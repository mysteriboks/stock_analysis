// Shared multi-symbol price chart — used by the report Overview panel and the
// Compare page. Supports interactive crosshair, formatted tooltips, and client-side
// SMA 20/50/200 overlays for single-symbol charts.
import { theme, fmtNum } from "./util.js";

const COMPARE_COLORS = ["faint", "warn", "pos", "neg"];
const SMA_COLORS = { 20: "#f59e0b", 50: "#8b5cf6", 200: "#ec4899" };

const crosshairPlugin = {
  id: "equityCrosshair",
  afterDatasetsDraw(chart) {
    const active = chart.tooltip?.getActiveElements?.() || [];
    if (!active.length) return;
    const x = active[0].element?.x;
    if (x == null) return;
    const { top, bottom } = chart.chartArea;
    const ctx = chart.ctx;
    ctx.save();
    ctx.beginPath();
    ctx.setLineDash([4, 4]);
    ctx.lineWidth = 1;
    ctx.strokeStyle = theme().faint;
    ctx.moveTo(x, top);
    ctx.lineTo(x, bottom);
    ctx.stroke();
    ctx.restore();
  },
};

function computeSMA(values, windowSize) {
  const out = new Array(values.length).fill(null);
  if (values.length < windowSize) return out;
  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    const v = values[i];
    if (typeof v !== "number") return out;
    sum += v;
    if (i >= windowSize) sum -= values[i - windowSize];
    if (i >= windowSize - 1) out[i] = sum / windowSize;
  }
  return out;
}

function baseOpts(t, extraScales = {}) {
  return {
    responsive: true,
    interaction: { mode: "index", intersect: false },
    scales: {
      x: { grid: { display: false }, border: { color: t.grid }, ticks: { maxTicksLimit: 6 }, ...(extraScales.x || {}) },
      y: { grid: { color: t.grid }, border: { display: false }, ...(extraScales.y || {}) },
    },
  };
}

export function renderPriceChart(canvas, seriesList, { smas = [] } = {}) {
  const t = theme();
  const ctx = canvas.getContext("2d");

  if (seriesList.length <= 1) {
    const s = seriesList[0] || { symbol: "", bars: [] };
    const closes = s.bars.map((b) => b.close);
    const firstClose = closes.find((v) => typeof v === "number" && v > 0);
    const grad = ctx.createLinearGradient(0, 0, 0, 240);
    grad.addColorStop(0, t.accent + "33");
    grad.addColorStop(1, t.accent + "00");

    const datasets = [{
      label: s.symbol || "Price",
      data: closes,
      borderColor: t.accent,
      backgroundColor: grad,
      fill: true,
      tension: 0.25,
      pointRadius: 0,
      pointHoverRadius: 4,
      borderWidth: 2,
    }];

    for (const period of smas) {
      const smaData = computeSMA(closes, period);
      if (smaData.some((v) => v !== null)) {
        datasets.push({
          label: `SMA ${period}`,
          data: smaData,
          borderColor: SMA_COLORS[period] || t.warn,
          borderWidth: 1.5,
          borderDash: period >= 200 ? [5, 3] : [],
          pointRadius: 0,
          tension: 0.2,
          fill: false,
        });
      }
    }

    return new Chart(canvas, {
      type: "line",
      data: { labels: s.bars.map((b) => b.date), datasets },
      plugins: [crosshairPlugin],
      options: {
        ...baseOpts(t, { y: { ticks: { callback: (v) => "$" + fmtNum(v, 0) } } }),
        plugins: {
          legend: { display: datasets.length > 1, position: "top", labels: { boxWidth: 10, font: { size: 11 } } },
          tooltip: {
            callbacks: {
              label: (c) => {
                const val = c.parsed.y;
                if (val == null) return null;
                if (c.datasetIndex === 0 && firstClose) {
                  const pct = ((val - firstClose) / firstClose) * 100;
                  const sign = pct >= 0 ? "+" : "";
                  return `${c.dataset.label}: $${fmtNum(val, 2)} (${sign}${fmtNum(pct, 1)}%)`;
                }
                return `${c.dataset.label}: $${fmtNum(val, 2)}`;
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
      pointRadius: 0,
      pointHoverRadius: 4,
      borderWidth: 2,
      tension: 0.2,
    };
  });
  return new Chart(canvas, {
    type: "line",
    data: { labels, datasets },
    plugins: [crosshairPlugin],
    options: {
      ...baseOpts(t, { y: { ticks: { callback: (v) => (v >= 0 ? "+" : "") + fmtNum(v, 0) + "%" } } }),
      plugins: {
        legend: { display: true, position: "top", labels: { boxWidth: 10 } },
        tooltip: {
          callbacks: {
            label: (c) => {
              const v = c.parsed.y;
              return v == null ? null : `${c.dataset.label}: ${v >= 0 ? "+" : ""}${fmtNum(v, 2)}%`;
            },
          },
        },
      },
    },
  });
}
