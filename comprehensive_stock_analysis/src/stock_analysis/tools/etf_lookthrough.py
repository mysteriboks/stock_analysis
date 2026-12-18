"""Pure ETF look-through exposure & pairwise overlap math (zero DB/HTTP I/O).

Unpacks ETF positions into underlying equity weights using SEC Form N-PORT /
ETF profile constituent disclosures and merges them with direct stock holdings
to surface hidden single-stock concentration, sector/country look-through, and
ETF overlap matrices.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Optional

from .report_model import normalize_etf_holdings

_EPS = 1e-9


def _enrich_raw_metadata(
    raw_holdings: Any,
) -> tuple[Dict[str, str], Dict[str, str]]:
    """Extract best-effort sector and country maps keyed by uppercase symbol."""
    sectors: Dict[str, str] = {}
    countries: Dict[str, str] = {}
    if not isinstance(raw_holdings, list):
        return sectors, countries
    for item in raw_holdings:
        if not isinstance(item, dict):
            continue
        sym = str(item.get("Symbol") or item.get("symbol") or "").strip().upper()
        if not sym:
            continue
        sec = str(item.get("sector") or item.get("Sector") or "").strip()
        cty = str(item.get("country") or item.get("Country") or "").strip()
        if sec and sym not in sectors:
            sectors[sym] = sec
        if cty and sym not in countries:
            countries[sym] = cty
    return sectors, countries


def _etf_weight_map(raw_holdings: Any) -> Dict[str, float]:
    """Return {SYMBOL: weight_pct} aggregated per symbol for an ETF."""
    weights: Dict[str, float] = defaultdict(float)
    for row in normalize_etf_holdings(raw_holdings):
        wp = row.get("weight_pct")
        if wp is None or wp <= 0:
            continue
        sym = str(row.get("symbol") or "").strip().upper()
        if not sym:
            sym = str(row.get("name") or "OTHER").strip()[:24].upper()
        weights[sym] += float(wp)
    return dict(weights)


def compute_etf_overlap_matrix(
    etf_holdings_map: Dict[str, List[Dict[str, Any]]],
) -> Dict[str, Any]:
    """Compute pairwise holding overlap across a map of {ETF: holdings_list}.

    Overlap between ETF A and ETF B is ``sum(min(w_A[s], w_B[s]))`` (in weight %)
    over all shared underlying symbols.
    """
    etfs = sorted(k.upper() for k, v in etf_holdings_map.items() if v)
    weight_maps = {
        sym: _etf_weight_map(etf_holdings_map[sym])
        for sym in etfs
        if etf_holdings_map.get(sym)
    }
    etfs = [sym for sym in etfs if weight_maps.get(sym)]

    pairs: List[Dict[str, Any]] = []
    for i, a in enumerate(etfs):
        wa = weight_maps[a]
        for b in etfs[i + 1 :]:
            wb = weight_maps[b]
            shared = [s for s in wa if s in wb]
            scored = [
                (s, min(wa[s], wb[s])) for s in shared if not s.startswith("OTHER")
            ]
            scored.sort(key=lambda pair: pair[1], reverse=True)
            overlap_pct = round(sum(val for _, val in scored), 2)
            pairs.append(
                {
                    "a": a,
                    "b": b,
                    "overlap_pct": overlap_pct,
                    "shared_count": len(scored),
                    "top_shared": [sym for sym, _ in scored[:5]],
                }
            )
    pairs.sort(key=lambda p: p["overlap_pct"], reverse=True)
    return {"etfs": etfs, "pairs": pairs}


def compute_lookthrough_exposure(
    positions: List[Dict[str, Any]],
    etf_holdings_map: Dict[str, List[Dict[str, Any]]],
    *,
    concentration_threshold_pct: float = 10.0,
    etf_sources: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Compute true single-stock look-through weights across stocks and ETFs.

    Pure function (no I/O). ``positions`` is a list of dicts containing at least
    ``symbol`` and ``market_value`` (plus optional ``name``, ``sector``,
    ``country``). ``etf_holdings_map`` maps ETF ticker -> raw holding dicts.
    """
    clean_positions = [
        p for p in positions if float(p.get("market_value") or 0.0) > _EPS
    ]
    total_mv = sum(float(p["market_value"]) for p in clean_positions)
    if total_mv <= _EPS:
        return {
            "total_market_value": 0.0,
            "etf_positions": [],
            "constituents": [],
            "effective_holdings_count": 0,
            "concentration_threshold_pct": float(concentration_threshold_pct),
            "concentration_warnings": [],
            "sector_breakdown": [],
            "country_breakdown": [],
            "overlap_matrix": {"etfs": [], "pairs": []},
        }

    norm_holdings_map: Dict[str, List[Dict[str, Any]]] = {}
    meta_sectors: Dict[str, str] = {}
    meta_countries: Dict[str, str] = {}
    for etf_sym, raw_list in etf_holdings_map.items():
        up = str(etf_sym).strip().upper()
        if not raw_list:
            continue
        sec_m, cty_m = _enrich_raw_metadata(raw_list)
        meta_sectors.update({k: v for k, v in sec_m.items() if k not in meta_sectors})
        meta_countries.update(
            {k: v for k, v in cty_m.items() if k not in meta_countries}
        )
        norm_holdings_map[up] = normalize_etf_holdings(raw_list)

    direct_pct: Dict[str, float] = defaultdict(float)
    indirect_pct: Dict[str, float] = defaultdict(float)
    sources_map: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    names_map: Dict[str, str] = {}
    etf_positions_out: List[Dict[str, Any]] = []
    held_etf_holdings: Dict[str, List[Dict[str, Any]]] = {}

    for pos in clean_positions:
        sym = str(pos["symbol"]).strip().upper()
        mv = float(pos["market_value"])
        port_wt = (mv / total_mv) * 100.0
        if pos.get("name"):
            names_map.setdefault(sym, str(pos["name"]))
        if pos.get("sector"):
            meta_sectors.setdefault(sym, str(pos["sector"]))
        if pos.get("country"):
            meta_countries.setdefault(sym, str(pos["country"]))

        etf_rows = norm_holdings_map.get(sym)
        if etf_rows:
            held_etf_holdings[sym] = etf_rows
            covered = 0.0
            for row in etf_rows:
                wp = row.get("weight_pct")
                if wp is None or wp <= 0:
                    continue
                covered += float(wp)
                c_sym = str(row.get("symbol") or "").strip().upper()
                c_name = str(row.get("name") or "").strip()
                target_key = c_sym if c_sym else "OTHER / UNMAPPED"
                if c_name and target_key != "OTHER / UNMAPPED":
                    names_map.setdefault(target_key, c_name)
                contrib = port_wt * (float(wp) / 100.0)
                indirect_pct[target_key] += contrib
                sources_map[target_key][sym] += contrib
            # Any residual undisclosed ETF weight remains attributable as unmapped
            residual_pct = max(0.0, 100.0 - covered)
            if residual_pct > 0.05:
                resid = port_wt * (residual_pct / 100.0)
                indirect_pct[f"{sym} (Unmapped)"] += resid
                sources_map[f"{sym} (Unmapped)"][sym] += resid
            etf_positions_out.append(
                {
                    "symbol": sym,
                    "portfolio_weight_pct": round(port_wt, 2),
                    "holdings_count": len(etf_rows),
                    "coverage_pct": round(min(100.0, covered), 2),
                    "source": (etf_sources or {}).get(sym, "etf_profile"),
                }
            )
        else:
            direct_pct[sym] += port_wt

    all_syms = set(direct_pct.keys()) | set(indirect_pct.keys())
    constituents: List[Dict[str, Any]] = []
    sector_totals: Dict[str, float] = defaultdict(float)
    country_totals: Dict[str, float] = defaultdict(float)
    warnings: List[Dict[str, Any]] = []
    threshold = float(concentration_threshold_pct)

    for sym in all_syms:
        d_wt = direct_pct.get(sym, 0.0)
        i_wt = indirect_pct.get(sym, 0.0)
        tot = d_wt + i_wt
        if tot <= 0.005:
            continue
        sec = meta_sectors.get(sym, "Unclassified")
        cty = meta_countries.get(sym, "Unclassified")
        sector_totals[sec] += tot
        country_totals[cty] += tot
        is_unmapped = sym.startswith("OTHER") or sym.endswith("(Unmapped)")
        over = (not is_unmapped) and tot >= threshold - 1e-6
        src_list = [
            {"etf": etf, "contribution_pct": round(val, 2)}
            for etf, val in sorted(
                sources_map.get(sym, {}).items(),
                key=lambda kv: kv[1],
                reverse=True,
            )
        ]
        item = {
            "symbol": sym,
            "name": names_map.get(sym, sym),
            "direct_pct": round(d_wt, 2),
            "indirect_pct": round(i_wt, 2),
            "total_pct": round(tot, 2),
            "sources": src_list,
            "sector": sec,
            "country": cty,
            "over_limit": over,
        }
        constituents.append(item)
        if over:
            warnings.append(
                {
                    "symbol": sym,
                    "name": item["name"],
                    "total_pct": item["total_pct"],
                    "threshold_pct": threshold,
                }
            )

    constituents.sort(key=lambda c: c["total_pct"], reverse=True)
    warnings.sort(key=lambda w: w["total_pct"], reverse=True)
    etf_positions_out.sort(key=lambda e: e["portfolio_weight_pct"], reverse=True)

    sector_breakdown = [
        {"sector": sec, "weight_pct": round(wt, 2)}
        for sec, wt in sorted(sector_totals.items(), key=lambda kv: kv[1], reverse=True)
    ]
    country_breakdown = [
        {"country": cty, "weight_pct": round(wt, 2)}
        for cty, wt in sorted(
            country_totals.items(), key=lambda kv: kv[1], reverse=True
        )
    ]

    effective_count = sum(
        1
        for c in constituents
        if not c["symbol"].startswith("OTHER")
        and not c["symbol"].endswith("(Unmapped)")
    )

    return {
        "total_market_value": round(total_mv, 2),
        "etf_positions": etf_positions_out,
        "constituents": constituents,
        "effective_holdings_count": effective_count,
        "concentration_threshold_pct": threshold,
        "concentration_warnings": warnings,
        "sector_breakdown": sector_breakdown,
        "country_breakdown": country_breakdown,
        "overlap_matrix": compute_etf_overlap_matrix(held_etf_holdings),
    }
