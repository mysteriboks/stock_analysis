"""Offline unit tests for Form 13F-HR Super Investor XML parsing and QoQ deltas."""

from __future__ import annotations

from src.stock_analysis.quant.disclosures.form13f import (
    compute_qoq_holdings,
    load_super_investors,
    parse_13f_infotable_xml,
)
from src.stock_analysis.web import db

_Q2_XML = """<?xml version="1.0" encoding="UTF-8"?>
<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
  <infoTable>
    <nameOfIssuer>APPLE INC</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>037833100</cusip>
    <value>100000</value>
    <shrsOrPrnAmt><sshPrnamt>500000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
  <infoTable>
    <nameOfIssuer>MICROSOFT CORP</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>594918104</cusip>
    <value>50000</value>
    <shrsOrPrnAmt><sshPrnamt>100000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
  <infoTable>
    <nameOfIssuer>ORACLE CORP</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>68389X105</cusip>
    <value>25000</value>
    <shrsOrPrnAmt><sshPrnamt>150000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
  <infoTable>
    <nameOfIssuer>META PLATFORMS INC</nameOfIssuer>
    <titleOfClass>CL A</titleOfClass>
    <cusip>30303M102</cusip>
    <value>40000</value>
    <shrsOrPrnAmt><sshPrnamt>80000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
</informationTable>
"""

_Q3_XML = """<?xml version="1.0" encoding="UTF-8"?>
<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
  <infoTable>
    <nameOfIssuer>APPLE INC</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>037833100</cusip>
    <value>60000</value>
    <shrsOrPrnAmt><sshPrnamt>300000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
  <infoTable>
    <nameOfIssuer>APPLE INC</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>037833100</cusip>
    <value>60000</value>
    <shrsOrPrnAmt><sshPrnamt>300000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
  <infoTable>
    <nameOfIssuer>APPLE INC PUT</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>037833100</cusip>
    <value>5000</value>
    <shrsOrPrnAmt><sshPrnamt>20000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
    <putCall>Put</putCall>
  </infoTable>
  <infoTable>
    <nameOfIssuer>MICROSOFT CORP</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>594918104</cusip>
    <value>25000</value>
    <shrsOrPrnAmt><sshPrnamt>50000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
  <infoTable>
    <nameOfIssuer>ORACLE CORP</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>68389X105</cusip>
    <value>26000</value>
    <shrsOrPrnAmt><sshPrnamt>150000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
  <infoTable>
    <nameOfIssuer>NVIDIA CORP</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>67066G104</cusip>
    <value>89000</value>
    <shrsOrPrnAmt><sshPrnamt>600000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
</informationTable>
"""


def test_load_super_investors_roster() -> None:
    mgrs = load_super_investors()
    assert len(mgrs) >= 12
    ciks = {m["cik"] for m in mgrs}
    assert "0001067983" in ciks  # Berkshire Hathaway
    assert all(len(c) == 10 and c.isdigit() for c in ciks)


def test_parse_13f_aggregates_duplicates_and_excludes_options() -> None:
    rows = parse_13f_infotable_xml(_Q3_XML)
    by_cusip = {r["cusip"]: r for r in rows}
    # Two AAPL equity lines summed (300k + 300k = 600k), Put excluded
    assert by_cusip["037833100"]["shares"] == 600000.0
    assert by_cusip["037833100"]["value_usd"] == 120_000_000.0


def test_compute_qoq_holdings_and_sqlite_persistence() -> None:
    q2 = parse_13f_infotable_xml(_Q2_XML)
    q3 = parse_13f_infotable_xml(_Q3_XML)
    cusip_map = {
        "037833100": "AAPL",
        "594918104": "MSFT",
        "68389X105": "ORCL",
        "30303M102": "META",
        "67066G104": "NVDA",
    }

    enriched = compute_qoq_holdings(
        q3,
        q2,
        manager_cik="0001067983",
        manager_name="Berkshire Hathaway Inc",
        report_date="2026-09-30",
        filed_date="2026-11-14",
        cusip_map=cusip_map,
        edgar_url="https://www.sec.gov/Archives/edgar/data/1067983/infotable.xml",
    )
    by_sym = {r["symbol"]: r for r in enriched}
    assert by_sym["AAPL"]["action"] == "add"
    assert by_sym["AAPL"]["qoq_share_change_pct"] == 20.0
    assert by_sym["MSFT"]["action"] == "trim"
    assert by_sym["MSFT"]["qoq_share_change_pct"] == -50.0
    assert by_sym["ORCL"]["action"] == "unchanged"
    assert by_sym["NVDA"]["action"] == "new"
    assert by_sym["META"]["action"] == "exit"
    assert by_sym["META"]["qoq_share_change_pct"] == -100.0

    # Portfolio weights across open positions sum to 100%
    total_w = sum(r["weight_pct"] for r in enriched if r["action"] != "exit")
    assert abs(total_w - 100.0) < 0.05

    assert db.upsert_super_investor_holdings(enriched) == 5
    saved = db.list_super_investor_holdings(manager_cik="0001067983")
    assert len(saved) == 5
