// LLM configuration view. Choices are local to this browser and apply to new runs.
import { $, fetchJSON } from "./util.js";
import { toast } from "./ui.js";

const STORAGE_KEY = "llm-selection";
let options = null;

function savedSelection() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}") || {};
  } catch (_) {
    return {};
  }
}

export function getLLMSelection() {
  const saved = savedSelection();
  const rawCats = saved.category_models || {};
  const category_models = {};
  for (const [cat, ov] of Object.entries(rawCats)) {
    const provider = String(ov?.provider || "").trim();
    const model = String(ov?.model || "").trim();
    if (provider || model) {
      category_models[cat] = {
        ...(provider ? { provider } : {}),
        ...(model ? { model } : {}),
      };
    }
  }
  return {
    llm_provider: saved.llm_provider || null,
    model: saved.model || null,
    category_models: Object.keys(category_models).length ? category_models : null,
  };
}

function modelsForProvider(providerId) {
  if (!options) return [];
  const selected = (options.providers || []).find((item) => item.id === providerId);
  return selected?.models || [];
}

function fillDatalist(datalist, models) {
  datalist.replaceChildren(
    ...models.map((model) => {
      const option = document.createElement("option");
      option.value = model;
      return option;
    }),
  );
}

function renderCategoryRows(savedCategories) {
  const grid = $("#settings-category-grid");
  if (!grid) return;
  const categories = options?.categories || [];
  grid.replaceChildren();
  for (const cat of categories) {
    const row = document.createElement("div");
    row.className = "settings-category-row";

    const meta = document.createElement("div");
    meta.className = "settings-category-meta";
    const title = document.createElement("div");
    title.className = "settings-category-title";
    title.textContent = cat.label;
    const desc = document.createElement("div");
    desc.className = "settings-category-desc";
    desc.textContent = cat.description;
    meta.append(title, desc);

    const controls = document.createElement("div");
    controls.className = "settings-category-controls";

    const providerSelect = document.createElement("select");
    providerSelect.dataset.catProvider = cat.id;
    providerSelect.setAttribute("aria-label", `${cat.label} provider`);
    const inheritOpt = document.createElement("option");
    inheritOpt.value = "";
    inheritOpt.textContent = "Use global / default";
    providerSelect.appendChild(inheritOpt);
    for (const provider of options.providers || []) {
      const option = document.createElement("option");
      option.value = provider.id;
      option.textContent = provider.label;
      providerSelect.appendChild(option);
    }

    const savedOv = savedCategories?.[cat.id] || {};
    providerSelect.value = savedOv.provider || "";

    const datalistId = `settings-cat-models-${cat.id}`;
    const modelInput = document.createElement("input");
    modelInput.type = "text";
    modelInput.dataset.catModel = cat.id;
    modelInput.setAttribute("list", datalistId);
    modelInput.setAttribute("aria-label", `${cat.label} model`);
    modelInput.value = savedOv.model || "";

    const datalist = document.createElement("datalist");
    datalist.id = datalistId;

    controls.append(providerSelect, modelInput, datalist);
    row.append(meta, controls);
    grid.appendChild(row);

    providerSelect.addEventListener("change", () =>
      updateCategorySuggestions(cat, true),
    );
    updateCategorySuggestions(cat, false);
  }
}

function updateCategorySuggestions(cat, resetModel) {
  if (!options) return;
  const providerSelect = document.querySelector(`[data-cat-provider="${cat.id}"]`);
  const modelInput = document.querySelector(`[data-cat-model="${cat.id}"]`);
  const datalist = document.getElementById(`settings-cat-models-${cat.id}`);
  if (!providerSelect || !modelInput || !datalist) return;

  const globalProvider = $("#settings-llm-provider")?.value || "";
  const effectiveProvider = providerSelect.value || globalProvider;
  const models = modelsForProvider(effectiveProvider);
  fillDatalist(datalist, models);

  if (resetModel) {
    modelInput.value = providerSelect.value ? (models[0] || "") : "";
  }
  modelInput.placeholder = providerSelect.value
    ? (models[0] || "Enter a model ID")
    : `${cat.default_provider} · ${cat.default_model}`;
}

export async function initSettings() {
  const providerSelect = $("#settings-llm-provider");
  if (!providerSelect) return;
  try {
    options = await fetchJSON("/api/llm/options");
    for (const provider of options.providers || []) {
      const option = document.createElement("option");
      option.value = provider.id;
      option.textContent = provider.label;
      providerSelect.appendChild(option);
    }
    const saved = savedSelection();
    providerSelect.value = saved.llm_provider || "";
    $("#settings-llm-model").value = saved.model || "";
    renderCategoryRows(saved.category_models);
    updateModelSuggestions(false);
    $("#settings-llm-provider").addEventListener("change", () => {
      updateModelSuggestions(true);
      for (const cat of options?.categories || []) {
        updateCategorySuggestions(cat, false);
      }
    });
    $("#settings-form").addEventListener("submit", saveSettings);
    $("#settings-reset").addEventListener("click", resetSettings);
  } catch (err) {
    showSettingsStatus(err.message || "Could not load model configuration", true);
  }
}

function updateModelSuggestions(resetModel) {
  if (!options) return;
  const provider = $("#settings-llm-provider").value;
  const models = modelsForProvider(provider);
  fillDatalist($("#settings-llm-models"), models);
  const modelInput = $("#settings-llm-model");
  if (resetModel) modelInput.value = models[0] || "";
  modelInput.placeholder = provider ? (models[0] || "Enter a model ID") : (options.default_model || "Configured default");
}

function saveSettings(event) {
  event.preventDefault();
  const category_models = {};
  for (const cat of options?.categories || []) {
    const provEl = document.querySelector(`[data-cat-provider="${cat.id}"]`);
    const modEl = document.querySelector(`[data-cat-model="${cat.id}"]`);
    const provider = (provEl?.value || "").trim();
    const model = (modEl?.value || "").trim();
    if (provider || model) {
      category_models[cat.id] = { provider, model };
    }
  }
  const selection = {
    llm_provider: $("#settings-llm-provider").value,
    model: $("#settings-llm-model").value.trim(),
    category_models,
  };
  localStorage.setItem(STORAGE_KEY, JSON.stringify(selection));
  showSettingsStatus("Saved for new analyses");
  toast("LLM settings saved", { type: "success" });
}

function resetSettings() {
  localStorage.removeItem(STORAGE_KEY);
  $("#settings-llm-provider").value = "";
  $("#settings-llm-model").value = "";
  for (const cat of options?.categories || []) {
    const provEl = document.querySelector(`[data-cat-provider="${cat.id}"]`);
    const modEl = document.querySelector(`[data-cat-model="${cat.id}"]`);
    if (provEl) provEl.value = "";
    if (modEl) modEl.value = "";
    updateCategorySuggestions(cat, false);
  }
  updateModelSuggestions(false);
  showSettingsStatus("Using configured defaults");
  toast("Reset to configured LLM defaults", { type: "info" });
}

function showSettingsStatus(message, error = false) {
  const status = $("#settings-status");
  if (!status) return;
  status.textContent = message;
  status.classList.toggle("error", error);
  status.classList.remove("hidden");
}
