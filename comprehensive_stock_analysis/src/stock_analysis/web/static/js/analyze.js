// New Analysis: form submit + refresh, then poll job status and drive progress.
//
// Runs are serialized server-side by a single-worker JobManager: a second
// submission while one is active is QUEUED (FIFO), never rejected and never
// cancelling the run in flight. This module must reflect that — submitting a
// refresh while an analysis is running previously wiped the progress card and
// dropped the in-flight job's polling, which read as "the first analysis was
// cancelled" even though it was still running. So the card follows the job the
// server is ACTUALLY running, and everything else the user queued is listed
// beside it. Cancellation happens only when the user clicks Cancel.
import { $, $$, fetchJSON, fmtNum, navigate } from "./util.js";
import { getLLMSelection } from "./settings.js";
import { confirmModal } from "./ui.js";

let polling = null;
let liveTicker = null;
let sseSource = null;
let sseJobId = null;
let sseErrorCount = 0;
let lastJobSnapshot = null;
let lastSyncMs = 0;
// Jobs submitted in this session, in submission order: id → {symbol, state}.
const watched = new Map();
// The job whose report we auto-open on completion (the user's latest intent).
let lastSubmittedId = null;
// The job currently rendered in the progress card (what Cancel targets).
let displayId = null;

export function initAnalyzeForm() {
  const form = $("#analyze-form");
  if (!form) return;
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    startAnalysis({
      symbol: $("#symbol").value.trim().toUpperCase(),
      depth: $("#depth").value,
      asset_type: $("#asset_type").value,
      use_cache: $("#use_cache").checked,
      resume: Boolean($("#resume_stages")?.checked),
    });
  });
  $("#cancel-btn").addEventListener("click", onCancel);
  $("#depth")?.addEventListener("change", refreshEstimate);
  $("#resume_stages")?.addEventListener("change", refreshEstimate);
  refreshEstimate();
  reattachActiveJobs();
}

async function refreshEstimate() {
  const box = $("#analyze-estimate");
  if (!box) return;
  const depth = $("#depth")?.value || "standard";
  const resume = Boolean($("#resume_stages")?.checked);
  try {
    const est = await fetchJSON(
      `/api/analyze/estimate?depth=${encodeURIComponent(depth)}&resume=${resume ? "true" : "false"}`
    );
    const s = est.stage_estimates || {};
    box.innerHTML = "";
    const lead = document.createElement("span");
    lead.append("Estimated overall time: ");
    const bold = document.createElement("b");
    bold.textContent = `~${fmtDuration(est.estimated_total_seconds)}`;
    lead.appendChild(bold);
    box.appendChild(lead);

    const stages = document.createElement("span");
    stages.className = "est-stages";
    stages.textContent = `(Data ~${fmtDuration(s.data)} · Specialists ~${fmtDuration(s.specialists)} · Synthesis ~${fmtDuration(s.synthesis)} · Report ~${fmtDuration(s.report)})`;
    box.appendChild(stages);

    if (est.source === "history") {
      const src = document.createElement("span");
      src.className = "est-source";
      src.textContent = "· based on past runs";
      box.appendChild(src);
    }
  } catch (_) {
    box.textContent = "";
  }
}

async function reattachActiveJobs() {
  try {
    const q = await fetchJSON("/api/jobs");
    const items = q.items || [];
    if (!items.length) return;
    for (const it of items) {
      if (!watched.has(it.id)) {
        watched.set(it.id, { symbol: it.symbol, state: it.state });
      }
    }
    lastSubmittedId = q.active_id || items[items.length - 1].id;
    $("#progress-card")?.classList.remove("hidden");
    $("#progress-error")?.classList.add("hidden");
    connectJobStream(lastSubmittedId);
    tick();
  } catch (_) { /* ignore when offline during init */ }
}

// Re-run an existing report with fresh data (used by History + Report refresh).
// `resume` reuses the specialist stages that already succeeded and re-runs only
// the missing ones — the right behaviour when the previous run died partway,
// since re-paying for finished stages is pure waste.
export function refreshSymbol(symbol, assetType, resume = false) {
  navigate("#/new");
  // let the view switch before showing progress
  setTimeout(() => startAnalysis({
    symbol, depth: "standard", asset_type: assetType || "auto",
    use_cache: Boolean(resume), resume,
  }), 60);
}

export async function startAnalysis(payload) {
  if (!payload.symbol) return;
  payload = { ...getLLMSelection(), ...payload };
  const btn = $("#run-btn");
  btn.disabled = true;
  $("#progress-card").classList.remove("hidden");
  $("#progress-error").classList.add("hidden");
  $("#progress-card").scrollIntoView({ behavior: "smooth", block: "nearest" });
  try {
    const { job_id } = await fetchJSON("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    // The server coalesces a duplicate submission onto the existing job, so
    // job_id may be one we are already watching — Map.set keeps that single.
    watched.set(job_id, { symbol: payload.symbol, state: "queued" });
    lastSubmittedId = job_id;
    resetActivityLog();
    connectJobStream(job_id);
    tick(); // reconcile immediately rather than waiting a full second
  } catch (err) {
    // A full analysis costs real money, so the server refuses a manual re-run
    // of a symbol analyzed recently. Say how recent it is and let the user
    // decide, rather than either refusing outright or silently spending.
    if (err.status === 409) {
      $("#progress-card").classList.add("hidden");
      const rerun = await confirmModal({
        title: `Re-run ${payload.symbol} analysis?`,
        message: `${err.message} Re-run anyway?`,
        confirmLabel: "Re-run anyway",
      });
      if (rerun) {
        return startAnalysis({ ...payload, force: true });
      }
      navigate(`#/report/${payload.symbol}`);
      return;
    }
    showError(err.message);
  } finally {
    // Re-enabled straight away: more runs may be queued while one is active.
    btn.disabled = false;
  }
}

async function onCancel() {
  // Cancel targets the job on screen — never "whatever was submitted last".
  if (!displayId) return;
  $("#cancel-btn").disabled = true;
  $("#progress-stage").textContent = "Cancelling…";
  try {
    await fetchJSON(`/api/jobs/${displayId}/cancel`, { method: "POST" });
  } catch (_) { /* 409 if already finished — polling reflects final state */ }
}

function showError(msg) {
  const box = $("#progress-error");
  box.textContent = msg;
  box.classList.remove("hidden");
  $("#progress-stage").textContent = "Stopped";
}

function fmtDuration(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  if (m < 60) return `${m}m ${String(rem).padStart(2, "0")}s`;
  const h = Math.floor(m / 60);
  const rm = m % 60;
  return `${h}h ${String(rm).padStart(2, "0")}m`;
}

function activeStageIndex(progress) {
  if (progress >= 0.92) return 3;
  if (progress >= 0.8) return 2;
  if (progress >= 0.1) return 1;
  return 0;
}

const STAGE_KEY_BY_INDEX = ["data", "specialists", "synthesis", "report"];

function setStepper(progress, state, stageTimings = {}) {
  // 0 data · 1 specialists · 2 synthesis · 3 report
  const active = activeStageIndex(progress);
  const done = state === "completed";
  $$("#stepper .step").forEach((el, i) => {
    el.classList.toggle("done", done || i < active);
    el.classList.toggle("active", !done && i === active);
    const timeEl = el.querySelector(".step-time");
    if (timeEl) {
      const key = el.dataset.stage;
      const val = key ? stageTimings[key] : undefined;
      timeEl.textContent = typeof val === "number" ? fmtDuration(val) : "—";
    }
  });
}

function stopLiveTicker() {
  if (liveTicker) { clearInterval(liveTicker); liveTicker = null; }
}

function tickSmoothTimers() {
  if (!lastJobSnapshot || lastJobSnapshot.state !== "running") return;
  const dt = Math.max(0, (Date.now() - lastSyncMs) / 1000);
  const elapsedEl = $("#progress-elapsed");
  if (elapsedEl) {
    elapsedEl.textContent = fmtDuration((lastJobSnapshot.elapsed_seconds || 0) + dt);
  }
  const idx = activeStageIndex(lastJobSnapshot.progress || 0);
  const stageKey = STAGE_KEY_BY_INDEX[idx];
  const baseStage = ((lastJobSnapshot.stage_timings || {})[stageKey]);
  if (typeof baseStage === "number") {
    const activeTimeEl = $(`#stepper .step[data-stage="${stageKey}"] .step-time`);
    if (activeTimeEl) activeTimeEl.textContent = fmtDuration(baseStage + dt);
  }
  if (typeof lastJobSnapshot.estimated_remaining_seconds === "number") {
    const etaVal = $("#progress-eta");
    if (etaVal) {
      const rem = Math.max(0, lastJobSnapshot.estimated_remaining_seconds - dt);
      etaVal.textContent = rem < 10 ? "< 10s" : `~${fmtDuration(rem)}`;
    }
  }
}

function ensureLiveTicker() {
  if (!liveTicker) liveTicker = setInterval(tickSmoothTimers, 1000);
}

const TERMINAL = ["completed", "failed", "aborted", "interrupted"];

function ensurePolling() {
  if (!polling) polling = setInterval(tick, 1000);
}

function stopPolling() {
  if (polling) { clearInterval(polling); polling = null; }
}

function closeJobStream() {
  if (sseSource) {
    try { sseSource.close(); } catch (_) {}
    sseSource = null;
  }
  sseJobId = null;
}

function resetActivityLog() {
  const wrap = $("#progress-log-wrap");
  const list = $("#progress-log-list");
  if (list) list.innerHTML = "";
  if (wrap) wrap.classList.add("hidden");
}

function appendActivityLog(text, stage) {
  if (!text) return;
  const wrap = $("#progress-log-wrap");
  const list = $("#progress-log-list");
  if (!wrap || !list) return;
  const ts = new Date().toTimeString().slice(0, 8);
  const li = document.createElement("li");
  li.textContent = `${ts} · ${stage ? `${stage}: ` : ""}${text}`;
  list.appendChild(li);
  while (list.children.length > 30) list.removeChild(list.firstChild);
  wrap.classList.remove("hidden");
}

function handleJobSnapshot(job) {
  if (!job || !job.id) return;
  const entry = watched.get(job.id);
  if (entry) {
    entry.state = job.state;
    entry.symbol = job.symbol || entry.symbol;
  }
  if (!displayId || job.id === displayId || job.state === "running") {
    displayId = job.id;
    renderCard(job);
  }
  renderQueue();
  if (TERMINAL.includes(job.state)) {
    handleTerminalJob(job);
  }
}

function handleTerminalJob(job) {
  $("#cancel-btn").classList.add("hidden");
  $("#progress-activity").classList.add("hidden");
  if (job.state === "completed" && job.id === lastSubmittedId) {
    $("#progress-bar").style.width = "100%";
    navigate(`#/report/${job.symbol}`);
  } else if (job.state === "aborted" && job.id === lastSubmittedId) {
    $("#progress-stage").textContent = "Aborted";
    showError("Analysis was cancelled before completing.");
  } else if (job.state === "interrupted" && job.id === lastSubmittedId) {
    $("#progress-stage").textContent = "Interrupted";
    showError("Analysis was interrupted by a server restart. Submit again to resume or re-run.");
  } else if (job.state === "failed" && job.id === lastSubmittedId) {
    showError(job.error || "Analysis failed.");
  }
  const anyLive = [...watched.values()].some((j) => !TERMINAL.includes(j.state));
  if (!anyLive) {
    closeJobStream();
    stopPolling();
    stopLiveTicker();
  }
}

function connectJobStream(jobId) {
  if (typeof EventSource === "undefined" || !jobId) {
    ensurePolling();
    return;
  }
  if (sseJobId === jobId && sseSource) return;
  closeJobStream();
  sseJobId = jobId;
  sseErrorCount = 0;

  try {
    const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/stream`);
    sseSource = es;
    es.addEventListener("job_state", (ev) => {
      sseErrorCount = 0;
      try { handleJobSnapshot(JSON.parse(ev.data)); } catch (_) {}
    });
    es.addEventListener("stage_change", (ev) => {
      sseErrorCount = 0;
      try {
        const d = JSON.parse(ev.data);
        if (lastJobSnapshot && (!d.job_id || d.job_id === lastJobSnapshot.id)) {
          lastJobSnapshot = { ...lastJobSnapshot, ...d };
          lastSyncMs = Date.now();
          renderCard(lastJobSnapshot);
        }
      } catch (_) {}
    });
    es.addEventListener("activity", (ev) => {
      sseErrorCount = 0;
      try {
        const d = JSON.parse(ev.data);
        if (d.text) {
          const act = $("#progress-activity");
          if (act) {
            act.querySelector(".txt").textContent = d.text;
            act.classList.remove("hidden");
          }
          appendActivityLog(d.text, d.stage);
        }
        if (typeof d.llm_calls === "number" || d.token_usage) {
          if (lastJobSnapshot) {
            if (typeof d.llm_calls === "number") lastJobSnapshot.llm_calls = d.llm_calls;
            if (d.token_usage) lastJobSnapshot.token_usage = d.token_usage;
          }
          if (typeof d.llm_calls === "number") {
            const cEl = $("#progress-calls");
            if (cEl) cEl.textContent = d.llm_calls;
          }
          if (d.token_usage) {
            const tEl = $("#progress-tokens");
            if (tEl) tEl.textContent = fmtNum(d.token_usage.total_tokens || 0, 0);
          }
        }
      } catch (_) {}
    });
    es.addEventListener("job_done", (ev) => {
      sseErrorCount = 0;
      try { handleJobSnapshot(JSON.parse(ev.data)); } catch (_) {}
      closeJobStream();
    });
    es.onerror = () => {
      sseErrorCount += 1;
      if (sseErrorCount >= 3) {
        closeJobStream();
        ensurePolling();
      }
    };
  } catch (_) {
    closeJobStream();
    ensurePolling();
  }
}

/** Which watched job the card should show: prefer the one actually running. */
function pickDisplayId(activeId) {
  if (activeId && watched.has(activeId)) return activeId;
  // Otherwise the newest watched job that has not finished yet…
  const live = [...watched.entries()].filter(([, j]) => !TERMINAL.includes(j.state));
  if (live.length) return live[live.length - 1][0];
  // …else keep showing the last thing the user asked for.
  return lastSubmittedId;
}

async function tick() {
  if (!watched.size) { stopPolling(); return; }

  // Queue endpoint tells us what the server is really running vs. holding.
  let activeId = null;
  try {
    const q = await fetchJSON("/api/jobs");
    activeId = q.active_id || null;
  } catch (_) { /* transient — fall back to per-job state below */ }

  displayId = pickDisplayId(activeId);
  if (!displayId) { stopPolling(); return; }

  let job;
  try {
    job = await fetchJSON(`/api/jobs/${displayId}`);
  } catch (_) { return; }

  const entry = watched.get(displayId);
  if (entry) entry.state = job.state;
  renderCard(job);

  // Refresh the recorded state of every OTHER watched job so the queue strip
  // and the "is anything still live" checks stay honest.
  await Promise.all([...watched.keys()].filter((id) => id !== displayId).map(async (id) => {
    try {
      const other = await fetchJSON(`/api/jobs/${id}`);
      const w = watched.get(id);
      if (w) { w.state = other.state; w.symbol = other.symbol || w.symbol; }
    } catch (_) { /* leave last known state */ }
  }));

  renderQueue();

  if (TERMINAL.includes(job.state)) {
    handleTerminalJob(job);
  }
}

function renderCard(job) {
  lastJobSnapshot = job;
  lastSyncMs = Date.now();
  if (job.state === "running") ensureLiveTicker();
  else stopLiveTicker();

  const pct = Math.round((job.progress || 0) * 100);
  $("#progress-symbol").textContent = job.symbol || "";
  $("#progress-name").textContent = job.company_name || "";
  $("#progress-bar").style.width = Math.max(pct, 3) + "%";
  $("#progress-pct").textContent = pct + "%";
  $("#progress-elapsed").textContent = fmtDuration(job.elapsed_seconds || 0);
  const etaChip = $("#progress-eta-chip");
  const etaVal = $("#progress-eta");
  const etaLbl = $("#progress-eta-label");
  if (etaChip && etaVal && etaLbl) {
    if (job.state === "running" && typeof job.estimated_remaining_seconds === "number") {
      etaVal.textContent = job.estimated_remaining_seconds < 10
        ? "< 10s"
        : `~${fmtDuration(job.estimated_remaining_seconds)}`;
      etaLbl.textContent = "remaining";
      etaChip.title = typeof job.estimated_total_seconds === "number"
        ? `Expected total: ~${fmtDuration(job.estimated_total_seconds)}`
        : "";
      etaChip.classList.remove("hidden");
    } else {
      etaChip.classList.add("hidden");
    }
  }
  const totalChip = $("#progress-total-chip");
  const totalVal = $("#progress-est-total");
  if (totalChip && totalVal) {
    if (typeof job.estimated_total_seconds === "number") {
      totalVal.textContent = `~${fmtDuration(job.estimated_total_seconds)}`;
      totalChip.classList.remove("hidden");
    } else {
      totalChip.classList.add("hidden");
    }
  }
  $("#progress-stage").textContent = job.state === "queued" && job.queue_position > 0
    ? `Queued — ${job.queue_position} ahead`
    : (job.stage || job.state);
  $("#progress-tokens").textContent = fmtNum((job.token_usage || {}).total_tokens || 0, 0);
  $("#progress-calls").textContent = job.llm_calls || 0;
  setStepper(job.progress || 0, job.state, job.stage_timings || {});

  const act = $("#progress-activity");
  if (job.activity) {
    act.querySelector(".txt").textContent = job.activity;
    act.classList.remove("hidden");
  } else {
    act.classList.add("hidden");
  }

  const cancel = $("#cancel-btn");
  if (TERMINAL.includes(job.state)) {
    cancel.classList.add("hidden");
  } else {
    cancel.classList.remove("hidden");
    cancel.disabled = false;
    // Name the target so Cancel can't be mistaken for "cancel everything".
    cancel.title = `Cancel the ${job.symbol} analysis`;
  }
}

/** Everything the user queued that is not the job on screen. */
function renderQueue() {
  const box = $("#progress-queue");
  if (!box) return;
  const others = [...watched.entries()].filter(([id]) => id !== displayId);
  if (!others.length) { box.classList.add("hidden"); box.innerHTML = ""; return; }

  box.innerHTML = "";
  for (const [id, j] of others) {
    const chip = document.createElement("span");
    chip.className = "queue-chip is-" + j.state;
    if (j.state === "completed") {
      const a = document.createElement("a");
      a.href = `#/report/${j.symbol}`;
      a.textContent = `${j.symbol} ✓ ready`;
      chip.appendChild(a);
    } else if (j.state === "failed" || j.state === "aborted") {
      chip.textContent = `${j.symbol} — ${j.state}`;
    } else {
      chip.textContent = `${j.symbol} — ${j.state}`;
      chip.dataset.jobId = id;
    }
    box.appendChild(chip);
  }
  box.classList.remove("hidden");
}
