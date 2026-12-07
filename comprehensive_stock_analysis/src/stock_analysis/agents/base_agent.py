"""Base agent class with centralised LLM configuration resolution."""

import asyncio
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from crewai import LLM, Agent

from ..config.loader import AgentConfig, config_loader
from ..config.settings import settings
from ..llm_budget import (
    AnalysisAbortedError,
    LLMBudgetExceededError,
    check_and_increment,
)

# Matches OpenAI's 400 when a model only accepts the default temperature, e.g.
# "Unsupported value: 'temperature' does not support 0 with this model."
_TEMPERATURE_UNSUPPORTED_RE = re.compile(
    r"'temperature'\s+does not support", re.IGNORECASE
)

# Providers that authenticate with a single API-key env var (LiteLLM's own
# naming), checked directly via os.environ since Settings only models the four
# providers this app wires an explicit api_key kwarg for (openai, anthropic,
# gemini, openrouter — see BaseAgent._build_llm). Providers not listed here
# (ollama, azure, bedrock, vertexai, and anything unlisted) use multi-value or
# credential-file auth, or need no key at all — validated by LiteLLM/the
# provider SDK at call time instead of here.
_PROVIDER_API_KEY_ENV = {
    "groq": "GROQ_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "cohere": "COHERE_API_KEY",
    "huggingface": "HUGGINGFACE_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "xai": "XAI_API_KEY",
    "perplexity": "PERPLEXITYAI_API_KEY",
    "fireworks_ai": "FIREWORKS_AI_API_KEY",
    "together_ai": "TOGETHERAI_API_KEY",
    "cerebras": "CEREBRAS_API_KEY",
    "zai": "ZAI_API_KEY",
}

_PROVIDER_ALIASES = {"z.ai": "zai", "google": "gemini"}


def _resolve_gemini_api_key() -> Optional[str]:
    return (
        settings.gemini_api_key
        or settings.google_api_key
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
    )


def _resolve_openrouter_api_key() -> Optional[str]:
    return settings.openrouter_api_key or os.environ.get("OPENROUTER_API_KEY")


# Matches OpenAI's 400 when a reasoning model can't combine tools + reasoning_effort
# on /v1/chat/completions, e.g. "Function tools with reasoning_effort are not
# supported for gpt-5.6-luna / gpt-6-luna in /v1/chat/completions. ... or set
# reasoning_effort to 'none'." — the message itself names the fix.
_REASONING_EFFORT_TOOLS_UNSUPPORTED_RE = re.compile(
    r"reasoning_effort.{0,60}not supported", re.IGNORECASE
)

# Matches providers/models that reject reasoning_effort outright as an unknown
# or unsupported parameter (without the tool-use "set reasoning_effort to 'none'"
# guidance above).
_REASONING_EFFORT_UNSUPPORTED_RE = re.compile(
    r"(?:unrecognized|unknown|unexpected|invalid|unsupported)\s+"
    r"(?:parameter|field|argument).*reasoning_effort"
    r"|reasoning_effort.{0,60}"
    r"(?:not accepted|is not allowed|unknown|unrecognized|invalid)",
    re.IGNORECASE,
)

_EMPTY_RESPONSE_RE = re.compile(
    r"Invalid response from LLM call.*None or empty", re.IGNORECASE
)

_TRAILING_MODEL_TURN_RE = re.compile(r"ending with a model turn", re.IGNORECASE)

_TRANSIENT_OVERLOAD_RE = re.compile(
    r"\b(502|503|504)\b|UNAVAILABLE|overloaded_error|high demand|"
    r"temporarily unavailable",
    re.IGNORECASE,
)
_TRANSIENT_MAX_RETRIES = 3
_TRANSIENT_BASE_DELAY_S = 2.0


def _ensure_ends_with_user_turn(
    args: tuple, kwargs: Dict[str, Any]
) -> Tuple[tuple, Dict[str, Any], bool]:
    """Append a user turn if ``messages`` ends on an assistant/model turn.

    Gemini rejects requests whose final message has role ``assistant``/``model``
    (which CrewAI occasionally passes on tool/iteration continuations). Returns
    shallow-copied args/kwargs so caller lists are never mutated in place.
    """
    cont = {"role": "user", "content": "Continue."}
    if "messages" in kwargs:
        msgs = kwargs["messages"]
        if (
            isinstance(msgs, list)
            and msgs
            and isinstance(msgs[-1], dict)
            and str(msgs[-1].get("role", "")).lower() in ("assistant", "model")
        ):
            new_kwargs = dict(kwargs)
            new_kwargs["messages"] = [*msgs, cont]
            return args, new_kwargs, True
    elif args:
        msgs = args[0]
        if (
            isinstance(msgs, list)
            and msgs
            and isinstance(msgs[-1], dict)
            and str(msgs[-1].get("role", "")).lower() in ("assistant", "model")
        ):
            new_args = ([*msgs, cont], *args[1:])
            return new_args, kwargs, True
    return args, kwargs, False


def _with_llm_param_fallbacks(llm: Any) -> Any:
    """Retry once with an unsupported param corrected, reacting to the actual rejection.

    Which OpenAI models accept a non-default temperature, or support function
    tools together with reasoning_effort on /v1/chat/completions, isn't
    consistent within a model family or predictable from the name (e.g.
    gpt-5.4-mini/nano accept custom temperature but gpt-5.5 doesn't;
    gpt-5/gpt-6 models may need reasoning_effort='none' to use tools at all) and shifts
    as new models ship — so this reacts to the provider's actual 400 instead of
    guessing per-model support upfront. The mutation persists on the llm
    instance, so only the first call on a given agent's LLM ever pays for a
    doomed attempt; later calls go straight through with the fix applied.
    """

    def _apply_fallback(e: Exception) -> bool:
        msg = str(e)
        if llm.temperature is not None and _TEMPERATURE_UNSUPPORTED_RE.search(msg):
            llm.temperature = None
            return True
        params = getattr(llm, "additional_params", None)
        if isinstance(params, dict):
            if params.get(
                "reasoning_effort"
            ) != "none" and _REASONING_EFFORT_TOOLS_UNSUPPORTED_RE.search(msg):
                # crewai's native OpenAICompletion class only forwards the
                # `reasoning_effort` *field* when its own is_o1_model check
                # matches (a hardcoded `"o1" in model.lower()` substring test that
                # doesn't know about gpt-5/gpt-6/o3/o4 — setting llm.reasoning_effort
                # directly is silently dropped for those). additional_params is
                # merged into the outgoing request unconditionally by every
                # completion-param builder (native and generic LiteLLM alike), so
                # route the override through there instead.
                params["reasoning_effort"] = "none"
                llm.reasoning_effort = "none"
                return True
            if (
                "reasoning_effort" in params
                and _REASONING_EFFORT_UNSUPPORTED_RE.search(msg)
            ):
                params.pop("reasoning_effort", None)
                llm.reasoning_effort = None
                return True
        return False

    def _recover_empty_response() -> bool:
        """Lower reasoning_effort and raise token cap if thinking exhausts budget."""
        changed = False
        params = getattr(llm, "additional_params", None)
        if not isinstance(params, dict):
            params = {}
            llm.additional_params = params
        cur_effort = params.get("reasoning_effort") or getattr(
            llm, "reasoning_effort", None
        )
        next_effort = {
            "high": "low",
            "medium": "low",
            "low": "none",
            "minimal": "none",
        }.get(str(cur_effort).lower() if cur_effort else "")
        if cur_effort is None:
            next_effort = "low"
        if next_effort and params.get("reasoning_effort") != next_effort:
            params["reasoning_effort"] = next_effort
            llm.reasoning_effort = next_effort
            changed = True

        for attr in ("max_completion_tokens", "max_tokens", "max_output_tokens"):
            val = getattr(llm, attr, None)
            if isinstance(val, int) and 0 < val < 16000:
                setattr(llm, attr, min(32000, max(16000, val * 2)))
                changed = True
        return changed

    is_gemini = (
        "gemini" in str(getattr(llm, "model", "")).lower()
        or getattr(llm, "llm_type", "") == "gemini"
    )

    def _prepare(args: tuple, kwargs: Dict[str, Any]) -> Tuple[tuple, Dict[str, Any]]:
        if is_gemini:
            new_args, new_kwargs, _ = _ensure_ends_with_user_turn(args, kwargs)
            return new_args, new_kwargs
        return args, kwargs

    def _retry_trailing_turn(
        e: Exception, args: tuple, kwargs: Dict[str, Any]
    ) -> Optional[Tuple[tuple, Dict[str, Any]]]:
        if _TRAILING_MODEL_TURN_RE.search(str(e)):
            new_args, new_kwargs, changed = _ensure_ends_with_user_turn(args, kwargs)
            if changed:
                return new_args, new_kwargs
        return None

    def _transient_delay(e: Exception, attempt: int) -> Optional[float]:
        if attempt >= _TRANSIENT_MAX_RETRIES:
            return None
        if isinstance(e, (AnalysisAbortedError, LLMBudgetExceededError)):
            return None
        msg = str(e)
        if "limit: 0" in msg:
            return None
        if _TRANSIENT_OVERLOAD_RE.search(msg):
            return _TRANSIENT_BASE_DELAY_S * (2**attempt)
        return None

    orig_call = llm.call

    def _call(*args: Any, **kwargs: Any) -> Any:
        call_args, call_kwargs = _prepare(args, kwargs)
        param_retried = False
        empty_retried = False
        for attempt in range(_TRANSIENT_MAX_RETRIES + 1):
            try:
                res = orig_call(*call_args, **call_kwargs)
                if (
                    res is None or (isinstance(res, str) and not res.strip())
                ) and not empty_retried:
                    if _recover_empty_response():
                        empty_retried = True
                        continue
                return res
            except Exception as e:
                if not empty_retried and _EMPTY_RESPONSE_RE.search(str(e)):
                    if _recover_empty_response():
                        empty_retried = True
                        continue
                if not param_retried and _apply_fallback(e):
                    param_retried = True
                    continue
                retried = _retry_trailing_turn(e, call_args, call_kwargs)
                if retried is not None:
                    call_args, call_kwargs = retried
                    continue
                delay = _transient_delay(e, attempt)
                if delay is not None:
                    time.sleep(delay)
                    continue
                raise

    llm.call = _call

    orig_acall = getattr(llm, "acall", None)
    if orig_acall is not None:

        async def _acall(*args: Any, **kwargs: Any) -> Any:
            call_args, call_kwargs = _prepare(args, kwargs)
            param_retried = False
            empty_retried = False
            for attempt in range(_TRANSIENT_MAX_RETRIES + 1):
                try:
                    res = await orig_acall(*call_args, **call_kwargs)
                    if (
                        res is None or (isinstance(res, str) and not res.strip())
                    ) and not empty_retried:
                        if _recover_empty_response():
                            empty_retried = True
                            continue
                    return res
                except Exception as e:
                    if not empty_retried and _EMPTY_RESPONSE_RE.search(str(e)):
                        if _recover_empty_response():
                            empty_retried = True
                            continue
                    if not param_retried and _apply_fallback(e):
                        param_retried = True
                        continue
                    retried = _retry_trailing_turn(e, call_args, call_kwargs)
                    if retried is not None:
                        call_args, call_kwargs = retried
                        continue
                    delay = _transient_delay(e, attempt)
                    if delay is not None:
                        await asyncio.sleep(delay)
                        continue
                    raise

        llm.acall = _acall
    return llm


def _with_budget(llm: Any) -> Any:
    """Wrap an LLM instance so every call checks the per-run budget FIRST.

    crewai.LLM is a factory (__new__ routes to native provider classes), so
    budget enforcement wraps the built instance's call/acall methods. Every
    agent in the app gets a wrapped LLM, so once the budget is exhausted no
    code path — agent loop, retry layer, or framework bug — can reach the
    LLM provider again within the run.
    """
    orig_call = llm.call

    def _budgeted_call(*args, **kwargs):
        check_and_increment()
        return orig_call(*args, **kwargs)

    llm.call = _budgeted_call

    orig_acall = getattr(llm, "acall", None)
    if orig_acall is not None:

        async def _budgeted_acall(*args, **kwargs):
            check_and_increment()
            return await orig_acall(*args, **kwargs)

        llm.acall = _budgeted_acall
    return llm


def preflight_llm_credentials(provider_override: Optional[str] = None) -> List[str]:
    """Return human-readable problems (empty list = OK) for the run's providers.

    Resolves every LLM provider the run could use — CLI override, else the env
    global, else the llm_config global plus any category/per-agent provider
    overrides — and checks each has its API key set. Lets a misconfigured run
    fail in ~1s with a clear message instead of after a full data-collection
    pass.
    """
    llm_cfg = config_loader.load_llm_config()
    providers = set()
    if provider_override:
        providers.add(provider_override)  # CLI override applies to every agent
    else:
        providers.add(settings.llm_provider or llm_cfg.global_defaults.provider)
        # Category providers still take effect under an env global
        for cat_cfg in llm_cfg.categories.values():
            if isinstance(cat_cfg, dict) and cat_cfg.get("provider"):
                providers.add(cat_cfg["provider"])
        # Per-agent provider overrides still take effect under an env global
        for agent_cfg in llm_cfg.agents.values():
            if isinstance(agent_cfg, dict) and agent_cfg.get("provider"):
                providers.add(agent_cfg["provider"])
        # agents.yaml llm_config blocks outrank llm_config.yaml per-agent
        # overrides (see BaseAgent._resolve_llm_config), so they must be
        # checked too or a misconfigured agent-level provider only fails
        # deep inside the flow instead of at preflight.
        for agent_config in config_loader.load_agents_config().values():
            agent_llm_cfg = agent_config.llm_config or {}
            if agent_llm_cfg.get("provider"):
                providers.add(agent_llm_cfg["provider"])

    problems: List[str] = []
    for p in sorted(providers):
        p = _PROVIDER_ALIASES.get(p.lower(), p.lower())
        if p == "openai":
            if not settings.openai_api_key:
                problems.append(
                    "provider 'openai' is selected but OPENAI_API_KEY is not set"
                )
        elif p == "anthropic":
            if not settings.anthropic_api_key:
                problems.append(
                    "provider 'anthropic' is selected but ANTHROPIC_API_KEY is not set"
                )
        elif p == "gemini":
            if not _resolve_gemini_api_key():
                problems.append(
                    "provider 'gemini' is selected but GEMINI_API_KEY "
                    "(or GOOGLE_API_KEY) is not set"
                )
        elif p == "openrouter":
            if not _resolve_openrouter_api_key():
                problems.append(
                    "provider 'openrouter' is selected but "
                    "OPENROUTER_API_KEY is not set"
                )
        elif p in _PROVIDER_API_KEY_ENV and not os.environ.get(
            _PROVIDER_API_KEY_ENV[p]
        ):
            problems.append(
                f"provider '{p}' is selected but {_PROVIDER_API_KEY_ENV[p]} is not set"
            )
        # ollama, azure, bedrock, vertexai, and any other unlisted provider use
        # multi-value or credential-file auth (or need no key) — validated by
        # LiteLLM/the provider SDK at call time instead of here.
    return problems


class BaseAgent:
    """Base agent that resolves LLM provider/model from a multi-layer config chain.

    Priority (highest wins):
      constructor args  >  agents.yaml llm_config  >  llm_config.yaml per-agent
      >  llm_config.yaml categories  >  env vars (settings)
      >  llm_config.yaml global defaults
    """

    def __init__(
        self,
        agent_name: str,
        llm_provider: Optional[str] = None,
        model: Optional[str] = None,
    ):
        self.agent_name = agent_name
        self._init_provider = llm_provider  # may be None → use config
        self._init_model = model  # may be None → use config
        self.config = config_loader.get_agent_config(agent_name)
        self._resolved = self._resolve_llm_config()
        # LLM, tools, and Agent are built lazily on first get_agent() call
        # so the app can be constructed without an API key (e.g. for --help).
        self._llm: Optional[Any] = None
        self._tools: Optional[List[Any]] = None
        self._agent: Optional[Any] = None

    # ── LLM resolution ────────────────────────────────────────────────────────

    def _resolve_llm_config(self) -> Dict[str, Any]:
        """Merge all config sources into a single resolved dict.

        Resolution order (lowest → highest priority):
          1. llm_config.yaml global defaults
          2. env vars via settings (global deployment override)
          3. llm_config.yaml category for this agent's workload class
          4. llm_config.yaml per-agent overrides
          5. agents.yaml llm_config block (per-agent fine-grained)
          6. constructor args (programmatic override)
        """
        llm_file_cfg = config_loader.load_llm_config()
        g = llm_file_cfg.global_defaults

        # 1. Start with yaml global defaults
        resolved: Dict[str, Any] = {
            "provider": g.provider,
            "model": g.model,
            "temperature": g.temperature,
            "max_tokens": g.max_tokens,
            "timeout": g.timeout,
            "max_retries": g.max_retries,
            "reasoning_effort": g.reasoning_effort,
        }

        # 2. Apply settings (env vars) — only when non-empty
        if settings.llm_provider:
            resolved["provider"] = settings.llm_provider
        if settings.llm_model:
            resolved["model"] = settings.llm_model
        # max_tokens from settings always applies (numeric default). temperature
        # only applies when explicitly set (None means "defer to the YAML layers
        # already in resolved") — settings.temperature used to default to 0.1 and
        # override every layer unconditionally, which is what sent an unsupported
        # temperature to models that only accept their own default.
        if settings.temperature is not None:
            resolved["temperature"] = settings.temperature
        resolved["max_tokens"] = settings.max_tokens

        # 3. Apply llm_config.yaml category for this agent's workload class
        category = llm_file_cfg.agent_categories.get(self.agent_name)
        resolved["category"] = category
        if category:
            cat_yaml = llm_file_cfg.categories.get(category) or {}
            for key in (
                "provider",
                "model",
                "temperature",
                "max_tokens",
                "timeout",
                "max_retries",
                "reasoning_effort",
            ):
                if cat_yaml.get(key) is not None:
                    resolved[key] = cat_yaml[key]

        # 4. Apply llm_config.yaml per-agent overrides
        agent_yaml = llm_file_cfg.agents.get(self.agent_name) or {}
        for key in (
            "provider",
            "model",
            "temperature",
            "max_tokens",
            "timeout",
            "max_retries",
            "reasoning_effort",
        ):
            if agent_yaml.get(key) is not None:
                resolved[key] = agent_yaml[key]

        # 5. Apply agents.yaml llm_config block
        agent_block = self.config.llm_config or {}
        for key in (
            "provider",
            "model",
            "temperature",
            "max_tokens",
            "timeout",
            "max_retries",
            "reasoning_effort",
        ):
            if agent_block.get(key) is not None:
                resolved[key] = agent_block[key]

        # 6. Apply constructor args (highest priority)
        if self._init_provider is not None:
            resolved["provider"] = self._init_provider
        if self._init_model is not None:
            resolved["model"] = self._init_model

        return resolved

    # OpenAI models that require max_completion_tokens instead of max_tokens
    _COMPLETION_TOKENS_PREFIXES = ("o1", "o3", "o4-", "gpt-5", "gpt-6")

    def _uses_completion_tokens(self, model: str) -> bool:
        """Return True for OpenAI models that only accept max_completion_tokens."""
        m = model.lower()
        if "/" in m:
            m = m.split("/", 1)[1]
        return any(m.startswith(p) for p in self._COMPLETION_TOKENS_PREFIXES)

    def _build_llm(self) -> LLM:
        """Construct a crewai.LLM from the resolved config."""
        provider = _PROVIDER_ALIASES.get(
            str(self._resolved["provider"]).strip().lower(),
            str(self._resolved["provider"]).strip().lower(),
        )
        model = str(self._resolved["model"]).strip()

        # LiteLLM calls Z.AI ``zai`` when it is selected as the direct
        # provider. OpenRouter keeps the upstream model ID inside its own
        # provider prefix, so do not rewrite that ID in the OpenRouter case.
        if provider == "zai" and model.lower().startswith("z.ai/"):
            model = "zai/" + model.split("/", 1)[1]
        if provider == "openrouter" and model.lower().startswith("z.ai/"):
            model = "z-ai/" + model.split("/", 1)[1]
        if provider == "openai" and model.lower().startswith("z.ai/"):
            model = "zai/" + model.split("/", 1)[1]
            provider = "zai"

        # Validate API key before attempting to construct the LLM
        if provider == "openai" and not settings.openai_api_key:
            raise ValueError(
                "OPENAI_API_KEY is not set. "
                "Set it in .env or as an environment variable."
            )
        if provider == "anthropic" and not settings.anthropic_api_key:
            raise ValueError(
                "ANTHROPIC_API_KEY is not set. "
                "Set it in .env or as an environment variable."
            )
        if provider == "gemini" and not _resolve_gemini_api_key():
            raise ValueError(
                "GEMINI_API_KEY (or GOOGLE_API_KEY) is not set. "
                "Set it in .env or as an environment variable."
            )
        if provider == "openrouter" and not _resolve_openrouter_api_key():
            raise ValueError(
                "OPENROUTER_API_KEY is not set. "
                "Set it in .env or as an environment variable."
            )

        # Build the LiteLLM model string: "<prefix><model>". A slash inside
        # an OpenRouter model ID is not itself a LiteLLM provider prefix.
        llm_cfg = config_loader.load_llm_config()
        prefix = llm_cfg.provider_prefixes.get(provider, f"{provider}/")
        if model.lower().startswith(prefix.lower()):
            litellm_model = model
        else:
            litellm_model = f"{prefix}{model.lstrip('/')}"

        # Newer OpenAI models (o1, o3, gpt-5, gpt-6, …) use max_completion_tokens;
        # CrewAI's native GeminiCompletion reads max_output_tokens rather than
        # max_tokens.
        if provider == "openai" and self._uses_completion_tokens(model):
            token_kwargs: dict = {"max_completion_tokens": self._resolved["max_tokens"]}
        elif provider == "gemini":
            token_kwargs = {"max_output_tokens": self._resolved["max_tokens"]}
        else:
            token_kwargs = {"max_tokens": self._resolved["max_tokens"]}

        extra_kwargs: Dict[str, Any] = {}
        if provider == "openrouter":
            extra_kwargs["base_url"] = settings.openrouter_base_url
            headers: Dict[str, str] = {}
            if settings.openrouter_app_name:
                headers["X-Title"] = settings.openrouter_app_name
            if settings.openrouter_site_url:
                headers["HTTP-Referer"] = settings.openrouter_site_url
            if headers:
                extra_kwargs["default_headers"] = headers

        llm = LLM(
            model=litellm_model,
            temperature=self._resolved["temperature"],
            **token_kwargs,
            timeout=self._resolved["timeout"],
            max_retries=self._resolved["max_retries"],
            api_key=(
                settings.openai_api_key
                if provider == "openai"
                else (
                    settings.anthropic_api_key
                    if provider == "anthropic"
                    else (
                        _resolve_gemini_api_key()
                        if provider == "gemini"
                        else (
                            _resolve_openrouter_api_key()
                            if provider == "openrouter"
                            else None
                        )
                    )
                )
            ),
            **extra_kwargs,
        )

        # Forward reasoning_effort via additional_params for OpenRouter and
        # OpenAI GPT-5/6/o-series models so unbounded internal thinking tokens
        # cannot consume the entire max_tokens budget. Direct Anthropic/Gemini
        # providers reject OpenAI's reasoning_effort field, so omit it there.
        effort = self._resolved.get("reasoning_effort")
        if effort and (
            provider == "openrouter"
            or (provider == "openai" and self._uses_completion_tokens(model))
        ):
            params = getattr(llm, "additional_params", None)
            if not isinstance(params, dict):
                params = {}
                llm.additional_params = params
            params["reasoning_effort"] = effort
            llm.reasoning_effort = effort

        return _with_budget(_with_llm_param_fallbacks(llm))

    # ── Agent creation ────────────────────────────────────────────────────────

    def _get_tools(self) -> List[Any]:
        """Return tools for this agent. Override in subclasses."""
        return []

    def _create_agent(self) -> Agent:
        """Instantiate the CrewAI Agent from config + resolved LLM."""
        kwargs: Dict[str, Any] = dict(
            role=self.config.role,
            goal=self.config.goal,
            backstory=self.config.backstory,
            verbose=self.config.verbose,
            allow_delegation=self.config.allow_delegation,
            tools=self._tools or [],
            llm=self._llm,
            max_iter=self.config.max_iter,
            # Hard timeout so a hung LLM/tool call can never stall a run forever
            max_execution_time=self.config.max_execution_time,
            # RPM throttle: a runaway loop is slowed to a crawl long before
            # the timeout or call budget end it
            max_rpm=self.config.max_rpm,
            # One retry after execution errors — retry storms multiply cost
            max_retry_limit=self.config.max_retry_limit,
            # Current date in task context (correct 'as of' statements for free)
            inject_date=self.config.inject_date,
            # CrewAI-native tool-result cache: identical tool calls within a run
            # return the cached result, which also lets CrewAI's repeated-call
            # guard terminate tool loops
            cache=True,
            respect_context_window=True,
        )
        # reasoning is opt-in via agents.yaml llm_config block
        agent_block = self.config.llm_config or {}
        if agent_block.get("reasoning"):
            kwargs["reasoning"] = True
            kwargs["max_reasoning_attempts"] = agent_block.get(
                "max_reasoning_attempts", 3
            )
        return Agent(**kwargs)

    # ── Public helpers ────────────────────────────────────────────────────────

    def apply_category_overrides(
        self, category_models: Optional[Dict[str, Dict[str, str]]]
    ) -> None:
        """Apply per-run category provider/model overrides on top of resolved config."""
        cat = self._resolved.get("category")
        if not cat or not category_models:
            return
        override = category_models.get(cat) or {}
        if override.get("provider"):
            self._resolved["provider"] = override["provider"]
        if override.get("model"):
            self._resolved["model"] = override["model"]
        self._llm = None

    def get_agent(self) -> Agent:
        if self._agent is None:
            if self._llm is None:
                self._llm = self._build_llm()
            if self._tools is None:
                self._tools = self._get_tools()
            self._agent = self._create_agent()
        return self._agent

    def get_config(self) -> AgentConfig:
        return self.config

    def get_resolved_llm_config(self) -> Dict[str, Any]:
        """Expose the resolved LLM config (useful for debugging/logging)."""
        return dict(self._resolved)
