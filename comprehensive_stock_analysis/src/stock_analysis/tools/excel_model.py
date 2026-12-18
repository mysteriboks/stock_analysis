"""Live-formula Excel (.xlsx) valuation & 3-year model exporter."""

from __future__ import annotations

import io
from typing import Any, List, Optional

from ..config.settings import settings
from .report_model import ReportModel, _num, normalize_etf_holdings


def _style_header(ws: Any, row: int, cols: int) -> None:
    from openpyxl.styles import Font, PatternFill

    fill = PatternFill("solid", fgColor="1E293B")
    font = Font(bold=True, color="FFFFFF", size=10)
    for col in range(1, cols + 1):
        cell = ws.cell(row=row, column=col)
        cell.fill = fill
        cell.font = font


def _autofit(ws: Any, max_w: int = 38) -> None:
    for col in ws.columns:
        length = 0
        col_letter = col[0].column_letter
        for cell in col:
            val = "" if cell.value is None else str(cell.value)
            if val.startswith("="):
                val = "123456.78%"
            length = max(length, len(val))
        ws.column_dimensions[col_letter].width = min(max_w, max(11, length + 3))


def build_excel_workbook_bytes(
    symbol: str,
    model: Optional[ReportModel] = None,
) -> bytes:
    """Generate a live-formula multi-tab .xlsx workbook for ``symbol``."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    m = model or ReportModel(symbol)
    ks = m.chart.get("key_stats") or {}
    wb = Workbook()

    title_font = Font(bold=True, size=14, color="0F172A")
    sec_font = Font(bold=True, size=11, color="0F172A")
    input_font = Font(color="1D4ED8")  # blue = editable model assumption
    bold_font = Font(bold=True)
    note_font = Font(italic=True, size=9, color="475569")

    # ── Sheet 1: Summary ────────────────────────────────────────────────────
    ws_sum = wb.active
    ws_sum.title = "Summary"
    ws_sum["A1"] = f"EquityLens Model — {m.name} ({m.symbol})"
    ws_sum["A1"].font = title_font
    ws_sum["A2"] = m.subtitle or m.symbol
    ws_sum["A2"].font = note_font

    sum_rows: List[tuple[str, Any, str]] = [
        ("Price As-Of", m.price_label or m.as_of or "N/A", "@"),
        ("AI Rating", (m.rating or "N/A").upper(), "@"),
        ("Current Price", m.price, "$#,##0.00"),
        ("Target Price", m.target, "$#,##0.00"),
        (
            "Implied Upside %",
            '=IF(AND(ISNUMBER(B6),ISNUMBER(B7),B6>0),(B7-B6)/B6,"")',
            "0.0%",
        ),
        ("Market Cap ($)", m.market_cap, "$#,##0"),
        ("Diluted Shares (M)", m.shares_m, "#,##0.0"),
        ("Trailing P/E", _num(ks.get("pe_ratio")), "0.00"),
        ("EV / EBITDA", _num(ks.get("ev_to_ebitda")), "0.00"),
        ("Beta", _num(ks.get("beta")), "0.00"),
    ]
    ws_sum["A3"] = "Metric"
    ws_sum["B3"] = "Value"
    _style_header(ws_sum, 3, 2)
    for idx, (label, val, num_fmt) in enumerate(sum_rows, start=4):
        ws_sum.cell(row=idx, column=1, value=label)
        c = ws_sum.cell(row=idx, column=2, value=val)
        c.number_format = num_fmt

    disclaimer = (
        settings.report_disclaimer
        or "Research and analytical model only — not investment, legal, or tax advice."
    )
    ws_sum.cell(row=16, column=1, value=disclaimer).font = note_font
    _autofit(ws_sum)

    # ── Sheet 2: DCF Model (Live Excel Formulas) ────────────────────────────
    ws_dcf = wb.create_sheet("DCF Model")
    ws_dcf["A1"] = f"{m.symbol} — 5-Year DCF Valuation Model (Live Formulas)"
    ws_dcf["A1"].font = title_font
    ws_dcf["A2"] = (
        "Blue cells are editable assumptions. Projections & sensitivity compute live."
    )
    ws_dcf["A2"].font = note_font

    dcf_data = m.chart.get("dcf") or {}
    fv = m.chart.get("forecast_valuation") or {}
    hist_fin = m.chart.get("financials_summary") or {}

    base_rev_raw = (
        _num(dcf_data.get("base_revenue"))
        or _num(fv.get("base_revenue"))
        or _num(hist_fin.get("revenue"))
        or _num(ks.get("total_revenue"))
    )
    base_rev_m = (
        round(base_rev_raw / 1e6, 2)
        if base_rev_raw and base_rev_raw > 1e5
        else (base_rev_raw or 10000.0)
    )
    rev_growth = _num(dcf_data.get("revenue_growth")) or 0.08
    if abs(rev_growth) > 1.0:
        rev_growth /= 100.0
    ebit_margin = (
        _num(dcf_data.get("ebit_margin")) or _num(ks.get("operating_margins")) or 0.20
    )
    if abs(ebit_margin) > 1.0:
        ebit_margin /= 100.0
    tax_rate = _num(dcf_data.get("tax_rate")) or 0.21
    da_pct = _num(dcf_data.get("da_pct_rev")) or 0.04
    capex_pct = _num(dcf_data.get("capex_pct_rev")) or 0.05
    nwc_pct = _num(dcf_data.get("nwc_pct_rev")) or 0.01
    wacc = _num(dcf_data.get("wacc")) or 0.095
    if abs(wacc) > 1.0:
        wacc /= 100.0
    term_g = _num(dcf_data.get("terminal_growth")) or 0.025
    if abs(term_g) > 1.0:
        term_g /= 100.0
    net_debt_raw = _num(dcf_data.get("net_debt")) or (
        (_num(ks.get("total_debt")) or 0.0) - (_num(ks.get("total_cash")) or 0.0)
    )
    net_debt_m = (
        round(net_debt_raw / 1e6, 2) if abs(net_debt_raw) > 1e5 else net_debt_raw
    )
    shares_m = m.shares_m or (
        round((m.market_cap / m.price) / 1e6, 2) if m.market_cap and m.price else 1000.0
    )

    ws_dcf["A4"] = "Model Assumptions ($ in Millions)"
    ws_dcf["A4"].font = sec_font
    assumptions = [
        ("Base Revenue ($M)", base_rev_m, "$#,##0.0"),  # B5
        ("Revenue Growth Rate", rev_growth, "0.0%"),  # B6
        ("EBIT Margin", ebit_margin, "0.0%"),  # B7
        ("Effective Tax Rate", tax_rate, "0.0%"),  # B8
        ("D&A (% of Revenue)", da_pct, "0.0%"),  # B9
        ("CapEx (% of Revenue)", capex_pct, "0.0%"),  # B10
        ("Change in NWC (% of Rev)", nwc_pct, "0.0%"),  # B11
        ("Discount Rate (WACC)", wacc, "0.00%"),  # B12
        ("Terminal Growth Rate", term_g, "0.00%"),  # B13
        ("Net Debt ($M)", net_debt_m, "$#,##0.0"),  # B14
        ("Diluted Shares (M)", shares_m, "#,##0.0"),  # B15
    ]
    for row_idx, (lbl, val, fmt) in enumerate(assumptions, start=5):
        ws_dcf.cell(row=row_idx, column=1, value=lbl)
        c = ws_dcf.cell(row=row_idx, column=2, value=val)
        c.font = input_font
        c.number_format = fmt

    # 5-year FCF projection block (rows 17..25, columns B..F for Year 1..5)
    ws_dcf["A17"] = "Line Item ($M)"
    for yr in range(1, 6):
        ws_dcf.cell(row=17, column=yr + 1, value=f"Year {yr}")
    _style_header(ws_dcf, 17, 6)

    proj_labels = [
        "Revenue",
        "EBIT",
        "Less: Taxes",
        "Plus: D&A",
        "Less: CapEx",
        "Less: Change in NWC",
        "Unlevered Free Cash Flow",
        "Discount Factor",
        "PV of Cash Flow",
    ]
    for offset, lbl in enumerate(proj_labels):
        cell = ws_dcf.cell(row=18 + offset, column=1, value=lbl)
        if lbl in ("Unlevered Free Cash Flow", "PV of Cash Flow"):
            cell.font = bold_font

    cols = ["B", "C", "D", "E", "F"]
    for idx, col in enumerate(cols):
        cnum = idx + 2
        prev_col = cols[idx - 1] if idx > 0 else None
        rev_formula = "=$B$5*(1+$B$6)" if idx == 0 else f"={prev_col}18*(1+$B$6)"
        ws_dcf.cell(row=18, column=cnum, value=rev_formula).number_format = "$#,##0.0"
        ws_dcf.cell(row=19, column=cnum, value=f"={col}18*$B$7").number_format = (
            "$#,##0.0"
        )
        ws_dcf.cell(row=20, column=cnum, value=f"=-{col}19*$B$8").number_format = (
            "$#,##0.0"
        )
        ws_dcf.cell(row=21, column=cnum, value=f"={col}18*$B$9").number_format = (
            "$#,##0.0"
        )
        ws_dcf.cell(row=22, column=cnum, value=f"=-{col}18*$B$10").number_format = (
            "$#,##0.0"
        )
        ws_dcf.cell(row=23, column=cnum, value=f"=-{col}18*$B$11").number_format = (
            "$#,##0.0"
        )
        fcf_cell = ws_dcf.cell(row=24, column=cnum, value=f"=SUM({col}19:{col}23)")
        fcf_cell.number_format = "$#,##0.0"
        fcf_cell.font = bold_font
        ws_dcf.cell(
            row=25, column=cnum, value=f"=1/((1+$B$12)^{idx + 1})"
        ).number_format = "0.0000"
        pv_cell = ws_dcf.cell(row=26, column=cnum, value=f"={col}24*{col}25")
        pv_cell.number_format = "$#,##0.0"
        pv_cell.font = bold_font

    # Valuation Bridge (rows 28..34)
    ws_dcf["A28"] = "DCF Valuation Bridge"
    ws_dcf["A28"].font = sec_font
    bridge = [
        ("Sum of PV of 5Y Cash Flows ($M)", "=SUM(B26:F26)", "$#,##0.0"),  # B29
        (
            "Terminal Value ($M)",
            "=IF($B$12>$B$13,F24*(1+$B$13)/($B$12-$B$13),0)",
            "$#,##0.0",
        ),  # B30
        ("PV of Terminal Value ($M)", "=B30*F25", "$#,##0.0"),  # B31
        ("Enterprise Value ($M)", "=B29+B31", "$#,##0.0"),  # B32
        ("Implied Equity Value ($M)", "=B32-$B$14", "$#,##0.0"),  # B33
        ("Implied Value per Share ($)", "=IF($B$15>0,B33/$B$15,0)", "$#,##0.00"),  # B34
        ("Current Share Price ($)", "=Summary!B6", "$#,##0.00"),  # B35
        (
            "DCF Upside / (Downside) %",
            '=IF(AND(ISNUMBER(B35),B35>0),(B34-B35)/B35,"")',
            "0.0%",
        ),  # B36
    ]
    for r_idx, (lbl, formula, fmt) in enumerate(bridge, start=29):
        lc = ws_dcf.cell(row=r_idx, column=1, value=lbl)
        vc = ws_dcf.cell(row=r_idx, column=2, value=formula)
        vc.number_format = fmt
        if r_idx in (32, 33, 34, 36):
            lc.font = bold_font
            vc.font = bold_font

    # 5x5 WACC x Terminal Growth Sensitivity Grid (rows 38..43)
    ws_dcf["A38"] = "Sensitivity: Implied Share Price (WACC vs Terminal Growth)"
    ws_dcf["A38"].font = sec_font
    ws_dcf.cell(row=39, column=1, value="WACC \\ Term. g")
    for g_off, col_idx in zip((-0.01, -0.005, 0.0, 0.005, 0.01), range(2, 7)):
        c = ws_dcf.cell(row=39, column=col_idx, value=f"=$B$13+{g_off:.3f}")
        c.number_format = "0.00%"
    _style_header(ws_dcf, 39, 6)

    for w_off, r_idx in zip((-0.02, -0.01, 0.0, 0.01, 0.02), range(40, 45)):
        wc = ws_dcf.cell(row=r_idx, column=1, value=f"=$B$12+{w_off:.3f}")
        wc.number_format = "0.00%"
        wc.font = bold_font
        for col_idx in range(2, 7):
            col_l = chr(ord("A") + col_idx - 1)
            # Live PV(NPV + TV - NetDebt) / Shares at cell (row wacc, col tg)
            pv_sum = (
                f"NPV($A{r_idx},$B$24:$F$24)"
                f"+IF($A{r_idx}>{col_l}$39,"
                f"$F$24*(1+{col_l}$39)/($A{r_idx}-{col_l}$39)/((1+$A{r_idx})^5),0)"
            )
            f_str = f"=IF($B$15>0,({pv_sum}-$B$14)/$B$15,0)"
            cell = ws_dcf.cell(row=r_idx, column=col_idx, value=f_str)
            cell.number_format = "$#,##0.00"
    _autofit(ws_dcf)

    # ── Sheet 3: 3Y Forecast & Comps ────────────────────────────────────────
    ws_fc = wb.create_sheet("3Y Forecast & Comps")
    ws_fc["A1"] = f"{m.symbol} — 3-Year Scenarios & Peer Comps"
    ws_fc["A1"].font = title_font

    ws_fc["A3"] = "Scenario"
    ws_fc["B3"] = "Intrinsic Value / Share"
    ws_fc["C3"] = "vs Current Price"
    ws_fc["D3"] = "Key Driver"
    _style_header(ws_fc, 3, 4)
    row_ptr = 4
    for sc in m.scenarios:
        ws_fc.cell(
            row=row_ptr, column=1, value=str(sc.get("name") or sc.get("case") or "Base")
        )
        iv = ws_fc.cell(
            row=row_ptr, column=2, value=_num(sc.get("intrinsic_per_share"))
        )
        iv.number_format = "$#,##0.00"
        up_formula = (
            f"=IF(AND(ISNUMBER(B{row_ptr}),ISNUMBER(Summary!$B$6),"
            f'Summary!$B$6>0),(B{row_ptr}-Summary!$B$6)/Summary!$B$6,"")'
        )
        up = ws_fc.cell(row=row_ptr, column=3, value=up_formula)
        up.number_format = "0.0%"
        ws_fc.cell(
            row=row_ptr,
            column=4,
            value=str(sc.get("assumptions") or sc.get("notes") or ""),
        )
        row_ptr += 1

    peers_start = row_ptr + 2
    ws_fc.cell(row=peers_start, column=1, value="Peer Symbol")
    ws_fc.cell(row=peers_start, column=2, value="Company")
    ws_fc.cell(row=peers_start, column=3, value="P/E")
    ws_fc.cell(row=peers_start, column=4, value="EV / EBITDA")
    ws_fc.cell(row=peers_start, column=5, value="Market Cap ($B)")
    _style_header(ws_fc, peers_start, 5)
    peers = m.chart.get("peers") or []
    p_first = peers_start + 1
    p_row = p_first
    for p in peers[:12]:
        if not isinstance(p, dict):
            continue
        ws_fc.cell(row=p_row, column=1, value=str(p.get("symbol") or ""))
        ws_fc.cell(row=p_row, column=2, value=str(p.get("name") or ""))
        c_pe = ws_fc.cell(row=p_row, column=3, value=_num(p.get("pe_ratio")))
        c_pe.number_format = "0.0x"
        c_ev = ws_fc.cell(row=p_row, column=4, value=_num(p.get("ev_to_ebitda")))
        c_ev.number_format = "0.0x"
        mc_b = _num(p.get("market_cap"))
        c_mc = ws_fc.cell(
            row=p_row,
            column=5,
            value=round(mc_b / 1e9, 2) if mc_b and mc_b > 1e5 else mc_b,
        )
        c_mc.number_format = "$#,##0.0"
        p_row += 1
    if p_row > p_first:
        p_last = p_row - 1
        ws_fc.cell(row=p_row, column=1, value="Peer Average").font = bold_font
        ws_fc.cell(
            row=p_row, column=3, value=f'=IFERROR(AVERAGE(C{p_first}:C{p_last}),"")'
        ).number_format = "0.0x"
        ws_fc.cell(
            row=p_row, column=4, value=f'=IFERROR(AVERAGE(D{p_first}:D{p_last}),"")'
        ).number_format = "0.0x"
        ws_fc.cell(row=p_row + 1, column=1, value="Peer Median").font = bold_font
        ws_fc.cell(
            row=p_row + 1, column=3, value=f'=IFERROR(MEDIAN(C{p_first}:C{p_last}),"")'
        ).number_format = "0.0x"
        ws_fc.cell(
            row=p_row + 1, column=4, value=f'=IFERROR(MEDIAN(D{p_first}:D{p_last}),"")'
        ).number_format = "0.0x"
    _autofit(ws_fc)

    # ── Sheet 4: ETF Holdings (if ETF) ──────────────────────────────────────
    prof = m.chart.get("etf_profile") or {}
    holdings = normalize_etf_holdings(prof.get("holdings") or prof.get("top_holdings"))
    if holdings:
        ws_h = wb.create_sheet("Holdings")
        ws_h["A1"] = f"{m.symbol} — Full Holdings Schedule"
        ws_h["A1"].font = title_font
        ws_h["A3"] = "Symbol"
        ws_h["B3"] = "Name"
        ws_h["C3"] = "Weight %"
        ws_h["D3"] = "Market Value ($)"
        ws_h["E3"] = "Asset Category"
        _style_header(ws_h, 3, 5)
        for idx, h in enumerate(holdings, start=4):
            ws_h.cell(row=idx, column=1, value=h.get("symbol") or "—")
            ws_h.cell(row=idx, column=2, value=h.get("name") or "")
            wc = ws_h.cell(
                row=idx,
                column=3,
                value=(
                    (h["weight_pct"] / 100.0)
                    if h.get("weight_pct") is not None
                    else None
                ),
            )
            wc.number_format = "0.00%"
            vc = ws_h.cell(row=idx, column=4, value=h.get("value_usd"))
            vc.number_format = "$#,##0"
            ws_h.cell(row=idx, column=5, value=h.get("asset_category") or "")
        tot_r = 4 + len(holdings)
        ws_h.cell(row=tot_r, column=1, value="Total Disclosed").font = bold_font
        ws_h.cell(row=tot_r, column=3, value=f"=SUM(C4:C{tot_r - 1})").number_format = (
            "0.00%"
        )
        ws_h.cell(row=tot_r, column=4, value=f"=SUM(D4:D{tot_r - 1})").number_format = (
            "$#,##0"
        )
        _autofit(ws_h)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
