"""Offline unit tests for Form 4 XML parser, Atom poller, backfill, and 90d net buy."""

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import MagicMock

from src.stock_analysis.quant.disclosures.form4 import (
    backfill_form4_for_symbol,
    compute_net_insider_buy_90d,
    normalize_role_bucket,
    parse_form4_xml,
    poll_recent_form4,
)
from src.stock_analysis.web import db

_SAMPLE_FORM4_XML = """<?xml version="1.0"?>
<ownershipDocument>
  <issuer>
    <issuerCik>0000320193</issuerCik>
    <issuerName>Apple Inc.</issuerName>
    <issuerTradingSymbol>AAPL</issuerTradingSymbol>
  </issuer>
  <reportingOwner>
    <reportingOwnerId>
      <rptOwnerName>Cook Timothy D</rptOwnerName>
    </reportingOwnerId>
    <reportingOwnerRelationship>
      <isDirector>1</isDirector>
      <isOfficer>1</isOfficer>
      <isTenPercentOwner>0</isTenPercentOwner>
      <officerTitle>Chief Executive Officer</officerTitle>
    </reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-11-15</value></transactionDate>
      <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>1000</value></transactionShares>
        <transactionPricePerShare><value>225.50</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-11-15</value></transactionDate>
      <transactionCoding><transactionCode>M</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>5000</value></transactionShares>
        <transactionPricePerShare><value>0</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-11-16</value></transactionDate>
      <transactionCoding><transactionCode>F</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>2100</value></transactionShares>
        <transactionPricePerShare><value>226.00</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-11-17</value></transactionDate>
      <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>200</value></transactionShares>
        <transactionPricePerShare><value>230.00</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-11-18</value></transactionDate>
      <transactionCoding><transactionCode>A</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>3000</value></transactionShares>
        <transactionPricePerShare><value/></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
</ownershipDocument>
"""


def test_role_normalization() -> None:
    assert (
        normalize_role_bucket(
            "Chief Executive Officer", is_director=True, is_officer=True
        )
        == "CEO"
    )
    assert normalize_role_bucket("EVP & CFO", is_officer=True) == "CFO"
    assert normalize_role_bucket("SVP Engineering", is_officer=True) == "Officer"
    assert normalize_role_bucket("", is_director=True) == "Director"
    assert normalize_role_bucket("", is_ten_pct_owner=True) == "10% Owner"


def test_parse_form4_xml_open_market_and_dedup() -> None:
    accn = "0000320193-26-000111"
    rows = parse_form4_xml(
        _SAMPLE_FORM4_XML,
        accession_no=accn,
        filed_date="2026-11-18",
        edgar_url="https://www.sec.gov/Archives/edgar/data/320193/form4.xml",
    )
    assert len(rows) == 5
    by_code = {r["tx_code"]: r for r in rows}

    assert by_code["P"]["is_open_market"] is True
    assert by_code["S"]["is_open_market"] is True
    assert by_code["M"]["is_open_market"] is False
    assert by_code["F"]["is_open_market"] is False
    assert by_code["A"]["is_open_market"] is False

    assert by_code["P"]["role_bucket"] == "CEO"
    assert by_code["P"]["usd_value"] == 225500.0
    assert by_code["S"]["usd_value"] == 46000.0
    assert by_code["A"]["usd_value"] is None

    # Idempotent insertion on (accession_no, line_no)
    assert db.insert_insider_trades(rows) == 5
    assert db.insert_insider_trades(rows) == 0
    assert db.has_insider_accession(accn) is True

    open_rows = db.list_insider_trades(symbol="AAPL", open_market_only=True)
    assert {r["tx_code"] for r in open_rows} == {"P", "S"}


def test_backfill_form4_strips_xslt_prefix_and_computes_90d_net() -> None:
    today = date(2026, 12, 1)
    recent_tx = (today - timedelta(days=10)).isoformat()
    stale_tx = (today - timedelta(days=120)).isoformat()

    recent_xml = _SAMPLE_FORM4_XML.replace("2026-11-15", recent_tx).replace(
        "2026-11-17", recent_tx
    )
    stale_xml = recent_xml.replace(recent_tx, stale_tx)

    client = MagicMock()
    client.fetch_submissions.return_value = {
        "filings": {
            "recent": {
                "form": ["10-Q", "4", "4"],
                "accessionNumber": [
                    "0000320193-26-000001",
                    "0000320193-26-000222",
                    "0000320193-26-000099",
                ],
                "filingDate": [
                    recent_tx,
                    recent_tx,
                    recent_tx,
                ],
                "primaryDocument": [
                    "aapl-10q.htm",
                    "xslF345X05/wf-form4_recent.xml",
                    "wf-form4_stale.xml",
                ],
            }
        }
    }
    client.get_text.side_effect = [recent_xml, stale_xml]

    res = backfill_form4_for_symbol(
        "AAPL", cik="320193", days=365, client=client, max_filings=10
    )
    assert res["filings_checked"] == 2
    assert res["rows_inserted"] == 10

    # Ensure raw XML path (without xslF345X05/) was requested
    fetched_urls = [c.args[0] for c in client.get_text.call_args_list]
    assert all("xslF345X05" not in u for u in fetched_urls)
    assert fetched_urls[0].endswith("/wf-form4_recent.xml")

    # 90-day net buy uses only recent window (1000*225.50 - 200*230.00 = 179500.0)
    net_map = compute_net_insider_buy_90d(as_of_date=today)
    assert net_map["AAPL"] == 179500.0


def test_poll_recent_form4_atom_feed() -> None:
    link_url = (
        "https://www.sec.gov/Archives/edgar/data/320193/"
        "000032019326000333/0000320193-26-000333-index.htm"
    )
    atom = f"""<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>urn:tag:sec.gov,2026:accession-number=0000320193-26-000333</id>
        <link href="{link_url}"/>
        <updated>2026-11-28T16:10:00-05:00</updated>
      </entry>
    </feed>"""
    p = "/Archives/edgar/data/320193/000032019326000333"
    index_html = f"""<html><body>
      <a href="{p}/xslF345X05/form4.xml">xsl</a>
      <a href="{p}/form4.xml">raw</a>
    </body></html>"""

    client = MagicMock()
    client.get_text.side_effect = [atom, index_html, _SAMPLE_FORM4_XML]

    res = poll_recent_form4(client=client, limit=20)
    assert res["filings_seen"] == 1
    assert res["filings_ingested"] == 1
    assert res["rows_inserted"] == 5

    # Polling again skips already-stored accession without fetching index/XML
    client.reset_mock()
    client.get_text.side_effect = [atom]
    res2 = poll_recent_form4(client=client, limit=20)
    assert res2["filings_ingested"] == 0
    assert res2["rows_inserted"] == 0
    assert client.get_text.call_count == 1
