function resetAllLeadFilters() {
  document.getElementById("leads-search-input").value = "";
  document.getElementById("filter-strict-orders").checked = false;
  document.getElementById("filter-min-revenue").value = "";
  document.getElementById("filter-sku").value = "";
  document.getElementById("filter-tier").value = "";
  document.getElementById("filter-lead-type").value = "";
  document.getElementById("filter-platform").value = "";
  document.getElementById("filter-qualified").checked = false;
  document.getElementById("leads-sort-by").value = "score_desc";
  loadLeads(true);
}

document.getElementById("btn-reset-filters").addEventListener("click", resetAllLeadFilters);

document.getElementById("leads-search-input").addEventListener("input", () => {
  renderActiveFilterChips();
  clearTimeout(window.__leadSearchTimer);
  window.__leadSearchTimer = setTimeout(() => loadLeads(true), 250);
});

document.getElementById("btn-clear-search").addEventListener("click", () => {
  const input = document.getElementById("leads-search-input");
  input.value = "";
  input.focus();
  loadLeads(true);
});

document.getElementById("active-filter-chips").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-remove-filter]");
  if (!btn) return;
  const key = btn.dataset.removeFilter;
  if (key === "all") {
    resetAllLeadFilters();
    return;
  }
  if (key === "search") document.getElementById("leads-search-input").value = "";
  if (key === "tier") document.getElementById("filter-tier").value = "";
  if (key === "platform") document.getElementById("filter-platform").value = "";
  if (key === "lead_type") document.getElementById("filter-lead-type").value = "";
  if (key === "sku") document.getElementById("filter-sku").value = "";
  if (key === "min_rev") document.getElementById("filter-min-revenue").value = "";
  if (key === "qualified") document.getElementById("filter-qualified").checked = false;
  if (key === "strict_orders") document.getElementById("filter-strict-orders").checked = false;
  loadLeads(true);
});

document.getElementById("category-search").addEventListener("input", renderChips);

document.querySelectorAll(".step-tab").forEach((btn) => {
  btn.addEventListener("click", () => switchDiscoveryStep(btn.dataset.step));
});
document.getElementById("btn-goto-step-2").addEventListener("click", () => switchDiscoveryStep(2));
document.getElementById("btn-back-step-1").addEventListener("click", () => switchDiscoveryStep(1));
document.getElementById("btn-goto-step-3").addEventListener("click", () => switchDiscoveryStep(3));
document.getElementById("btn-back-step-2").addEventListener("click", () => switchDiscoveryStep(2));

document.getElementById("step1-dfs-badge").addEventListener("click", (e) => {
  e.stopPropagation();
  switchTab("profile");
});

document.getElementById("btn-step3-to-leads").addEventListener("click", () => switchTab("leads"));

document.getElementById("btn-step3-rescore").addEventListener("click", async () => {
  const btn = document.getElementById("btn-step3-rescore");
  setButtonLoading(btn, true);
  try {
    const res = await fetchJson("/api/v1/scoring/rescore-all", { method: "POST" });
    showToast(`Schritt 3 fertig: ${res.rescored_count} Shops neu bewertet.`);
    await loadPipelineWorkflowStatus();
    await refreshAll();
  } catch (err) {
    showToast(`Bewertung fehlgeschlagen: ${err.message}`, "error");
  } finally {
    setButtonLoading(btn, false);
  }
});

document.getElementById("btn-batch-enrich").addEventListener("click", async () => {
  const limit = Number(document.getElementById("step2-batch-limit").value || 50);
  const btn = document.getElementById("btn-batch-enrich");
  setButtonLoading(btn, true);
  try {
    const res = await fetchJson(`/api/v1/pipeline/batch/enqueue-unanalyzed?limit=${limit}&max_subpages=3`, {
      method: "POST",
    });
    showToast(
      `Schritt 2 gestartet: ${res.enqueued_count} neue Shops zur Analyse eingereiht (${res.already_queued_count} bereits in Queue).`
    );
    await loadQueueStatus();
    await loadPipelineWorkflowStatus();
    await refreshAll();
  } catch (err) {
    showToast(`Analyse-Start fehlgeschlagen: ${err.message}`, "error");
  } finally {
    setButtonLoading(btn, false);
  }
});

document.getElementById("view-mode-toggle").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-view-mode]");
  if (!btn) return;
  leadsViewMode = btn.dataset.viewMode === "table" ? "table" : "cards";
  localStorage.setItem("fli_leads_view_mode", leadsViewMode);
  updateViewModeToggleUI();
  renderCurrentLeads();
});
updateViewModeToggleUI();

document.getElementById("bulk-select-all").addEventListener("change", (e) => {
  const checked = e.target.checked;
  currentPageLeads.forEach((lead) => {
    if (checked) selectedLeadIds.add(lead.web_entity_public_id);
    else selectedLeadIds.delete(lead.web_entity_public_id);
  });
  document.querySelectorAll(".lead-select-cb[data-select-entity]").forEach((cb) => {
    cb.checked = checked;
    const card = cb.closest(".lead-card, tr");
    if (card) card.classList.toggle("selected", checked);
  });
  updateBulkActionBar();
});

document.getElementById("btn-bulk-clear").addEventListener("click", () => {
  selectedLeadIds.clear();
  document.querySelectorAll(".lead-select-cb[data-select-entity]").forEach((cb) => {
    cb.checked = false;
    const card = cb.closest(".lead-card, tr");
    if (card) card.classList.remove("selected");
  });
  updateBulkActionBar();
});

document.getElementById("btn-bulk-crm").addEventListener("click", async () => {
  const ids = Array.from(selectedLeadIds);
  if (ids.length === 0) return;
  const provider = getSelectedCrmProvider() || "hubspot";
  const btn = document.getElementById("btn-bulk-crm");
  btn.disabled = true;
  let ok = 0;
  let fail = 0;
  for (const entityId of ids) {
    try {
      const res = await fetchJson(`/api/v1/crm/entities/${entityId}/sync?provider=${encodeURIComponent(provider)}`, {
        method: "POST",
      });
      if (res.sync_status === "synced") ok += 1;
      else fail += 1;
    } catch (_err) {
      fail += 1;
    }
  }
  btn.disabled = false;
  showToast(
    `Auswahl-Export (${provider}): ${ok} erfolgreich synchronisiert, ${fail} fehlgeschlagen.`,
    fail > 0 && ok === 0 ? "error" : "success"
  );
  selectedLeadIds.clear();
  updateBulkActionBar();
  await loadLeads(false);
});

document.getElementById("btn-bulk-exclude").addEventListener("click", async () => {
  const leadsById = new Map(currentPageLeads.map((l) => [l.web_entity_public_id, l]));
  const targets = Array.from(selectedLeadIds)
    .map((id) => leadsById.get(id))
    .filter(Boolean);
  if (targets.length === 0) return;
  const confirmed = await confirmAction({
    title: `${targets.length} Domains sperren?`,
    message: `Möchtest du wirklich ${targets.length} ausgewählte Domains dauerhaft sperren und disqualifizieren?`,
    confirmLabel: `${targets.length} Domains sperren`,
    danger: true,
  });
  if (!confirmed) return;
  const btn = document.getElementById("btn-bulk-exclude");
  btn.disabled = true;
  let ok = 0;
  let fail = 0;
  for (const lead of targets) {
    try {
      await fetchJson(`/api/v1/domains/${lead.domain_public_id}/exclusions`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          scope: "all",
          reason_code: "manual_dashboard_exclusion",
          reason_text: "Manuell per Mehrfachauswahl gesperrt",
          created_by: "dashboard_user",
        }),
      });
      await fetchJson(`/api/v1/scoring/entities/${lead.web_entity_public_id}/score`, { method: "POST" });
      ok += 1;
    } catch (_err) {
      fail += 1;
    }
  }
  btn.disabled = false;
  selectedLeadIds.clear();
  showToast(
    `${ok} Domains gesperrt${fail > 0 ? `, ${fail} fehlgeschlagen` : ""}.`,
    fail > 0 && ok === 0 ? "error" : "success"
  );
  await refreshAll();
});

document.getElementById("leads-cards").addEventListener("change", (event) => {
  const cb = event.target.closest(".lead-select-cb[data-select-entity]");
  if (!cb) return;
  const entityId = cb.dataset.selectEntity;
  if (cb.checked) selectedLeadIds.add(entityId);
  else selectedLeadIds.delete(entityId);
  const container = cb.closest(".lead-card, tr");
  if (container) container.classList.toggle("selected", cb.checked);
  updateBulkActionBar();
});

document.getElementById("leads-cards").addEventListener("click", (event) => {
  const inspectBtn = event.target.closest(".btn-inspect");
  if (inspectBtn) {
    inspectLead(inspectBtn.dataset.entityId, inspectBtn.dataset.domain);
    return;
  }
  const crmBtn = event.target.closest(".btn-crm-single");
  if (crmBtn) {
    syncSingleLeadToHubspot(crmBtn.dataset.entityId, crmBtn.dataset.domain);
    return;
  }
  const excludeBtn = event.target.closest(".btn-exclude");
  if (excludeBtn) {
    excludeDomain(
      excludeBtn.dataset.domainId,
      excludeBtn.dataset.entityId,
      excludeBtn.dataset.domain
    );
  }
});

document.getElementById("drawer-content").addEventListener("click", async (event) => {
  const copyBtn = event.target.closest(".copy-btn[data-copy-value]");
  if (!copyBtn) return;
  const val = copyBtn.dataset.copyValue;
  try {
    await navigator.clipboard.writeText(val);
    showToast(`Kopiert: ${val}`, "info");
  } catch (_err) {
    showToast(`Kopieren fehlgeschlagen.`, "error");
  }
});

document.getElementById("btn-close-drawer").addEventListener("click", closeLeadDrawer);

document.getElementById("drawer-backdrop").addEventListener("click", (event) => {
  if (event.target.id === "drawer-backdrop") {
    closeLeadDrawer();
  }
});

document.addEventListener("keydown", (event) => {
  const confirmBackdrop = document.getElementById("confirm-modal-backdrop");
  const drawerBackdrop = document.getElementById("drawer-backdrop");
  const tag = (document.activeElement?.tagName || "").toLowerCase();
  const isEditing = tag === "input" || tag === "textarea" || tag === "select" || document.activeElement?.isContentEditable;

  if (event.key === "Escape") {
    if (confirmBackdrop && confirmBackdrop.classList.contains("open")) {
      event.preventDefault();
      closeConfirmModal(false);
      return;
    }
    if (drawerBackdrop && drawerBackdrop.classList.contains("open")) {
      event.preventDefault();
      closeLeadDrawer();
      return;
    }
  }

  if (event.key === "/" && !isEditing && !event.ctrlKey && !event.metaKey && !event.altKey) {
    if (document.getElementById("app-shell")?.classList.contains("visible")) {
      event.preventDefault();
      if (currentTab !== "leads") switchTab("leads");
      const searchInput = document.getElementById("leads-search-input");
      if (searchInput) {
        searchInput.focus();
        searchInput.select();
      }
    }
    return;
  }

  if (
    (event.key === "ArrowDown" || event.key === "ArrowUp") &&
    !isEditing &&
    drawerBackdrop &&
    drawerBackdrop.classList.contains("open") &&
    currentInspectedEntityId &&
    currentPageLeads.length > 1
  ) {
    const idx = currentPageLeads.findIndex((l) => l.web_entity_public_id === currentInspectedEntityId);
    if (idx >= 0) {
      const nextIdx = event.key === "ArrowDown" ? idx + 1 : idx - 1;
      if (nextIdx >= 0 && nextIdx < currentPageLeads.length) {
        event.preventDefault();
        const nextLead = currentPageLeads[nextIdx];
        inspectLead(nextLead.web_entity_public_id, nextLead.registrable_domain);
      }
    }
  }
});

function applyTheme(theme) {
  const isDark = theme === "dark";
  document.documentElement.setAttribute("data-theme", isDark ? "dark" : "light");
  const moon = document.getElementById("theme-icon-moon");
  const sun = document.getElementById("theme-icon-sun");
  const btn = document.getElementById("btn-theme-toggle");
  if (moon) moon.style.display = isDark ? "none" : "block";
  if (sun) sun.style.display = isDark ? "block" : "none";
  if (btn) {
    const label = isDark ? "Light Mode aktivieren" : "Dark Mode aktivieren";
    btn.setAttribute("aria-label", label);
    btn.setAttribute("title", label);
    btn.setAttribute("data-tooltip", isDark ? "Light Mode" : "Dark Mode");
  }
}

applyTheme(localStorage.getItem("fli_theme") === "dark" ? "dark" : "light");

document.getElementById("btn-theme-toggle").addEventListener("click", () => {
  const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
  localStorage.setItem("fli_theme", next);
  applyTheme(next);
});

checkAuthOnLoad();
