// Pure vanilla-JS Squarified Universe Treemap rendered on DPR-scaled <canvas>.
// Stock Meadow-inspired visual exploration: group by Sector or Market-Cap Tier,
// size by Market Cap / Equal / Score, color by Composite Score or 6M Momentum,
// click group header to zoom, hover for details, click stock tile to audit/jump.
import { el, fmtMoney, fmtNum, theme } from "./util.js";
import { sicToSector } from "./ui.js";

function lerp(a, b, t) {
  return a + (b - a) * t;
}

function rgbStr(r, g, b, alpha = 1) {
  return `rgba(${Math.round(r)}, ${Math.round(g)}, ${Math.round(b)}, ${alpha})`;
}

// Diverging palette: red (#dc2626) -> amber (#d97706) -> teal/emerald (#16a34a)
function scoreToColor(val, mode = "composite_score") {
  let norm = 0.5;
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return "rgba(100, 116, 139, 0.35)";
  }
  const n = Number(val);
  if (mode === "return_6m") {
    // Map -30% .. +40% -> 0 .. 1
    norm = Math.max(0, Math.min(1, (n + 0.30) / 0.70));
  } else {
    norm = Math.max(0, Math.min(1, n / 100));
  }
  if (norm < 0.5) {
    const t = norm * 2;
    return rgbStr(lerp(185, 217, t), lerp(28, 119, t), lerp(28, 6, t), 0.88);
  }
  const t = (norm - 0.5) * 2;
  return rgbStr(lerp(202, 21, t), lerp(138, 128, t), lerp(4, 61, t), 0.90);
}

function mcapTier(mcap) {
  const v = Number(mcap || 0);
  if (v >= 200e9) return "Mega Cap (≥$200B)";
  if (v >= 10e9) return "Large Cap ($10B–$200B)";
  if (v >= 2e9) return "Mid Cap ($2B–$10B)";
  return "Small / Other (<$2B)";
}

// Standard Bruls squarify algorithm over [x, y, w, h]
function squarify(items, x, y, w, h) {
  if (!items.length || w <= 1 || h <= 1) return [];
  const total = items.reduce((s, it) => s + it._weight, 0);
  if (total <= 0) return [];

  const areaTotal = w * h;
  const scaled = items
    .map((it) => ({ ...it, _area: (it._weight / total) * areaTotal }))
    .sort((a, b) => b._area - a._area);

  const rects = [];

  function layoutRow(row, rx, ry, rw, rh, vertical) {
    const sum = row.reduce((s, it) => s + it._area, 0);
    if (sum <= 0) return;
    if (vertical) {
      const stripW = sum / rh;
      let cy = ry;
      for (const it of row) {
        const th = it._area / stripW;
        rects.push({ item: it, x: rx, y: cy, w: stripW, h: th });
        cy += th;
      }
    } else {
      const stripH = sum / rw;
      let cx = rx;
      for (const it of row) {
        const tw = it._area / stripH;
        rects.push({ item: it, x: cx, y: ry, w: tw, h: stripH });
        cx += tw;
      }
    }
  }

  function worstAspect(row, side) {
    if (!row.length || side <= 0) return Infinity;
    const sum = row.reduce((s, it) => s + it._area, 0);
    let maxA = 0;
    let minA = Infinity;
    for (const it of row) {
      if (it._area > maxA) maxA = it._area;
      if (it._area < minA) minA = it._area;
    }
    const s2 = sum * sum;
    const side2 = side * side;
    return Math.max((side2 * maxA) / s2, s2 / (side2 * Math.max(minA, 1e-9)));
  }

  let cx = x;
  let cy = y;
  let cw = w;
  let ch = h;
  let remaining = [...scaled];
  let row = [];

  while (remaining.length) {
    const side = Math.min(cw, ch);
    const next = remaining[0];
    const nextRow = [...row, next];
    if (!row.length || worstAspect(nextRow, side) <= worstAspect(row, side)) {
      row = nextRow;
      remaining.shift();
    } else {
      const vertical = cw >= ch;
      const sum = row.reduce((s, it) => s + it._area, 0);
      layoutRow(row, cx, cy, cw, ch, vertical);
      if (vertical) {
        const usedW = sum / ch;
        cx += usedW;
        cw = Math.max(0, cw - usedW);
      } else {
        const usedH = sum / cw;
        cy += usedH;
        ch = Math.max(0, ch - usedH);
      }
      row = [];
    }
  }
  if (row.length) layoutRow(row, cx, cy, cw, ch, cw >= ch);
  return rects;
}

export class UniverseTreemap {
  constructor(canvas, tooltipEl, breadcrumbEl, { onSelectSymbol } = {}) {
    this.canvas = canvas;
    this.tooltip = tooltipEl;
    this.breadcrumb = breadcrumbEl;
    this.onSelectSymbol = onSelectSymbol || (() => {});
    this.rows = [];
    this.groupBy = "sector";
    this.sizeBy = "market_cap";
    this.colorBy = "composite_score";
    this.searchQuery = "";
    this.zoomGroup = null;
    this.tileBoxes = [];
    this.headerBoxes = [];
    this._bindEvents();
  }

  _bindEvents() {
    this.canvas.addEventListener("mousemove", (e) => this._onMove(e));
    this.canvas.addEventListener("mouseleave", () => {
      this.tooltip?.classList.add("hidden");
    });
    this.canvas.addEventListener("click", (e) => this._onClick(e));
  }

  _coords(e) {
    const r = this.canvas.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  }

  _onMove(e) {
    if (!this.tooltip) return;
    const { x, y } = this._coords(e);
    const hit = this.tileBoxes.find(
      (b) => x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h
    );
    if (!hit) {
      this.tooltip.classList.add("hidden");
      this.canvas.style.cursor = this.headerBoxes.some(
        (h) => x >= h.x && x <= h.x + h.w && y >= h.y && y <= h.y + h.h
      )
        ? "pointer"
        : "default";
      return;
    }
    this.canvas.style.cursor = "pointer";
    const row = hit.item;
    this.tooltip.innerHTML = "";
    this.tooltip.append(
      el("div", { class: "map-tt-head" }, el("strong", {}, row.ticker), el("span", { class: "muted" }, ` #${row.rank}`)),
      el("div", { class: "map-tt-name" }, row.name || ""),
      el(
        "div",
        { class: "map-tt-stats num" },
        el("span", {}, `Score: ${fmtNum(row.composite_score, 1)}`),
        el("span", {}, `MCap: ${fmtMoney(row.metrics?.market_cap)}`),
        el("span", {}, `P/E: ${fmtNum(row.metrics?.pe_ratio, 1)}`),
        el("span", {}, `ROIC: ${row.metrics?.roic != null ? fmtNum(row.metrics.roic * 100, 1) + "%" : "—"}`)
      )
    );
    const wrapRect = this.canvas.parentElement.getBoundingClientRect();
    const left = Math.min(wrapRect.width - 230, Math.max(8, x + 14));
    const top = Math.min(wrapRect.height - 110, Math.max(8, y + 14));
    this.tooltip.style.left = `${left}px`;
    this.tooltip.style.top = `${top}px`;
    this.tooltip.classList.remove("hidden");
  }

  _onClick(e) {
    const { x, y } = this._coords(e);
    const hdr = this.headerBoxes.find(
      (h) => x >= h.x && x <= h.x + h.w && y >= h.y && y <= h.y + h.h
    );
    if (hdr) {
      this.zoomGroup = this.zoomGroup === hdr.group ? null : hdr.group;
      this.draw();
      return;
    }
    const tile = this.tileBoxes.find(
      (b) => x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h
    );
    if (tile) {
      this.onSelectSymbol(tile.item.ticker);
    }
  }

  setData(rows, opts = {}) {
    if (rows !== null && rows !== undefined) this.rows = rows;
    if (opts.groupBy) this.groupBy = opts.groupBy;
    if (opts.sizeBy) this.sizeBy = opts.sizeBy;
    if (opts.colorBy) this.colorBy = opts.colorBy;
    if (opts.searchQuery !== undefined) this.searchQuery = opts.searchQuery;
    if (opts.resetZoom) this.zoomGroup = null;
    this.draw();
  }

  _renderBreadcrumb() {
    if (!this.breadcrumb) return;
    this.breadcrumb.innerHTML = "";
    const allBtn = el(
      "button",
      {
        type: "button",
        class: `btn btn-ghost btn-sm ${!this.zoomGroup ? "is-active" : ""}`,
        onclick: () => {
          this.zoomGroup = null;
          this.draw();
        },
      },
      `All Groups (${this.rows.length})`
    );
    this.breadcrumb.append(allBtn);
    if (this.zoomGroup) {
      this.breadcrumb.append(el("span", { class: "muted" }, " › "));
      this.breadcrumb.append(el("span", { class: "chip" }, `${this.zoomGroup} (click header or All to reset)`));
    }
  }

  draw() {
    this._renderBreadcrumb();
    const dpr = window.devicePixelRatio || 1;
    const width = Math.max(320, this.canvas.parentElement?.clientWidth || 900);
    const height = 540;
    this.canvas.width = width * dpr;
    this.canvas.height = height * dpr;
    this.canvas.style.width = `${width}px`;
    this.canvas.style.height = `${height}px`;

    const ctx = this.canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const th = theme();
    ctx.fillStyle = th.surface;
    ctx.fillRect(0, 0, width, height);

    this.tileBoxes = [];
    this.headerBoxes = [];
    if (!this.rows.length) {
      ctx.fillStyle = th.faint;
      ctx.font = '14px "Inter var", sans-serif';
      ctx.fillText("No equities to display in map.", 20, 36);
      return;
    }

    const weightOf = (r) => {
      if (this.sizeBy === "equal") return 1;
      if (this.sizeBy === "score") return Math.max(10, Number(r.composite_score || 10));
      return Math.max(1e8, Number(r.metrics?.market_cap || 1e9));
    };
    const groupOf = (r) =>
      this.groupBy === "mcap_tier"
        ? mcapTier(r.metrics?.market_cap)
        : sicToSector(r.sic);

    const scoped = this.zoomGroup
      ? this.rows.filter((r) => groupOf(r) === this.zoomGroup)
      : this.rows;

    const byGroup = new Map();
    for (const r of scoped) {
      const g = groupOf(r);
      const w = weightOf(r);
      if (!byGroup.has(g)) byGroup.set(g, { name: g, items: [], _weight: 0 });
      const entry = byGroup.get(g);
      entry.items.push({ ...r, _weight: w });
      entry._weight += w;
    }

    const groupRects = squarify([...byGroup.values()], 2, 2, width - 4, height - 4);
    const ql = (this.searchQuery || "").trim().toLowerCase();

    for (const gr of groupRects) {
      const gName = gr.item.name;
      const gx = gr.x + 2;
      const gy = gr.y + 2;
      const gw = Math.max(0, gr.w - 4);
      const gh = Math.max(0, gr.h - 4);
      if (gw < 16 || gh < 16) continue;

      const hdrH = gw > 70 && gh > 42 ? 20 : 0;
      if (hdrH) {
        ctx.fillStyle = th.grid;
        ctx.fillRect(gx, gy, gw, hdrH);
        ctx.fillStyle = th.text;
        ctx.font = '600 11px "Inter var", sans-serif';
        ctx.textBaseline = "middle";
        ctx.save();
        ctx.beginPath();
        ctx.rect(gx + 4, gy, gw - 8, hdrH);
        ctx.clip();
        ctx.fillText(`${gName} (${gr.item.items.length})`, gx + 6, gy + hdrH / 2);
        ctx.restore();
        this.headerBoxes.push({ group: gName, x: gx, y: gy, w: gw, h: hdrH });
      }

      const inner = squarify(gr.item.items, gx, gy + hdrH, gw, Math.max(0, gh - hdrH));
      for (const t of inner) {
        const tx = t.x + 1;
        const ty = t.y + 1;
        const tw = Math.max(0, t.w - 2);
        const thH = Math.max(0, t.h - 2);
        if (tw < 2 || thH < 2) continue;

        const val =
          this.colorBy === "return_6m"
            ? t.item.metrics?.return_6m
            : t.item.composite_score;
        ctx.fillStyle = scoreToColor(val, this.colorBy);
        ctx.fillRect(tx, ty, tw, thH);

        const isMatch =
          ql &&
          (t.item.ticker.toLowerCase().includes(ql) ||
            (t.item.name || "").toLowerCase().includes(ql));
        if (isMatch) {
          ctx.strokeStyle = "#ffffff";
          ctx.lineWidth = 2.5;
          ctx.strokeRect(tx + 1, ty + 1, Math.max(0, tw - 2), Math.max(0, thH - 2));
        }

        if (tw >= 36 && thH >= 20) {
          ctx.fillStyle = "#ffffff";
          ctx.font = `700 ${tw >= 72 ? 12 : 10}px "Inter var", sans-serif`;
          ctx.textBaseline = "top";
          ctx.fillText(t.item.ticker, tx + 5, ty + 4);
          if (tw >= 56 && thH >= 36) {
            ctx.font = '500 10px "Inter var", sans-serif';
            const sub =
              this.colorBy === "return_6m"
                ? val != null
                  ? `${(val * 100).toFixed(1)}%`
                  : "—"
                : fmtNum(t.item.composite_score, 0);
            ctx.fillText(sub, tx + 5, ty + 18);
          }
        }
        this.tileBoxes.push({ item: t.item, x: tx, y: ty, w: tw, h: thH });
      }
    }
  }
}
