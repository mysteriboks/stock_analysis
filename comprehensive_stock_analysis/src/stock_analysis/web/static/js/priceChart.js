// Shared multi-symbol price chart — used by the report Overview panel and the
// Compare page. A single series renders as a plain price line (unchanged
// look from before); two or more render indexed to "% change from the first
// bar" so symbols at different price levels are comparable on one axis,
// primary solid + comparisons dashed, with a legend (mirrors portfolio.js's
// benchmarkChart styling).
import { theme } from "./util.js";

const COMPARE_COLORS = ["faint", "warn", "pos", "neg"];

function baseOpts(t, extraScales = {}) {
  return {
    responsive: true,
    scales: {
      x: { grid: { display: false }, border: { color: t.grid }, ticks: { maxTicksLimit: 6 }, ...(extraScales.x || {}) },
      y: { grid: { color: t.grid }, border: { display: false }, ...(extraScales.y || {}) },
    },
  };
}

function _nearestBar(bars, targetDate) {
  if (!bars.length || !targetDate) return null;
  let best = bars[0];
  for (const b of bars) {
    if (b.date <= targetDate) best = b;
    else break;
  }
  return best;
}

export function renderPriceChart(canvas, seriesList, overlays = null) {
  const t = theme();
  const ctx = canvas.getContext("2d");

  if (seriesList.length <= 1) {
    const s = seriesList[0] || { bars: [] };
    const bars = s.bars || [];
    const grad = ctx.createLinearGradient(0, 0, 0, 240);
    grad.addColorStop(0, t.accent + "33");
    grad.addColorStop(1, t.accent + "00");

    const datasets = [{
      label: s.symbol || "Price",
      data: bars.map((b) => b.close), borderColor: t.accent, backgroundColor: grad,
      fill: true, tension: .25, pointRadius: 0, borderWidth: 2,
    }];

    const hasIns = overlays && (overlays.insider_markers || []).length > 0;
    const hasCong = overlays && (overlays.congress_markers || []).length > 0;
    if ((hasIns || hasCong) && bars.length) {
      const buys = new Array(bars.length).fill(null);
      const buyNotes = new Array(bars.length).fill("");
      const sells = new Array(bars.length).fill(null);
      const sellNotes = new Array(bars.length).fill("");
      const cong = new Array(bars.length).fill(null);
      const congNotes = new Array(bars.length).fill("");

      const dateToIdx = new Map(bars.map((b, i) => [b.date, i]));
      const idxFor = (dt) => {
        if (dateToIdx.has(dt)) return dateToIdx.get(dt);
        const nb = _nearestBar(bars, dt);
        return nb ? dateToIdx.get(nb.date) : 0;
      };

      for (const m of overlays.insider_markers || []) {
        const idx = idxFor(m.date);
        if (idx == null) continue;
        const val = m.usd_value != null ? ` ($${Math.round(m.usd_value / 1000)}k)` : "";
        const txt = `${m.role_bucket} ${m.insider_name}: ${m.tx_code === "P" ? "Buy" : "Sell"}${val}`;
        if (m.tx_code === "P") { buys[idx] = bars[idx].close; buyNotes[idx] = txt; }
        else if (m.tx_code === "S") { sells[idx] = bars[idx].close; sellNotes[idx] = txt; }
      }
      for (const m of overlays.congress_markers || []) {
        const idx = idxFor(m.date);
        if (idx == null) continue;
        cong[idx] = bars[idx].close;
        congNotes[idx] = `${m.chamber} ${m.member}: ${m.tx_type} (${m.amount_range || ""})`;
      }

      if (buys.some((v) => v != null)) {
        datasets.push({
          label: "Insider Buy", data: buys, _notes: buyNotes, showLine: false,
          pointStyle: "triangle", pointRadius: 7, pointHoverRadius: 9,
          borderColor: t.pos, backgroundColor: t.pos,
        });
      }
      if (sells.some((v) => v != null)) {
        datasets.push({
          label: "Insider Sell", data: sells, _notes: sellNotes, showLine: false,
          pointStyle: "triangle", rotation: 180, pointRadius: 7, pointHoverRadius: 9,
          borderColor: t.neg, backgroundColor: t.neg,
        });
      }
      if (cong.some((v) => v != null)) {
        datasets.push({
          label: "Congress", data: cong, _notes: congNotes, showLine: false,
          pointStyle: "rectRot", pointRadius: 7, pointHoverRadius: 9,
          borderColor: t.warn, backgroundColor: t.warn,
        });
      }
    }

    return new Chart(canvas, {
      type: "line",
      data: {
        labels: bars.map((b) => b.date),
        datasets,
      },
      options: {
        ...baseOpts(t),
        plugins: {
          legend: { display: datasets.length > 1, position: "top", labels: { boxWidth: 10 } },
          tooltip: {
            callbacks: {
              label: (ctx) => {
                const notes = ctx.dataset._notes;
                if (notes && notes[ctx.dataIndex]) return notes[ctx.dataIndex];
                return `${ctx.dataset.label}: $${ctx.parsed.y}`;
              },
            },
          },
        },
      },
    });
  }

  const labels = seriesList[0].bars.map((b) => b.date);
  const datasets = seriesList.map((s, i) => {
    const first = s.bars[0] ? s.bars[0].close : null;
    const indexed = s.bars.map((b) => (first ? ((b.close - first) / first) * 100 : 0));
    return {
      label: s.symbol,
      data: indexed,
      borderColor: i === 0 ? t.accent : t[COMPARE_COLORS[(i - 1) % COMPARE_COLORS.length]],
      borderDash: i === 0 ? [] : [4, 3],
      pointRadius: 0, borderWidth: 2, tension: .2,
    };
  });
  return new Chart(canvas, {
    type: "line",
    data: { labels, datasets },
    options: {
      ...baseOpts(t, { y: { ticks: { callback: (v) => v + "%" } } }),
      plugins: { legend: { display: true, position: "top", labels: { boxWidth: 10 } } },
    },
  });
}
