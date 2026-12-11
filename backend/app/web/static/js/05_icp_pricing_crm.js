async function loadPricingConfig() {
  try {
    const cfg = await fetchJson("/api/v1/scoring/pricing-config");
    document.getElementById("cfg-working-days").value = cfg.working_days_per_month;
    document.getElementById("cfg-pick-pack").value = Number(cfg.pick_pack_fee_eur).toFixed(2);
    document.getElementById("cfg-storage").value = Number(cfg.monthly_storage_fee_eur).toFixed(2);
    document.getElementById("cfg-base-fee").value = Number(cfg.monthly_base_fee_eur).toFixed(2);
    document.getElementById("cfg-target-rev").value = Number(cfg.target_monthly_revenue_eur).toFixed(2);
  } catch (_err) {
    // Optional beim Start
  }
}

function renderOrderBracketPills() {
  document.querySelectorAll("#order-range-pills .filter-pill").forEach((p) => {
    p.classList.toggle("active", selectedOrderBrackets.has(p.dataset.orderRange));
  });
}

document.getElementById("btn-save-pricing").addEventListener("click", async () => {
  const btn = document.getElementById("btn-save-pricing");
  setButtonLoading(btn, true);
  try {
    await fetchJson("/api/v1/scoring/pricing-config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        working_days_per_month: Number(document.getElementById("cfg-working-days").value),
        pick_pack_fee_eur: Number(document.getElementById("cfg-pick-pack").value),
        monthly_storage_fee_eur: Number(document.getElementById("cfg-storage").value),
        monthly_base_fee_eur: Number(document.getElementById("cfg-base-fee").value),
        target_monthly_revenue_eur: Number(document.getElementById("cfg-target-rev").value),
      }),
    });
    const res = await fetchJson("/api/v1/scoring/rescore-all", { method: "POST" });
    showToast(`Preismodell gespeichert & ${res.rescored_count} Leads neu berechnet.`);
    await refreshAll();
  } catch (err) {
    showToast(`Preismodell-Fehler: ${err.message}`, "error");
  } finally {
    setButtonLoading(btn, false);
  }
});

async function loadIcpProfile() {
  try {
    const prof = await fetchJson("/api/v1/scoring/icp-profiles/active");
    activeIcpProfileCache = prof;
    const cfg = prof.config || {};
    selectedOrderBrackets.clear();
    (cfg.target_monthly_order_brackets || ["500_1500", "1500_4000"]).forEach((b) =>
      selectedOrderBrackets.add(b)
    );
    renderOrderBracketPills();
    document.getElementById("icp-min-sku").value = cfg.min_sku_count ?? 20;
    document.getElementById("icp-max-sku").value = cfg.max_sku_count ?? 500;
    if (cfg.target_monthly_revenue_eur) {
      document.getElementById("cfg-target-rev").value = Number(cfg.target_monthly_revenue_eur);
    }
  } catch (_err) {
    // Optional
  }
}

document.getElementById("btn-save-icp").addEventListener("click", async () => {
  const btn = document.getElementById("btn-save-icp");
  setButtonLoading(btn, true);
  try {
    const prof = activeIcpProfileCache || (await fetchJson("/api/v1/scoring/icp-profiles/active"));
    const brackets = Array.from(selectedOrderBrackets);
    if (brackets.length === 0) {
      showToast("Bitte mindestens einen Bestell-Korridor wählen.", "error");
      return;
    }
    const targetRev = Number(document.getElementById("cfg-target-rev").value || 2500);
    const minRev = Number(document.getElementById("filter-min-revenue").value || 0);
    const nextConfig = {
      ...(prof.config || {}),
      target_monthly_order_brackets: brackets,
      min_sku_count: Number(document.getElementById("icp-min-sku").value),
      max_sku_count: Number(document.getElementById("icp-max-sku").value),
      min_monthly_revenue_eur: minRev,
      target_monthly_revenue_eur: targetRev,
    };
    const updated = await fetchJson(`/api/v1/scoring/icp-profiles/${prof.profile_key}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ config: nextConfig }),
    });
    activeIcpProfileCache = updated;
    await fetchJson("/api/v1/scoring/pricing-config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_monthly_revenue_eur: targetRev }),
    });
    const rescore = await fetchJson("/api/v1/scoring/rescore-all", { method: "POST" });
    showToast(`Wunschprofil angewendet – ${rescore.rescored_count} Leads nach Nähe neu bewertet.`);
    await refreshAll();
  } catch (err) {
    showToast(`Speichern fehlgeschlagen: ${err.message}`, "error");
  } finally {
    setButtonLoading(btn, false);
  }
});

let activeCrmIntegrations = [];

function getSelectedCrmProvider() {
  const sel = document.getElementById("crm-export-provider");
  return sel ? sel.value : "hubspot";
}

function getSelectedCrmLabel() {
  const sel = document.getElementById("crm-export-provider");
  if (!sel || sel.selectedIndex < 0) return "CRM";
  const opt = sel.options[sel.selectedIndex];
  return opt && opt.value ? opt.textContent : "CRM";
}

async function loadActiveCrmOptions() {
  const sel = document.getElementById("crm-export-provider");
  if (!sel) return;
  try {
    const items = await fetchJson("/api/v1/integrations");
    activeCrmIntegrations = items.filter((i) => i.is_connected && i.category === "CRM");
    if (activeCrmIntegrations.length === 0) {
      sel.innerHTML = '<option value="hubspot">HubSpot CRM (im Profil verbinden)</option>';
    } else {
      sel.innerHTML = activeCrmIntegrations
        .map((i) => `<option value="${escapeHtml(i.provider)}">${escapeHtml(i.display_name)}</option>`)
        .join("");
    }
  } catch (_err) {
    sel.innerHTML = '<option value="hubspot">HubSpot CRM</option>';
  }
}

async function syncSingleLeadToHubspot(entityId, domainName) {
  const provider = getSelectedCrmProvider() || "hubspot";
  try {
    const res = await fetchJson(`/api/v1/crm/entities/${entityId}/sync?provider=${encodeURIComponent(provider)}`, {
      method: "POST",
    });
    if (res.sync_status === "synced") {
      showToast(`CRM-Export (${provider}) erfolgreich für ${domainName} (${res.last_action}, ID: ${res.external_object_id}).`);
    } else {
      showToast(`CRM-Export fehlgeschlagen für ${domainName}: ${res.last_error || "Fehler"}`, "error");
    }
  } catch (err) {
    showToast(`CRM-Export Fehler: ${err.message}`, "error");
  }
}

document.getElementById("btn-sync-crm-batch").addEventListener("click", async () => {
  const provider = getSelectedCrmProvider() || "hubspot";
  const btn = document.getElementById("btn-sync-crm-batch");
  setButtonLoading(btn, true);
  try {
    const res = await fetchJson("/api/v1/crm/sync-qualified", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider, limit: 50, force_resync: false }),
    });
    showToast(
      `CRM-Export (${provider}): ${res.created} neu, ${res.updated} aktualisiert, ${res.skipped} unverändert, ${res.failed} fehlgeschlagen.`
    );
  } catch (err) {
    showToast(`CRM-Export Fehler: ${err.message}`, "error");
  } finally {
    setButtonLoading(btn, false);
  }
});

document.getElementById("crm-export-provider").addEventListener("change", loadLeads);

// Leads filters & unified order-bracket pills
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
