// Watchlist: add/remove symbols, see latest rec + freshness, analyze one or all.
import { $, el, fetchJSON, fmtNum, fmtMoney, badgeClass, navigate, sparkline, theme, timeAgo, debounce, attachSortHeaders, sortByAccessor } from "./util.js";
import { toast, mountEmptyState, skeletonRows } from "./ui.js";
import { openTickerDrawer } from "./drawer.js";

let watchlist = [];
let historyBySymbol = {};
let liveQuotes = {};
let pollTimer = null;
let sortAccessor = null;
let sortDir = 1;

export async function loadWatchlist() {
  const body = $("#watchlist-body");
  const empty = $("#watchlist-empty");
  empty.classList.add("hidden");
  body.innerHTML = "";
  body.append(skeletonRows(3, 7));

  const [wl, hist] = await Promise.all([
    fetchJSON("/api/watchlist").catch(() => ({ items: [] })),
    fetchJSON("/api/history").catch(() => ({ items: [] })),
  ]);
  watchlist = wl.items || [];
  historyBySymbol = Object.fromEntries((hist.items || []).map((it) => [it.symbol, it]));
  liveQuotes = {};

  $("#watchlist-form").onsubmit = onAdd;
  $("#watchlist-analyze-all").onclick = onAnalyzeAll;
  $("#watchlist-refresh-prices").onclick = onRefreshPrices;
  $("#watchlist-filter").oninput = debounce(render, 200);
  const priceOf = (w) => {
    const live = liveQuotes[w.symbol];
    return live ? live.price : (historyBySymbol[w.symbol] || {}).current_price;
  };
  attachSortHeaders($("#watchlist-body").closest("table").querySelector("thead"),
    [(w) => w.symbol, (w) => (historyBySymbol[w.symbol] || {}).recommendation,
     (w) => (historyBySymbol[w.symbol] || {}).confidence, priceOf,
     null, (w) => (historyBySymbol[w.symbol] || {}).mtime, null],
    (accessor, dir) => { sortAccessor = accessor; sortDir = dir; render(); });
  render();
  mountEmptyState(empty, {
    icon: "ic-eye",
    title: "Your watchlist is empty",
    subtitle: "Add ticker symbols above to monitor recommendations, trends, and live quotes.",
  });
  empty.classList.toggle("hidden", watchlist.length > 0);
  // Only start polling if something is actually in flight — otherwise this
  // would recurse forever (tick finds nothing active -> reloads -> polls again).
  if (await refreshJobChips()) ensurePolling();
}

function render() {
  const body = $("#watchlist-body");
  const q = ($("#watchlist-filter").value || "").trim().toLowerCase();
  let rows = q ? watchlist.filter((w) => w.symbol.toLowerCase().includes(q)) : watchlist;
  if (sortAccessor) rows = sortByAccessor(rows, sortAccessor, sortDir);
  body.innerHTML = "";
  rows.forEach((w) => body.append(row(w)));
}

async function onRefreshPrices() {
  const btn = $("#watchlist-refresh-prices");
  btn.disabled = true;
  try {
    const data = await fetchJSON("/api/watchlist/quotes");
    liveQuotes = data.quotes || {};
    if (!Object.keys(liveQuotes).length) {
      toast("Live price refresh requires a Polygon API key to be configured.", { tone: "warn" });
      return;
    }
    toast("Live quotes updated", { tone: "success" });
    render();
  } catch (err) {
    toast(err.message, { tone: "error" });
  } finally {
    btn.disabled = false;
  }
}

async function onAdd(ev) {
  ev.preventDefault();
  const symbolInput = $("#watchlist-symbol");
  const notesInput = $("#watchlist-notes");
  const symbol = symbolInput.value.trim().toUpperCase();
  if (!symbol) return;
  const btn = $("#watchlist-add-btn");
  btn.disabled = true;
  try {
    await fetchJSON("/api/watchlist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol, notes: notesInput.value.trim() }),
    });
    symbolInput.value = "";
    notesInput.value = "";
    toast(`Added ${symbol} to watchlist`, { tone: "success" });
    await loadWatchlist();
  } catch (err) {
    toast(err.message, { tone: "error" });
  } finally {
    btn.disabled = false;
  }
}

async function onRemove(symbol) {
  const prev = watchlist.slice();
  const removed = watchlist.find((w) => w.symbol === symbol);
  watchlist = watchlist.filter((w) => w.symbol !== symbol);
  render();
  $("#watchlist-empty").classList.toggle("hidden", watchlist.length > 0);
  try {
    await fetchJSON(`/api/watchlist/${symbol}`, { method: "DELETE" });
    toast(`Removed ${symbol}`, {
      tone: "info",
      actionLabel: "Undo",
      onAction: async () => {
        try {
          await fetchJSON("/api/watchlist", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ symbol, notes: removed?.notes || "" }),
          });
          toast(`Restored ${symbol}`, { tone: "success" });
          await loadWatchlist();
        } catch (err) {
          toast(err.message, { tone: "error" });
        }
      },
    });
  } catch (err) {
    watchlist = prev;
    render();
    $("#watchlist-empty").classList.toggle("hidden", watchlist.length > 0);
    toast(err.message, { tone: "error" });
  }
}

async function onAnalyzeOne(symbol) {
  try {
    await fetchJSON("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol, depth: "standard", asset_type: "auto", use_cache: true }),
    });
    toast(`Queued analysis for ${symbol}`, { tone: "success" });
    if (await refreshJobChips()) ensurePolling();
  } catch (err) {
    toast(err.message, { tone: "error" });
  }
}

async function onAnalyzeAll() {
  const btn = $("#watchlist-analyze-all");
  btn.disabled = true;
  try {
    await fetchJSON("/api/watchlist/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ depth: "standard", use_cache: true }),
    });
    toast("Queued watchlist analyses", { tone: "success" });
    if (await refreshJobChips()) ensurePolling();
  } catch (err) {
    toast(err.message, { tone: "error" });
  } finally {
    btn.disabled = false;
  }
}

// Update each row's status chip from the live queue. Returns whether anything
// is still queued/running, so callers know whether polling is worth starting.
async function refreshJobChips() {
  let queue;
  try {
    queue = await fetchJSON("/api/jobs");
  } catch (_) {
    return false;
  }
  const bySymbol = Object.fromEntries((queue.items || []).map((j) => [j.symbol, j]));
  let anyActive = false;
  watchlist.forEach((w) => {
    const job = bySymbol[w.symbol];
    const chip = $(`.wl-status[data-symbol="${w.symbol}"]`);
    if (!chip) return;
    if (job) {
      anyActive = true;
      chip.textContent = job.state === "running" ? "Running…" : "Queued";
      chip.classList.remove("hidden");
    } else {
      chip.classList.add("hidden");
    }
  });
  return anyActive;
}

// Poll the queue while any watchlist symbol has an in-flight job. Stops
// itself the moment nothing is active, then does exactly one loadWatchlist()
// to pick up new recs/sparklines — that reload does NOT restart polling
// (loadWatchlist only calls ensurePolling when refreshJobChips finds work),
// so this never recurses into an idle refresh loop.
function ensurePolling() {
  if (pollTimer) return; // already running
  pollTimer = setInterval(async () => {
    const stillActive = await refreshJobChips();
    if (!stillActive) {
      clearInterval(pollTimer);
      pollTimer = null;
      loadWatchlist();
    }
  }, 1500);
}

function lastAnalyzedLabel(iso) {
  const ago = timeAgo(iso);
  return ago ? ago.charAt(0).toUpperCase() + ago.slice(1) : "Never analyzed";
}

function freshnessClass(iso) {
  if (!iso) return "stale";
  const hrs = (Date.now() - new Date(iso.replace(" ", "T")).getTime()) / 3600000;
  if (hrs < 24) return "fresh";
  if (hrs < 24 * 3) return "aging";
  return "stale";
}

function row(w) {
  const h = historyBySymbol[w.symbol];
  const tr = el("tr", { class: "wl-row" });
  if (h && h.has_html) {
    tr.classList.add("clickable");
    tr.addEventListener("click", (e) => {
      if (!e.target.closest("button")) navigate(`#/report/${w.symbol}`);
    });
  }

  tr.append(el("td", {},
    el("button", {
      type: "button",
      class: "ticker-link wl-sym",
      title: `Quick view ${w.symbol}`,
      onclick: (e) => { e.stopPropagation(); openTickerDrawer(w.symbol); },
    }, w.symbol),
    w.notes ? el("div", { class: "wl-notes" }, w.notes) : null));

  if (h) {
    tr.append(el("td", {}, h.recommendation
      ? el("span", { class: "rec-badge " + badgeClass(h.recommendation) }, h.recommendation.toUpperCase())
      : el("span", { class: "muted" }, "—")));
    tr.append(el("td", { class: "num" }, h.confidence != null ? fmtNum(h.confidence * 100, 0) + "%" : "—"));
    const live = liveQuotes[w.symbol];
    const priceCell = el("td", { class: "num" }, fmtMoney(live ? live.price : h.current_price));
    if (live) priceCell.title = "Live quote";
    tr.append(priceCell);
    const sparkCell = el("td", {});
    if ((h.spark || []).length >= 2) {
      const cv = el("canvas", { class: "wl-spark" });
      sparkCell.append(cv);
      const up = h.spark[h.spark.length - 1] >= h.spark[0];
      queueMicrotask(() => sparkline(cv, h.spark, up ? theme().pos : theme().neg));
    } else {
      sparkCell.append(el("span", { class: "muted" }, "—"));
    }
    tr.append(sparkCell);
    tr.append(el("td", {}, el("span", { class: "freshness " + freshnessClass(h.mtime) }, lastAnalyzedLabel(h.mtime))));
  } else {
    tr.append(el("td", { colspan: "4", class: "muted" }, "Not yet analyzed"));
    tr.append(el("td", {}, el("span", { class: "freshness stale" }, "Never analyzed")));
  }

  tr.append(el("td", { class: "wl-actions" },
    el("span", { class: "chip wl-status hidden", "data-symbol": w.symbol }),
    el("button", { class: "btn btn-ghost btn-sm", onclick: () => onAnalyzeOne(w.symbol) }, "Analyze"),
    el("button", { class: "btn btn-ghost btn-sm btn-danger", onclick: () => onRemove(w.symbol) }, "Remove")));

  return tr;
}
