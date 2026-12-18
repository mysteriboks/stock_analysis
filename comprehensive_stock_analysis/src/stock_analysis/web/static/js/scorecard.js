// Scorecard: recommendations graded against realized & SPY-excess forward returns.
import { $, el, fetchJSON, fmtNum, theme } from "./util.js";
import { exportTableCsv, toast } from "./ui.js";

let calChart = null;
let selectedHorizon = 90;

function fmtRet(v) {
  return typeof v === "number" ? `${v > 0 ? "+" : ""}${v.toFixed(1)}%` : "—";
}

function destroyCalChart() {
  if (calChart) {
    try { calChart.destroy(); } catch (_) {}
    calChart = null;
  }
}

export async function loadScorecard() {
  const body = $("#scorecard-body");
  const empty = $("#scorecard-empty");
  empty.classList.add("hidden");
  body.innerHTML = "";
  destroyCalChart();

  let data;
  try {
    data = await fetchJSON("/api/scorecard");
  } catch (_) {
    data = null;
  }
  const s = data?.summary;
  if (!data || !s.total) {
    empty.classList.remove("hidden");
    return;
  }

  renderScorecardView(data);
}

function renderScorecardView(data) {
  const body = $("#scorecard-body");
  const sum = $("#scorecard-summary");
  const s = data.summary || {};
  const attr = data.attribution || {};
  destroyCalChart();
  sum.innerHTML = "";
  body.innerHTML = "";

  sum.append(
    el("div", { class: "stat" },
      el("div", { class: "label" }, "Graded calls"),
      el("div", { class: "value" }, `${s.graded}/${s.total}`)),
    el("div", { class: "stat" },
      el("div", { class: "label" }, "Directionally correct"),
      el("div", { class: "value" }, String(s.correct))),
    el("div", { class: "stat" },
      el("div", { class: "label" }, "90D Accuracy"),
      el("div", { class: "value" }, s.accuracy_pct == null ? "—" : `${s.accuracy_pct}%`)),
    el("div", { class: "stat" },
      el("div", { class: "label" }, "Avg 90D Excess vs SPY"),
      el("div", { class: `value ${(s.avg_excess_90d_pct || 0) >= 0 ? "pos" : "neg"}` }, fmtRet(s.avg_excess_90d_pct))),
  );

  // Attribution grid: Confidence Calibration + Rating Breakdown
  const byRating = attr.by_rating || [];
  const calBuckets = attr.calibration_buckets || [];
  if (byRating.length || calBuckets.length) {
    const calCanvas = el("canvas");
    const grid = el("div", { class: "grid-2", style: "margin-top:16px" },
      el("div", { class: "panel" },
        el("div", { class: "panel-head" }, el("h3", {}, "Attribution by Rating")),
        el("table", { class: "peers", style: "margin-top:10px" },
          el("thead", {}, el("tr", {}, ["Rating", "Calls", "Graded", "Accuracy", "Avg 90D vs SPY"].map((h) => el("th", {}, h)))),
          el("tbody", {}, ...byRating.map((r) => el("tr", {},
            el("td", {}, el("strong", {}, r.rating)),
            el("td", { class: "num" }, String(r.total)),
            el("td", { class: "num" }, String(r.graded)),
            el("td", { class: "num" }, r.accuracy_pct != null ? `${fmtNum(r.accuracy_pct, 1)}%` : "—"),
            el("td", { class: `num ${(r.avg_excess_90d_pct || 0) >= 0 ? "pos" : "neg"}` }, fmtRet(r.avg_excess_90d_pct)),
          )))),
      ),
      el("div", { class: "panel" },
        el("div", { class: "panel-head" }, el("h3", {}, "Confidence Calibration")),
        el("p", { class: "panel-sub" }, "Predicted confidence vs. empirical 90D directional accuracy."),
        el("div", { style: "position:relative;height:180px;margin-top:10px" }, calCanvas),
      ),
    );
    body.append(grid);

    if (typeof Chart !== "undefined" && calBuckets.length) {
      const th = theme();
      calChart = new Chart(calCanvas.getContext("2d"), {
        type: "bar",
        data: {
          labels: calBuckets.map((b) => b.bucket),
          datasets: [
            { label: "Expected %", data: calBuckets.map((b) => b.predicted_mid_pct), backgroundColor: th.faint + "66" },
            { label: "Actual Hit %", data: calBuckets.map((b) => b.actual_accuracy_pct), backgroundColor: th.accent + "cc" },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { labels: { color: th.text, boxWidth: 12 } } },
          scales: {
            x: { ticks: { color: th.faint }, grid: { display: false } },
            y: { min: 0, max: 100, ticks: { color: th.faint, callback: (v) => `${v}%` }, grid: { color: th.grid } },
          },
        },
      });
    }
  }

  // Horizon selector + Calls Table
  const hToggle = el("div", { class: "seg-toggle", role: "group", "aria-label": "Excess Horizon" },
    ...[30, 60, 90, 180, 365].map((h) =>
      el("button", {
        type: "button",
        class: `seg-btn ${selectedHorizon === h ? "is-active" : ""}`,
        onclick: () => {
          selectedHorizon = h;
          renderScorecardView(data);
        },
      }, `+${h}d`)
    )
  );
  const expBtn = el("button", {
    type: "button",
    class: "btn btn-ghost btn-sm",
    onclick: () => {
      exportTableCsv(
        "scorecard_attribution.csv",
        ["Symbol", "Date", "Call", "Confidence", "+30d", "+60d", "+90d", "+180d", "+365d", "90d vs SPY", "Verdict"],
        (data.items || []).map((it) => [
          it.symbol,
          (it.recorded_at || "").slice(0, 10),
          it.recommendation,
          it.confidence,
          it.returns?.["30"],
          it.returns?.["60"],
          it.returns?.["90"],
          it.returns?.["180"],
          it.returns?.["365"],
          it.excess_returns?.["90"],
          it.grade || "pending",
        ])
      );
      toast("Exported scorecard_attribution.csv", { type: "success" });
    },
  }, "Export CSV");

  const tbl = el("table", { class: "peers", style: "margin-top:10px" });
  tbl.append(
    el("thead", {},
      el("tr", {},
        ["Symbol", "Date", "Call", "Conf.", "+30d", "+60d", "+90d", `+${selectedHorizon}d vs SPY`, "Verdict"]
          .map((h) => el("th", {}, h))))
  );
  const tbody = el("tbody", {});
  for (const it of data.items) {
    const ret = (h) => it.returns?.[String(h)];
    const ex = it.excess_returns?.[String(selectedHorizon)];
    const verdict = it.grade === "correct" ? "✓" : it.grade === "wrong" ? "✗" : "pending";
    tbody.append(
      el("tr", {},
        el("td", {}, el("a", { href: `#/report/${it.symbol}` }, it.symbol)),
        el("td", {}, (it.recorded_at || "").slice(0, 10)),
        el("td", {}, it.recommendation || "—"),
        el("td", { class: "num" }, typeof it.confidence === "number" ? `${fmtNum(it.confidence <= 1 ? it.confidence * 100 : it.confidence, 0)}%` : "—"),
        el("td", { class: "num" }, fmtRet(ret(30))),
        el("td", { class: "num" }, fmtRet(ret(60))),
        el("td", { class: "num" }, fmtRet(ret(90))),
        el("td", { class: `num ${(ex || 0) >= 0 ? "pos" : "neg"}` }, fmtRet(ex)),
        el("td", {}, verdict),
      )
    );
  }
  tbl.append(tbody);

  body.append(
    el("div", { class: "panel", style: "margin-top:16px" },
      el("div", { class: "panel-toolbar" },
        el("h3", {}, "Tracked Recommendation History"),
        el("div", { style: "display:flex;gap:8px;align-items:center;flex-wrap:wrap" }, hToggle, expBtn),
      ),
      el("div", { style: "overflow-x:auto" }, tbl),
    )
  );
}
