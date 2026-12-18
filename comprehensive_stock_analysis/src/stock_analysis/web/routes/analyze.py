"""Run-submission and job-status endpoints."""

import json
from datetime import datetime
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from ...config.settings import settings
from ..jobs import estimate_analysis_duration, manager
from ..schemas import (
    AnalyzeRequest,
    AnalyzeResponse,
    DurationEstimateResponse,
    JobState,
    QueueResponse,
)

router = APIRouter(prefix="/api", tags=["analyze"])


def _hours_since_last_run(symbol: str) -> Optional[float]:
    """Age of the last *completed* analysis, or None.

    Aborted/failed runs return None on purpose — retrying those immediately is
    exactly what a user should be able to do.
    """
    try:
        from .. import _paths
        from ..reports_index import _analyzed_at, _read_json

        status = _read_json(_paths.status_path(symbol)) or {}
        if status.get("status") not in (None, "completed"):
            return None
        stamp = _analyzed_at(symbol, status)
        if not stamp:
            return None
        return (datetime.now() - datetime.fromisoformat(stamp)).total_seconds() / 3600
    except Exception:  # a freshness check must never block a run
        return None


def _last_run_is_resumable(symbol: str) -> bool:
    """True when the prior run failed, was aborted, or finished incomplete."""
    try:
        from .. import _paths
        from ..reports_index import _read_json

        status = _read_json(_paths.status_path(symbol)) or {}
        state = status.get("status")
        if state in ("failed", "aborted"):
            return True
        if state == "completed" and bool(status.get("degradations")):
            return True
    except Exception:
        return False
    return False


@router.post("/analyze", response_model=AnalyzeResponse, status_code=202)
def submit_analysis(req: AnalyzeRequest) -> AnalyzeResponse:
    # A full analysis costs a full set of LLM calls and the underlying data
    # barely moves within a day, so an accidental Refresh minutes after a run
    # is almost always a mistake. Only manual submissions reach this route —
    # scheduled and watchlist runs call manager.submit directly — so no
    # origin check is needed here.
    window = settings.min_rerun_interval_hours
    if window > 0 and not req.force and not req.resume:
        age = _hours_since_last_run(req.symbol)
        if age is not None and age < window:
            raise HTTPException(
                status_code=409,
                detail=f"{req.symbol} was analyzed {age:.1f} hours ago.",
            )

    cat_models = (
        {
            cat: ov.model_dump(exclude_none=True)
            for cat, ov in req.category_models.items()
        }
        if req.category_models
        else None
    )
    effective_resume = req.resume or (
        req.use_cache and not req.force and _last_run_is_resumable(req.symbol)
    )
    job = manager.submit(
        req.symbol,
        req.depth,
        req.asset_type,
        req.use_cache,
        resume=effective_resume,
        llm_provider=req.llm_provider,
        model=req.model,
        category_models=cat_models,
    )
    return AnalyzeResponse(job_id=job.id, state=job.state)


@router.get("/analyze/estimate", response_model=DurationEstimateResponse)
def get_analysis_estimate(
    depth: Literal["quick", "standard", "deep"] = "standard",
    resume: bool = False,
) -> DurationEstimateResponse:
    """Return expected overall and per-stage runtime before launching a job."""
    return DurationEstimateResponse(**estimate_analysis_duration(depth, resume=resume))


@router.get("/jobs", response_model=QueueResponse)
def list_queue() -> QueueResponse:
    """Active + queued jobs, in run order (for a backlog/queue display)."""
    return QueueResponse(active_id=manager.active_id, items=manager.queue_view())


@router.get("/jobs/stream")
async def stream_all_jobs(request: Request) -> StreamingResponse:
    """Server-Sent Events stream of global queue & job state updates."""
    from ..event_bus import EVENT_BUS, GLOBAL_CHANNEL

    try:
        last_id = int(request.headers.get("last-event-id") or 0)
    except ValueError:
        last_id = 0

    async def _gen():
        async for chunk in EVENT_BUS.subscribe(
            GLOBAL_CHANNEL, last_event_id=last_id, stop_on_terminal=False
        ):
            if await request.is_disconnected():
                break
            yield chunk

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/jobs/{job_id}/stream")
async def stream_job(job_id: str, request: Request) -> StreamingResponse:
    """Server-Sent Events stream for a single analysis job."""
    from ..event_bus import EVENT_BUS

    job = manager.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="unknown job id")

    try:
        last_id = int(request.headers.get("last-event-id") or 0)
    except ValueError:
        last_id = 0

    terminal = {"completed", "failed", "aborted", "interrupted"}
    snapshot: Dict[str, Any] = JobState(**manager.live_view(job)).model_dump()

    async def _gen():
        if job.state in terminal:
            payload = json.dumps(snapshot, default=str)
            yield f"id: 0\nevent: job_done\ndata: {payload}\n\n"
            return
        async for chunk in EVENT_BUS.subscribe(
            job_id, last_event_id=last_id, stop_on_terminal=True
        ):
            if await request.is_disconnected():
                break
            yield chunk

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/jobs/{job_id}", response_model=JobState)
def job_status(job_id: str) -> JobState:
    job = manager.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="unknown job id")
    return JobState(**manager.live_view(job))


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict:
    result = manager.cancel(job_id)
    if result is None:
        raise HTTPException(status_code=404, detail="unknown job id")
    if result is False:
        raise HTTPException(status_code=409, detail="job is not active")
    return {"job_id": job_id, "state": "cancelling"}
