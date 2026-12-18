"""Tools for generating structured investment reports."""

import html
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from crewai.tools import BaseTool

from ..config.settings import settings
from ..symbols import normalize_symbol
from .report_model import ReportModel, scenario_method_note

_logger = logging.getLogger(__name__)

# Order and labels for the specialist markdown files — stock path
_MD_SECTIONS: List[Tuple[str, str]] = [
    ("technical_analysis", "Technical Analysis"),
    ("fundamental_analysis", "Fundamental Analysis"),
    ("ownership_analysis", "Ownership & Capital Allocation"),
    ("risk_analysis", "Risk Analysis"),
    ("sentiment_analysis", "Sentiment Analysis"),
    ("market_analysis", "Market Analysis"),
    ("industry_analysis", "Industry Analysis"),
    ("competitor_analysis", "Competitor Analysis"),
    ("economic_analysis", "Economic Analysis"),
    ("investment_recommendation", "Investment Recommendation"),
]

# ETF path — technical_analysis omitted; three sections replaced by ETF variants
_ETF_MD_SECTIONS: List[Tuple[str, str]] = [
    ("etf_fundamental_analysis", "ETF Profile & Cost Analysis"),
    ("etf_holdings_analysis", "Holdings & Sector Allocation"),
    ("etf_peer_analysis", "Peer ETF Comparison"),
    ("risk_analysis", "Risk Analysis"),
    ("sentiment_analysis", "Sentiment Analysis"),
    ("market_analysis", "Market Analysis"),
    ("economic_analysis", "Economic Analysis"),
    ("investment_recommendation", "Investment Recommendation"),
]

_HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ symbol }} — Equity Research Report</title>
<style>
  :root {
    --ink: #1a202c; --ink-soft: #4a5568; --ink-faint: #718096;
    --brand: #1a365d; --accent: #2b6cb0; --line: #e2e8f0; --bg-soft: #f7fafc;
    --green: #276749; --green-bg: #c6f6d5; --amber: #744210; --amber-bg: #fefcbf;
    --red: #822727; --red-bg: #fed7d7;
  }
  * { box-sizing: border-box; }
  body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
      "Helvetica Neue", Arial, sans-serif;
         max-width: 1000px; margin: 0 auto; color: var(--ink); line-height: 1.65;
         padding: 0 24px 48px;
         font-size: 15.5px; -webkit-font-smoothing: antialiased; }
  .report-header { display: flex; align-items: center; gap: 18px; padding: 28px 0 18px;
                   border-bottom: 3px solid var(--brand); margin-bottom: 6px; }
  .logo { width: 56px; height: 56px; border-radius: 12px; background: var(--bg-soft);
          display: flex; align-items: center; justify-content: center;
          border: 1px solid var(--line)
          overflow: hidden; flex-shrink: 0; }
  .logo img { width: 40px; height: 40px; }
  .logo-fallback { font-size: 1.5em; font-weight: 700; color: var(--brand); }
  .title-block h1 { margin: 0; font-size: 1.65em; color: var(--brand); line-height: 1.2;
  }
  .title-block .subtitle { color: var(--ink-soft); font-size: 0.95em; margin-top: 2px; }
  .chips { display: flex; flex-wrap: wrap; gap: 8px; margin: 14px 0 4px; }
  .chip { background: var(--bg-soft); border: 1px solid var(--line);
  border-radius: 14px;
          padding: 3px 12px; font-size: 0.82em; color: var(--ink-soft); }
  h2 { color: var(--brand); margin-top: 40px; font-size: 1.25em;
       border-bottom: 1px solid var(--line); padding-bottom: 8px; }
  h3 { color: #2d3748; margin: 22px 0 8px; font-size: 1.05em; }
  h4 { color: var(--ink-soft); margin: 16px 0 6px; }
  table { border-collapse: collapse; width: 100%; margin: 14px 0; font-size: 0.93em; }
  th, td { border: 1px solid var(--line); padding: 8px 12px; text-align: left; }
  th { background: var(--bg-soft); font-weight: 600; color: var(--ink-soft);
       text-transform: uppercase; font-size: 0.8em; letter-spacing: 0.4px; }
  tr:nth-child(even) td { background: #fbfdfe; }
  .badge { display: inline-block; padding: 6px 20px; border-radius: 20px;
  font-weight: 700;
           font-size: 1.05em; letter-spacing: 1.2px; }
  .buy  { background: var(--green-bg); color: var(--green); }
  .hold { background: var(--amber-bg); color: var(--amber); }
  .sell { background: var(--red-bg); color: var(--red); }
  .meta { color: var(--ink-faint); font-size: 0.85em; }
  .card { background: var(--bg-soft); border-left: 4px solid #4299e1;
  padding: 16px 20px;
          margin: 12px 0; border-radius: 0 8px 8px 0; }
  .rec-card { background: #ebf8ff; border: 1px solid #bee3f8;
  border-left: 5px solid var(--accent);
              padding: 22px 26px; margin: 24px 0; border-radius: 10px; }
  .exec-card { background: #f0fff4; border-left: 4px solid #38a169; padding: 16px 20px;
               margin: 12px 0; border-radius: 0 8px 8px 0; }
  .chart { background: #fff; border: 1px solid var(--line); border-radius: 10px;
           padding: 16px 12px 8px; margin: 14px 0; }
  .chart svg { width: 100%; height: auto; display: block; }
  .stat-grid { display: grid;
  grid-template-columns: repeat(auto-fill, minmax(170px, 1fr));
               gap: 12px; margin: 16px 0; }
  .stat { background: var(--bg-soft); border: 1px solid var(--line);
  border-radius: 10px;
          padding: 12px 14px; }
  .stat .label { font-size: 0.74em; text-transform: uppercase; letter-spacing: 0.5px;
                 color: var(--ink-faint); margin-bottom: 2px; }
  .stat .value { font-size: 1.15em; font-weight: 650; color: var(--ink); }
  .detail-section { background: #fff; border: 1px solid var(--line);
  border-radius: 10px;
                    padding: 24px 28px; margin: 24px 0; }
  .detail-section h2 { margin-top: 0; border: none; }
  .toc { background: var(--bg-soft); border: 1px solid var(--line); border-radius: 10px;
         padding: 16px 24px; margin: 24px 0; }
  .toc ul { margin: 6px 0; columns: 2; }
  .toc a { color: var(--accent); text-decoration: none; }
  .toc a:hover { text-decoration: underline; }
  hr { border: none; border-top: 1px solid var(--line); margin: 36px 0; }
  ul { margin: 6px 0; padding-left: 24px; }
  li { margin: 4px 0; }
  .two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
  @media (max-width: 640px) { .two-col, .toc ul { grid-template-columns: 1fr;
  columns: 1; } }
  /* Appendix body copy is dense reference material read in long stretches, so
     it gets a narrower measure and more line spacing than the main narrative —
     ~75 characters is where continuous prose stays comfortable to scan. */
  .md-content { max-width: 68ch; line-height: 1.72; }
  /* The main narrative shares md-content's styling but not its appendix
     measure: capped at 68ch it sat in a narrow left column beside
     full-width charts and tables. */
  .md-content.narrative { max-width: none; }
  .narrative p { text-align: justify; hyphens: auto; }
  .md-content p { margin: 12px 0; }
  .md-content ul, .md-content ol { padding-left: 24px; }
  .md-content li { margin: 6px 0; }
  /* Specialist workpapers carry their own h1/h2 hierarchy. Inside an appendix
     these must read as sub-headings, not compete with the report's own
     section headings — hence the step down in size and weight. */
  .md-content h1 { font-size: 1.18em; color: var(--brand); margin: 22px 0 8px; }
  .md-content h2 { font-size: 1.06em; color: var(--accent);
  border-bottom: 1px solid var(--line);
                   padding-bottom: 3px; margin: 20px 0 8px; }
  .md-content h3 { font-size: 0.98em; color: var(--ink-soft); margin: 16px 0 6px;
                   text-transform: none; letter-spacing: 0.01em; }
  /* The lead-in label the renderer bolds — give it a little air so the item
     structure is visible at a glance. */
  .md-content p > strong:first-child { color: var(--ink); }
  .md-content table { font-size: 0.94em; }
  .md-content code { background: #edf2f7; padding: 2px 5px; border-radius: 3px;
  font-size: 0.88em; }
  .md-content pre { background: #f1f5f9; padding: 14px; border-radius: 6px;
  overflow: auto; }
  .md-content blockquote { border-left: 3px solid #4299e1; margin: 10px 0;
  padding-left: 14px; color: #555; }
  details.detail-section summary { cursor: pointer; font-size: 1.05em;
  color: var(--brand);
    padding: 4px 0; list-style-position: outside; }
  details.detail-section summary:hover { color: var(--accent); }
  details.detail-section[open] summary { margin-bottom: 12px;
  border-bottom: 1px solid var(--line);
    padding-bottom: 10px; }
  .narrative > h2:first-child { margin-top: 12px; }
  /* Within the synthesized narrative, render any sub-headings the writer slips
     in as run-in (inline) lead-ins rather than block section breaks — this is
     what keeps the body reading as continuous prose, not a stack of sections. */
  .narrative h3, .narrative h4 {
    display: inline; font-size: 1em; color: var(--ink); font-weight: 700;
    border: none; margin: 0; padding: 0;
  }
  .narrative h3::after, .narrative h4::after { content: ". "; font-weight: 700; }
  .narrative h3 + p, .narrative h4 + p { display: inline; }
  @media print {
    .toc, .to-top { display: none; }
    /* Print gets a serif body: on paper a serif holds up better at small sizes
       over long stretches than the screen sans, and the report is read as a
       document rather than scanned as a page. */
    body {
    font-family: "Iowan Old Style", Palatino, "Palatino Linotype", Georgia, serif;
           font-size: 10.5pt; line-height: 1.5; max-width: none; padding: 0;
           color: #000; }
    h1, h2, h3, h4, .report-header .company,
    .rec-badge, .stat .label, th {
    font-family: "Helvetica Neue", Helvetica, Arial, sans-serif; }
    h2 { font-size: 13pt; letter-spacing: -0.01em; }
    h3 { font-size: 11.5pt; }
    /* Masthead: logo and company sit together on the cover page, then the
       running header carries the identity on every page after it. */
    .report-header { border-bottom: 2pt solid #1a365d; padding: 0 0 8pt;
                     margin-bottom: 10pt; }
    .report-header .logo img { max-height: 34pt; }
    .report-body { padding: 0; }
    /* Ratings and stat tiles must survive losing their screen backgrounds. */
    .rec-badge, .chip { border: 0.6pt solid #666; background: none !important;
                        color: #000 !important; padding: 1pt 4pt; }
    .stat { border: 0.5pt solid #bbb; background: none !important; }
    .card, .panel { border: 0.5pt solid #ccc; background: none !important;
                    box-shadow: none !important; }
    table { border-collapse: collapse; width: 100%; }
    th { background: #eee !important; border-bottom: 0.8pt solid #333; }
    td, th { border-bottom: 0.4pt solid #ddd; padding: 3pt 5pt; }
    /* A link's href is invisible on paper, so surface the ones that carry
       information and leave in-page anchors silent. */
    a[href^="http"]::after { content: " (" attr(href) ")"; font-size: 8pt; color: #555;
    }
    a[href^="#"]::after { content: none; }
    /* Appendices must appear in a PDF whether or not script ran. The
       beforeprint handler below opens them, but it never fires when the page
       is embedded in the app's sandboxed iframe, so force the content visible
       in CSS as well — a printed report missing its appendices is the one
       failure this feature exists to prevent. */
    details.detail-section > *,
    details.detail-section[open] > * { display: revert !important; }
    details.detail-section summary { list-style: none; font-weight: 700; }
    details.detail-section summary::-webkit-details-marker { display: none; }
    details.detail-section { page-break-inside: auto; break-inside: auto;
      border: none; padding: 0; margin: 14px 0; }
    /* Keep a heading with the text it introduces, and never strand a line. */
    h1, h2, h3 { page-break-after: avoid; break-after: avoid-page; }
    table, .stat-grid, svg { page-break-inside: avoid; break-inside: avoid; }
    p, li { orphans: 3; widows: 3; }
    a { text-decoration: none; color: inherit; }
    .report-header { page-break-after: avoid; }
  }
  /* Page furniture: a named running header/footer with the symbol, the
     document type and a page number, so a printed copy is identifiable once it
     leaves the screen. Browsers vary in @page margin-box support; where it is
     ignored the report simply prints without the furniture. */
  @page {
    size: A4;
    margin: 16mm 14mm 18mm;
    @top-left {
      content: "{{ symbol }} — {{ "ETF" if asset_type == "etf"
               else "Equity" }} Research";
                font-family: Helvetica, Arial, sans-serif; font-size: 8pt; color: #555;
                }
    @top-right { content: "{{ generated_at }}";
                 font-family: Helvetica, Arial, sans-serif; font-size: 8pt; color: #555;
                 }
    @bottom-right { content: "Page " counter(page) " of " counter(pages);
                    font-family: Helvetica, Arial, sans-serif; font-size: 8pt;
                    color: #555; }
    @bottom-left { content: "Generated for research purposes — not investment advice.";
                   font-family: Helvetica, Arial, sans-serif; font-size: 7.5pt;
                   color: #777; }
  }
  @page :first { @top-left { content: ""; } @top-right { content: ""; } }
  html { scroll-behavior: smooth; }
  .to-top { position: fixed; right: 22px; bottom: 22px; width: 42px; height: 42px;
    border-radius: 50%; background: var(--brand); color: #fff; display: flex;
    align-items: center; justify-content: center; font-size: 20px; line-height: 1;
    text-decoration: none; box-shadow: 0 2px 10px rgba(16,24,40,.28); opacity: 0;
    pointer-events: none; transition: opacity .2s ease; z-index: 50; }
  .to-top.show { opacity: .92; pointer-events: auto; }
  .to-top:hover { opacity: 1; }
  @media print { .to-top { display: none; } }
</style>
</head>
<body>

<div class="report-header" id="top">
  <div class="logo">

    {% if logo_url %}
        {# The fallback swaps in the symbol's initial if the favicon 404s.
           No newline inside the attribute value — legal HTML but reads as
           broken markup to anyone inspecting the source. #}
        <img src="{{ logo_url }}" alt=""
             onerror="this.outerHTML='<span class=logo-fallback>{{symbol[0]}}</span>'">
    {% else %}<span class="logo-fallback">{{ symbol[0] }}</span>{% endif %}
  </div>
  <div class="title-block">
    <h1>{{ company_name or symbol }}
    {% if company_name and company_name != symbol %}
    <span style="color:var(--ink-faint); font-weight:400">({{ symbol }})</span>
    {%- endif %}</h1>
    <div
    class="subtitle">
        {{ "ETF Research Report" if asset_type == "etf" else "Equity Research Report" }}
    {% if price_as_of %} &bull; Prices as of {{ price_as_of }}{% endif %}
    {% if latest_filing_date %} &bull; Filings as of {{ latest_filing_date }}
    {%- endif %}</div>
  </div>
</div>
<div class="chips">
  {% if meta.get('exchange') %}<span class="chip">{{ meta['exchange'] }}</span>
  {% endif %}
  {% if meta.get('sector') %}<span class="chip">{{ meta['sector'] }}</span>{% endif %}
  {% if meta.get('industry') %}<span class="chip">{{ meta['industry'] }}</span>
  {% endif %}
  <span class="chip">Timeframe: {{ timeframe }}</span>
  <span class="chip">{{ "ETF" if asset_type == "etf" else "Stock" }}</span>
  {% for label, value in quant_forensics %}
  <span class="chip">{{ label }}: {{ value }}</span>
  {% endfor %}
</div>

{% if key_stats %}
<div class="stat-grid" style="margin-top:18px">
  {% for label, value in key_stats %}
  <div class="stat"><div class="label">{{ label }}</div>
  <div class="value">{{ value }}</div></div>
  {% endfor %}
</div>
{% endif %}

{% if catalysts %}
<div class="stat-grid" style="margin-top:4px">
  {% for label, value in catalysts %}
  <div class="stat" style="border-left:3px solid var(--accent)">
  <div class="label">{{ label }}</div>
  <div class="value" style="font-size:0.98em">{{ value }}</div></div>
  {% endfor %}
</div>
{% endif %}

{% if inv_rec %}
<div class="rec-card" id="recommendation">
  <h2 style="margin-top:0; border:none; color:var(--brand)">
    Recommendation:
    <span class="badge {{ rec_class }}">{{ rating }}</span>
  </h2>
  <div class="stat-grid">

    {% if inv_rec.get('target_price') %}
        <div class="stat"><div class="label">Target Price</div>
            <div class="value">${{ inv_rec['target_price'] }}</div></div>
    {% endif %}

    {% if inv_rec.get('stop_loss') %}
        {% set stop_lbl = 'Short-cover stop' if 'SELL' in rating else 'Stop Loss' %}
        <div class="stat"><div class="label">{{ stop_lbl }}</div>
            <div class="value">${{ inv_rec['stop_loss'] }}</div></div>
    {% endif %}

    {% if inv_rec.get('time_horizon') %}
        <div class="stat"><div class="label">Time Horizon</div>
            <div class="value">{{ time_horizon_tile }}</div></div>
    {% endif %}

    {% if inv_rec.get('risk_level') %}
        <div class="stat"><div class="label">Risk Level</div>
            <div class="value">{{ inv_rec['risk_level'] }}</div></div>
    {% endif %}

    {% if inv_rec.get('confidence') is not none %}
        <div class="stat"><div class="label">Confidence</div>
            <div class="value">{{ "%.0f%%"|
          format(inv_rec['confidence']|float * 100) }}</div></div>
    {% endif %}
  </div>
  {% if inv_rec.get('rationale') %}
  <h3 style="margin-top:12px">Rationale</h3>
  <ul>{% for r in inv_rec['rationale'] %}<li>{{ r | md }}</li>{% endfor %}</ul>
  {% elif inv_rec.get('reasoning') and not narrative_html %}
  {# Fallback only. 'rationale' is not a real schema field — the model always
     produces 'reasoning' (an unstructured numbered brief: "1. What the
     business does... 7. Target price... 8. Stop-loss..."), so this branch
     fired on every report with a recommendation and dumped that raw brief
     into the page verbatim. When narrative_html exists it already covers the
     same ground in polished prose (Investment Thesis, Financial Performance,
     Valuation & Recommendation, ...), so showing both told the same story
     twice — once as internal analyst scratch notes, once properly written.
     This now renders only when there is no narrative to fall back on. #}
  <div>{{ inv_rec['reasoning'] | md }}</div>
  {% endif %}
  <div class="two-col">
    {% if inv_rec.get('upside_drivers') or inv_rec.get('opportunities') %}
    <div>
      <h3>Upside Drivers</h3>
      <ul>
      {% for d in (inv_rec.get('upside_drivers')
                   or inv_rec.get('opportunities') or []) %}
          <li>{{ d }}</li>
      {% endfor %}</ul>
    </div>
    {% endif %}
    {% if inv_rec.get('downside_risks') or inv_rec.get('risks') %}
    <div>
      <h3>Downside Risks</h3>
      <ul>
      {% for r in (inv_rec.get('downside_risks') or inv_rec.get('risks') or []) %}
          <li>{{ r }}</li>
      {% endfor %}</ul>
    </div>
    {% endif %}
  </div>
</div>
{% endif %}

<div class="toc">
  <strong>Contents</strong>
  <ul>
    {% if inv_rec %}<li><a href="#recommendation">Recommendation</a></li>{% endif %}

    {% if exec_sum and not narrative_html %}
        <li><a href="#executive-summary">Executive Summary</a></li>
    {% endif %}
    {% for sec in narrative_sections %}
    <li><a href="#{{ sec.anchor }}">{{ sec.title }}</a></li>
    {% endfor %}
    {% if standalone.get('consensus')
    %}<li><a href="#analyst-consensus">Analyst Consensus</a></li>{% endif %}
    {% if standalone.get('peers')
    %}<li><a href="#peer-comparison">Peer Comparison</a></li>{% endif %}
    {% if standalone.get('valuation')
    %}<li><a href="#valuation-scenarios">Valuation Scenarios</a></li>{% endif %}
    {% if standalone.get('price')
    %}<li><a href="#price-chart">Price History</a></li>{% endif %}
    {% if market_snap %}<li><a href="#market-snapshot">Market Snapshot</a></li>
    {% endif %}
    {% if asset_type == "etf" %}
    {% if etf_profile %}<li><a href="#etf-profile">ETF Profile &amp;
    Cost</a></li>{% endif %}
    {% if sector_chart_svg %}<li><a href="#sector-allocation">Sector Allocation</a></li>
    {% endif %}
    {% else %}
    {% if technical %}<li><a href="#technical-analysis">Technical Analysis</a></li>
    {% endif %}

    {% if fundamental %}
        <li><a href="#fundamental-analysis">Fundamental Analysis</a></li>
    {% endif %}
    {% endif %}
    {% if risk %}<li><a href="#risk-assessment">Risk Assessment</a></li>{% endif %}
    {% if sentiment %}<li><a href="#sentiment-analysis">Sentiment Analysis</a></li>
    {% endif %}
    {% if market_ctx %}<li><a href="#market-context">Market &amp;
    Economic Context</a></li>{% endif %}
    {% if asset_type != "etf" %}
    {% if industry %}<li><a href="#industry-analysis">Industry Analysis</a></li>
    {% endif %}

    {% if competitive %}
        <li><a href="#competitive-analysis">Competitive Analysis</a></li>
    {% endif %}
    {% endif %}
    <li><a href="#appendix">Appendix</a></li>
  </ul>
</div>

{% if exec_sum and not narrative_html %}
<h2 id="executive-summary">Executive Summary</h2>
{% if exec_sum.get('headline') %}
<div class="exec-card"><strong>{{ exec_sum['headline'] | md }}</strong></div>
{% endif %}
{% if exec_sum.get('investment_thesis') %}
<div class="exec-card">{{ exec_sum['investment_thesis'] | md }}</div>
{% endif %}
{% if exec_sum.get('key_findings') %}
<h3>Key Findings</h3>
<ul>{% for f in exec_sum['key_findings'] %}<li>{{ f | md }}</li>{% endfor %}</ul>
{% endif %}
{% endif %}

{# Visuals whose narrative section is absent render as front matter #}
{% if standalone.get('price') %}
<h2>Price History</h2>
{{ standalone['price'] }}
{% endif %}
{% if standalone.get('range52w') %}{{ standalone['range52w'] }}{% endif %}
{% if standalone.get('consensus') %}
<h2>Analyst Consensus &amp; Positioning</h2>
{{ standalone['consensus'] }}
{% endif %}
{% if standalone.get('peers') %}
<h2>Competitive Standing</h2>
{{ standalone['peers'] }}
{% endif %}
{% if standalone.get('valuation') %}
<h2>Valuation</h2>
{{ standalone['valuation'] }}
{% endif %}
{% if standalone.get('revenue') %}
<h2>Revenue Trend</h2>
{{ standalone['revenue'] }}
{% endif %}

{% if narrative_sections %}
<div id="analysis">
{% for sec in narrative_sections %}
<h2 id="{{ sec.anchor }}">{{ sec.title }}</h2>
<div class="md-content narrative">{{ sec.html | safe }}</div>
{% for visual in sec.visuals %}{{ visual }}{% endfor %}
{% endfor %}
</div>
{% elif narrative_html %}
<h2 id="analysis">Analysis</h2>
<div class="md-content narrative">{{ narrative_html }}</div>
{% endif %}

{% if market_snap %}
<h2 id="market-snapshot">Market Snapshot</h2>
<div class="stat-grid">
  {% for k, v in market_snap.items() %}
  <div class="stat"><div class="label">{{ k | replace('_', ' ') | title }}</div>
  <div class="value">{{ v }}</div></div>
  {% endfor %}
</div>
{% endif %}

{% if asset_type == "etf" %}

{% if etf_profile %}
<h2 id="etf-profile">ETF Profile &amp; Cost Analysis</h2>
<table>
  <tr><th>Metric</th><th>Value</th></tr>

  {% if etf_profile.get('fund_family') %}
      <tr><td>Fund Family</td><td>{{ etf_profile['fund_family'] }}</td></tr>
  {% endif %}

  {% if etf_profile.get('category') %}
      <tr><td>Category</td><td>{{ etf_profile['category'] }}</td></tr>
  {% endif %}

  {% if etf_profile.get('total_assets_bn') is not none %}
      <tr><td>AUM</td><td>${{ etf_profile['total_assets_bn'] }}B</td></tr>
  {% endif %}

  {% if etf_profile.get('expense_ratio') is not none %}
      <tr><td>Expense Ratio</td>
       <td>{{ "%.2f%%"|format(etf_profile['expense_ratio'] * 100) }}</td></tr>
  {% endif %}

  {% if etf_profile.get('distribution_yield') is not none %}
      <tr><td>Distribution Yield</td>
       <td>{{ "%.2f%%"|format(etf_profile['distribution_yield'] * 100) }}</td></tr>
  {% endif %}

  {% if etf_profile.get('ytd_return') is not none %}
      <tr><td>YTD Return</td>
       <td>{{ "%.2f%%"|format(etf_profile['ytd_return'] * 100) }}</td></tr>
  {% endif %}

  {% if etf_profile.get('three_year_return') is not none %}
      <tr><td>3Y Return (ann.)</td>
       <td>{{ "%.2f%%"|format(etf_profile['three_year_return'] * 100) }}</td></tr>
  {% endif %}

  {% if etf_profile.get('five_year_return') is not none %}
      <tr><td>5Y Return (ann.)</td>
       <td>{{ "%.2f%%"|format(etf_profile['five_year_return'] * 100) }}</td></tr>
  {% endif %}

  {% if etf_profile.get('turnover_ratio') is not none %}
      <tr><td>Turnover Ratio</td>
       <td>{{ "%.0f%%"|format(etf_profile['turnover_ratio'] * 100) }}</td></tr>
  {% endif %}

  {# yfinance sometimes fills this with the category; only show a real index. #}
  {% if etf_profile.get('index_tracked')
        and etf_profile['index_tracked'] != etf_profile.get('category') %}
      <tr><td>Index / Benchmark</td><td>{{ etf_profile['index_tracked'] }}</td></tr>
  {% endif %}
</table>
{% if etf_profile.get('top_holdings') %}
<h3>Top Holdings</h3>
<table>
  <tr><th>Symbol</th><th>Name</th><th>Weight</th></tr>
  {% for h in etf_profile['top_holdings'] %}
  <tr>
    <td>{{ h.get('Symbol') or h.get('symbol') or '—' }}</td>
    <td>{{ h.get('Name') or h.get('name') or '—' }}</td>
    {# yfinance's "Holding Percent" is a fraction (0.0687 = 6.87%). #}
    <td>
        {%- if h.get('Holding Percent') is number %}
        {{- "%.2f%%"|format(h['Holding Percent'] * 100) }}
        {%- elif h.get('weight_pct') is number %}{{ "%.2f%%"|format(h['weight_pct']) }}
        {%- else %}{{ h.get('% of Net Assets') or '—' }}{% endif %}</td>
  </tr>
  {% endfor %}
</table>
{% endif %}
{% endif %}

{% if sector_chart_svg %}
<h2 id="sector-allocation">Sector Allocation</h2>
<div class="chart">{{ sector_chart_svg }}</div>
{% endif %}

{% else %}


{% if technical %}
<h2 id="technical-analysis">Technical Analysis — Summary</h2>
{% if technical.get('summary') %}<div class="card">{{ technical['summary'] | md }}</div>
{% endif %}
{% if technical.get('key_observations') %}
<h3>Key Observations</h3>
<ul>{% for o in technical['key_observations'] %}<li>{{ o | md }}</li>{% endfor %}</ul>
{% endif %}
{% if technical.get('support_levels') or technical.get('resistance_levels') %}
<div class="two-col">
  {% if technical.get('support_levels') %}
  <div>
    <h3>Support Levels</h3>
    <ul>{% for s in technical['support_levels'] %}<li>${{ s }}</li>{% endfor %}</ul>
  </div>
  {% endif %}
  {% if technical.get('resistance_levels') %}
  <div>
    <h3>Resistance Levels</h3>
    <ul>{% for r in technical['resistance_levels'] %}<li>{{ r }}</li>{% endfor %}</ul>
  </div>
  {% endif %}
</div>
{% endif %}
{% if technical.get('technical_bias') %}
    <p><strong>Technical Bias:</strong> {{ technical['technical_bias'] }}</p>
{% endif %}
{% endif %}

{% if fundamental %}
<h2 id="fundamental-analysis">Fundamental Analysis — Summary</h2>
{% if fundamental.get('summary') %}
    <div class="card">{{ fundamental['summary'] | md }}</div>
{% endif %}
{% if fundamental.get('key_metrics') %}
<h3>Key Metrics</h3>
<table>
  <tr><th>Metric</th><th>Value</th></tr>
  {% for k, v in fundamental['key_metrics'].items() %}
  <tr><td>{{ k | replace('_', ' ') | title }}</td><td>{{ v }}</td></tr>
  {% endfor %}
</table>
{% endif %}
{% if fundamental.get('interpretation') %}
<h3>Interpretation</h3>
<ul>{% for i in fundamental['interpretation'] %}<li>{{ i | md }}</li>{% endfor %}</ul>
{% endif %}
{% if fundamental.get('valuation_view') %}
    <p><strong>Valuation View:</strong> {{ fundamental['valuation_view'] }}</p>
{% endif %}
{% if fundamental.get('investment_quality_score') is not none %}
    <p><strong>Investment Quality Score:</strong>
        {{ fundamental['investment_quality_score'] }}/100</p>
{% endif %}
{% endif %}

{% endif %}

{% if risk %}
<h2 id="risk-assessment">Risk Assessment — Summary</h2>
{% if risk.get('summary') %}<div class="card">{{ risk['summary'] | md }}</div>
{% endif %}
{% if risk.get('overall_risk_score') is not none %}
    <p><strong>Overall Risk Score:</strong> {{ risk['overall_risk_score'] }}/100</p>
{% endif %}
{% if risk.get('risk_categories') %}
<table>
  <tr><th>Risk Category</th><th>Score</th><th>Level</th></tr>
  {% for cat, info in risk['risk_categories'].items() %}
  <tr>
    <td>{{ cat | replace('_', ' ') | title }}</td>
    <td>{{ info.get('score', '—') }}</td>
    <td>{{ info.get('level', '—') }}</td>
  </tr>
  {% endfor %}
</table>
{% endif %}
{% if risk.get('key_risks') %}
<h3>Key Risks</h3>
<ul>{% for r in risk['key_risks'] %}<li>{{ r | md }}</li>{% endfor %}</ul>
{% endif %}
{% if risk.get('mitigation_strategies') %}
<h3>Mitigation Strategies</h3>
<ul>{% for m in risk['mitigation_strategies'] %}<li>{{ m | md }}</li>{% endfor %}</ul>
{% endif %}
{% endif %}

{% if sentiment %}
<h2 id="sentiment-analysis">Sentiment Analysis — Summary</h2>
{% if sentiment.get('summary') %}<div class="card">{{ sentiment['summary'] | md }}</div>
{% endif %}
{% if sentiment.get('overall_sentiment') %}
    <p><strong>Overall Sentiment:</strong> {{ sentiment['overall_sentiment'] }}</p>
{% endif %}
{% if sentiment.get('analyst_sentiment') %}
    <p><strong>Analyst Sentiment:</strong> {{ sentiment['analyst_sentiment'] }}</p>
{% endif %}
{% if sentiment.get('market_sentiment') %}
    <p><strong>Market Sentiment:</strong> {{ sentiment['market_sentiment'] }}</p>
{% endif %}
{% endif %}

{% if market_ctx %}
<h2 id="market-context">Market &amp; Economic Context — Summary</h2>
{% if market_ctx.get('summary') %}
    <div class="card">{{ market_ctx['summary'] | md }}</div>
{% endif %}
{% if market_ctx.get('macro_metrics') %}
<table>
  <tr><th>Indicator</th><th>Value</th></tr>
  {% for k, v in market_ctx['macro_metrics'].items() %}
  <tr><td>{{ k | replace('_', ' ') | title }}</td><td>{{ v }}</td></tr>
  {% endfor %}
</table>
{% endif %}
{% if market_ctx.get('interpretation') %}
<ul>{% for i in market_ctx['interpretation'] %}<li>{{ i }}</li>{% endfor %}</ul>
{% endif %}
{% endif %}

{% if asset_type != "etf" %}

{% if industry %}
<h2 id="industry-analysis">Industry Analysis — Summary</h2>
{% if industry.get('summary') %}<div class="card">{{ industry['summary'] | md }}</div>
{% endif %}
{% if industry.get('industry_trends') %}
<h3>Industry Trends</h3>
<ul>{% for t in industry['industry_trends'] %}<li>{{ t | md }}</li>{% endfor %}</ul>
{% endif %}
{% if industry.get('growth_prospects') %}
<h3>Growth Prospects</h3>
<ul>{% for g in industry['growth_prospects'] %}<li>{{ g | md }}</li>{% endfor %}</ul>
{% endif %}
{% if industry.get('industry_positioning') %}
    <p><strong>Positioning:</strong> {{ industry['industry_positioning'] }}</p>
{% endif %}
{% endif %}

{% if competitive %}
<h2 id="competitive-analysis">Competitive Analysis — Summary</h2>
{% if competitive.get('summary') %}
    <div class="card">{{ competitive['summary'] | md }}</div>
{% endif %}
{% if competitive.get('peer_set') %}
    <p><strong>Key Peers:</strong> {{ competitive['peer_set'] | join(', ') }}</p>
{% endif %}
<div class="two-col">
  {% if competitive.get('competitive_advantages') %}
  <div>
    <h3>Competitive Advantages</h3>
    <ul>{% for a in competitive['competitive_advantages'] %}<li>{{ a | md }}</li>
    {% endfor %}</ul>
  </div>
  {% endif %}
  {% if competitive.get('competitive_disadvantages') %}
  <div>
    <h3>Competitive Disadvantages</h3>
    <ul>{% for d in competitive['competitive_disadvantages'] %}<li>{{ d | md }}</li>
    {% endfor %}</ul>
  </div>
  {% endif %}
</div>
{% endif %}

{% endif %}

<h2 id="appendix" style="border:none; font-size:1.35em">Appendix</h2>

<h3 style="margin-bottom:.3em">Rating definitions</h3>
<table>
  <thead><tr><th>Rating</th><th>Meaning</th></tr></thead>
  <tbody>
    <tr><td>Buy</td><td>Total return expected to exceed a 9%/yr benchmark
      (a conventional long-run US equity assumption) over the stated
      horizon.</td></tr>
    <tr><td>Hold</td><td>Total return expected within roughly 9%/yr of
      that benchmark over the stated horizon.</td></tr>
    <tr><td>Sell</td><td>Total return expected below a 9%/yr benchmark
      over the stated horizon.</td></tr>
  </tbody>
</table>
{% if inv_rec and inv_rec.get('time_horizon') %}
<p class="meta">Ratings apply over a {{ inv_rec['time_horizon'] }} horizon.</p>
{% endif %}

{% if valuation_method %}
<h3 style="margin-bottom:.3em">Valuation method</h3>
{{ valuation_method }}
{% endif %}

<h3 style="margin-bottom:.3em">Risk and confidence scales</h3>
<table>
  <thead><tr><th>Risk level</th><th>Meaning</th></tr></thead>
  <tbody>
    <tr><td>Low</td><td>Earnings and cash flow are predictable; drawdowns
      track the market.</td></tr>
    <tr><td>Medium</td><td>Cyclical or competitive pressure can move earnings
      materially.</td></tr>
    <tr><td>High</td><td>Realistic scenarios break the thesis, or volatility
      and drawdown run well above the market.</td></tr>
  </tbody>
</table>
<table>
  <thead><tr><th>Confidence</th><th>Meaning</th></tr></thead>
  <tbody>
    <tr><td>Above 80%</td><td>Thesis rests on demonstrated, recurring
      results.</td></tr>
    <tr><td>60&ndash;80%</td><td>Direction is well supported; magnitude or
      timing is uncertain.</td></tr>
    <tr><td>Below 60%</td><td>Thesis depends on an outcome not yet
      evidenced.</td></tr>
  </tbody>
</table>

<h3 style="margin-bottom:.3em">Basis and disclosures</h3>
<p class="meta">{{ disclaimer }}</p>


<script>
  window.addEventListener("beforeprint", function () {
    document.querySelectorAll("details").forEach(function (d) {
    d.setAttribute("open", ""); });
  });
</script>

<hr>
<p class="meta">
  Prepared from public data sources (Yahoo Finance, SEC EDGAR, FRED,
  Stocktwits, Google News).
      This report is generated automatically and is for informational
  purposes only. It does not constitute financial advice.
</p>

<a href="#top" class="to-top" id="to-top" aria-label="Back to top"
title="Back to top">&uarr;</a>
<script>
  (function () {
    var btn = document.getElementById('to-top');
    if (!btn) return;
    var scroller = document.scrollingElement || document.documentElement;
    function onScroll() {
      var y = scroller.scrollTop || window.pageYOffset || 0;
      btn.classList.toggle('show', y > 400);
    }
    window.addEventListener('scroll', onScroll, { passive: true });
    // Scroll via JS so it works every time — an href="#top" only scrolls when
    // the hash actually changes (a second click would otherwise do nothing).
    // Force instant scroll-behavior for the jump so it lands reliably even where
    // smooth-scrolling is unsupported; restore the CSS smooth afterwards (which
    // still applies to the table-of-contents anchor links).
    btn.addEventListener('click', function (e) {
      e.preventDefault();
      var prev = scroller.style.scrollBehavior;
      scroller.style.scrollBehavior = 'auto';
      scroller.scrollTop = 0;
      window.scrollTo(0, 0);  // belt-and-suspenders for body-scrolling layouts
      scroller.style.scrollBehavior = prev;
    });
    onScroll();
  })();
</script>

</body>
</html>
"""


_LIST_ITEM_RE = re.compile(r"^\s{0,3}(?:[-*+]\s+|\d{1,3}[.)]\s+)\S")
_TABLE_ROW_RE = re.compile(r"^\s{0,3}\|")

# Parenthetical provenance notes the prompts forbid but models still emit —
# "(source: Yahoo Finance, as of 2026-08-14)", "(*same source*)", "(as-of ...)".
# Bounded, no-nesting character classes keep this linear-time; a naive
# `[^()]{0,100}?` alternation backtracked badly on real report text.
_SOURCE_PAREN_RE = re.compile(
    r"\s*\((?=[^()]{0,140}\))"  # open paren whose contents hold no nested parens
    r"[^()]*?\b(?:sources?|as[-\s]of|per\s+the|data\s+package)\b[^()]*?\)",
    re.IGNORECASE,
)
# Same note rendered as a trailing bracket note rather than parentheses.
_SOURCE_BRACKET_RE = re.compile(
    r"\s*\[(?=[^\[\]]{0,140}\])[^\[\]]*?\b(?:sources?|as[-\s]of)\b[^\[\]]*?\]",
    re.IGNORECASE,
)
# Bare machine identifiers that leaked into prose (tool/function names).
_TOOL_NAME_RE = re.compile(
    r"`?\b(?:free_[a-z_]+|[a-z_]+_tool|[a-z_]+_collector)\b`?", re.IGNORECASE
)
# "source label: `analyst_consensus_and_estimates`" — a machine field dressed up
# as a citation. Meaningless to a reader wherever it appears, appendix included.
_SOURCE_LABEL_RE = re.compile(
    r"\(?\s*\bsource\s+labels?\s*:\s*[^)\n]*\)?", re.IGNORECASE
)
# Backticked machine paths like `social.market_mood` or `x.y[0].Holding Percent`.
_BACKTICKED_IDENT_RE = re.compile(r"`[A-Za-z0-9_]+(?:[._\[\]][A-Za-z0-9_ \[\]]*)+`")
# A whole line that is nothing but an attribution, e.g.
# '**Source:** user-provided "4. Financial Performance → annual_income"'.
# Outside the appendix the entire line goes; keeping it would leave a dangling
# bold "Source:" label with nothing useful after it.
_SOURCE_LINE_RE = re.compile(
    r"^\s*(?:[-*+]\s+)?[*_]{0,2}\s*sources?\b[*_]{0,2}\s*:", re.IGNORECASE
)


# Pipeline narration: which source answered, what a run did or did not fetch.
# Operator detail that means nothing to a client reading a research report.
_RUN_STATE = (
    r"(?:in|during|for)\s+th(?:is|e)\s+run"
    r"|in\s+the\s+(?:current|present)\s+run"
    r"|(?:in|from|within)\s+the\s+(?:provided|supplied|collected|given)\s+"
    r"(?:data(?:set)?|inputs?|pull|content|material)(?:\s+pull)?"
    r"|from\s+provided\s+dataset"
    r"|(?:not\s+available\s+in|,\s*)\s*provided\s+dataset"
    r"|see\s+Data\s+Sources\s*&?\s*(?:amp;)?\s*Gaps"
    r"|not\s+quantified\s+in\s+(?:the\s+)?(?:provided|supplied)"
    r"|the\s+tool\s+(?:returned|output)"
    r"|(?:we\s+)?fell\s+back\s+to"
    r"|since\s+\w[\w\s]{0,30}?\s+(?:was|were)\s+unavailable"
)
# As a parenthetical: "(since FRED was unavailable in this run)".
_RUN_PAREN_RE = re.compile(
    rf"\s*\((?=[^()]{{0,140}}\))[^()]*?(?:{_RUN_STATE})[^()]*?\)", re.IGNORECASE
)
# As a trailing qualifier inside a sentence: "…are not available in this run".
_RUN_CLAUSE_RE = re.compile(rf"[,;]?\s*(?:{_RUN_STATE})", re.IGNORECASE)
# A whole line whose only content is "X: not available …" — a placeholder row
# that tells the reader nothing except that the pipeline came up short.
_NOT_AVAILABLE_LINE_RE = re.compile(
    r"^\s*(?:[-*+]\s+)?[*_]{0,2}[^:*_\n]{2,60}[*_]{0,2}\s*:\s*"
    r"[*_]{0,2}\s*(?:not\s+available|unavailable|n/?a)\b.*$",
    re.IGNORECASE,
)


# Pipeline narration in *subject* position — "Your provided dataset does not
# include…", "The provided dataset shows…". Deleting the phrase would leave a
# headless sentence, so the whole sentence goes.
_RUN_SENTENCE_RE = re.compile(
    r"(?:the|your|our|this)\s+(?:provided|supplied|collected)\s+"
    r"(?:data(?:set)?|inputs?|content|material)"
    r"|\bprovided\s+dataset\b"
    r"|\bin\s+provided\s+(?:data(?:set)?|inputs?)\b",
    re.IGNORECASE,
)
# Sentence boundary that tolerates the markdown around it.
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _drop_run_sentences(text: str) -> str:
    """Drop whole sentences that exist only to narrate the data supply."""
    if not _RUN_SENTENCE_RE.search(text):
        return text
    kept = [s for s in _SENTENCE_SPLIT_RE.split(text) if not _RUN_SENTENCE_RE.search(s)]
    return " ".join(kept)


def _strip_run_commentary(line: str) -> str:
    """Remove pipeline narration from a single body line."""
    out = _RUN_PAREN_RE.sub("", line)
    out = _RUN_CLAUSE_RE.sub("", out)
    out = _drop_run_sentences(out)
    if out == line:
        # Nothing removed, nothing stranded — and the connective sweep below
        # would otherwise delete a sentence-opening "However," from clean prose.
        return line
    # Tidy what the removal stranded: doubled spaces, space-before-punctuation,
    # and an orphaned connective left dangling at the end of a clause.
    out = re.sub(r"\s+([.,;:)])", r"\1", out)
    out = re.sub(r"\(\s*\)", "", out)
    out = re.sub(
        r"\b(?:though|however|although|but|while)\s*([.;,])", r"\1", out, flags=re.I
    )
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out


def _write_run_report(symbol: str, gaps: List[Tuple[str, str]]) -> Optional[Path]:
    """Write the operator-facing run report: sources used and what was missing.

    Kept deliberately out of the client report. A reader wants the analysis; an
    operator wants to know which sources answered, what was substituted, and
    where a rerun would add value. Mixing the two made the research document
    read like a job log.

    Best-effort: a failure here must never cost the user their report.
    """
    try:
        from .. import token_meter

        models_used = dict(token_meter.snapshot().get("models_used") or {})
    except Exception:
        models_used = {}

    if not gaps and not models_used:
        return None
    path = (
        Path(settings.report_output_dir)
        / symbol.upper()
        / f"{symbol.upper()}_run_report.md"
    )
    lines = [
        f"# {symbol.upper()} — Run Report",
        "",
        f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}.",
        "",
        "Operator notes on data provenance and coverage for this analysis. "
        "Not part of the client-facing report.",
        "",
    ]
    if models_used:
        lines += [
            "## Models used",
            "",
            "| Agent | Provider | Model | Reasoning Effort |",
            "| --- | --- | --- | --- |",
        ]
        for agent_name, info in models_used.items():
            effort = info.get("reasoning_effort") or "—"
            lines.append(
                f"| `{agent_name}` | {info.get('provider') or '—'} | "
                f"`{info.get('model') or '—'}` | {effort} |"
            )
        lines.append("")
    lines += [
        "## Why data was unavailable",
        "",
        "Recorded where the fetch happened, so a missing API key is "
        "distinguishable from a provider tier limit or a failed request.",
        "",
    ]
    try:
        from .. import run_diagnostics

        lines += [run_diagnostics.as_markdown(), ""]
    except Exception:  # diagnostics must never cost the run report
        lines += ["Diagnostics unavailable for this run.", ""]

    lines += [
        "## Gaps reported by each analysis stage",
        "",
        "What each specialist said it could not cover, in its own words.",
        "",
    ]
    for title, gaps_md in gaps:
        lines += [f"### {title}", "", gaps_md.strip(), ""]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines), encoding="utf-8")
        return path
    except OSError as exc:
        _logger.warning("could not write run report for %s: %s", symbol, exc)
        return None


def _strip_inline_sources(text: str) -> str:
    """Remove inline provenance notes from report prose.

    The stage prompts forbid these, but compliance is not guaranteed and a
    report already on disk was written under the old instructions. Stripping at
    render time means re-rendering an existing report cleans it up, and a model
    slip never reaches the reader. The closing 'Data Sources & Gaps' section is
    left intact — that is where provenance is supposed to live.

    Fenced code blocks and table rows are skipped: a pipe table's cells are
    positional, so deleting text inside one would corrupt the row.
    """
    out: List[str] = []
    in_fence = False
    fence_marker = ""
    in_sources_section = False
    for line in text.split("\n"):
        stripped = line.lstrip()
        if in_fence:
            if stripped.startswith(fence_marker):
                in_fence = False
            out.append(line)
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = True
            fence_marker = stripped[:3]
            out.append(line)
            continue
        # Once inside the sources appendix, leave provenance alone — but still
        # scrub raw tool names, which are never appropriate for a reader.
        if stripped.startswith("#"):
            in_sources_section = bool(
                re.search(r"data\s+sources?|sources?\s*&\s*gaps", stripped, re.I)
            )
        if in_sources_section or _TABLE_ROW_RE.match(line):
            keep = _SOURCE_LABEL_RE.sub("", line)
            keep = _BACKTICKED_IDENT_RE.sub("internal data", keep)
            keep = _TOOL_NAME_RE.sub("internal data", keep)
            out.append(re.sub(r"[ \t]{2,}", " ", keep).rstrip())
            continue

        # A line that exists only to attribute a source, or to report that a
        # value was missing, carries nothing for the reader — drop it whole
        # rather than leaving a bare "Source:" label or a "not available" row.
        if _SOURCE_LINE_RE.match(line) or _NOT_AVAILABLE_LINE_RE.match(line):
            continue

        cleaned = _SOURCE_LABEL_RE.sub("", line)
        cleaned = _SOURCE_PAREN_RE.sub("", cleaned)
        cleaned = _SOURCE_BRACKET_RE.sub("", cleaned)
        cleaned = _BACKTICKED_IDENT_RE.sub("internal data", cleaned)
        cleaned = _TOOL_NAME_RE.sub("internal data", cleaned)
        # Pipeline narration ("in this run", "from the provided dataset") is
        # operator detail; the client report must not expose it.
        cleaned = _strip_run_commentary(cleaned)
        # Tidy punctuation left stranded by the removal.
        cleaned = re.sub(r"\s+([.,;:])", r"\1", cleaned)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        # A line that was nothing but a citation should vanish, not leave a stub.
        if stripped and not cleaned.strip(" -*\t"):
            continue
        out.append(cleaned.rstrip())
    return "\n".join(out)


def _normalize_md_blocks(text: str) -> str:
    """Insert the blank line Python-Markdown needs before a list or table.

    Agents habitually write a lead-in line with the list attached directly
    underneath::

        Key drivers:
        - AWS margin expansion
        - Advertising growth

    Python-Markdown only starts a ``<ul>`` after a blank line, so without one
    those items stay inside the preceding paragraph — and because ``nl2br`` is
    enabled they render as ``<br/>``-joined text. The result is the wall of
    prose the report is supposed to avoid (one AMZN report had 109 of them).
    Rather than fight the model's formatting in every prompt, normalise here so
    an attached list always becomes a real list.

    Fenced code blocks are passed through untouched — indentation and blank
    lines are significant inside them.
    """
    out: List[str] = []
    in_fence = False
    fence_marker = ""
    prev = ""
    for line in text.split("\n"):
        stripped = line.lstrip()
        if in_fence:
            if stripped.startswith(fence_marker):
                in_fence = False
            out.append(line)
            prev = line
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = True
            fence_marker = stripped[:3]
            out.append(line)
            prev = line
            continue

        starts_block = bool(_LIST_ITEM_RE.match(line)) or bool(
            _TABLE_ROW_RE.match(line)
        )
        prev_stripped = prev.strip()
        prev_is_same_block = bool(_LIST_ITEM_RE.match(prev)) or bool(
            _TABLE_ROW_RE.match(prev)
        )
        # Only a *paragraph* line above needs separating. A heading, an existing
        # list item, a table row, or a blank line is already a valid boundary.
        if (
            starts_block
            and prev_stripped
            and not prev_is_same_block
            and not prev_stripped.startswith("#")
            and not prev_stripped.startswith(">")
        ):
            out.append("")
        out.append(line)
        prev = line
    return _split_long_paragraphs("\n".join(out))


# A narrative paragraph longer than this reads as a wall of text in the PDF,
# where justified 9.3pt type gives roughly 15 words per line — 120 words is
# already ~8 unbroken lines. Agents occasionally emit 150–180-word monoliths
# (the ACN 2026-08-24 report had one 177 words long). Split at sentence
# boundaries near the target so each chunk stays a readable size.
_MAX_PARA_WORDS = 120


def _split_long_paragraphs(text: str) -> str:
    """Break over-long prose paragraphs into chunks at sentence ends.

    Operates on individual lines: agents emit each narrative paragraph as one
    physical line (sometimes directly under a heading), and a 150–180-word
    single line renders as an unbroken wall of justified text in the PDF.
    Only plain prose lines are touched — headings, list items, table rows,
    blockquotes and fenced code are left alone. Splitting inserts a real
    paragraph break (blank line), which both the HTML renderer and Typst turn
    into visually separated blocks.
    """
    out: List[str] = []
    for line in text.split("\n"):
        stripped = line.strip()
        words = len(stripped.split())
        is_plain_prose = (
            stripped
            and not _LIST_ITEM_RE.match(line)
            and not _TABLE_ROW_RE.match(line)
            and not stripped.startswith(("#", ">", "```", "|"))
        )
        if not is_plain_prose or words <= _MAX_PARA_WORDS:
            out.append(line)
            continue
        # Split after sentence-ending punctuation, keeping the punctuation.
        sentences = re.split(r"(?<=[.!?:;])\s+", stripped)
        chunk: List[str] = []
        chunk_words = 0
        for sentence in sentences:
            s_words = len(sentence.split())
            if chunk and chunk_words + s_words > _MAX_PARA_WORDS:
                out.append(" ".join(chunk))
                out.append("")  # paragraph break
                chunk, chunk_words = [], 0
            chunk.append(sentence)
            chunk_words += s_words
        if chunk:
            out.append(" ".join(chunk))
    return "\n".join(out)


# A paragraph that opens with a short label on its own line, e.g.
#   <p>Track record<br />Management has delivered…</p>
# The agents write memo items this way constantly. Without emphasis the label
# melts into the body and the whole item reads as one undifferentiated block —
# which is what makes the appendices feel like walls of prose even though the
# paragraphs themselves are short.
_LEAD_IN_RE = re.compile(
    # Markdown emits <li>Label<br> for a tight list and <li><p>Label<br> for a
    # loose one, so both openers have to be recognised.
    r"(<p>|<li>)"
    r"(?!<)"  # not already opening with a tag (e.g. <strong>)
    r"([^<>]{2,70}?)"  # the candidate label — short, no nested markup
    r"(?<![.!?:;,])"  # a finished sentence is prose, not a label
    r"(\s*<br\s*/?>\s*)"
    r"(?=[^<]{40,})"  # and real body text follows, not another short line
)


def _emphasize_lead_in_labels(html: str) -> str:
    """Bold the short label that opens a 'Label<br>body' paragraph.

    Purely presentational: it changes no words, only makes the structure the
    author intended actually visible. Applied at render time so reports already
    on disk improve without a re-run.
    """
    return _LEAD_IN_RE.sub(r"\1<strong>\2</strong>\3", html)


def _md_to_html(text: str) -> str:
    """Convert markdown to HTML."""
    # Markdown deliberately preserves raw HTML. Agent output is untrusted, and
    # the report also has a direct same-origin URL outside the dashboard's
    # sandboxed iframe, so neutralize source HTML before conversion.
    text = re.sub(r"<(?=[A-Za-z!/])[^>]*>", lambda m: html.escape(m.group(0)), text)
    try:
        import markdown

        return _emphasize_lead_in_labels(
            markdown.markdown(
                _normalize_md_blocks(_strip_inline_sources(text)),
                extensions=[
                    "tables",
                    "fenced_code",
                    "nl2br",
                    "sane_lists",
                    "attr_list",
                    "pymdownx.superfences",
                ],
            )
        )
    except ImportError:
        pass
    # Pure-Python fallback — handles the most common markdown patterns so the
    # report is still readable when the markdown library isn't installed.
    import html as _html

    text = _html.escape(text)

    # Headings
    for level in (4, 3, 2, 1):
        hashes = "#" * level
        text = re.sub(
            rf"^{re.escape(hashes)}\s+(.+)$",
            rf"<h{level}>\1</h{level}>",
            text,
            flags=re.MULTILINE,
        )

    # Bold / italic
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"\*(.+?)\*", r"<em>\1</em>", text)

    # Inline code
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)

    # Bullet lists (- or *)
    def _list_block(m: re.Match) -> str:
        items = re.sub(
            r"^[*\-]\s+(.+)$", r"<li>\1</li>", m.group(0), flags=re.MULTILINE
        )
        return f"<ul>{items}</ul>"

    text = re.sub(r"(?:^[*\-] .+\n?)+", _list_block, text, flags=re.MULTILINE)

    # Simple tables: | col | col |
    def _table_block(m: re.Match) -> str:
        rows = [r.strip() for r in m.group(0).strip().splitlines() if r.strip()]
        out = ["<table>"]
        for i, row in enumerate(rows):
            if re.match(r"^\|[-| :]+\|$", row):
                continue  # separator row
            cells = [c.strip() for c in row.strip("|").split("|")]
            tag = "th" if i == 0 else "td"
            out.append("<tr>" + "".join(f"<{tag}>{c}</{tag}>" for c in cells) + "</tr>")
        out.append("</table>")
        return "\n".join(out)

    text = re.sub(r"(?:^\|.+\|\n?)+", _table_block, text, flags=re.MULTILINE)

    # Paragraphs (double newline → <p>)
    paragraphs = text.split("\n\n")
    parts = []
    for p in paragraphs:
        p = p.strip()
        if not p:
            continue
        if p.startswith(("<h", "<ul", "<table", "<pre")):
            parts.append(p)
        else:
            parts.append(f"<p>{p.replace(chr(10), ' ')}</p>")
    return "\n".join(parts)


def _strip_leading_title(md_text: str) -> str:
    """Drop a leading markdown title — the template already renders the section
    header."""
    stripped = md_text.lstrip()
    if stripped.startswith("#"):
        first_break = stripped.find("\n")
        if first_break > 0:
            return stripped[first_break + 1 :].lstrip()
    return md_text


def _split_gaps(md_text: str) -> Tuple[str, str]:
    """Excise a 'Data Sources & Gaps' section; return (cleaned_md, gaps_md).

    Per-section gap footers are consolidated into one appendix so the report
    doesn't repeat the same boilerplate after every section.
    """
    import re

    m = re.search(
        r"^(#{1,4})\s*Data Sources?\s*(?:&(?:amp;)?|and)\s*Gaps[^\n]*$",
        md_text,
        re.IGNORECASE | re.MULTILINE,
    )
    if not m:
        return md_text, ""
    level = len(m.group(1))
    nxt = re.search(rf"^#{{1,{level}}}\s", md_text[m.end() :], re.MULTILINE)
    end = m.end() + nxt.start() if nxt else len(md_text)
    gaps = md_text[m.end() : end].strip()
    cleaned = (md_text[: m.start()] + md_text[end:]).strip()
    return cleaned, gaps


def _load_narrative(symbol: str) -> str:
    """Load the synthesized comprehensive narrative markdown, if present."""
    path = (
        Path(settings.report_output_dir)
        / symbol.upper()
        / f"{symbol.upper()}_comprehensive_report.md"
    )
    if not path.exists():
        return ""
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return ""
    # Strip only a duplicate H1 title line — the narrative's own '## ' section
    # headings (starting with '## Investment Thesis') must survive
    stripped = text.lstrip()
    if stripped.startswith("# ") and not stripped.startswith("## "):
        first_break = stripped.find("\n")
        if first_break > 0:
            text = stripped[first_break + 1 :]
    text, _ = _split_gaps(text)
    # A valid narrative has the mandated '## ' sections; a status summary or
    # fragment must not be embedded as the report body.
    if text.count("## ") < 3:
        _logger.warning(
            "Narrative file %s looks malformed; skipping body embed", path.name
        )
        return ""
    return text


def _build_narrative_sections(
    narrative_md: str, visual_groups: Dict[str, Any]
) -> Tuple[List[Dict[str, Any]], set]:
    """Split the narrative into its '## ' sections and attach each visual group
    to the section that discusses it — charts appear inside the argument, not
    stacked in front of it.

    visual_groups maps a section keyword → Markup block. Returns the section
    list and the set of consumed group keys (unmatched groups render in their
    standalone fallback positions).
    """
    import re

    matches = list(re.finditer(r"^##\s+(.+)$", narrative_md, re.MULTILINE))
    if not matches:
        return [], set()

    # keywords → which visual group belongs in that section (first match wins;
    # synonyms cover narratives that don't follow the canonical headings)
    section_map = [
        (("thesis", "bottom line", "summary"), "price"),
        (("business", "overview", "selling", "what "), "peers"),
        (("financial", "income statement", "revenue", "margin"), "revenue"),
        (("sentiment", "positioning"), "consensus"),
        (("valuation", "recommendation"), "valuation"),
        (("timing", "technical"), "range52w"),
    ]
    sections: List[Dict[str, Any]] = []
    consumed: set = set()
    for i, m in enumerate(matches):
        title = m.group(1).strip()
        body_end = matches[i + 1].start() if i + 1 < len(matches) else len(narrative_md)
        body_md = narrative_md[m.end() : body_end].strip()
        visuals = []
        lowered = title.lower()
        # Appendix-style sections never receive visuals
        if not lowered.startswith("appendix"):
            for keywords, group in section_map:
                if (
                    any(k in lowered for k in keywords)
                    and group in visual_groups
                    and group not in consumed
                ):
                    visuals.append(visual_groups[group])
                    consumed.add(group)
        sections.append(
            {
                "anchor": "sec-" + re.sub(r"[^a-z0-9]+", "-", lowered).strip("-"),
                "title": title,
                "html": _md_to_html(body_md),
                "visuals": visuals,
            }
        )
    return sections, consumed


def _peers_table_html(peers: List[Dict[str, Any]]) -> str:
    """Peer comparison table (subject row highlighted)."""
    if not peers:
        return ""
    rows = []
    for p in peers:
        style = (
            ' style="font-weight:700; background:#ebf8ff"'
            if p.get("is_subject")
            else ""
        )

        def cell(v, suffix=""):
            return f"{v}{suffix}" if v is not None else "—"

        rows.append(
            f"<tr{style}><td>{html.escape(str(p.get('symbol', '')))} — "
            f"{html.escape(str(p.get('name', '')))}</td>"
            f"<td>{cell(p.get('market_cap_b'))}</td>"
            f"<td>{cell(p.get('pe_ttm'))}</td>"
            f"<td>{cell(p.get('fwd_pe'))}</td>"
            f"<td>{cell(p.get('revenue_growth_pct'), '%')}</td>"
            f"<td>{cell(p.get('operating_margin_pct'), '%')}</td></tr>"
        )
    return (
        '<div id="peer-comparison"><h3>Peer Comparison</h3><table>'
        "<tr><th>Company</th><th>Mkt Cap ($B)</th><th>P/E (TTM)</th><th>Fwd P/E</th>"
        "<th>Rev Growth</th><th>Op Margin</th></tr>"
        + "".join(rows)
        + '</table><p class="meta">Peers from Yahoo Finance similarity data; '
        "metrics as of report generation.</p></div>"
    )


def _valuation_method_html(scenarios: List[Dict[str, Any]], identity_line: str) -> str:
    """Appendix statement of the method; the grid itself stays in the body."""
    if not scenarios:
        return ""
    return f"<p>{html.escape(scenario_method_note(scenarios))}</p>" + (
        f"<p>{html.escape(identity_line)}</p>" if identity_line else ""
    )


def _scenarios_table_html(
    scenarios: List[Dict[str, Any]], identity_line: str = ""
) -> str:
    """Bear/base/bull DCF grid with disclosed assumptions."""
    if not scenarios:
        return ""
    rows = []
    for sc in scenarios:
        upside = (
            f"{sc['upside_pct']:+.1f}%" if sc.get("upside_pct") is not None else "—"
        )
        rows.append(
            f"<tr><td><strong>{sc['scenario']}</strong></td>"
            f"<td>{sc['growth_pct']}%</td><td>{sc['discount_pct']}%</td>"
            f"<td>{sc['terminal_pct']}%</td>"
            f"<td>${sc['intrinsic_per_share']:,.2f}</td><td>{upside}</td></tr>"
        )
    return (
        '<div id="valuation-scenarios"><h3>Valuation Scenarios</h3><table>'
        "<tr><th>Scenario</th><th>FCF Growth</th><th>WACC</th>"
        "<th>Terminal Growth</th>"
        "<th>Intrinsic Value / Share</th><th>vs Current Price</th></tr>"
        + "".join(rows)
        + f'</table><p class="meta">{html.escape(scenario_method_note(scenarios))}</p>'
        + (f'<p class="meta">{html.escape(identity_line)}</p>' if identity_line else "")
        + "</div>"
    )


def _sensitivity_table_html(
    grid: Dict[str, Any], current_price: Optional[float]
) -> str:
    """DCF sensitivity: implied value/share per discount-rate × growth combo.

    Rows are discount rates, columns are FCF-growth rates. The centre cell is
    the Base case (guaranteed by fcf_dcf_sensitivity reusing the scenario
    model), marked so a reader can orient. A None cell means that assumption
    pair was rejected by the Gordon-spread guard — shown as '—', not invented.
    """
    values = grid.get("values") or []
    discs = grid.get("discount_rates") or []
    growths = grid.get("growth_rates") or []
    if not values or not discs or not growths:
        return ""
    base = grid.get("base") or {}
    base_d, base_g = base.get("discount_pct"), base.get("growth_pct")
    header = (
        "<tr><th>WACC \\ Growth</th>"
        + "".join(f"<th>{g}%{' (base)' if g == base_g else ''}</th>" for g in growths)
        + "</tr>"
    )
    rows = []
    for d, row_vals in zip(discs, values):
        cells = []
        for g, v in zip(growths, row_vals):
            if v is None:
                cells.append("<td>—</td>")
                continue
            vs_price = ""
            if current_price:
                delta = (v - current_price) / current_price * 100
                vs_price = f' <span class="meta">({delta:+.0f}%)</span>'
            # Only the centre cell is the Base case, not its whole row.
            emph = " <strong>(base)</strong>" if (d, g) == (base_d, base_g) else ""
            cells.append(f"<td>${v:,.2f}{vs_price}{emph}</td>")
        rows.append(f"<tr><td><strong>{d}%</strong></td>{''.join(cells)}</tr>")
    return (
        '<div id="dcf-sensitivity"><h3>DCF Sensitivity</h3><table>'
        + header
        + "".join(rows)
        + '</table><p class="meta">Implied value per share across discount-rate '
        "(rows) and FCF-growth (columns) assumptions — same two-stage model as "
        "the scenarios above; centre cell is the Base case. '—' marks an "
        "assumption pair rejected by the model's spread guard.</p></div>"
    )


def _load_chart_data(symbol: str) -> Dict[str, Any]:
    """Load chart data written during collection, or build it live as fallback.

    The live fallback is fully guarded — when offline (or in tests) it simply
    returns {} and the report renders without charts.
    """
    sym = symbol.upper()
    path = Path(settings.report_output_dir) / sym / f"{sym}_chart_data.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            _logger.warning("Could not read chart data %s: %s", path, exc)

    try:
        import yfinance as yf

        ticker = yf.Ticker(sym)
        hist = ticker.history(period="1y", interval="1wk")
        chart: Dict[str, Any] = {}
        info = {}
        try:
            info = ticker.info or {}
        except Exception:
            pass
        chart["company"] = {
            "name": info.get("longName"),
            "website": info.get("website"),
            "sector": info.get("sector"),
            "industry": info.get("industry"),
            "exchange": info.get("exchange"),
        }
        if hist is not None and not hist.empty:
            chart["price_history"] = [
                {"date": idx.date().isoformat(), "close": round(float(row["Close"]), 2)}
                for idx, row in hist.iterrows()
                if row["Close"] == row["Close"]
            ]
        try:
            qis = ticker.quarterly_income_stmt
            if qis is not None and not qis.empty and "Total Revenue" in qis.index:
                rev = qis.loc["Total Revenue"]
                chart["quarterly_revenue_m"] = {
                    (
                        c.date().isoformat() if hasattr(c, "date") else str(c)[:10]
                    ): round(float(v) / 1e6, 1)
                    for c, v in sorted(rev.items())
                    if v == v and v is not None
                }
        except Exception:
            pass
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(chart, indent=2), encoding="utf-8")
        return chart
    except Exception as exc:
        _logger.debug("Live chart-data fallback failed for %s: %s", sym, exc)
        return {}


def _logo_url(company: Dict[str, Any]) -> str:
    """Keyless company logo via Google's favicon service from the company domain."""
    website = (company or {}).get("website") or ""
    if not website:
        return ""
    domain = website.split("//")[-1].split("/")[0]
    if domain.startswith("www."):
        domain = domain[4:]
    if not domain or "." not in domain:
        return ""
    return f"https://www.google.com/s2/favicons?domain={domain}&sz=64"


def render_html_report(
    symbol: str,
    asset_type: str = "stock",
    timeframe: str = "1y",
    analysis_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Render the HTML report directly from the specialist files already on disk.

    Deterministic, LLM-free entry point used by the crews after a run completes,
    so a report is always produced even when the report-generator agent did not
    invoke the tool itself. The tool pulls the recommendation and all specialist
    sections from reports/{SYMBOL}/, so empty analysis_data is sufficient.
    """
    return ReportGeneratorTool()._run(
        symbol=symbol,
        analysis_data=analysis_data or {},
        timeframe=timeframe,
        asset_type=asset_type,
    )


class ReportGeneratorTool(BaseTool):
    """Generates an HTML investment report from structured analysis data."""

    name: str = "Report Generator Tool"
    description: str = (
        "Generates a formatted HTML investment report from analysis results "
        "and saves it to the configured reports directory. "
        "Falls back to JSON when jinja2 is not installed."
    )

    def _run(
        self,
        symbol: str,
        analysis_data: str,
        timeframe: str = "1y",
        asset_type: str = "stock",
    ) -> Dict[str, Any]:
        """Generate a report. analysis_data is a JSON object of analysis results."""
        try:
            symbol = normalize_symbol(symbol)
        except ValueError as exc:
            return {"error": str(exc)}
        if isinstance(analysis_data, dict):
            data: Dict[str, Any] = analysis_data
        else:
            v = (analysis_data or "").strip()
            try:
                data = json.loads(v) if v and v != "null" else {}
            except Exception:
                data = {}
        # Auto-detect ETF by checking for ETF-specific output files when not specified
        if asset_type == "stock":
            etf_check = (
                Path(settings.report_output_dir)
                / symbol.upper()
                / f"{symbol.upper()}_etf_fundamental_analysis.md"
            )
            if etf_check.exists():
                asset_type = "etf"
        try:
            return self._render_html(symbol, data, timeframe, asset_type)
        except ImportError:
            _logger.warning("jinja2 not installed; falling back to JSON report")
            return self._render_json(symbol, data)
        except Exception as exc:
            return {"error": f"Report generation failed: {exc}"}

    def _extract_rec_from_md(self, symbol: str) -> Dict[str, Any]:
        """Extract investment recommendation — tries JSON file first, then markdown
        fallback."""
        import re

        report_dir = Path(settings.report_output_dir) / symbol.upper()

        # ── Primary: structured JSON written by output_pydantic ──────────────────
        json_path = report_dir / f"{symbol.upper()}_investment_recommendation.json"
        if json_path.exists():
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
                # Normalise field names to what the template expects
                rec = data.get("recommendation", data.get("rating", ""))
                # House rule (see ReportModel.stop_loss_display): a stop with
                # no stored basis is automation data, not a client exhibit.
                stop = data.get("stop_loss") if data.get("stop_loss_basis") else None
                return {
                    "rating": str(rec).upper(),
                    "recommendation": rec,
                    "target_price": data.get("target_price"),
                    "stop_loss": stop,
                    "time_horizon": data.get("time_horizon"),
                    "risk_level": data.get("risk_level"),
                    "confidence": data.get("confidence"),
                    "reasoning": data.get("reasoning", ""),
                    "key_factors": data.get("key_factors", []),
                    "risks": data.get("risks", []),
                    "opportunities": data.get("opportunities", []),
                }
            except Exception:
                pass

        # ── Fallback: parse markdown file ─────────────────────────────────────────
        md_path = report_dir / f"{symbol.upper()}_investment_recommendation.md"
        if not md_path.exists():
            return {}
        try:
            text = md_path.read_text(encoding="utf-8")
        except Exception:
            return {}

        # Prefer the rating stated on a "Recommendation:" line — a whole-text scan
        # can latch onto incidental words (e.g. "HOLD (with a Buy-on-confirmation
        # plan)" must read as HOLD, not BUY).
        rating = ""
        m = re.search(
            r"recommendation[^A-Za-z]*((?:STRONG\s+)?(?:BUY|SELL)|HOLD)\b",
            text,
            re.IGNORECASE,
        )
        if m:
            rating = re.sub(r"\s+", " ", m.group(1)).upper()
        else:
            for candidate in ("STRONG BUY", "STRONG SELL", "BUY", "SELL", "HOLD"):
                if re.search(rf"\b{re.escape(candidate)}\b", text, re.IGNORECASE):
                    rating = candidate
                    break

        target_price = None
        m = re.search(r"[Tt]arget\s+[Pp]rice[:\s]+\$?([\d,]+(?:\.\d+)?)", text)
        if m:
            target_price = m.group(1)

        paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
        reasoning = paragraphs[0] if paragraphs else text[:400].strip()

        result: Dict[str, Any] = {"rating": rating or "N/A", "reasoning": reasoning}
        if target_price:
            result["target_price"] = target_price
        return result

    # ── executive-summary helpers ─────────────────────────────────────────────

    @staticmethod
    def _extract_bullets(text: str, max_bullets: int = 6) -> List[str]:
        """Pull the first `max_bullets` substantive bullet-point lines from
        markdown text."""
        bullets: List[str] = []
        # Metadata lines to skip (bold key: value patterns at the top of files)
        _SKIP_PREFIXES = (
            "**as of",
            "**instrument",
            "**current price",
            "**52-week",
            "**data timestamp",
            "**exchange",
            "**source",
        )
        for raw in text.splitlines():
            stripped = raw.strip()
            if not stripped.startswith(("- ", "* ")):
                continue
            content = stripped[2:].strip()
            if len(content) < 15:
                continue
            if any(content.lower().startswith(p) for p in _SKIP_PREFIXES):
                continue
            bullets.append(content)
            if len(bullets) >= max_bullets:
                break
        return bullets

    @staticmethod
    def _first_paragraph(text: str, max_chars: int = 350) -> str:
        """Return the first non-header, non-blank paragraph of a markdown file."""
        for block in text.split("\n\n"):
            block = block.strip()
            if not block or block.startswith("#") or block.startswith("---"):
                continue
            # Skip pure-metadata blocks (all lines are **Key:** Value)
            lines = block.splitlines()
            if all(ln.strip().startswith("**") for ln in lines if ln.strip()):
                continue
            return block[:max_chars] + ("…" if len(block) > max_chars else "")
        return ""

    def _build_exec_summary(
        self, symbol: str, inv_rec: Dict[str, Any], asset_type: str = "stock"
    ) -> Dict[str, Any]:
        """Build an executive summary from the specialist analysis files.

        Key findings are drawn from the analyst reports (fundamental, risk, sentiment)
        — NOT from the investment recommendation, which has its own dedicated section
        and would otherwise just repeat itself here.
        """
        report_dir = Path(settings.report_output_dir) / symbol.upper()
        key_findings: List[str] = []

        # Pull one leading insight from each specialist report.
        # Order: fundamental → risk → sentiment (most important first).
        section_slugs = (
            [
                ("fundamental_analysis", "Business & Fundamentals"),
                ("risk_analysis", "Risk"),
                ("sentiment_analysis", "Market Sentiment"),
                ("market_analysis", "Market Context"),
                ("industry_analysis", "Industry"),
            ]
            if asset_type != "etf"
            else [
                ("etf_fundamental_analysis", "ETF Profile"),
                ("risk_analysis", "Risk"),
                ("sentiment_analysis", "Market Sentiment"),
            ]
        )

        for slug, label in section_slugs:
            path = report_dir / f"{symbol.upper()}_{slug}.md"
            if not path.exists():
                continue
            try:
                text = path.read_text(encoding="utf-8")
                # First paragraph is preferred — narrative reports open
                # with an analytical
                # summary sentence, while bullets are often product/item enumerations.
                para = self._first_paragraph(text, max_chars=280)
                if para:
                    key_findings.append(f"**{label}:** {para}")
                else:
                    # Fall back to the first substantive bullet if no
                    # good paragraph exists
                    bullets = self._extract_bullets(text, max_bullets=1)
                    if bullets:
                        key_findings.append(f"**{label}:** {bullets[0]}")
            except Exception:
                pass
            if len(key_findings) >= 5:
                break

        return {"key_findings": key_findings} if key_findings else {}

    @staticmethod
    def _rec_json_to_md(data: Dict[str, Any]) -> str:
        """Convert a structured InvestmentRecommendation JSON dict to readable
        markdown."""
        lines = [f"## Investment Recommendation: {data.get('recommendation', 'N/A')}"]
        fields = [
            ("Target Price", data.get("target_price")),
            # Same house rule as the template tile: no basis, no exhibit.
            (
                (
                    "Short-cover Stop"
                    if "SELL" in str(data.get("recommendation", "")).upper()
                    else "Stop Loss"
                ),
                data.get("stop_loss") if data.get("stop_loss_basis") else None,
            ),
            ("Time Horizon", data.get("time_horizon")),
            ("Risk Level", data.get("risk_level")),
            (
                "Confidence",
                (
                    f"{int(float(data['confidence']) * 100)}%"
                    if data.get("confidence") is not None
                    else None
                ),
            ),
        ]
        for label, val in fields:
            if val is not None:
                lines.append(f"- **{label}:** {val}")
        if data.get("reasoning"):
            lines += ["", "### Reasoning", data["reasoning"]]
        for section, key in [
            ("Key Factors", "key_factors"),
            ("Risks", "risks"),
            ("Opportunities", "opportunities"),
        ]:
            items = data.get(key) or []
            if items:
                lines += ["", f"### {section}"]
                lines += [f"- {item}" for item in items]
        return "\n".join(lines)

    def _load_detail_sections(
        self, symbol: str, asset_type: str = "stock"
    ) -> Tuple[List[Tuple[str, str, Any]], List[Tuple[str, Any]]]:
        """Read specialist .md files; return (appendix_sections, consolidated_gaps).

        Each section's own title line is stripped (the template renders the
        header) and its 'Data Sources & Gaps' footer is excised — the gaps are
        consolidated into a single appendix instead of repeating per section.
        """
        try:
            from markupsafe import Markup
        except ImportError:
            from jinja2 import Markup  # type: ignore[no-redef]

        report_dir = Path(settings.report_output_dir) / symbol.upper()
        sections = _ETF_MD_SECTIONS if asset_type == "etf" else _MD_SECTIONS
        result = []
        gaps_acc: List[Tuple[str, Any]] = []
        for slug, title in sections:
            path = report_dir / f"{symbol.upper()}_{slug}.md"
            md_text = ""
            if path.exists():
                try:
                    md_text = path.read_text(encoding="utf-8")
                except Exception as exc:
                    _logger.warning("Could not read %s: %s", path, exc)
            elif slug == "investment_recommendation":
                # Recommendation may exist only as structured JSON (output_pydantic)
                json_path = report_dir / f"{symbol.upper()}_{slug}.json"
                if json_path.exists():
                    try:
                        data = json.loads(json_path.read_text(encoding="utf-8"))
                        md_text = self._rec_json_to_md(data)
                    except Exception as exc:
                        _logger.warning("Could not render %s: %s", json_path, exc)
            if not md_text:
                continue
            md_text = _strip_leading_title(md_text)
            md_text, gaps_md = _split_gaps(md_text)
            if gaps_md:
                # Raw markdown, not HTML: these no longer render into the
                # client report, they are written to the separate run report.
                gaps_acc.append((title, gaps_md))
            result.append((slug, title, Markup(_md_to_html(md_text))))
        return result, gaps_acc

    def _render_html(
        self,
        symbol: str,
        analysis_data: Dict[str, Any],
        timeframe: str,
        asset_type: str = "stock",
    ) -> Dict[str, Any]:
        from jinja2 import Environment
        from markupsafe import Markup

        env = Environment(autoescape=True)
        # Filter: convert a markdown string to safe HTML inline
        env.filters["md"] = lambda t: Markup(_md_to_html(str(t))) if t else Markup("")
        template = env.from_string(_HTML_TEMPLATE)

        # Support both new agent format and legacy flat format
        inv_rec = (
            analysis_data.get("investment_recommendation")
            or analysis_data.get("recommendation")
            or {}
        )
        rating = str(inv_rec.get("rating") or inv_rec.get("recommendation", "")).upper()
        if "BUY" in rating:
            rec_class = "buy"
        elif "SELL" in rating:
            rec_class = "sell"
        else:
            rec_class = "hold"

        # Fall back to parsing the markdown file when the LLM didn't
        # pass structured JSON.
        if not inv_rec and not analysis_data.get("current_run_only"):
            inv_rec = self._extract_rec_from_md(symbol)
            rating = str(inv_rec.get("rating") or "").upper()
            if "BUY" in rating:
                rec_class = "buy"
            elif "SELL" in rating:
                rec_class = "sell"
            else:
                rec_class = "hold"

        # Tiles are stat chips, not prose. The LLM sometimes writes a full
        # rationale into time_horizon ("3 years (revisit quarterly against
        # ...)"), which as a tile is a paragraph squeezed into a one-line
        # box. Keep the duration for the tile; the prose "Ratings apply
        # over a ... horizon" sentence below still prints the full text.
        horizon_full = str(inv_rec.get("time_horizon") or "").strip()
        time_horizon_tile = (
            re.split(r"[;—–(]", horizon_full, maxsplit=1)[0].strip().rstrip(".")
            or horizon_full
        )

        exec_sum = analysis_data.get("executive_summary") or {}
        if not exec_sum:
            exec_sum = self._build_exec_summary(symbol, inv_rec, asset_type)

        detail = analysis_data.get("detailed_analysis") or {}
        supporting = analysis_data.get("supporting_evidence") or {}
        market_snap = (
            supporting.get("market_snapshot") or analysis_data.get("market_data") or {}
        )

        # Charts + branding (all degrade gracefully when data is unavailable)
        from ._svg_charts import (
            _fmt,
            bar_chart_svg,
            line_chart_svg,
            range_bar_svg,
            rating_bar_svg,
        )

        chart_data = _load_chart_data(symbol)
        company = chart_data.get("company") or {}

        # Key statistics strip — deterministic, from collected data
        ks = chart_data.get("key_stats") or {}
        key_stats: List[Tuple[str, str]] = []
        if ks.get("current_price") is not None:
            key_stats.append(("Price", f"${_fmt(ks['current_price'])}"))
        if ks.get("market_cap"):
            key_stats.append(("Market Cap", f"${_fmt(ks['market_cap'])}"))
        if ks.get("pe_ratio"):
            key_stats.append(("P/E (TTM)", _fmt(ks["pe_ratio"])))
        if ks.get("low_52w") and ks.get("high_52w"):
            key_stats.append(
                ("52-Week Range", f"${_fmt(ks['low_52w'])} – ${_fmt(ks['high_52w'])}")
            )
        if ks.get("beta"):
            key_stats.append(("Beta", _fmt(ks["beta"])))

        # Analyst consensus visuals
        analyst = chart_data.get("analyst") or {}
        pt = analyst.get("price_targets") or {}
        target_range_svg = ""
        if pt.get("low") and pt.get("high"):
            markers = [
                (
                    "Current",
                    pt.get("current_price") or ks.get("current_price"),
                    "#1a202c",
                ),
                ("Mean target", pt.get("mean"), "#2b6cb0"),
            ]
            target_range_svg = Markup(
                range_bar_svg(
                    pt["low"],
                    pt["high"],
                    [(m, v, c) for m, v, c in markers if v is not None],
                    title="Analyst Price Targets (12-month)",
                )
            )
        rating_svg = ""
        rc = analyst.get("rating_counts") or {}
        if any(rc.get(k) for k in ("strong_buy", "buy", "hold", "sell", "strong_sell")):
            rating_svg = Markup(rating_bar_svg(rc, title="Analyst Ratings"))
        range_52w_svg = ""
        if ks.get("low_52w") and ks.get("high_52w") and ks.get("current_price"):
            range_52w_svg = Markup(
                range_bar_svg(
                    ks["low_52w"],
                    ks["high_52w"],
                    [("Current", ks["current_price"], "#1a202c")],
                    title="52-Week Range",
                    height=84,
                )
            )

        # Sentiment chips
        ss = chart_data.get("sentiment_snapshot") or {}
        sentiment_chips: List[Tuple[str, str]] = []
        if ss.get("stocktwits_bullish_pct") is not None:
            sentiment_chips.append(
                (
                    "Retail (Stocktwits)",
                    f"{_fmt(ss['stocktwits_bullish_pct'])}% bullish of "
                    f"{ss.get('stocktwits_labeled', 0)} labeled",
                )
            )
        if ss.get("put_call_oi_ratio") is not None:
            pc = ss["put_call_oi_ratio"]
            tone = (
                "bullish tilt"
                if pc < 0.7
                else ("bearish tilt" if pc > 1.0 else "neutral")
            )
            sentiment_chips.append(("Options Put/Call OI", f"{_fmt(pc)} ({tone})"))
        if ss.get("short_pct_of_float") is not None:
            sentiment_chips.append(
                ("Short Interest", f"{_fmt(ss['short_pct_of_float'])}% of float")
            )
        if ss.get("fear_greed_score") is not None:
            # NB: must not be named `rating` — that variable holds the
            # investment recommendation shown in the badge.
            fg_label = (ss.get("fear_greed_rating") or "").replace("_", " ")
            sentiment_chips.append(
                ("Market Mood (CNN)", f"{_fmt(ss['fear_greed_score'])} — {fg_label}")
            )
        if ss.get("watchers"):
            sentiment_chips.append(("Stocktwits Watchers", _fmt(ss["watchers"])))

        # Catalysts strip (next earnings, dividends)
        cat = chart_data.get("catalysts") or {}
        catalysts: List[Tuple[str, str]] = []
        if cat.get("next_earnings_date"):
            val = cat["next_earnings_date"]
            if cat.get("earnings_eps_estimate") is not None:
                val += f" (est. EPS ${_fmt(cat['earnings_eps_estimate'])})"
            catalysts.append(("Next Earnings", val))
        if cat.get("ex_dividend_date"):
            catalysts.append(("Ex-Dividend", cat["ex_dividend_date"]))
        if cat.get("dividend_date"):
            catalysts.append(("Dividend Payment", cat["dividend_date"]))

        # Peer comparison rows (subject company flagged)
        peers = chart_data.get("peers") or []

        # Valuation scenario grid (assumption-disclosed DCF)
        valuation_scenarios = chart_data.get("valuation_scenarios") or []
        current_px = ks.get("current_price")
        for sc in valuation_scenarios:
            iv = sc.get("intrinsic_per_share")
            sc["upside_pct"] = (
                round((iv - current_px) / current_px * 100, 1)
                if iv and current_px
                else None
            )

        # Sentiment trend across runs
        history = chart_data.get("sentiment_history") or []
        trend_points = [
            (h["date"][5:], h["stocktwits_bullish_pct"])
            for h in history
            if h.get("stocktwits_bullish_pct") is not None
        ]
        sentiment_trend_svg = ""
        if len(trend_points) >= 3:
            sentiment_trend_svg = Markup(
                line_chart_svg(
                    trend_points,
                    title="Retail Bullishness Over Time (% bullish, Stocktwits)",
                    height=200,
                    currency="",
                )
            )
        if len(trend_points) >= 2:
            prev_label, prev_val = trend_points[-2]
            _, last_val = trend_points[-1]
            sentiment_chips.append(
                (
                    "Retail Trend",
                    f"{_fmt(last_val)}% bullish "
                    f"(was {_fmt(prev_val)}% on {prev_label})",
                )
            )
        if ss.get("search_momentum_pct") is not None:
            sm = ss["search_momentum_pct"]
            sentiment_chips.append(
                (
                    "Search Interest (Google)",
                    f"{'+' if sm > 0 else ''}{_fmt(sm)}% vs 3-mo avg",
                )
            )

        price_chart_svg = ""
        prices = chart_data.get("price_history") or []
        if len(prices) >= 2:
            price_chart_svg = Markup(
                line_chart_svg(
                    [(p["date"][5:], p["close"]) for p in prices],
                    title=f"{symbol.upper()} — 1-Year Weekly Close",
                )
            )
        revenue_chart_svg = ""
        qrev = chart_data.get("quarterly_revenue_m") or {}
        if qrev:
            items = sorted(qrev.items())[-5:]
            revenue_chart_svg = Markup(
                bar_chart_svg(
                    [k[2:7] for k, _ in items],
                    # Stored in millions; scale to dollars so _fmt picks the
                    # unit ("$94.0B"), rather than "94.0K" + a fixed "M".
                    [v * 1e6 for _, v in items],
                    title="Quarterly Revenue",
                    suffix="",
                )
            )
        sector_chart_svg = ""
        sectors = chart_data.get("sector_weightings_pct") or {}
        if sectors:
            # Zero-weight sectors are rows of empty bars, not information.
            top = sorted(
                ((k, v) for k, v in sectors.items() if v),
                key=lambda kv: kv[1],
                reverse=True,
            )[:10]
            sector_chart_svg = Markup(
                bar_chart_svg(
                    [k.replace("_", " ").title() for k, _ in top],
                    [v for _, v in top],
                    title="Sector Weightings (%)",
                    unit="",
                    suffix="%",
                    horizontal=True,
                    height=max(220, 36 * len(top) + 50),
                )
            )

        # Synthesized narrative = report body; specialist reports become appendices.
        # Visuals are interleaved INTO their matching narrative sections so the
        # document reads as one argument, not a dashboard followed by an essay.
        narrative_md = _load_narrative(symbol)
        narrative_html = Markup(_md_to_html(narrative_md)) if narrative_md else ""

        peers_table = _peers_table_html(peers)
        try:
            identity_line = ReportModel(symbol).valuation_identity_line
        except Exception:
            identity_line = ""
        scenarios_table = _scenarios_table_html(valuation_scenarios, identity_line)
        sensitivity_table = _sensitivity_table_html(
            chart_data.get("dcf_sensitivity") or {},
            (chart_data.get("key_stats") or {}).get("current_price"),
        )

        def _chips_html(chips: List[Tuple[str, str]]) -> str:
            if not chips:
                return ""
            cells = "".join(
                f'<div class="stat"><div class="label">{label}</div>'
                f'<div class="value" style="font-size:0.98em">{value}</div></div>'
                for label, value in chips
            )
            return f'<div class="stat-grid">{cells}</div>'

        visual_groups: Dict[str, Any] = {}
        if price_chart_svg:
            visual_groups["price"] = Markup(
                f'<div class="chart" id="price-chart">{price_chart_svg}</div>'
            )
        if revenue_chart_svg:
            visual_groups["revenue"] = Markup(
                f'<div class="chart" id="revenue-chart">{revenue_chart_svg}</div>'
            )
        if peers_table:
            visual_groups["peers"] = Markup(peers_table)
        consensus_parts = []
        if rating_svg:
            consensus_parts.append(f'<div class="chart">{rating_svg}</div>')
        consensus_parts.append(_chips_html(sentiment_chips))
        if sentiment_trend_svg:
            consensus_parts.append(f'<div class="chart">{sentiment_trend_svg}</div>')
        if any(consensus_parts):
            visual_groups["consensus"] = Markup(
                '<div id="analyst-consensus">' + "".join(consensus_parts) + "</div>"
            )
        valuation_parts = []
        if target_range_svg:
            valuation_parts.append(f'<div class="chart">{target_range_svg}</div>')
        if scenarios_table:
            valuation_parts.append(scenarios_table)
        if sensitivity_table:
            valuation_parts.append(sensitivity_table)
        if valuation_parts:
            visual_groups["valuation"] = Markup("".join(valuation_parts))
        if range_52w_svg:
            visual_groups["range52w"] = Markup(
                f'<div class="chart">{range_52w_svg}</div>'
            )

        narrative_sections, consumed = _build_narrative_sections(
            narrative_md, visual_groups
        )
        # Visual groups not matched to a section render in standalone fallback spots
        unconsumed = {k: v for k, v in visual_groups.items() if k not in consumed}

        meta = analysis_data.get("report_metadata") or {}
        for key in ("exchange", "sector", "industry"):
            meta.setdefault(key, company.get(key))

        # The specialist workpapers are still read — their gaps feed the
        # operator run report — but they are no longer reprinted in the client
        # document. They were ~31 of its ~39 pages, and every topic they
        # covered already appears in the narrative, so the reader met each
        # argument twice: once condensed, once verbatim. One appendix even
        # reprinted the recommendation card, because both rendered the same
        # investment_recommendation.json.
        _, consolidated_gaps = self._load_detail_sections(symbol, asset_type)
        # Provenance and gaps are operator concerns, not client-facing content:
        # they go to a separate run report instead of an appendix in the report.
        _write_run_report(symbol, consolidated_gaps)
        detail_sections: List[Tuple[str, str, Any]] = []

        quant_forensics: List[Tuple[str, str]] = []
        latest_filing_date: Optional[str] = None
        quant_price_date: Optional[str] = None
        if settings.quant_enabled:
            try:
                from ..quant.snapshot import get_symbol_snapshot

                qsnap = get_symbol_snapshot(symbol)
            except Exception:
                qsnap = None
            if qsnap:
                q_for = qsnap.get("forensics") or {}
                if q_for.get("piotroski_f") is not None:
                    quant_forensics.append(
                        ("Piotroski F", f"{int(q_for['piotroski_f'])}/9")
                    )
                if q_for.get("altman_z") is not None:
                    quant_forensics.append(("Altman Z", f"{q_for['altman_z']:.2f}"))
                if q_for.get("beneish_m") is not None:
                    quant_forensics.append(("Beneish M", f"{q_for['beneish_m']:.2f}"))
                q_fresh = qsnap.get("freshness") or {}
                latest_filing_date = q_fresh.get("latest_filing_date")
                quant_price_date = q_fresh.get("price_as_of")

        html = template.render(
            symbol=symbol.upper(),
            generated_at=datetime.now().strftime("%Y-%m-%d %H:%M UTC"),
            # The note is dated by the session its prices belong to, not by
            # when the file was produced. A "Generated 11:29 UTC" masthead
            # reads as machine output and, worse, implies the figures are
            # live when they are a settled close.
            price_as_of=(
                f"{(snap.get('price_basis') or 'close').lower()} "
                f"{str(snap['price_date'])[:10]}"
                if (snap := (chart_data.get("snapshot") or {})).get("price_date")
                else quant_price_date
            ),
            latest_filing_date=latest_filing_date,
            quant_forensics=quant_forensics,
            timeframe=timeframe,
            asset_type=asset_type,
            company_name=company.get("name"),
            logo_url=_logo_url(company),
            price_chart_svg=price_chart_svg,
            revenue_chart_svg=revenue_chart_svg,
            sector_chart_svg=sector_chart_svg,
            key_stats=key_stats,
            target_range_svg=target_range_svg,
            rating_svg=rating_svg,
            range_52w_svg=range_52w_svg,
            sentiment_chips=sentiment_chips,
            catalysts=catalysts,
            peers=peers,
            valuation_scenarios=valuation_scenarios,
            sentiment_trend_svg=sentiment_trend_svg,
            narrative_html=narrative_html,
            narrative_sections=narrative_sections,
            standalone=unconsumed,
            meta=meta,
            exec_sum=exec_sum,
            inv_rec=inv_rec,
            time_horizon_tile=time_horizon_tile,
            rating=rating or "N/A",
            rec_class=rec_class,
            market_snap=market_snap,
            technical=detail.get("technical_analysis") or {},
            fundamental=detail.get("fundamental_analysis") or {},
            etf_profile=analysis_data.get("etf_profile")
            or chart_data.get("etf_profile")
            or {},
            risk=detail.get("risk_assessment") or {},
            sentiment=detail.get("sentiment_analysis") or {},
            market_ctx=detail.get("market_context") or {},
            industry=detail.get("industry_context") or {},
            competitive=detail.get("competitive_analysis") or {},
            supporting=supporting,
            appendices=analysis_data.get("appendices") or {},
            detail_sections=detail_sections,
            # The appendix states the method where a reader checks methods; the
            # scenario grid itself is already in the valuation section. Markup:
            # the env autoescapes, so a plain str would print its tags as text.
            valuation_method=Markup(
                _valuation_method_html(valuation_scenarios, identity_line)
            ),
            disclaimer=(
                settings.report_disclaimer
                or "This report was produced by automated analysis of public "
                "data sources. It is information, not investment advice, and "
                "no recommendation is made as to the suitability of any "
                "security for any particular investor. Figures are as stated "
                "above and may have moved since."
            ),
        )

        path = self._output_path(symbol, "html")
        path.write_text(html, encoding="utf-8")

        return {
            "status": "success",
            "symbol": symbol.upper(),
            "report_path": str(path),
            "format": "html",
        }

    def _render_json(
        self, symbol: str, analysis_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        path = self._output_path(symbol, "json")
        path.write_text(
            json.dumps(analysis_data, indent=2, default=str), encoding="utf-8"
        )
        return {
            "status": "success",
            "symbol": symbol.upper(),
            "report_path": str(path),
            "format": "json",
        }

    def _output_path(self, symbol: str, ext: str) -> Path:
        """One canonical report file per symbol, overwritten on each render.

        A timestamped filename here caused two problems: report folders filled
        up across runs, and the report-generator agent could loop on the tool
        because every call returned a different path (defeating CrewAI's
        repeated-call detection). The generation time is shown inside the
        report itself.
        """
        symbol = normalize_symbol(symbol)
        output_dir = Path(settings.report_output_dir) / symbol / "html"
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir / f"{symbol}_report.{ext}"
