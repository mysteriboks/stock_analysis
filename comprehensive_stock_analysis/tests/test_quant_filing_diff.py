"""Unit tests for 10-K/10-Q sentence diffing and 7-category red-flag classifier."""

from __future__ import annotations

import json
from pathlib import Path

from src.stock_analysis.quant.filing_diff import (
    classify_red_flags,
    compute_filing_diff,
    diff_sections,
)


def test_diff_sections_fuzzy_matching() -> None:
    old_txt = (
        "Our revenue depends on global macroeconomic conditions and consumer spending. "
        "We face intense competition across our core software and cloud markets. "
        "Historically we maintained a conservative debt profile with ample liquidity."
    )
    # Sentence 1 slightly reworded (>= 0.85 ratio -> unchanged); Sentence 3 removed;
    # new litigation sentence added.
    new_txt = (
        "Our revenue depends on global macroeconomic conditions and consumer "
        "spending patterns. "
        "We face intense competition across our core software and cloud markets. "
        "In 2026 we received a formal SEC investigation subpoena regarding "
        "revenue recognition."
    )
    res = diff_sections(old_txt, new_txt, similarity_threshold=0.85)
    assert res["unchanged_count"] == 2
    assert res["added_count"] == 1
    assert res["removed_count"] == 1
    assert "subpoena" in res["added_sentences"][0]


def test_classify_red_flags_all_seven_categories() -> None:
    sentences = [
        "We are named in a federal class action and received an SEC "
        "investigation subpoena.",
        "Management identified substantial doubt regarding our ability to "
        "continue as a going concern.",
        "A covenant breach on our credit facility could trigger an event of default.",
        "Our largest customer accounts for more than 45% of annual revenue.",
        "Auditors reported a material weakness in internal control over "
        "financial reporting.",
        "We experienced a ransomware cybersecurity incident resulting in "
        "unauthorized access.",
        "The company announced a restatement of previously issued "
        "financial statements.",
    ]
    hits = classify_red_flags(sentences, section_name="item_1a")
    cats = {h["category"] for h in hits}
    assert cats == {
        "litigation",
        "going_concern",
        "liquidity_covenant",
        "customer_concentration",
        "material_weakness",
        "cybersecurity",
        "restatement",
    }


def test_compute_filing_diff_caches_and_optional_summary(tmp_path: Path) -> None:
    override = {
        "symbol": "TEST",
        "cik": "0000123456",
        "form_type": "10-K",
        "latest": {
            "accession": "0001-26-000001",
            "filing_date": "2026-02-15",
            "url": "https://www.sec.gov/Archives/edgar/data/123456/latest.htm",
            "item_1a": (
                "General business risks remain consistent with prior fiscal periods. "
                "Management identified a material weakness in internal control "
                "over financial reporting."
            ),
            "item_7": (
                "Revenue grew steadily across all operating segments during "
                "fiscal 2025."
            ),
        },
        "prior": {
            "accession": "0001-25-000001",
            "filing_date": "2025-02-15",
            "url": "https://www.sec.gov/Archives/edgar/data/123456/prior.htm",
            "item_1a": (
                "General business risks remain consistent with prior fiscal periods."
            ),
            "item_7": (
                "Revenue grew steadily across all operating segments during "
                "fiscal 2024."
            ),
        },
    }

    r1 = compute_filing_diff(
        "TEST",
        form_type="10-K",
        summarize=False,
        data_dir=tmp_path,
        filings_override=override,
    )
    assert r1["risk_delta_level"] in {"elevated", "high"}
    assert r1["red_flag_counts"]["material_weakness"] == 1
    assert r1["ai_summary"] is None
    assert (tmp_path / "filing_diffs" / "TEST_10-K.json").exists()

    # Second call reads disk cache & runs mocked AI summary
    r2 = compute_filing_diff(
        "TEST",
        form_type="10-K",
        summarize=True,
        data_dir=tmp_path,
        completion_fn=lambda _s, _u: json.dumps(
            {
                "summary": "New material weakness disclosed in Item 1A.",
                "top_themes": ["internal controls"],
            }
        ),
    )
    assert r2["ai_summary"]["summary"] == "New material weakness disclosed in Item 1A."
