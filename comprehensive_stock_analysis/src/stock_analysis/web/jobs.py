"""Single-worker job queue for serialized analysis runs.

Runs MUST be serialized: ``token_meter`` and ``llm_budget`` are process-global
and reset at the start of each run, so two concurrent in-process analyses would
corrupt each other's accounting. A ``ThreadPoolExecutor(max_workers=1)`` is the
serialization point — exactly one ``_run`` executes at a time.

Unlike the earlier design, a second submission while one is active is **queued**,
not rejected: ``submit`` appends to a FIFO the single worker drains in order.
Jobs are mirrored into SQLite (best-effort) so the queue and its history survive
a restart — ``recover`` re-enqueues anything left queued and flags runs that were
interrupted mid-flight.

The blocking analysis runs in the worker thread — never in the request handler —
so the event loop stays responsive and the status endpoint can be polled live.
"""

from __future__ import annotations  # the `progress` field must not shadow the module

import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from . import progress

_logger = logging.getLogger(__name__)

_ACTIVE_STATES = ("queued", "running")
_DEPTH_RANK = {"quick": 0, "standard": 1, "deep": 2}
_DEFAULT_DURATION_SECONDS = {"quick": 90.0, "standard": 210.0, "deep": 360.0}
_STAGE_SHARES = {"data": 0.12, "specialists": 0.66, "synthesis": 0.13, "report": 0.09}

# Python sets a process-global flag at interpreter shutdown, after which every
# ThreadPoolExecutor.submit() — ours and litellm's alike — raises this. An
# analysis still running in the worker thread then fails one stage at a time
# with a message that says nothing about the real cause, so translate it.
_SHUTDOWN_ERROR = "cannot schedule new futures after shutdown"
_SHUTDOWN_MESSAGE = "server shut down while the analysis was running"


def _is_shutdown_error(text: Optional[str]) -> bool:
    return bool(text) and _SHUTDOWN_ERROR in str(text)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def estimate_analysis_duration(depth: str, resume: bool = False) -> Dict[str, Any]:
    """Return overall and stage-level duration estimates (seconds) for a run."""
    source = "default"
    total: Optional[float] = None
    try:
        from . import db

        val = db.median_job_duration_seconds(depth, resume=resume)
        if val is not None and val > 0:
            total = round(val, 1)
            source = "history"
    except Exception:
        pass
    if total is None:
        base = _DEFAULT_DURATION_SECONDS.get(depth, 210.0)
        total = round(base * (0.5 if resume else 1.0), 1)
    return {
        "depth": depth,
        "resume": resume,
        "source": source,
        "estimated_total_seconds": total,
        "stage_estimates": {
            k: round(total * share, 1) for k, share in _STAGE_SHARES.items()
        },
    }


def _estimate_total_seconds(depth: str, resume: bool = False) -> float:
    """Estimate total run time from recent DB history, falling back to depth priors."""
    return float(
        estimate_analysis_duration(depth, resume=resume)["estimated_total_seconds"]
    )


def _estimate_remaining_seconds(
    state: str, progress_frac: float, elapsed: float, prior_total: Optional[float]
) -> Optional[float]:
    """Blend prior duration with live pace to estimate seconds remaining."""
    if state == "completed":
        return 0.0
    if state in ("failed", "aborted", "interrupted"):
        return None
    if prior_total is None or prior_total <= 0:
        return None
    if state == "queued":
        return round(prior_total, 1)
    if state == "running":
        if progress_frac >= 0.20 and elapsed >= 5.0:
            pace_total = elapsed / progress_frac
            weight = min(0.75, max(0.0, (progress_frac - 0.15) / 0.65))
            blended_total = (1.0 - weight) * prior_total + weight * pace_total
        else:
            blended_total = prior_total
        return round(max(0.0, blended_total - elapsed), 1)
    return None


class JobConflictError(RuntimeError):
    """Retained for backward compatibility; no longer raised (runs now queue)."""


@dataclass
class Job:
    id: str
    symbol: str
    depth: str
    asset_type: str
    use_cache: bool
    llm_provider: Optional[str] = None
    model: Optional[str] = None
    category_models: Optional[Dict[str, Dict[str, str]]] = None
    # True = reuse specialist stage outputs already on disk instead of paying
    # for them again. Set when refreshing a run that finished incomplete.
    resume: bool = False
    origin: str = "manual"
    state: str = "queued"
    stage: Optional[str] = None
    progress: float = 0.0
    token_usage: Dict[str, int] = field(default_factory=dict)
    llm_calls: int = 0
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    company_name: Optional[str] = None
    cancel_requested: bool = False
    # Post-run display-contract verdict (see run_review.py); None until a run
    # completes, since only a completed run has artifacts worth checking.
    review: Optional[Dict[str, Any]] = None
    # Stages the flow could not produce. A degraded run still reports
    # "completed" by design (partial output beats none), so without carrying
    # these the history tile would render it as a clean, whole report.
    degradations: List[str] = field(default_factory=list)
    created_at: str = field(default_factory=_now)
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    tracker: Optional[progress.StageTracker] = None
    elapsed_seconds: float = 0.0
    stage_timings: Dict[str, float] = field(default_factory=dict)
    estimated_total_seconds: Optional[float] = None


class JobManager:
    """Owns the single worker and the job registry (single-user)."""

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="analysis"
        )
        self._jobs: Dict[str, Job] = {}
        self._pending: List[str] = []  # queued job ids, FIFO (for position + resume)
        self._active_id: Optional[str] = None
        self._lock = threading.RLock()
        self._recovered = False
        self._shutting_down = False

    # ── persistence (best-effort — the in-memory queue is authoritative) ──────
    def _persist(self, job: Job) -> None:
        try:
            from . import db

            db.upsert_job(
                {
                    "id": job.id,
                    "symbol": job.symbol,
                    "depth": job.depth,
                    "asset_type": job.asset_type,
                    "use_cache": 1 if job.use_cache else 0,
                    "resume": 1 if job.resume else 0,
                    "origin": job.origin,
                    "state": job.state,
                    "stage": job.stage,
                    "error": job.error,
                    "company_name": job.company_name,
                    "progress": float(job.progress),
                    "llm_calls": int(job.llm_calls),
                    "total_tokens": int(
                        (job.token_usage or {}).get("total_tokens") or 0
                    ),
                    "created_at": job.created_at,
                    "started_at": job.started_at,
                    "finished_at": job.finished_at,
                }
            )
        except Exception:  # persistence must never break a run
            pass
        try:
            from .event_bus import EVENT_BUS

            event_type = "job_state" if job.state in _ACTIVE_STATES else "job_done"
            EVENT_BUS.publish(job.id, event_type, self.live_view(job))
        except Exception:
            pass

    # ── submission ──────────────────────────────────────────────────────────
    def submit(
        self,
        symbol: str,
        depth: str,
        asset_type: str,
        use_cache: bool,
        origin: str = "manual",
        resume: bool = False,
        llm_provider: Optional[str] = None,
        model: Optional[str] = None,
        category_models: Optional[Dict[str, Dict[str, str]]] = None,
    ) -> Job:
        """Enqueue an analysis. If an equal-or-deeper run for the same symbol is
        already queued/running, return that job instead (coalescing) so repeated
        or scheduled submissions never pile up duplicate work."""
        with self._lock:
            existing = self._find_coalescible(
                symbol,
                depth,
                use_cache=use_cache,
                resume=resume,
                llm_provider=llm_provider,
                model=model,
                category_models=category_models,
            )
            if existing is not None:
                return existing
            job = Job(
                id=uuid.uuid4().hex,
                symbol=symbol,
                depth=depth,
                asset_type=asset_type,
                use_cache=use_cache,
                llm_provider=llm_provider,
                model=model,
                category_models=category_models,
                resume=resume,
                origin=origin,
                estimated_total_seconds=_estimate_total_seconds(depth, resume=resume),
            )
            self._jobs[job.id] = job
            self._pending.append(job.id)
        self._persist(job)
        self._executor.submit(self._run_wrapper, job.id)
        return job

    def _find_coalescible(
        self,
        symbol: str,
        depth: str,
        *,
        use_cache: bool,
        resume: bool,
        llm_provider: Optional[str],
        model: Optional[str],
        category_models: Optional[Dict[str, Dict[str, str]]] = None,
    ) -> Optional[Job]:
        """A queued/running job for *symbol* whose depth covers *depth* (caller
        must hold the lock)."""
        want = _DEPTH_RANK.get(depth, 1)
        for jid in self._pending + ([self._active_id] if self._active_id else []):
            job = self._jobs.get(jid)
            if (
                job is not None
                and job.symbol == symbol
                and job.state in _ACTIVE_STATES
                and _DEPTH_RANK.get(job.depth, 1) >= want
                and job.llm_provider == llm_provider
                and job.model == model
                # Refresh and resume change execution semantics. Attaching
                # either request to a plain cached job discards the caller's
                # intent even though the symbol and depth happen to match.
                and job.use_cache == use_cache
                and job.resume == resume
                and job.category_models == category_models
            ):
                return job
        return None

    def _queue_position(self, job: Job) -> int:
        """0 = running/next up; N = N jobs ahead in the queue."""
        with self._lock:
            if job.id == self._active_id or job.state == "running":
                return 0
            try:
                return self._pending.index(job.id) + (
                    0 if self._active_id is None else 1
                )
            except ValueError:
                return 0

    # ── cancellation ─────────────────────────────────────────────────────────
    def cancel(self, job_id: str):
        """Request cancellation. Returns None (unknown), False (not active), or
        True (requested). A still-queued job is cancelled immediately."""
        cancelled_queued = False
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job.state not in _ACTIVE_STATES:
                return False
            job.cancel_requested = True
            if job.state == "queued":
                # Never started — drop it from the queue without touching the
                # running job's budget.
                if job_id in self._pending:
                    self._pending.remove(job_id)
                job.state = "aborted"
                job.stage = "Aborted"
                job.finished_at = _now()
                cancelled_queued = True
        if cancelled_queued:
            self._persist(job)
            _logger.info(
                "queued job %s (%s) cancelled before start", job_id, job.symbol
            )
            return True
        from ..llm_budget import request_abort

        request_abort()
        _logger.info(
            "cancellation requested for running job %s (%s)", job_id, job.symbol
        )
        return True

    def shutdown(self) -> None:
        """Stop accepting work and abort any in-flight analysis.

        Called from the web app's lifespan shutdown. Without it the worker
        thread keeps running a doomed analysis while the interpreter tears
        down: once Python's global executor-shutdown flag is set every
        ``submit()`` in the process raises, so each remaining stage fails in
        turn while the interpreter blocks joining the (non-daemon) worker.
        That turned one Ctrl-C into a ~70s hang plus a job recorded as
        ``failed`` with an inscrutable error. Aborting up front makes shutdown
        prompt and the outcome honestly labelled ``aborted``.

        Queued jobs are deliberately left in ``queued`` so ``recover()``
        re-queues them on the next start rather than marking them failed.
        """
        with self._lock:
            if self._shutting_down:
                return
            self._shutting_down = True
            active = self._jobs.get(self._active_id) if self._active_id else None
            queued = len(self._pending)
            if active is not None:
                active.cancel_requested = True

        if active is not None:
            from ..llm_budget import request_abort

            request_abort()
            _logger.warning(
                "shutdown: aborting in-flight job %s (%s); %d queued job(s) "
                "left for recovery on next start",
                active.id,
                active.symbol,
                queued,
            )
        else:
            _logger.info("shutdown: no active job; %d queued job(s) left", queued)

        # Don't wait: abort is cooperative (it lands at the next LLM budget
        # checkpoint), and cancel_futures stops queued work from starting.
        self._executor.shutdown(wait=False, cancel_futures=True)

    # ── worker (runs in the single worker thread) ────────────────────────────
    def _run_wrapper(self, job_id: str) -> None:
        job = self._jobs.get(job_id)
        if job is None:
            return
        with self._lock:
            if job_id in self._pending:
                self._pending.remove(job_id)
            # A job cancelled while queued is already terminal — skip it.
            if job.state != "queued":
                return
            self._active_id = job_id
        try:
            self._run(job)
        finally:
            with self._lock:
                if self._active_id == job_id:
                    self._active_id = None

    def _run(self, job: Job) -> None:
        # analyze_stock() never lets AnalysisAbortedError propagate — it catches
        # everything internally and returns a {"status": "failed", ...} dict, so
        # abort-detection here happens via result.get("status") below, not a
        # try/except around AnalysisAbortedError.
        from ..main import StockAnalysisApp

        if job.estimated_total_seconds is None:
            job.estimated_total_seconds = _estimate_total_seconds(
                job.depth, resume=job.resume
            )
        job.tracker = progress.StageTracker(job_id=job.id)
        progress.set_active(job.tracker)
        job.started_at = _now()
        job.state = "running"
        self._persist(job)

        # The outcome is accumulated here and only published onto `job` in the
        # finally, *after* the status marker is on disk. Assigning job.state
        # directly would make the job observably terminal while its artifacts
        # were still being written: the UI polls every second, so it could see
        # "completed" and open a report whose marker did not exist yet. That
        # race was real and intermittently failed test_cancel_marks_job_aborted.
        pending_state = "failed"
        pending_stage = "Failed"
        pending_error: Optional[str] = None
        pending_progress: Optional[float] = None
        try:
            from ..tools.free_data_collection import resolve_symbol

            info = resolve_symbol(job.symbol)
            if info is None:
                pending_error = (
                    f"'{job.symbol}' doesn't look like a valid stock or ETF symbol"
                )
                return
            job.company_name = info["name"]
            # Archive the previous recommendation so diff can compare before/after
            try:
                import shutil

                from . import _paths as _p

                cur = _p.recommendation_path(job.symbol)
                prev = _p.prev_recommendation_path(job.symbol)
                if cur and prev and cur.exists():
                    shutil.copy2(cur, prev)
            except Exception as exc:
                # Not fatal, but the recommendation diff silently compares
                # against a stale snapshot when this fails — say so.
                _logger.warning(
                    "could not archive previous recommendation for %s: %s "
                    "(the before/after diff will be stale)",
                    job.symbol,
                    exc,
                )
            _logger.info(
                "[job-start] id=%s symbol=%s depth=%s override_provider=%s "
                "override_model=%s",
                job.id,
                job.symbol,
                job.depth,
                job.llm_provider or "default",
                job.model or "default",
            )
            app = StockAnalysisApp(
                llm_provider=job.llm_provider,
                model=job.model,
                depth=job.depth,
                asset_type=job.asset_type,
                use_data_cache=job.use_cache,
                resume=job.resume,
                category_models=job.category_models,
            )
            result = app.analyze_stock(job.symbol)
            job.result = result
            job.token_usage = result.get("token_usage") or {}
            job.llm_calls = int(result.get("llm_calls") or 0)
            job.degradations = list(result.get("degradations") or [])
            if result.get("status") == "completed":
                pending_state = "completed"
                pending_stage = "Completed"
                pending_progress = 1.0
            elif job.cancel_requested:
                pending_state = "aborted"
                pending_stage = "Aborted"
            elif _is_shutdown_error(result.get("error")):
                # Not a real analysis failure — the process was going down.
                # Classified by message as well as by flag, so a shutdown that
                # bypasses JobManager.shutdown() (a hard kill) still reads
                # correctly in history instead of as a mystery failure.
                _logger.warning(
                    "job %s (%s) ended because the server shut down mid-run",
                    job.id,
                    job.symbol,
                )
                pending_state = "aborted"
                pending_stage = "Aborted"
                pending_error = _SHUTDOWN_MESSAGE
            else:
                pending_state = "failed"
                pending_stage = "Failed"
                pending_error = result.get("error") or "analysis failed"
        except Exception as exc:  # noqa: BLE001 - surface any failure to the UI
            if _is_shutdown_error(str(exc)):
                _logger.warning(
                    "job %s (%s) ended because the server shut down mid-run",
                    job.id,
                    job.symbol,
                )
                pending_state = "aborted"
                pending_stage = "Aborted"
                pending_error = _SHUTDOWN_MESSAGE
            else:
                _logger.exception("analysis job %s failed", job.id)
                pending_state = "aborted" if job.cancel_requested else "failed"
                pending_stage = "Aborted" if job.cancel_requested else "Failed"
                pending_error = None if job.cancel_requested else str(exc)
        finally:
            if job.tracker is not None:
                job.tracker.finish()
                job.elapsed_seconds, job.stage_timings = job.tracker.timings_snapshot()
            progress.set_active(None)
            # Review a completed run against the display contract before the
            # status is written, so the marker carries the verdict. A run that
            # "completed" can still be missing pieces the UI needs — the flow
            # degrades rather than aborts by design — and nothing else notices.
            if pending_state == "completed":
                try:
                    from .run_review import review_and_log

                    job.review = review_and_log(
                        job.symbol,
                        degradations=(job.result or {}).get("degradations"),
                        current_recommendation_produced=bool(
                            (job.result or {}).get("recommendation")
                        ),
                    )
                except Exception:  # review must never affect the outcome
                    _logger.exception("run review failed for %s", job.symbol)
            try:
                from .reports_index import write_run_status

                write_run_status(
                    job.symbol,
                    pending_state,
                    review=job.review,
                    degradations=job.degradations,
                    models_used=job.token_usage.get("models_used") or None,
                )
            except Exception:  # status persistence is best-effort
                pass

            # Publish the outcome only now: everything a client can reach after
            # seeing a terminal state already exists on disk.
            job.finished_at = _now()
            job.stage = pending_stage
            job.error = pending_error
            if pending_progress is not None:
                job.progress = pending_progress
            job.state = pending_state
            self._persist(job)
            self._post_run_alerts_and_history(job)

    def _post_run_alerts_and_history(self, job: Job) -> None:
        """Fire alerts and capture a recommendation snapshot after a run."""
        # These are actionable outputs. A failed, aborted, or review-rejected
        # run can leave the previous files in the shared symbol directory, so
        # consuming them here would make an old call look newly issued.
        if job.state != "completed" or not (job.review or {}).get("ok", False):
            return
        try:
            import json as _json

            from . import _paths as _ap
            from .alerts import check_and_dispatch

            cur_rec = None
            prev_rec_data = None
            cur_p = _ap.recommendation_path(job.symbol)
            prev_p = _ap.prev_recommendation_path(job.symbol)
            if cur_p and cur_p.exists():
                cur_rec = _json.loads(cur_p.read_text(encoding="utf-8"))
            if prev_p and prev_p.exists():
                prev_rec_data = _json.loads(prev_p.read_text(encoding="utf-8"))
            check_and_dispatch(job.symbol, cur_rec, prev_rec_data)
            if cur_rec:
                self._capture_rec_history(job, cur_rec)
        except Exception:
            # This block owns alert dispatch. Swallowing it silently meant a
            # broken alert path looked exactly like "no alerts were due" —
            # nothing anywhere would have said otherwise.
            _logger.exception(
                "post-run alerts/history failed for %s — any alerts due for "
                "this run were NOT dispatched",
                job.symbol,
            )

    def _capture_rec_history(self, job: Job, rec: Dict[str, Any]) -> None:
        """Append a recommendation snapshot (raw material for the scorecard)."""
        try:
            import json as _json

            from . import _paths as _ap
            from . import db

            price = None
            chart_p = _ap.chart_path(job.symbol)
            if chart_p and chart_p.exists():
                chart = _json.loads(chart_p.read_text(encoding="utf-8"))
                price = (chart.get("key_stats") or {}).get("current_price")
            db.record_recommendation(
                symbol=job.symbol,
                recorded_at=job.finished_at or _now(),
                recommendation=rec.get("recommendation"),
                target_price=_num(rec.get("target_price")),
                stop_loss=_num(rec.get("stop_loss")),
                confidence=_num(rec.get("confidence")),
                price_at_rec=_num(price),
            )
        except Exception as exc:
            # Silent failure here leaves gaps in rec_history that only show up
            # much later, as a recommendation trend with missing points.
            _logger.warning(
                "could not record recommendation history for %s: %s",
                job.symbol,
                exc,
            )

    # ── startup recovery ─────────────────────────────────────────────────────
    def recover(self) -> None:
        """Reconcile with the DB after a restart: flag interrupted runs and
        re-enqueue anything that was still queued. Runs once."""
        with self._lock:
            if self._recovered:
                return
            self._recovered = True
        try:
            from . import db

            db.mark_orphaned_running()
            for row in db.queued_jobs():
                # Preserve the durable identity and all execution options.
                # submit() creates a new id and previously left the original
                # SQLite row queued forever, duplicating it on every restart.
                job = Job(
                    id=row["id"],
                    symbol=row["symbol"],
                    depth=row["depth"],
                    asset_type=row["asset_type"],
                    use_cache=bool(row["use_cache"]),
                    resume=bool(row.get("resume") or False),
                    origin=row.get("origin") or "manual",
                    state="queued",
                    created_at=row.get("created_at") or _now(),
                )
                with self._lock:
                    self._jobs[job.id] = job
                    self._pending.append(job.id)
                self._executor.submit(self._run_wrapper, job.id)
        except Exception:
            _logger.debug("job recovery skipped", exc_info=True)

    # ── queries ─────────────────────────────────────────────────────────────
    def get(self, job_id: str) -> Optional[Job]:
        return self._jobs.get(job_id)

    @property
    def active_id(self) -> Optional[str]:
        with self._lock:
            return self._active_id

    @property
    def queue_depth(self) -> int:
        with self._lock:
            return len(self._pending)

    def queue_view(self) -> List[Dict[str, Any]]:
        """Active + pending jobs, in run order — for a queue/backlog display."""
        with self._lock:
            ids = ([self._active_id] if self._active_id else []) + list(self._pending)
        items = []
        for jid in ids:
            job = self._jobs.get(jid)
            if job is not None:
                items.append(
                    {
                        "id": job.id,
                        "symbol": job.symbol,
                        "depth": job.depth,
                        "origin": job.origin,
                        "state": job.state,
                        "created_at": job.created_at,
                    }
                )
        return items

    def live_view(self, job: Job) -> Dict[str, Any]:
        """Job state with live token/stage signals merged in while running."""
        token_usage = dict(job.token_usage)
        llm_calls = job.llm_calls
        stage = job.stage
        prog = job.progress
        activity = None
        elapsed_seconds = job.elapsed_seconds
        stage_timings = dict(job.stage_timings)
        if job.state == "running":
            # token_meter/llm_budget are global; the one running job owns them.
            try:
                from .. import token_meter
                from ..llm_budget import used as _used

                token_usage = token_meter.snapshot()
                llm_calls = _used()
            except Exception:  # pragma: no cover
                pass
            if job.tracker is not None:
                stage, prog = job.tracker.snapshot()
                activity = job.tracker.activity or None
                elapsed_seconds, stage_timings = job.tracker.timings_snapshot()
        estimated_remaining_seconds = _estimate_remaining_seconds(
            job.state, float(prog), elapsed_seconds, job.estimated_total_seconds
        )
        rec = None
        if job.result:
            rec = job.result.get("recommendation")
        return {
            "id": job.id,
            "symbol": job.symbol,
            "company_name": job.company_name,
            "depth": job.depth,
            "asset_type": job.asset_type,
            "origin": job.origin,
            "state": job.state,
            "stage": stage,
            "activity": activity,
            "progress": round(float(prog), 3),
            "queue_position": self._queue_position(job),
            "token_usage": token_usage,
            "models_used": dict(token_usage.get("models_used") or {}),
            "llm_calls": llm_calls,
            "error": job.error,
            "result_ready": job.state == "completed",
            "recommendation": rec,
            "created_at": job.created_at,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
            "elapsed_seconds": elapsed_seconds,
            "stage_timings": stage_timings,
            "estimated_total_seconds": job.estimated_total_seconds,
            "estimated_remaining_seconds": estimated_remaining_seconds,
        }


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
        return None if f != f else f  # drop NaN
    except (TypeError, ValueError):
        return None


# Module-level singleton used by the routes.
manager = JobManager()
