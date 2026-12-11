const DIMENSION_META = {
  shipping_volume: { label: "Monatliche Bestellungen", max: 35 },
  product_storage_fit: { label: "SKU-Anzahl & Plattform", max: 25 },
  outsourcing_potential: { label: "Fulfillment / Outsourcing", max: 20 },
  geographic_fit: { label: "Geografische Eignung", max: 10 },
  growth_potential: { label: "Wachstumspotenzial", max: 5 },
  decision_maker_reachability: { label: "Entscheider-Erreichbarkeit", max: 5 },
  shop_fit: { label: "Shop-Fit (v1)", max: 25 },
  platform_fit: { label: "Plattform-Fit (v1)", max: 20 },
  geo_legal_fit: { label: "Geo/Legal-Fit (v1)", max: 20 },
  fulfillment_need: { label: "Fulfillment-Bedarf (v1)", max: 25 },
  reachability_data_quality: { label: "Erreichbarkeit (v1)", max: 10 },
};

const ORDER_RANGE_LABELS = {
  under_500: "unter 500/Mon.",
  "500_1500": "500–1.500/Mon.",
  "1500_4000": "1.500–4.000/Mon.",
  "4000_plus": "4.000+/Mon.",
  unknown: "unbekannt",
};

const LEAD_TYPE_LABELS = {
  new_fulfillment: "New Fulfillment",
  fulfillment_switch: "Fulfillment Switch",
  unknown: "Unbekannt",
};

const EVIDENCE_TYPE_LABELS = {
  verified: "Belegt",
  inferred: "Abgeleitet",
  estimated: "Geschätzt",
  unknown: "Unbekannt",
};

let activeIcpProfileCache = null;

function formatEur(val) {
  if (val === null || val === undefined || val === "") return "–";
  return `${Number(val).toLocaleString("de-DE", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} €`;
}

function evBadge(evType) {
  const key = evType || "unknown";
  const label = EVIDENCE_TYPE_LABELS[key] || key;
  return `<span class="badge ev-badge-${escapeHtml(key)}">${escapeHtml(label)}</span>`;
}

const PRESET_CATEGORIES = [
  "Naturkosmetik",
  "Kaffee",
  "Tee",
  "Nahrungsergänzung",
  "Duftkerzen",
  "Tierbedarf",
  "Feinkost",
  "Wohndeko",
  "Outdoor",
  "Babybedarf",
  "Geschenkideen",
  "Wein",
  "Sport & Fitness",
  "Gewürze",
  "Mode & Accessoires",
  "Schmuck",
  "Hundezubehör",
  "Spielzeug",
  "Schreibwaren",
  "Fahrrad & E-Bike",
  "Garten & Pflanzen",
  "Küche & Haushalt",
  "Elektronik-Zubehör",
  "Pflege & Hygiene",
];

const PRESET_INTENTS = [
  "Onlineshop",
  "Shopify Shop",
  "online kaufen",
];

const selectedCategories = new Set(PRESET_CATEGORIES.slice(0, 10));
const selectedIntents = new Set(["Onlineshop"]);
let pollTimer = null;
let currentTab = "leads";
const selectedOrderBrackets = new Set(["500_1500", "1500_4000"]);
let currentUser = null;

function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(message, type = "success") {
  const el = document.getElementById("toast");
  const msgEl = document.getElementById("toast-message");
  if (msgEl) msgEl.textContent = message;
  else el.textContent = message;
  el.className = `toast visible ${type}`;
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.remove("visible"), 7000);
}

document.getElementById("toast-close").addEventListener("click", () => {
  document.getElementById("toast").classList.remove("visible");
  clearTimeout(window.__toastTimer);
});

let confirmResolver = null;
function closeConfirmModal(result) {
  const backdrop = document.getElementById("confirm-modal-backdrop");
  if (backdrop) {
    backdrop.classList.remove("open");
    backdrop.setAttribute("aria-hidden", "true");
  }
  if (confirmResolver) {
    const resolve = confirmResolver;
    confirmResolver = null;
    resolve(result);
  }
}

function confirmAction({ title, message, confirmLabel = "Bestätigen", danger = true }) {
  return new Promise((resolve) => {
    confirmResolver = resolve;
    const backdrop = document.getElementById("confirm-modal-backdrop");
    document.getElementById("confirm-modal-title").textContent = title;
    document.getElementById("confirm-modal-message").textContent = message;
    const okBtn = document.getElementById("btn-confirm-ok");
    okBtn.textContent = confirmLabel;
    okBtn.className = danger ? "btn btn-danger btn-sm" : "btn btn-primary btn-sm";
    backdrop.classList.add("open");
    backdrop.setAttribute("aria-hidden", "false");
    okBtn.focus();
  });
}

document.getElementById("btn-confirm-cancel").addEventListener("click", () => closeConfirmModal(false));
document.getElementById("btn-confirm-ok").addEventListener("click", () => closeConfirmModal(true));
document.getElementById("confirm-modal-backdrop").addEventListener("click", (e) => {
  if (e.target.id === "confirm-modal-backdrop") closeConfirmModal(false);
});

async function fetchJson(url, options = {}) {
  const resp = await fetch(url, options);
  const text = await resp.text();
  const data = text ? JSON.parse(text) : null;
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    if (data && data.detail) {
      if (typeof data.detail === "string") {
        detail = data.detail;
      } else if (Array.isArray(data.detail)) {
        detail = data.detail
          .map((item) => (item && item.msg ? `${(item.loc || []).join(".")}: ${item.msg}` : JSON.stringify(item)))
          .join("; ");
      } else {
        detail = JSON.stringify(data.detail);
      }
    }
    throw new Error(detail);
  }
  return data;
}

function updateBannerToLeadsVisibility() {
  const btn = document.getElementById("btn-banner-to-leads");
  if (btn) {
    btn.style.display = currentTab === "leads" ? "none" : "inline-flex";
  }
}

function switchTab(tabName) {
  currentTab = tabName;
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  const headerProfileBtn = document.getElementById("btn-header-profile");
  if (headerProfileBtn) {
    headerProfileBtn.classList.toggle("active", tabName === "profile");
  }
  document.getElementById("view-leads").classList.toggle("active", tabName === "leads");
  document.getElementById("view-discovery").classList.toggle("active", tabName === "discovery");
  document.getElementById("view-profile").classList.toggle("active", tabName === "profile");
  updateBannerToLeadsVisibility();
  if (tabName === "discovery") {
    loadOverview();
    loadPipelineWorkflowStatus();
    refreshCampaignPreview();
    loadQueriesHistory();
  } else if (tabName === "profile") {
    loadProfileAndIntegrations();
    loadIcpProfile();
    loadPricingConfig();
  } else {
    loadOverview();
    loadLeads();
  }
}
