// Alerts view: notification settings form, test dispatch, and alert log.
import { $, $$, el, fetchJSON } from "./util.js";
import { toast } from "./ui.js";

export async function loadAlerts() {
  $("#alert-settings-form").onsubmit = onSaveSettings;
  $$("[data-test-channel]").forEach((btn) => {
    btn.onclick = () => onTestChannel(btn.dataset.testChannel, btn);
  });
  await Promise.all([loadSettings(), loadLog()]);
}

async function loadSettings() {
  let cfg;
  try {
    cfg = await fetchJSON("/api/settings/alerts");
  } catch (_) {
    return;
  }
  $("#alert-email").value = cfg.alert_email || "";
  $("#alert-smtp-host").value = cfg.alert_smtp_host || "";
  $("#alert-smtp-port").value = cfg.alert_smtp_port || "";
  $("#alert-smtp-user").value = cfg.alert_smtp_user || "";
  $("#alert-smtp-password").placeholder = cfg.alert_smtp_password_set
    ? "•••••••• (set — leave blank to keep)"
    : "Not set";
  $("#alert-webhook").value = cfg.alert_webhook_url || "";

  if ($("#alert-slack-enabled")) $("#alert-slack-enabled").checked = Boolean(cfg.alert_slack_enabled);
  if ($("#alert-slack-webhook")) {
    $("#alert-slack-webhook").value = "";
    $("#alert-slack-webhook").placeholder = cfg.alert_slack_configured
      ? `${cfg.alert_slack_webhook} (leave blank to keep)`
      : "https://hooks.slack.com/services/…";
  }
  if ($("#alert-discord-enabled")) $("#alert-discord-enabled").checked = Boolean(cfg.alert_discord_enabled);
  if ($("#alert-discord-webhook")) {
    $("#alert-discord-webhook").value = "";
    $("#alert-discord-webhook").placeholder = cfg.alert_discord_configured
      ? `${cfg.alert_discord_webhook} (leave blank to keep)`
      : "https://discord.com/api/webhooks/…";
  }
  if ($("#alert-telegram-enabled")) $("#alert-telegram-enabled").checked = Boolean(cfg.alert_telegram_enabled);
  if ($("#alert-telegram-token")) {
    $("#alert-telegram-token").value = "";
    $("#alert-telegram-token").placeholder = cfg.alert_telegram_configured
      ? `${cfg.alert_telegram_bot_token} (leave blank to keep)`
      : "Bot token (123456:ABC…)";
  }
  if ($("#alert-telegram-chat-id")) {
    $("#alert-telegram-chat-id").value = cfg.alert_telegram_chat_id || "";
  }
}

async function onSaveSettings(ev) {
  ev.preventDefault();
  const status = $("#alert-settings-status");
  status.textContent = "Saving…";
  const payload = {
    alert_email: $("#alert-email").value.trim() || null,
    alert_smtp_host: $("#alert-smtp-host").value.trim() || null,
    alert_smtp_port: $("#alert-smtp-port").value ? Number($("#alert-smtp-port").value) : null,
    alert_smtp_user: $("#alert-smtp-user").value.trim() || null,
    alert_smtp_password: $("#alert-smtp-password").value || null,
    alert_webhook_url: $("#alert-webhook").value.trim() || null,
    alert_slack_enabled: Boolean($("#alert-slack-enabled")?.checked),
    alert_slack_webhook: $("#alert-slack-webhook")?.value.trim() || null,
    alert_discord_enabled: Boolean($("#alert-discord-enabled")?.checked),
    alert_discord_webhook: $("#alert-discord-webhook")?.value.trim() || null,
    alert_telegram_enabled: Boolean($("#alert-telegram-enabled")?.checked),
    alert_telegram_bot_token: $("#alert-telegram-token")?.value.trim() || null,
    alert_telegram_chat_id: $("#alert-telegram-chat-id")?.value.trim() || null,
  };
  try {
    await fetchJSON("/api/settings/alerts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    status.textContent = "Saved.";
    toast("Alert settings saved.", { type: "success" });
    $("#alert-smtp-password").value = "";
    await loadSettings();
  } catch (err) {
    status.textContent = "Error: " + err.message;
    toast(err.message, { type: "error" });
  }
  setTimeout(() => {
    if (status.textContent !== "Saving…") status.textContent = "";
  }, 3000);
}

async function onTestChannel(channel, btn) {
  if (!channel) return;
  if (btn) btn.disabled = true;
  try {
    const res = await fetchJSON("/api/alerts/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ channel }),
    });
    toast(res.detail || `Test sent via ${channel}`, { type: "success" });
  } catch (err) {
    toast(err.message, { type: "error" });
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function loadLog() {
  const box = $("#alerts-log");
  const empty = $("#alerts-empty");
  box.innerHTML = "";
  let items = [];
  try {
    items = await fetchJSON("/api/alerts?limit=100");
  } catch (_) {
    items = [];
  }
  empty.classList.toggle("hidden", items.length > 0);
  items.forEach((it) => box.append(logItem(it)));
}

function logItem(it) {
  return el(
    "div",
    { class: "alert-log-item" },
    el("span", { class: "alert-log-dot" }),
    el(
      "div",
      { class: "alert-log-body" },
      el("div", { class: "alert-log-reason" }, `${it.symbol}: ${it.reason}`),
      el("div", { class: "alert-log-meta" }, (it.timestamp || "").replace("T", " "))
    )
  );
}
