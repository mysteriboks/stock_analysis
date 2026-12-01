"""Tests for quant forensic/freshness enrichment in /chart API and HTML reports."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from fastapi.testclient import TestClient

from src.stock_analysis.config.settings import settings
from src.stock_analysis.tools.report_tools import render_html_report
from src.stock_analysis.web.app import app

client = TestClient(app)


def _write_mock_snapshot(symbol: str = "AAPL") -> None:
    snap_dir = Path(settings.quant_data_dir) / "snapshots" / "daily"
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_path = snap_dir / "2026-11-30.parquet"
    df = pd.DataFrame(
        [
            {
                "security_id": "id-aapl",
                "ticker": symbol,
                "piotroski_f": 8,
                "altman_z": 4.25,
                "beneish_m": -2.41,
                "forensics_json": json.dumps({"piotroski": {"value": 8}}),
                "price_as_of": date(2026, 11, 30),
                "latest_filing_date": date(2026, 11, 1),
            }
        ]
    )
    pq.write_table(pa.Table.from_pandas(df, preserve_index=False), snap_path)
    (Path(settings.quant_data_dir) / "snapshots" / "latest.json").write_text(
        json.dumps({"date": "2026-11-30", "path": str(snap_path), "row_count": 1}),
        encoding="utf-8",
    )


def test_chart_endpoint_enriches_when_snapshot_exists_and_degrades_without() -> None:
    sym_dir = Path(settings.report_output_dir) / "AAPL"
    sym_dir.mkdir(parents=True, exist_ok=True)
    (sym_dir / "AAPL_chart_data.json").write_text(
        json.dumps({"k": 1}), encoding="utf-8"
    )

    # Without snapshot -> untouched chart JSON
    r_no = client.get("/api/reports/AAPL/chart")
    assert r_no.status_code == 200
    assert r_no.json() == {"k": 1}

    # With snapshot -> forensic & freshness fields attached
    _write_mock_snapshot("AAPL")
    r_yes = client.get("/api/reports/AAPL/chart")
    assert r_yes.status_code == 200
    body = r_yes.json()
    assert body["k"] == 1
    assert body["quant_forensics"]["piotroski_f"] == 8
    assert body["quant_forensics"]["altman_z"] == 4.25
    assert body["quant_forensics"]["beneish_m"] == -2.41
    assert body["quant_freshness"]["price_as_of"] == "2026-11-30"
    assert body["quant_freshness"]["latest_filing_date"] == "2026-11-01"


def test_html_report_embeds_forensic_badges_when_snapshot_present() -> None:
    _write_mock_snapshot("AAPL")
    out = render_html_report(
        "AAPL",
        {
            "company": {"name": "Apple Inc.", "exchange": "Nasdaq"},
            "narrative_markdown": "## Summary\n\nSolid quarter.",
        },
    )
    assert out["status"] == "success"
    html = Path(out["report_path"]).read_text(encoding="utf-8")
    assert "Piotroski F: 8/9" in html
    assert "Altman Z: 4.25" in html
    assert "Beneish M: -2.41" in html
    assert "Filings as of 2026-11-01" in html
