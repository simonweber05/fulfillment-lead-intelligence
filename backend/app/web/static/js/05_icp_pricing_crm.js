function renderOrderBracketPills() {
  document.querySelectorAll("#order-range-pills .filter-pill").forEach((p) => {
    p.classList.toggle("active", selectedOrderBrackets.has(p.dataset.orderRange));
  });
}

async function loadIcpProfile() {
  if (!currentUser) return;
  try {
    const cfg = await fetchJson("/api/v1/saas/icp-weights");
    activeIcpConfigCache = cfg;
    selectedOrderBrackets.clear();
    (cfg.target_monthly_order_brackets || ["500_1500", "1500_4000"]).forEach((b) =>
      selectedOrderBrackets.add(b)
    );
    renderOrderBracketPills();
    document.getElementById("icp-min-sku").value = cfg.min_sku_count ?? 20;
    document.getElementById("icp-max-sku").value = cfg.max_sku_count ?? 500;
    if (cfg.target_monthly_revenue_eur !== undefined) {
      document.getElementById("cfg-target-rev").value = Number(cfg.target_monthly_revenue_eur);
    }
    document.getElementById("cfg-working-days").value = cfg.working_days_per_month ?? 22;
    document.getElementById("cfg-pick-pack").value = Number(cfg.pick_pack_fee_eur ?? 2.5).toFixed(2);
    document.getElementById("cfg-storage").value = Number(cfg.monthly_storage_fee_eur ?? 30.0).toFixed(2);
    document.getElementById("cfg-base-fee").value = Number(cfg.monthly_base_fee_eur ?? 0.0).toFixed(2);
  } catch (_err) {
    // Optional
  }
}

async function saveTenantIcpAndPricing(triggerBtnId, toastPrefix) {
  if (!hasProOrAbove()) {
    showToast("Individuelles ICP-Scoring & Preismodell sind ab dem Pro-Plan verfügbar.", "error");
    switchTab("profile");
    return;
  }
  const btn = document.getElementById(triggerBtnId);
  setButtonLoading(btn, true);
  try {
    const baseCfg = activeIcpConfigCache || (await fetchJson("/api/v1/saas/icp-weights"));
    const brackets = Array.from(selectedOrderBrackets);
    if (brackets.length === 0) {
      showToast("Bitte mindestens einen Bestell-Korridor wählen.", "error");
      return;
    }
    const nextConfig = {
      ...baseCfg,
      target_monthly_order_brackets: brackets,
      min_sku_count: Number(document.getElementById("icp-min-sku").value || 20),
      max_sku_count: Number(document.getElementById("icp-max-sku").value || 500),
      min_monthly_revenue_eur: Number(document.getElementById("filter-min-revenue").value || 0),
      target_monthly_revenue_eur: Number(document.getElementById("cfg-target-rev").value || 2500),
      working_days_per_month: Number(document.getElementById("cfg-working-days").value || 22),
      pick_pack_fee_eur: Number(document.getElementById("cfg-pick-pack").value || 2.5),
      monthly_storage_fee_eur: Number(document.getElementById("cfg-storage").value || 30.0),
      monthly_base_fee_eur: Number(document.getElementById("cfg-base-fee").value || 0.0),
    };
    const res = await fetchJson("/api/v1/saas/icp-weights", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(nextConfig),
    });
    activeIcpConfigCache = res.icp_weights;
    showToast(`${toastPrefix} (${res.rescored_profiles} gespeicherte Profile aktualisiert).`);
    await refreshAll();
  } catch (err) {
    showToast(`Speichern fehlgeschlagen: ${err.message}`, "error");
  } finally {
    setButtonLoading(btn, false);
  }
}

document.getElementById("btn-save-icp").addEventListener("click", () =>
  saveTenantIcpAndPricing("btn-save-icp", "Wunschprofil angewendet")
);

document.getElementById("btn-save-pricing").addEventListener("click", () =>
  saveTenantIcpAndPricing("btn-save-pricing", "Preismodell angewendet")
);

async function loadActiveCrmOptions() {
  const sel = document.getElementById("crm-export-provider");
  if (!sel) return;
  if (!hasAgencyOrAdmin()) {
    sel.innerHTML = '<option value="hubspot">HubSpot CRM (Agency)</option>';
    return;
  }
  try {
    const hs = await fetchJson("/api/v1/saas/integrations/hubspot");
    sel.innerHTML = hs.is_connected
      ? '<option value="hubspot">HubSpot CRM ✓</option>'
      : '<option value="hubspot">HubSpot CRM (im Profil verbinden)</option>';
  } catch (_err) {
    sel.innerHTML = '<option value="hubspot">HubSpot CRM</option>';
  }
}

async function syncSingleLeadToHubspot(shopId, domainName) {
  if (!hasAgencyOrAdmin()) {
    showToast("Direkter HubSpot-CRM-Sync ist im Agency-Plan verfügbar.", "error");
    switchTab("profile");
    return;
  }
  try {
    const res = await fetchJson(`/api/v1/saas/shops/${shopId}/sync-hubspot`, {
      method: "POST",
    });
    if (res.sync_status === "synced") {
      showToast(`HubSpot-Sync erfolgreich für ${domainName} (${res.action}, ID: ${res.hubspot_company_id}).`);
      await loadLeads(false);
    } else {
      showToast(`HubSpot-Sync fehlgeschlagen für ${domainName}: ${res.error || "Fehler"}`, "error");
    }
  } catch (err) {
    showToast(`HubSpot-Sync Fehler: ${err.message}`, "error");
  }
}

document.getElementById("btn-sync-crm-batch").addEventListener("click", async () => {
  if (!hasAgencyOrAdmin()) {
    showToast("Direkter HubSpot-CRM-Sync ist im Agency-Plan verfügbar.", "error");
    switchTab("profile");
    return;
  }
  const btn = document.getElementById("btn-sync-crm-batch");
  setButtonLoading(btn, true);
  try {
    const res = await fetchJson("/api/v1/saas/shops/sync-hubspot-batch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ limit: 50, qualified_only: true }),
    });
    showToast(
      `HubSpot Batch-Export: ${res.created} neu, ${res.updated} aktualisiert, ${res.skipped} übersprungen, ${res.failed} fehlgeschlagen.`
    );
    await loadLeads(false);
  } catch (err) {
    showToast(`CRM-Export Fehler: ${err.message}`, "error");
  } finally {
    setButtonLoading(btn, false);
  }
});

document.getElementById("order-range-pills").addEventListener("click", (e) => {
  const pill = e.target.closest("[data-order-range]");
  if (!pill) return;
  const val = pill.dataset.orderRange;
  if (selectedOrderBrackets.has(val) && selectedOrderBrackets.size > 1) {
    selectedOrderBrackets.delete(val);
  } else {
    selectedOrderBrackets.add(val);
  }
  renderOrderBracketPills();
  if (document.getElementById("filter-strict-orders").checked) {
    loadLeads();
  }
});

document.getElementById("filter-strict-orders").addEventListener("change", () => loadLeads(true));
document.getElementById("filter-min-revenue").addEventListener("input", () => {
  clearTimeout(window.__revFilterTimer);
  window.__revFilterTimer = setTimeout(() => loadLeads(true), 250);
});
document.getElementById("filter-sku").addEventListener("change", () => loadLeads(true));
document.getElementById("filter-tier").addEventListener("change", () => loadLeads(true));
document.getElementById("filter-lead-type").addEventListener("change", () => loadLeads(true));
document.getElementById("filter-platform").addEventListener("change", () => loadLeads(true));
document.getElementById("filter-qualified").addEventListener("change", () => loadLeads(true));
document.getElementById("filter-unlocked")?.addEventListener("change", () => loadLeads(true));
document.getElementById("leads-sort-by").addEventListener("change", () => loadLeads(true));
document.getElementById("leads-page-size").addEventListener("change", () => loadLeads(true));
document.getElementById("btn-page-prev").addEventListener("click", () => {
  if (leadsPage > 1) {
    leadsPage -= 1;
    loadLeads(false);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
});
document.getElementById("btn-page-next").addEventListener("click", () => {
  const pageSize = Number(document.getElementById("leads-page-size").value);
  const totalPages = pageSize > 0 ? Math.max(1, Math.ceil(leadsTotalCount / pageSize)) : 1;
  if (leadsPage < totalPages) {
    leadsPage += 1;
    loadLeads(false);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
});
