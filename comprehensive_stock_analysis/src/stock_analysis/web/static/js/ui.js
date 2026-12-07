// Shared UI primitives: toasts, accessible confirm modal, actionable empty states, and skeletons.
import { $, el } from "./util.js";

function svgIcon(id) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", `#${id}`);
  svg.append(use);
  return svg;
}

export function toast(message, { tone = "info", actionLabel = null, onAction = null, duration = 4200 } = {}) {
  let stack = $("#toast-stack");
  if (!stack) {
    stack = el("div", { id: "toast-stack", class: "toast-stack", "aria-live": "polite", "aria-atomic": "true" });
    document.body.append(stack);
  }
  const node = el("div", { class: `toast tone-${tone}` },
    el("span", { class: "toast-msg" }, message));

  let timer = null;
  const dismiss = () => {
    if (timer) clearTimeout(timer);
    node.remove();
  };

  if (actionLabel && typeof onAction === "function") {
    node.append(el("button", {
      type: "button",
      class: "btn btn-ghost btn-xs toast-act",
      onclick: () => {
        dismiss();
        onAction();
      },
    }, actionLabel));
  }
  node.append(el("button", {
    type: "button",
    class: "btn btn-ghost btn-xs",
    "aria-label": "Dismiss",
    onclick: dismiss,
  }, svgIcon("ic-close")));

  stack.append(node);
  if (duration > 0) timer = setTimeout(dismiss, duration);
  return dismiss;
}

export function confirmModal({ title, body, confirmLabel = "Confirm", cancelLabel = "Cancel", tone = "primary" } = {}) {
  return new Promise((resolve) => {
    const dlg = el("dialog", { class: "modal-dialog" });
    let settled = false;
    const finish = (val) => {
      if (settled) return;
      settled = true;
      try { dlg.close(); } catch (_) { /* noop */ }
      dlg.remove();
      resolve(val);
    };

    const confirmCls = tone === "danger" ? "btn btn-sm btn-danger-solid" : "btn btn-sm btn-primary";
    dlg.append(
      el("h3", { class: "modal-title" }, title || "Confirm"),
      el("p", { class: "modal-body" }, body || ""),
      el("div", { class: "modal-actions" },
        el("button", { type: "button", class: "btn btn-sm btn-secondary", onclick: () => finish(false) }, cancelLabel),
        el("button", { type: "button", class: confirmCls, onclick: () => finish(true) }, confirmLabel),
      ),
    );
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); finish(false); });
    dlg.addEventListener("click", (e) => { if (e.target === dlg) finish(false); });
    document.body.append(dlg);
    dlg.showModal();
  });
}

export function emptyState({ icon = "ic-chart", title, subtitle = "", actionLabel = null, onAction = null } = {}) {
  const card = el("div", { class: "empty-card" },
    el("div", { class: "empty-card-icon" }, svgIcon(icon)),
    el("div", { class: "empty-card-title" }, title || "Nothing here yet"),
    subtitle ? el("div", { class: "empty-card-sub" }, subtitle) : null);
  if (actionLabel && typeof onAction === "function") {
    card.append(el("button", { type: "button", class: "btn btn-secondary btn-sm", onclick: onAction }, actionLabel));
  }
  return card;
}

export function mountEmptyState(host, opts) {
  if (!host) return;
  host.innerHTML = "";
  host.classList.remove("empty-state");
  host.append(emptyState(opts));
}

export function skeletonCards(count = 4) {
  const frag = document.createDocumentFragment();
  for (let i = 0; i < count; i++) frag.append(el("div", { class: "skeleton sk-card" }));
  return frag;
}

export function skeletonRows(count = 4, colspan = 7) {
  const frag = document.createDocumentFragment();
  for (let i = 0; i < count; i++) {
    frag.append(el("tr", {}, el("td", { colspan: String(colspan) }, el("div", { class: "skeleton sk-row" }))));
  }
  return frag;
}
