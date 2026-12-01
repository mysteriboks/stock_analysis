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
    """Ensure no LLM_TEMPERATURE leaks from the developer's environment."""
    monkeypatch.delenv("LLM_TEMPERATURE", raising=False)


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

        llm = LLM(model="openai/gpt-5.6-luna", temperature=0.1, max_tokens=100)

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


class TestProviderModelPrefixing:
    """_build_llm must prefix the model with the provider's LiteLLM prefix
    unless it already carries it. A bare '/'-in-model check misfires for
    providers whose model strings legitimately contain slashes without the
    routing prefix — OpenRouter's mandatory 'vendor/model' scheme above all."""

    @pytest.fixture(autouse=True)
    def _clean_env(self, monkeypatch):
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    def _build(self, provider, model, monkeypatch):
        """Return the built LLM instance. Note: crewai's native provider
        classes normalise .model (stripping the routing prefix) and carry
        routing in .provider/.base_url instead — so assertions target those."""
        from src.stock_analysis.agents.base_agent import BaseAgent

        agent = BaseAgent("technical_analyst", llm_provider=provider, model=model)
        return agent._build_llm()

    def test_openrouter_vendor_model_gets_prefixed(self, monkeypatch):
        """openrouter + 'vendor/model' must route via OpenRouter, not direct
        to the vendor (the old '/'-check bug sent 'anthropic/…' verbatim,
        which crewai resolves to a native Anthropic client)."""
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
        llm = self._build("openrouter", "anthropic/claude-sonnet-4-6", monkeypatch)
        assert llm.provider == "openrouter"
        assert "openrouter.ai" in str(llm.base_url)
        assert llm.model == "anthropic/claude-sonnet-4-6"

    def test_pre_prefixed_model_not_double_prefixed(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
        llm = self._build(
            "openrouter", "openrouter/anthropic/claude-sonnet-4-6", monkeypatch
        )
        assert llm.provider == "openrouter"
        assert "openrouter.ai" in str(llm.base_url)

    def test_openai_plain_model_unchanged(self, monkeypatch):
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.openai_api_key", "sk-test"
        )
        llm = self._build("openai", "gpt-5.6-luna", monkeypatch)
        assert llm.model == "gpt-5.6-luna"
        assert getattr(llm, "provider", "openai") != "openrouter"

    def test_openrouter_missing_key_raises(self, monkeypatch):
        from src.stock_analysis.agents.base_agent import BaseAgent

        agent = BaseAgent(
            "technical_analyst",
            llm_provider="openrouter",
            model="anthropic/claude-sonnet-4-6",
        )
        with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
            agent._build_llm()


class TestReasoningEffort:
    """reasoning_effort is always sent explicitly (default 'none') so OpenAI
    reasoning models never combine function tools with a non-none effort on
    /v1/chat/completions — the 400 that cost a doomed request per agent."""

    def test_default_is_none(self):
        """No layer sets reasoning_effort → resolved value is 'none'.

        Hermetic: patches the loader's parsed global AND clears
        technical_analyst's tier entry, since every production agent is now
        explicitly wired to a tier in llm_config.yaml — this test exercises
        the fallthrough-to-global path in isolation, not any live agent."""
        from src.stock_analysis.agents.base_agent import BaseAgent
        from src.stock_analysis.config.loader import config_loader

        cfg = config_loader.load_llm_config()
        original_global = cfg.global_defaults.reasoning_effort
        original_agent = cfg.agents.pop("technical_analyst", None)
        cfg.global_defaults.reasoning_effort = "none"
        try:
            agent = BaseAgent("technical_analyst")
            assert agent.get_resolved_llm_config()["reasoning_effort"] == "none"
        finally:
            cfg.global_defaults.reasoning_effort = original_global
            if original_agent is not None:
                cfg.agents["technical_analyst"] = original_agent

    def test_built_llm_carries_none_by_default(self, _no_temperature_env):
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
        try:
            from src.stock_analysis.agents.base_agent import BaseAgent
            from src.stock_analysis.config.loader import config_loader

            cfg = config_loader.load_llm_config()
            original_global = cfg.global_defaults.reasoning_effort
            original_agent = cfg.agents.pop("technical_analyst", None)
            cfg.global_defaults.reasoning_effort = "none"
            try:
                agent = BaseAgent("technical_analyst")
                llm = agent._build_llm()
                assert llm.additional_params["reasoning_effort"] == "none"
            finally:
                cfg.global_defaults.reasoning_effort = original_global
                if original_agent is not None:
                    cfg.agents["technical_analyst"] = original_agent
        finally:
            monkeypatch.undo()

    def test_openrouter_llm_uses_stable_prompt_cache_key(self, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        from src.stock_analysis.agents.base_agent import BaseAgent

        agent = BaseAgent(
            "technical_analyst",
            llm_provider="openrouter",
            model="deepseek/deepseek-chat",
        )
        llm = agent._build_llm()
        assert llm.additional_params["prompt_cache_key"] == (
            "stock-analysis:technical_analyst"
        )

    def test_yaml_per_agent_override_reaches_llm(self, monkeypatch):
        """investment_advisor with reasoning_effort: high in llm_config.yaml →
        built LLM carries it via additional_params."""
        # Hermetic: neutralise any developer .env so layer 2 (env) doesn't
        # override the YAML global provider/model under test.
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")
        monkeypatch.setattr(
            "src.stock_analysis.config.settings.settings.llm_provider", ""
        )
        monkeypatch.setattr("src.stock_analysis.config.settings.settings.llm_model", "")

        from src.stock_analysis.config.loader import config_loader

        cfg = config_loader.load_llm_config()
        original = dict(cfg.agents.get("investment_advisor") or {})
        cfg.agents["investment_advisor"] = {
            **original,
            "reasoning_effort": "high",
        }

        try:
            from src.stock_analysis.agents.base_agent import BaseAgent

            agent = BaseAgent("investment_advisor")
            assert agent.get_resolved_llm_config()["reasoning_effort"] == "high"
            llm = agent._build_llm()
            assert llm.additional_params["reasoning_effort"] == "high"
        finally:
            cfg.agents["investment_advisor"] = original

    def test_reactive_fallback_raises_mandatory_reasoning(self, monkeypatch):
        """OpenRouter's ':free' models can route to a different upstream
        provider per request, and some of those mandate reasoning — rejecting
        effort 'none' with 'Reasoning is mandatory for this endpoint and
        cannot be disabled.' The wrapper retries once with effort bumped up,
        mirroring the temperature/tools-unsupported fallback above."""
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")

        from crewai import LLM

        from src.stock_analysis.agents.base_agent import _with_llm_param_fallbacks

        llm = LLM(model="openai/gpt-5.6-luna", max_tokens=100)
        llm.additional_params = {"reasoning_effort": "none"}
        llm.reasoning_effort = "none"

        calls = []

        def raising_then_ok(*args, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise Exception(
                    "Reasoning is mandatory for this endpoint and cannot be "
                    "disabled."
                )
            return "ok"

        llm.call = raising_then_ok
        wrapped = _with_llm_param_fallbacks(llm)
        assert wrapped.call(messages="hi") == "ok"
        assert len(calls) == 2
        assert llm.additional_params["reasoning_effort"] == "low"
        assert llm.reasoning_effort == "low"
