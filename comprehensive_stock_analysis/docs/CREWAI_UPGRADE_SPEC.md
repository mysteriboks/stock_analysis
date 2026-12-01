# CrewAI upgrade and feature adoption spec

**Status:** Proposed  
**Prepared:** 2026-11-18  
**Target:** CrewAI 1.15.41, the latest stable PyPI release checked on this date  
**Owner:** Stock analysis application  

## Outcome

Upgrade the application from CrewAI 1.14.5 to a reproducible 1.15.41 installation while preserving the CLI, web, and scheduled analysis contracts. Adopt new runtime capabilities only where they measurably improve recovery, observability, or report review. The upgrade and each feature can ship independently.

The version must be rechecked when implementation starts. Development releases are outside this proposal. CrewAI 1.15.41 supports Python >=3.10,<3.14, but that does not establish that all of its dependencies have usable wheels on every deployment platform. [Release metadata](https://pypi.org/project/crewai/1.15.41/) and [release notes](https://github.com/crewAIInc/crewAI/releases/tag/1.15.41).

## Current contracts anas constraints

| Area | Current implementation | Upgrade constraint |
| --- | --- | --- |
| Dependencies | `pyproject.toml` and `requirements.txt` pin `crewai==1.14.5`; `crewai-tools` has an open lower bound. The pin records a `lancedb>=0.29` wheel problem. | Resolve both entry points to the same versions on local macOS and the Python 3.11 Linux Docker image. Record the resolved graph. |
| Flow | `src/stock_analysis/crew/flow_crew.py` runs `StockAnalysisFlow`, concurrent specialist stages, typed state, structured recommendation, guardrails, and deterministic HTML rendering. | Preserve stage routing, state isolation, structured output, and report creation when an LLM stage fails. |
| LLM | `agents/base_agent.py` resolves per-agent provider/model settings, wraps calls with `llm_budget`, and sends stable prompt-cache keys for OpenAI/OpenRouter. | Keep the hard call cap and cooperative abort effective for synchronous and asynchronous calls. Preserve provider routing and prompt-cache parameters. |
| Usage | `_run_crew` adds each mini crew's `usage_metrics` to `token_meter`; tool events and web progress have persistent listeners. | Do not double count calls or cached tokens when adding hooks. Do not log prompt contents or credentials. |
| Jobs | `web/jobs.py` serializes runs; SQLite stores jobs; recovery retains queued job IDs and marks interrupted running jobs orphaned. `resume=True` can reuse recent specialist output files. | A resumed job must keep its ID/options and never publish a prior run's recommendation as current. |
| Review | `web/run_review.py` validates output after the Flow. Only reviewed, completed runs update recommendation history and dispatch alerts. | Any optional approval must happen before history and alerts, with an explicit UI state. |

This is a version and focused capability migration. It does not redesign the analysis prompts, change the selected investment models, or enable agent reasoning by default. CrewAI 1.14.5's planning schema previously caused strict-provider failures; the new version must pass a bounded reproduction before that setting is reconsidered.

## Delivery sequence

### 0. Baseline and dependency feasibility

1. Capture installed versions and dependency graph in a clean 1.14.5 environment. Record baseline results for the full automated suite, CLI help/startup, web startup, and a mocked quick/standard/deep Flow. Measure one capped, consented provider run using the same symbol, data snapshot, and model that will be used after upgrade; record wall time, calls, total/input/output/cached tokens, review verdict, and report artifacts. Never include secrets or raw prompts in the comparison record.
2. Resolve CrewAI 1.15.41 and a compatible exact `crewai-tools` version in a disposable environment for supported local Python versions and in the Docker build. Use binary-only resolution first to detect the recorded `lancedb` issue; if it fails, identify the exact package, version, platform tag, and dependency edge. Do not silently compile a native dependency as the production solution.
3. Check for package conflicts with the app's direct `openai`, `anthropic`, `pydantic`, and web dependencies. Record `pip check` and the complete resolved versions. If macOS or Linux cannot install reproducibly, stop at this gate and retain 1.14.5 until a supported wheel or compatible dependency path exists.

**Exit:** Both supported deployment environments install from a repeatable set of versions and import `crewai`, `crewai_tools`, `stock_analysis.main`, and `stock_analysis.web`.

### 1. Framework compatibility upgrade

1. Update both dependency declarations together; add a committed constraints/lock artifact or equivalent reproducible resolver output used by local development and Docker. Remove the historical `lancedb` pin comment only after its cause is resolved and documented.
2. Review the 1.14.5 → 1.15.41 API changes for `Agent`, `LLM`, `BaseTool`, `Task`, `Crew`, `Flow`, event types, `usage_metrics`, and structured output. Centralize any changed API handling in `agents/base_agent.py`, `crew/flow_crew.py`, and the two listener modules rather than scattering version checks across specialist agents.
3. Validate constructor options and model routing for OpenAI, Anthropic, and OpenRouter. Confirm that the LLM call/acall budget wrapper, abort behavior, completion-token selection, per-agent model overrides, and `prompt_cache_key` still reach the actual provider path. Confirm no two overlapping web runs can reset the process-global meters.
4. Keep `reasoning` off. Reproduce the former strict function-schema failure with a bounded mock or low-call canary before considering a later opt-in. Also inspect the changed semantics of CrewAI tool-result caching; it is distinct from provider prompt-token caching and the cross-run market-data cache.

**Exit:** Existing regression suite passes; quick, standard, and deep flows produce the same required artifacts and valid current-run recommendations; cancellation and failure paths remain bounded.

### 2. Execution hooks for observability (first feature)

CrewAI execution hooks can observe LLM and tool calls. Use them to fill gaps in the existing event listener: request duration, provider/model, retries, tool errors, and cache indicators. [Execution hooks documentation](https://github.com/crewAIInc/crewAI/blob/main/docs/v1.13.0/en/learn/execution-hooks.mdx). This capability is already documented before 1.15; adoption is part of the upgrade work, not a claim that 1.15 introduced it.

- Add a small registration module under `crew/` that registers once per process and associates events with the active job/run ID. Keep counters in `token_meter` sourced from crew `usage_metrics` until hook values are proven equivalent, so costs are not counted twice.
- Add aggregate fields to the run result/status only when available: model-call duration, tool-call duration, provider failures/retries, tool cache hits, and provider cached prompt tokens. Omit raw prompts, response bodies, API keys, and full tool arguments.
- Keep `llm_budget` as the authoritative safety stop. A hook may provide an additional assertion, but it cannot replace the wrapper until tests prove all native, LiteLLM, sync, async, and fallback paths are covered. CrewAI 1.15.22 notes that native tool completion events carry `from_cache`; verify this field against 1.15.41 rather than assuming all tools expose it. [Release notes](https://github.com/crewAIInc/crewAI/releases/tag/1.15.22).

**Exit:** Exactly one metric series per call, no sensitive data in logs, cancellation still blocks the next provider request, and cached-token counts match provider usage for a canary call.

### 3. Checkpoint and resume pilot (second feature)

CrewAI offers both Flow `@persist` state snapshots and execution checkpoints. They are distinct restoration systems and must not be combined in one kickoff. For this application, prototype **execution checkpoints** in an isolated quick or standard run because the desired outcome is continuation after interruption. Keep existing stage artifact resume during the pilot. [Flow state guide](https://github.com/crewAIInc/crewAI/blob/main/docs/edge/en/guides/flows/mastering-flow-state.mdx) and [checkpoint configuration](https://github.com/crewAIInc/crewAI/blob/main/lib/crewai/src/crewai/state/checkpoint_config.py).

- Gate checkpointing behind a default-off setting. Write per-job checkpoints to a dedicated path under `data/`, bounded by retention and size limits. Associate each checkpoint with job ID, symbol, depth, cache choice, model configuration hash, and source-data timestamp; reject a mismatch on restore.
- First verify serialization of `StockAnalysisState`, listener behavior, and restoration across concurrent specialist stages in a disposable process. Test interruption during collection, during one specialist, before recommendation, and after report write. A restored run must not repeat external side effects or reuse stale analyses. Check the specific 1.15.41 behavior because upstream has reported checkpoint/concurrent-listener defects. [Upstream issue tracker](https://github.com/crewAIInc/crewAI/issues/9290).
- Only after the pilot passes, change `web/jobs.py` recovery: an interrupted running row with a valid checkpoint may requeue under its original ID and options; an absent/invalid checkpoint retains the current orphaned outcome. Keep queued-job recovery unchanged. Scheduled and CLI runs need explicit behavior documented before rollout.
- Define checkpoint cleanup after successful completion and a retention window for failed runs. Ensure file writes are atomic and that restoration never invokes two analyses concurrently in the process.

**Exit:** A killed worker resumes once, under the original job ID, with no duplicate recommendation history, alerts, or stale report publication. If this gate fails, ship the version upgrade without checkpointing.

### 4. Optional human approval (third feature)

CrewAI's Flow `@human_feedback` supports approval/revision routing, and 1.15.x includes pause/feedback events and fixes to preserve earlier outputs on resume. [Flow documentation](https://github.com/crewAIInc/crewAI/blob/main/docs/v1.15.5/en/concepts/flows.mdx) and [1.15.41 release notes](https://github.com/crewAIInc/crewAI/releases/tag/1.15.41).

- Add an opt-in `approval_required` setting for manual web analyses. After deterministic `run_review` passes, mark the job `awaiting_review`; show a provisional report and explicit Approve/Reject actions. Withhold recommendation history and post-run alerts until approval. Rejection records a reason and never sends those alerts.
- Implement a durable feedback provider and web endpoints within the app's local single-user access model, record a single decision per job, and resume the paused Flow or complete publication exactly once. The UI must explain that a report is awaiting approval. Define cancellation and restart behavior for this state.
- Keep scheduled `monitor_only` refreshes outside this workflow. Decide separately whether scheduled full analyses should require approval; default them to the current automatic publication path unless the user explicitly enables review for schedules.
- Do not introduce an extra LLM merely to classify an Approve/Reject button; use deterministic outcomes. Use free-form feedback only if a revision loop is later designed with a bounded call budget.

**Exit:** No history/alert is emitted before approval; duplicate clicks and restarts cannot publish twice; rejection and cancellation remain visible in the gallery. Ship this independently from checkpoint recovery if the pause integration is unstable.

## Acceptance matrix

| Gate | Required checks |
| --- | --- |
| Installation | Clean local and Docker builds, pinned reproducible dependencies, `pip check`, import and startup smoke checks. |
| Framework behavior | Full existing suite; Flow routing and state reset; event listener imports; structured output and guardrail retries; report fallback; job recovery and cancellation. |
| Provider behavior | Mocked OpenAI, Anthropic, and OpenRouter construction; one bounded live canary on the configured provider after credentials are available; no runaway reasoning retries. |
| Token use | Hard call cap unchanged; prompt-cache key reaches supported providers; cached input tokens remain visible; total token and latency deltas explained against baseline. |
| Output quality | Report review passes for the same fixed data snapshot; recommendation, price targets, cited evidence, data freshness, and displayed charts remain internally consistent. A prior run's recommendation never satisfies a new run. |
| Feature gates | Hooks do not double count; checkpoint kill/restart scenarios are idempotent; optional approval suppresses publication until a durable decision. |

Use captured market-data fixtures for deterministic comparisons. Treat live model outputs as qualitative canaries, not byte-for-byte golden files. Keep each new feature behind a separate flag until its gate passes.

## Rollout and rollback

1. Land the dependency and compatibility upgrade first, with feature flags off. Deploy one local/Docker instance and compare the canary metrics and report review with the baseline.
2. Enable hooks for one process; inspect metric parity and log redaction. Then trial checkpointing on manual runs, followed by optional approval in the web UI.
3. Roll back by disabling the corresponding feature flag. If the framework upgrade itself fails, restore the prior pinned dependency set and application code; retain SQLite job rows and report artifacts. Do not attempt to restore a 1.15 checkpoint under 1.14.5. Keep the previous image/environment available until the new version has passed a representative analysis cycle.

## Deferred ideas

- OpenRouter embeddings are available in the 1.15.x line, but the current report pipeline already passes compact data directly into prompts. Add retrieval only with a defined corpus and quality measure. [1.15.22 release notes](https://github.com/crewAIInc/crewAI/releases/tag/1.15.22).
- `llm_overlay` can route roles to models, but the existing per-agent YAML settings already cover that use case. Do not add a second routing layer without a need that the current configuration cannot meet. [1.15.22 release notes](https://github.com/crewAIInc/crewAI/releases/tag/1.15.22).
- Conversational Flows could support follow-up questions about a report, but that is a separate product feature with new session and citation requirements. It is outside the upgrade gates.
