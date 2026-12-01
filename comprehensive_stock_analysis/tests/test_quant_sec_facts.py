"""Unit tests for quant.sec_facts (PIT D+1 visibility & restatement isolation)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pyarrow.parquet as pq
import requests

from src.stock_analysis.config.settings import settings
from src.stock_analysis.quant.sec_client import SecClient
from src.stock_analysis.quant.sec_facts import (
    FACTS_SCHEMA,
    backfill_facts,
    facts_as_of,
    facts_path_for_cik,
    parse_company_facts,
    update_facts_incremental,
    write_cik_facts,
)


def _sample_companyfacts_payload() -> dict:
    return {
        "cik": 320193,
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            {
                                "start": "2024-01-01",
                                "end": "2024-03-31",
                                "val": 100.0,
                                "accn": "0001-24-000001",
                                "fy": 2024,
                                "fp": "Q1",
                                "form": "10-Q",
                                "filed": "2024-05-01",
                            },
                            # Restatement filed later on 2025-02-01 for Q1 2024
                            {
                                "start": "2024-01-01",
                                "end": "2024-03-31",
                                "val": 115.0,
                                "accn": "0001-25-000010",
                                "fy": 2024,
                                "fp": "Q1",
                                "form": "10-K/A",
                                "filed": "2025-02-01",
                            },
                            # Should be ignored (non-10-K/Q/8-K form)
                            {
                                "start": "2024-01-01",
                                "end": "2024-03-31",
                                "val": 999.0,
                                "accn": "0001-24-999999",
                                "fy": 2024,
                                "fp": "Q1",
                                "form": "S-1",
                                "filed": "2024-04-01",
                            },
                        ]
                    }
                },
                "Assets": {
                    "units": {
                        "USD": [
                            {
                                "end": "2024-03-31",
                                "val": 500.0,
                                "accn": "0001-24-000001",
                                "fy": 2024,
                                "fp": "Q1",
                                "form": "10-Q",
                                "filed": "2024-05-01",
                            }
                        ]
                    }
                },
            }
        },
    }


def test_facts_as_of_enforces_d_plus_1_and_prevents_restatement_leakage() -> None:
    df = parse_company_facts(320193, _sample_companyfacts_payload())
    assert len(df) == 3  # S-1 excluded

    path = write_cik_facts(320193, df)
    assert path == facts_path_for_cik("0000320193")
    assert pq.read_schema(path).equals(FACTS_SCHEMA)

    # On the filing date itself (2024-05-01), D+1 means NOT YET visible.
    on_filing_day = facts_as_of("320193", date(2024, 5, 1))
    assert on_filing_day.empty

    # One day after filing (2024-05-02), original 100.0 is visible.
    day_after = facts_as_of("320193", date(2024, 5, 2))
    rev_before = day_after[day_after["tag"] == "Revenues"].iloc[0]
    assert rev_before["value"] == 100.0

    # On the restatement filing date (2025-02-01), still sees original 100.0.
    on_restatement = facts_as_of("320193", date(2025, 2, 1))
    assert on_restatement[on_restatement["tag"] == "Revenues"].iloc[0]["value"] == 100.0

    # On D+1 after restatement (2025-02-02), sees restated 115.0 (deduplicated).
    after_restatement = facts_as_of("320193", date(2025, 2, 2))
    rev_rows = after_restatement[after_restatement["tag"] == "Revenues"]
    assert len(rev_rows) == 1
    assert rev_rows.iloc[0]["value"] == 115.0


def test_backfill_and_incremental_refresh() -> None:
    payload = _sample_companyfacts_payload()

    def _mock_resp(data: dict) -> MagicMock:
        r = MagicMock(spec=requests.Response)
        r.status_code = 200
        r.headers = {}
        r.json.return_value = data
        r.raise_for_status.return_value = None
        return r

    client = SecClient(rps=10.0, email="ops@firm.org", sleep_fn=lambda _: None)

    with patch(
        "src.stock_analysis.tools._http.SESSION.get",
        return_value=_mock_resp(payload),
    ):
        res = backfill_facts(["320193"], client, max_workers=1)
    assert res["ciks_written"] == 1
    assert res["rows_written"] == 3
    assert Path(settings.quant_data_dir, "facts", "cik=0000320193.parquet").exists()

    # 0000320193 has a new filing >= 2025-02-01; 0000000001 has a missing file.
    def _inc_get(url: str, **_kwargs):
        if "submissions/CIK0000320193.json" in url:
            return _mock_resp(
                {
                    "filings": {
                        "recent": {
                            "form": ["10-K/A"],
                            "filingDate": ["2025-02-01"],
                        }
                    }
                }
            )
        if "companyfacts" in url:
            return _mock_resp(payload)
        raise AssertionError(f"Unexpected URL: {url}")

    with patch("src.stock_analysis.tools._http.SESSION.get", side_effect=_inc_get):
        inc = update_facts_incremental(
            ["0000320193", "0000000001"],
            since_date=date(2025, 1, 15),
            sec_client=client,
            max_workers=1,
        )
    assert inc["checked"] == 2
    assert inc["refreshed"] == 2
    assert inc["ciks_written"] == 2
