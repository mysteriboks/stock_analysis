"""Dedicated single-worker background executor for PIT backtests (zero LLM state)."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from ...config.settings import settings
from ...web import db
from ..scoring.schemas import ScoringModelSpec
from .engine import run_backtest
from .schemas import BacktestRequest
from .validation import run_monte_carlo, run_walk_forward

_logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_json(payload: Dict[str, Any], target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".bt_", suffix=".json.tmp", dir=str(target.parent)
    )
    os.close(fd)
    try:
        Path(tmp_name).write_text(
            json.dumps(payload, indent=2, default=str), encoding="utf-8"
        )
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


class BacktestRunner:
    """Isolated single-worker backtest executor; never touches ``JobManager``."""

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="backtest"
        )
        self._futures: Dict[str, Future] = {}

    def submit(
        self,
        req: BacktestRequest,
        model_spec: ScoringModelSpec,
        *,
        data_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        run_id = uuid.uuid4().hex
        row = db.create_backtest_run(
            {
                "id": run_id,
                "model_name": model_spec.name,
                "config": req.model_dump(),
                "status": "queued",
                "progress": 0.0,
            }
        )
        fut = self._executor.submit(self._execute, run_id, req, model_spec, data_dir)
        self._futures[run_id] = fut
        return row

    def get_future(self, run_id: str) -> Optional[Future]:
        return self._futures.get(run_id)

    def _execute(
        self,
        run_id: str,
        req: BacktestRequest,
        model_spec: ScoringModelSpec,
        data_dir: Optional[Path],
    ) -> None:
        db.update_backtest_run(
            run_id, {"status": "running", "started_at": _now_iso(), "progress": 0.05}
        )
        try:

            def _on_prog(frac: float) -> None:
                # Reserve [0.05, 0.80] for core simulation
                scaled = 0.05 + 0.75 * max(0.0, min(1.0, float(frac)))
                db.update_backtest_run(run_id, {"progress": round(scaled, 3)})

            result = run_backtest(
                model_spec,
                req=req,
                data_dir=data_dir,
                progress_cb=_on_prog,
            )

            if req.run_walk_forward:
                db.update_backtest_run(run_id, {"progress": 0.85})
                result["walk_forward"] = run_walk_forward(
                    None,
                    model_spec,
                    filters=req.filters,
                    tx_cost_bps=req.tx_cost_bps,
                    reinvest_dividends=req.reinvest_dividends,
                    rebalance_timing=req.rebalance_timing,
                    data_dir=data_dir,
                )

            if req.run_monte_carlo:
                db.update_backtest_run(run_id, {"progress": 0.92})
                prs = result.get("period_returns") or []
                result["monte_carlo"] = run_monte_carlo(
                    [float(p["portfolio_ret"]) for p in prs],
                    [float(p["spy_ret"]) for p in prs],
                    seed=req.monte_carlo_seed,
                )

            qdir = Path(settings.quant_data_dir) if data_dir is None else Path(data_dir)
            artifact = qdir / "backtests" / f"{run_id}.json"
            _atomic_write_json(result, artifact)

            m = result["metrics"]
            cov = result["coverage"]
            summary = {
                "total_return_pct": m["total_return_pct"],
                "cagr_pct": m["cagr_pct"],
                "spy_cagr_pct": m["spy_cagr_pct"],
                "excess_cagr_pct": m["excess_cagr_pct"],
                "sharpe_ratio": m["sharpe_ratio"],
                "max_drawdown_pct": m["max_drawdown_pct"],
                "months": m["months"],
                "survivorship_biased": cov["survivorship_biased"],
            }
            db.update_backtest_run(
                run_id,
                {
                    "status": "completed",
                    "progress": 1.0,
                    "artifact_path": str(artifact),
                    "summary": summary,
                    "finished_at": _now_iso(),
                },
            )
        except Exception as exc:
            _logger.exception("Backtest run %s failed: %s", run_id, exc)
            db.update_backtest_run(
                run_id,
                {
                    "status": "failed",
                    "error": str(exc),
                    "finished_at": _now_iso(),
                },
            )


backtest_runner = BacktestRunner()
