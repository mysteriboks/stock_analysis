"""Tests for LLM temperature resolution across the config layers.

The temperature chain had a class of bug where a hardcoded 0.1 default at any
layer (settings, llm_config.yaml global, Pydantic field defaults) silently
overrode the layers below it and sent an unsupported value to models that only
accept their own default (e.g. gpt-5.6-luna). These tests pin the fixed
semantics: unset means None ("omit from the request"), and an explicit value —
including 0.0 — always wins.
"""

import pytest


@pytest.fixture
def _no_temperature_env(monkeypatch):
    """Ensure no LLM_TEMPERATURE leaks from the developer's environment or .env."""
    monkeypatch.delenv("LLM_TEMPERATURE", raising=False)
    monkeypatch.setattr("src.stock_analysis.config.settings.settings.temperature", None)


class TestTemperatureResolution:
    def test_unset_everywhere_resolves_to_none(self, _no_temperature_env):
        """No layer sets a temperature → resolved config must be None.

        None is what makes crewai.LLM omit the param entirely (both the
        generic LiteLLM path and the native OpenAICompletion class strip
        None), letting the model use its own default.
        """
        from src.stock_analysis.agents.base_agent import BaseAgent

        agent = BaseAgent("technical_analyst")
        assert agent.get_resolved_llm_config()["temperature"] is None

    def test_unset_temperature_builds_llm_with_none(self, _no_temperature_env):
        """The built crewai.LLM itself carries temperature=None."""
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.openrouter_api_key",
            "sk-or-test",
        )
        try:
            from src.stock_analysis.agents.base_agent import BaseAgent

            agent = BaseAgent("technical_analyst")
            assert agent._build_llm().temperature is None
        finally:
            monkeypatch.undo()

    def test_env_zero_is_applied_not_treated_as_unset(self, monkeypatch):
        """LLM_TEMPERATURE=0.0 must survive: 'is not None' checks everywhere,
        never truthiness — 0.0 is a legitimate deterministic-output setting."""
        monkeypatch.setenv("LLM_TEMPERATURE", "0.0")

        # Settings is a singleton instantiated at import; re-read the env var
        # through a fresh instance to avoid reloading the module globally.
        from src.stock_analysis.config.settings import Settings

        assert Settings(_env_file=None).temperature == 0.0

        # Patch the singleton BEFORE constructing the agent — resolution
        # happens in BaseAgent.__init__, not at get_resolved_llm_config().
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.temperature", 0.0
        )

        from src.stock_analysis.agents.base_agent import BaseAgent

        agent = BaseAgent("technical_analyst")
        assert agent.get_resolved_llm_config()["temperature"] == 0.0

    def test_yaml_per_agent_override_wins_over_env(self, monkeypatch):
        """llm_config.yaml per-agent overrides outrank env vars (step 3 > 2)."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.openrouter_api_key",
            "sk-or-test",
        )
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.temperature", 0.9
        )

        from src.stock_analysis.config.loader import config_loader

        # investment_advisor has per-agent entries in llm_config.yaml; give it
        # a temperature override via the loader's parsed agents dict.
        cfg = config_loader.load_llm_config()
        original = dict(cfg.agents.get("investment_advisor") or {})
        cfg.agents["investment_advisor"] = {**original, "temperature": 0.2}

        try:
            from src.stock_analysis.agents.base_agent import BaseAgent

            agent = BaseAgent("investment_advisor")
            assert agent.get_resolved_llm_config()["temperature"] == 0.2
        finally:
            cfg.agents["investment_advisor"] = original

    def test_reactive_fallback_clears_rejected_temperature(self, monkeypatch):
        """When a provider rejects a set temperature with its 400 message, the
        wrapper retries once with temperature cleared — the safety net that
        stays in place even though the YAML no longer sends 0.1 by default."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")

        from crewai import LLM

        from src.stock_analysis.agents.base_agent import _with_llm_param_fallbacks

        llm = LLM(model="openai/gpt-6-luna", temperature=0.1, max_tokens=100)

        calls = []

        def raising_then_ok(*args, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise Exception(
                    "Unsupported value: 'temperature' does not support 0.1 "
                    "with this model. Only the default (1) value is supported."
                )
            return "ok"

        llm.call = raising_then_ok
        wrapped = _with_llm_param_fallbacks(llm)
        assert wrapped.call(messages="hi") == "ok"
        assert len(calls) == 2
        assert llm.temperature is None

    def test_gpt6_uses_max_completion_tokens(self, _no_temperature_env):
        """GPT-6 family models must use max_completion_tokens instead of max_tokens."""
        from src.stock_analysis.agents.base_agent import BaseAgent

        agent = BaseAgent("technical_analyst")
        for model in (
            "gpt-6-luna",
            "openai/gpt-6.2-sol",
            "gpt-6.1-terra",
            "gpt-6.2-astra",
        ):
            assert agent._uses_completion_tokens(model) is True
        assert agent._uses_completion_tokens("claude-sonnet-5-5") is False


class TestMultiProviderModels:
    """Verify CrewAI LLM construction & preflight for Gemini and Claude 5.5."""

    def test_gemini_neon_and_hydrogen_build_with_max_output_tokens(
        self, monkeypatch, _no_temperature_env
    ):
        from crewai.llms.providers.gemini.completion import GeminiCompletion

        from src.stock_analysis.agents.base_agent import BaseAgent

        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.google_api_key", None
        )
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.gemini_api_key",
            "AIza-test-gemini",
        )

        for provider, model in (
            ("gemini", "gemini-4-neon"),
            ("gemini", "gemini-4-hydrogen"),
            ("gemini", "gemini/gemini-4-neon"),
            ("google", "gemini-4-neon"),
        ):
            llm = BaseAgent(
                "technical_analyst", llm_provider=provider, model=model
            )._build_llm()
            assert isinstance(llm, GeminiCompletion)
            assert llm.max_output_tokens == 12000
            assert llm.api_key == "AIza-test-gemini"
            expected = model.split("/", 1)[1] if "/" in model else model
            assert llm.model == expected

    def test_gemini_falls_back_to_google_api_key(
        self, monkeypatch, _no_temperature_env
    ):
        from src.stock_analysis.agents.base_agent import BaseAgent

        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.gemini_api_key", None
        )
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.google_api_key",
            "AIza-test-google",
        )

        llm = BaseAgent(
            "technical_analyst", llm_provider="gemini", model="gemini-4-hydrogen"
        )._build_llm()
        assert llm.api_key == "AIza-test-google"
        assert llm.model == "gemini-4-hydrogen"

    def test_anthropic_claude_5_5_models_build_cleanly(
        self, monkeypatch, _no_temperature_env
    ):
        from crewai.llms.providers.anthropic.completion import AnthropicCompletion

        from src.stock_analysis.agents.base_agent import BaseAgent

        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.anthropic_api_key",
            "sk-ant-test",
        )

        for agent_name, model in (
            ("investment_advisor", "claude-sonnet-5-5"),
            ("technical_analyst", "claude-haiku-5-5"),
        ):
            llm = BaseAgent(
                agent_name, llm_provider="anthropic", model=model
            )._build_llm()
            assert isinstance(llm, AnthropicCompletion)
            assert llm.model == model
            assert llm.api_key == "sk-ant-test"
            assert llm.max_tokens > 0

    def test_preflight_checks_gemini_and_anthropic_keys(self, monkeypatch):
        from src.stock_analysis.agents.base_agent import preflight_llm_credentials

        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.gemini_api_key", None
        )
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.google_api_key", None
        )
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.anthropic_api_key", None
        )

        gemini_problems = preflight_llm_credentials(provider_override="gemini")
        assert gemini_problems and "GEMINI_API_KEY" in gemini_problems[0]

        anthropic_problems = preflight_llm_credentials(provider_override="anthropic")
        assert anthropic_problems and "ANTHROPIC_API_KEY" in anthropic_problems[0]

        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.gemini_api_key", "AIza-ok"
        )
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.anthropic_api_key", "sk-ant-ok"
        )
        assert preflight_llm_credentials(provider_override="gemini") == []
        assert preflight_llm_credentials(provider_override="google") == []
        assert preflight_llm_credentials(provider_override="anthropic") == []

    def test_openrouter_models_build_with_base_url_and_headers(
        self, monkeypatch, _no_temperature_env
    ):
        from crewai.llms.providers.openai_compatible.completion import (
            OpenAICompatibleCompletion,
        )

        from src.stock_analysis.agents.base_agent import BaseAgent

        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.openrouter_api_key",
            "sk-or-test",
        )
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.openrouter_site_url",
            "https://equitylens.local",
        )

        for model, expected_model in (
            ("openai/gpt-6.2-sol", "openai/gpt-6.2-sol"),
            ("anthropic/claude-sonnet-5-5", "anthropic/claude-sonnet-5-5"),
            ("google/gemini-4-neon", "google/gemini-4-neon"),
            ("openrouter/openai/gpt-6-luna", "openai/gpt-6-luna"),
        ):
            llm = BaseAgent(
                "technical_analyst", llm_provider="openrouter", model=model
            )._build_llm()
            assert isinstance(llm, OpenAICompatibleCompletion)
            assert llm.model == expected_model
            assert llm.base_url == "https://openrouter.ai/api/v1"
            assert llm.api_key == "sk-or-test"
            assert llm.default_headers["X-Title"] == "Comprehensive Stock Analysis"
            assert llm.default_headers["HTTP-Referer"] == "https://equitylens.local"

    def test_preflight_checks_openrouter_key(self, monkeypatch):
        from src.stock_analysis.agents.base_agent import preflight_llm_credentials

        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.openrouter_api_key", None
        )
        problems = preflight_llm_credentials(provider_override="openrouter")
        assert problems and "OPENROUTER_API_KEY" in problems[0]

        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.openrouter_api_key",
            "sk-or-ok",
        )
        assert preflight_llm_credentials(provider_override="openrouter") == []

    def test_apply_category_overrides_routes_tasks_independently(self, monkeypatch):
        from src.stock_analysis.agents.base_agent import BaseAgent

        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.openrouter_api_key",
            "sk-or-test",
        )
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.anthropic_api_key",
            "sk-ant-test",
        )
        overrides = {
            "extraction": {"provider": "openrouter", "model": "openai/gpt-6-luna"},
            "synthesis": {"provider": "anthropic", "model": "claude-sonnet-5-5"},
        }

        extractor = BaseAgent(
            "data_collector", llm_provider="openrouter", model="openai/gpt-6-luna"
        )
        extractor.apply_category_overrides(overrides)
        ext_llm = extractor._build_llm()
        assert ext_llm.model == "openai/gpt-6-luna"
        assert ext_llm.base_url == "https://openrouter.ai/api/v1"

        advisor = BaseAgent(
            "investment_advisor", llm_provider="openrouter", model="openai/gpt-6-luna"
        )
        advisor.apply_category_overrides(overrides)
        adv_llm = advisor._build_llm()
        assert adv_llm.model == "claude-sonnet-5-5"
        assert adv_llm.api_key == "sk-ant-test"

    def test_gemini_trailing_model_turn_gets_user_continuation(self, monkeypatch):
        from crewai import LLM

        from src.stock_analysis.agents.base_agent import _with_llm_param_fallbacks

        monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")

        for model in ("gemini/gemini-4-neon", "openrouter/google/gemini-4-neon"):
            llm = LLM(model=model, max_tokens=100)
            seen = []

            def _fake_call(*args, **kwargs):
                seen.append((args, kwargs))
                return "ok"

            llm.call = _fake_call
            wrapped = _with_llm_param_fallbacks(llm)

            # Keyword messages ending on assistant -> appended cleanly without mutation
            kw_msgs = [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "thinking"},
            ]
            assert wrapped.call(messages=kw_msgs) == "ok"
            assert len(kw_msgs) == 2
            assert seen[-1][1]["messages"][-1] == {
                "role": "user",
                "content": "Continue.",
            }

            # Positional messages ending on model -> appended
            pos_msgs = [
                {"role": "user", "content": "hi"},
                {"role": "model", "content": "step"},
            ]
            assert wrapped.call(pos_msgs) == "ok"
            assert len(pos_msgs) == 2
            assert seen[-1][0][0][-1] == {"role": "user", "content": "Continue."}

            # Already ending with user -> untouched
            user_msgs = [{"role": "user", "content": "hi"}]
            assert wrapped.call(messages=user_msgs) == "ok"
            assert seen[-1][1]["messages"] == user_msgs

    def test_reactive_fallback_retries_trailing_model_turn(self, monkeypatch):
        from crewai import LLM

        from src.stock_analysis.agents.base_agent import _with_llm_param_fallbacks

        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
        llm = LLM(model="openai/gpt-6-luna", max_tokens=100)
        calls = []

        def _fail_once(*args, **kwargs):
            calls.append(kwargs["messages"])
            if len(calls) == 1:
                raise Exception(
                    "400 INVALID_ARGUMENT: Requests ending with a model turn "
                    "are not supported."
                )
            return "ok"

        llm.call = _fail_once
        wrapped = _with_llm_param_fallbacks(llm)
        msgs = [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "halfway"},
        ]
        assert wrapped.call(messages=msgs) == "ok"
        assert len(calls) == 2
        assert calls[1][-1] == {"role": "user", "content": "Continue."}

    def test_transient_503_retries_with_backoff_and_succeeds(self, monkeypatch):
        from crewai import LLM

        from src.stock_analysis.agents import base_agent

        monkeypatch.setenv("GEMINI_API_KEY", "AIza-test")
        delays = []
        monkeypatch.setattr(base_agent.time, "sleep", delays.append)

        llm = LLM(model="gemini/gemini-4-neon", max_tokens=100)
        attempts = []

        def _flaky_call(*args, **kwargs):
            attempts.append(1)
            if len(attempts) <= 2:
                raise Exception(
                    "503 UNAVAILABLE. {'error': {'code': 503, 'message': "
                    "'This model is currently experiencing high demand.', "
                    "'status': 'UNAVAILABLE'}}"
                )
            return "ok"

        llm.call = _flaky_call
        wrapped = base_agent._with_llm_param_fallbacks(llm)
        assert wrapped.call(messages=[{"role": "user", "content": "hi"}]) == "ok"
        assert len(attempts) == 3
        assert delays == [2.0, 4.0]

    def test_permanent_401_is_not_retried(self, monkeypatch):
        from crewai import LLM

        from src.stock_analysis.agents import base_agent

        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
        delays = []
        monkeypatch.setattr(base_agent.time, "sleep", delays.append)

        llm = LLM(model="openai/gpt-6-luna", max_tokens=100)
        attempts = []

        def _auth_fail(*args, **kwargs):
            attempts.append(1)
            raise Exception("401 authentication_error: invalid x-api-key")

        llm.call = _auth_fail
        wrapped = base_agent._with_llm_param_fallbacks(llm)
        with pytest.raises(Exception, match="401"):
            wrapped.call(messages=[{"role": "user", "content": "hi"}])
        assert len(attempts) == 1
        assert delays == []


class TestReasoningEffortAndEmptyRecovery:
    """Verify reasoning_effort config, provider gating, and empty recovery."""

    def test_category_and_agent_reasoning_effort_resolution(self):
        from src.stock_analysis.agents.base_agent import BaseAgent

        assert (
            BaseAgent("fundamental_analyst").get_resolved_llm_config()[
                "reasoning_effort"
            ]
            == "low"
        )
        assert (
            BaseAgent("investment_advisor").get_resolved_llm_config()[
                "reasoning_effort"
            ]
            == "medium"
        )
        assert (
            BaseAgent("report_generator").get_resolved_llm_config()["reasoning_effort"]
            == "low"
        )

    def test_build_llm_gates_reasoning_effort_to_openai_and_openrouter(
        self, monkeypatch, _no_temperature_env
    ):
        from src.stock_analysis.agents.base_agent import BaseAgent

        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.openrouter_api_key",
            "sk-or-test",
        )
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.openai_api_key",
            "sk-openai-test",
        )
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.anthropic_api_key",
            "sk-ant-test",
        )
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.gemini_api_key",
            "AIza-test",
        )

        or_llm = BaseAgent(
            "fundamental_analyst",
            llm_provider="openrouter",
            model="openai/gpt-6-luna",
        )._build_llm()
        assert or_llm.additional_params.get("reasoning_effort") == "low"

        oai_llm = BaseAgent(
            "investment_advisor",
            llm_provider="openai",
            model="gpt-6.2-sol",
        )._build_llm()
        assert oai_llm.additional_params.get("reasoning_effort") == "medium"

        ant_llm = BaseAgent(
            "fundamental_analyst",
            llm_provider="anthropic",
            model="claude-sonnet-5-5",
        )._build_llm()
        assert "reasoning_effort" not in (ant_llm.additional_params or {})

        gem_llm = BaseAgent(
            "fundamental_analyst",
            llm_provider="gemini",
            model="gemini-4-neon",
        )._build_llm()
        assert "reasoning_effort" not in (gem_llm.additional_params or {})

    def test_empty_response_triggers_lower_effort_and_higher_token_cap(
        self, monkeypatch
    ):
        from crewai import LLM

        from src.stock_analysis.agents.base_agent import _with_llm_param_fallbacks

        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
        llm = LLM(
            model="openai/gpt-6-luna",
            max_completion_tokens=6000,
            additional_params={"reasoning_effort": "medium"},
        )
        calls = []

        def _empty_then_ok(*args, **kwargs):
            calls.append(
                (
                    llm.additional_params.get("reasoning_effort"),
                    llm.max_completion_tokens,
                )
            )
            if len(calls) == 1:
                return ""
            return "recovered analysis"

        llm.call = _empty_then_ok
        wrapped = _with_llm_param_fallbacks(llm)
        assert wrapped.call(messages=[{"role": "user", "content": "hi"}]) == (
            "recovered analysis"
        )
        assert calls[0] == ("medium", 6000)
        assert calls[1] == ("low", 16000)

    def test_empty_response_exception_retries_with_none_effort(self, monkeypatch):
        from crewai import LLM

        from src.stock_analysis.agents.base_agent import _with_llm_param_fallbacks

        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
        llm = LLM(
            model="openai/gpt-6-luna",
            max_completion_tokens=6000,
            additional_params={"reasoning_effort": "low"},
        )
        attempts = []

        def _raise_empty_then_ok(*args, **kwargs):
            attempts.append(llm.additional_params.get("reasoning_effort"))
            if len(attempts) == 1:
                raise ValueError("Invalid response from LLM call - None or empty.")
            return "ok"

        llm.call = _raise_empty_then_ok
        wrapped = _with_llm_param_fallbacks(llm)
        assert wrapped.call(messages=[{"role": "user", "content": "hi"}]) == "ok"
        assert attempts == ["low", "none"]
        assert llm.max_completion_tokens == 16000

    def test_unrecognized_reasoning_effort_param_is_stripped(self, monkeypatch):
        from crewai import LLM

        from src.stock_analysis.agents.base_agent import _with_llm_param_fallbacks

        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
        llm = LLM(
            model="openai/gpt-6-luna",
            max_tokens=100,
            additional_params={"reasoning_effort": "low"},
        )
        attempts = []

        def _reject_param_then_ok(*args, **kwargs):
            attempts.append("reasoning_effort" in llm.additional_params)
            if len(attempts) == 1:
                raise Exception("400 Unknown parameter: 'reasoning_effort'")
            return "ok"

        llm.call = _reject_param_then_ok
        wrapped = _with_llm_param_fallbacks(llm)
        assert wrapped.call(messages=[{"role": "user", "content": "hi"}]) == "ok"
        assert attempts == [True, False]
