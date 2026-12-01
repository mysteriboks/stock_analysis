"""Tests for CrewAI {quant_data} prompt context generation."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from src.stock_analysis.config.settings import settings
from src.stock_analysis.crew.flow_crew import StockAnalysisFlow
from src.stock_analysis.quant.scoring.prompt_context import build_quant_prompt_block


def _write_test_snapshot(qdir: Path) -> None:
    snap_dir = qdir / "snapshots" / "daily"
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_path = snap_dir / "2026-12-01.parquet"
    df = pd.DataFrame(
        [
            {
                "security_id": "id-aapl",
                "ticker": "AAPL",
                "name": "Apple Inc.",
                "exchange": "Nasdaq",
                "indices": "SP500,NDX",
                "sic": "3571",
                "market_cap": 3.2e12,
                "close_price": 225.0,
                "pe_ratio": 28.0,
                "earnings_yield": 0.0357,
                "ev_to_ebitda": 21.0,
                "ebit_ev_yield": 0.045,
                "fcf_yield": 0.04,
                "roic": 0.45,
                "roe": 0.80,
                "operating_margin": 0.31,
                "gross_margin": 0.46,
                "net_margin": 0.25,
                "revenue_growth_1y": 0.08,
                "debt_to_equity": 1.2,
                "current_ratio": 1.1,
                "return_6m": 0.14,
                "momentum_12m_1m": 0.22,
                "piotroski_f": 8,
                "altman_z": 7.5,
                "beneish_m": -2.4,
            },
            {
                "security_id": "id-msft",
                "ticker": "MSFT",
                "name": "Microsoft Corp",
                "exchange": "Nasdaq",
                "indices": "SP500,NDX",
                "sic": "7372",
                "market_cap": 3.0e12,
                "close_price": 420.0,
                "pe_ratio": 32.0,
                "earnings_yield": 0.0312,
                "ev_to_ebitda": 24.0,
                "ebit_ev_yield": 0.04,
                "fcf_yield": 0.035,
                "roic": 0.30,
                "roe": 0.38,
                "operating_margin": 0.44,
                "gross_margin": 0.69,
                "net_margin": 0.36,
                "revenue_growth_1y": 0.15,
                "debt_to_equity": 0.4,
                "current_ratio": 1.5,
                "return_6m": 0.18,
                "momentum_12m_1m": 0.28,
                "piotroski_f": 7,
                "altman_z": 8.1,
                "beneish_m": -2.6,
            },
            {
                "security_id": "id-jpm",
                "ticker": "JPM",
                "name": "JPMorgan Chase",
                "exchange": "NYSE",
                "indices": "SP500",
                "sic": "6021",
                "market_cap": 6.0e11,
                "close_price": 240.0,
                "pe_ratio": 12.0,
                "earnings_yield": 0.083,
                "ev_to_ebitda": None,
                "ebit_ev_yield": None,
                "fcf_yield": 0.07,
                "roic": 0.12,
                "roe": 0.17,
                "operating_margin": 0.35,
                "gross_margin": None,
                "net_margin": 0.28,
                "revenue_growth_1y": 0.10,
                "debt_to_equity": 1.8,
                "current_ratio": None,
                "return_6m": 0.10,
                "momentum_12m_1m": 0.19,
                "piotroski_f": 6,
                "altman_z": None,
                "beneish_m": None,
            },
        ]
    )
    pq.write_table(pa.Table.from_pandas(df, preserve_index=False), snap_path)
    (qdir / "snapshots" / "latest.json").write_text(
        json.dumps(
            {
                "date": "2026-12-01",
                "path": str(snap_path),
                "row_count": len(df),
            }
        ),
        encoding="utf-8",
    )


def test_build_quant_prompt_block_populated(tmp_path: Path) -> None:
    qdir = tmp_path / "quant"
    _write_test_snapshot(qdir)

    block = build_quant_prompt_block("aapl", data_dir=qdir)
    assert "AAPL" in block
    assert "2026-12-01" in block
    assert "3 tracked equities" in block
    assert "Weighted Ranking" in block
    assert "Z-Score Composite" in block
    assert "Magic Formula" in block
    assert "Piotroski F-Score 8/9" in block
    assert "Altman Z-Score 7.50" in block
    assert "Beneish M-Score -2.40" in block
    assert "universe median" in block
    assert len(block) <= 2000


def test_build_quant_prompt_block_missing_symbol(tmp_path: Path) -> None:
    qdir = tmp_path / "quant"
    _write_test_snapshot(qdir)
    assert (
        build_quant_prompt_block("ZZZZ", data_dir=qdir)
        == "Quant snapshot not available."
    )


def test_build_quant_prompt_block_no_snapshot(tmp_path: Path) -> None:
    assert (
        build_quant_prompt_block("AAPL", data_dir=tmp_path / "empty_quant")
        == "Quant snapshot not available."
    )


def test_flow_inputs_includes_quant_data(monkeypatch) -> None:
    _write_test_snapshot(Path(settings.quant_data_dir))
    flow = StockAnalysisFlow()
    flow.state.symbol = "AAPL"
    flow.state.asset_type = "stock"
    inputs = flow._inputs()
    assert "quant_data" in inputs
    assert "Weighted Ranking" in inputs["quant_data"]

    monkeypatch.setattr(settings, "quant_enabled", False)
    inputs_off = flow._inputs()
    assert inputs_off["quant_data"] == "Quant snapshot not available."
