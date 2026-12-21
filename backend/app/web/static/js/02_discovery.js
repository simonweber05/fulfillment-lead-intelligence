function renderChips() {
  const catWrap = document.getElementById("category-chips");
  if (!catWrap) return;
  const searchEl = document.getElementById("category-search");
  const query = searchEl ? searchEl.value.trim().toLowerCase() : "";
  const visibleCats = query
    ? PRESET_CATEGORIES.filter((c) => c.toLowerCase().includes(query))
    : PRESET_CATEGORIES;
  catWrap.innerHTML = visibleCats
    .map((cat) => {
      const cls = selectedCategories.has(cat) ? "chip selected" : "chip";
      return `<button type="button" class="${cls}" data-cat="${escapeHtml(cat)}">${escapeHtml(cat)}</button>`;
    })
    .join("");

  const countEl = document.getElementById("selected-cats-count");
  if (countEl) countEl.textContent = selectedCategories.size;

  const intWrap = document.getElementById("intent-chips");
  if (intWrap) {
    intWrap.innerHTML = PRESET_INTENTS.map((intent) => {
      const cls = selectedIntents.has(intent) ? "chip selected" : "chip";
      return `<button type="button" class="${cls}" data-intent="${escapeHtml(intent)}">${escapeHtml(intent)}</button>`;
    }).join("");
  }
}

function buildCampaignPayload() {
  const customCats = (document.getElementById("custom-categories")?.value || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  const categories = Array.from(new Set([...selectedCategories, ...customCats]));

  const regions = (document.getElementById("campaign-regions")?.value || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);

  const intents = Array.from(selectedIntents);
  return {
    provider_code: document.getElementById("campaign-provider")?.value || "dataforseo",
    categories,
    regions,
    intents: intents.length > 0 ? intents : ["Onlineshop"],
    depth: Number(document.getElementById("campaign-depth")?.value || 50),
    auto_enrich: Boolean(document.getElementById("campaign-auto-enrich")?.checked),
    skip_already_run: Boolean(document.getElementById("campaign-skip-existing")?.checked),
  };
}

async function refreshCampaignPreview() {
  if (!isSystemAdmin()) return;
  const payload = buildCampaignPayload();
  const launchBtn = document.getElementById("btn-launch-campaign");
  const sampleEl = document.getElementById("prev-sample-list");
  if (!launchBtn || !sampleEl) return;

  if (payload.categories.length === 0) {
    document.getElementById("prev-to-run").textContent = "0";
    document.getElementById("prev-skipped").textContent = "0";
    document.getElementById("prev-results").textContent = "0";
    document.getElementById("prev-cost").textContent = "$0.0000";
    sampleEl.innerHTML = "<li>Bitte mindestens eine Branche wählen.</li>";
    launchBtn.disabled = true;
    return;
  }

  try {
    const prev = await fetchJson("/api/v1/saas/admin/campaigns/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    document.getElementById("prev-to-run").textContent = prev.queries_to_run;
    document.getElementById("prev-skipped").textContent = prev.already_run_skipped;
    document.getElementById("prev-results").textContent = prev.estimated_max_results;
    document.getElementById("prev-cost").textContent =
      `$${Number(prev.estimated_cost_usd).toFixed(4)}`;

    if (prev.sample_queries.length === 0) {
      sampleEl.innerHTML = "<li>Alle gewählten Suchanfragen liegen bereits frisch im 30-Tage-Cache.</li>";
      launchBtn.disabled = true;
      launchBtn.textContent = "Alle Queries im 30d-Cache vorhanden";
    } else {
      const more =
        prev.queries_to_run > prev.sample_queries.length
          ? `<li>… und ${prev.queries_to_run - prev.sample_queries.length} weitere</li>`
          : "";
      sampleEl.innerHTML =
        prev.sample_queries.map((q) => `<li>${escapeHtml(q)}</li>`).join("") + more;
      launchBtn.disabled = false;
      launchBtn.textContent = `Schritt 1: Kampagne starten (${prev.queries_to_run} Queries · ~$${Number(prev.estimated_cost_usd).toFixed(4)})`;
    }
  } catch (err) {
    sampleEl.innerHTML = `<li>Vorschau-Fehler: ${escapeHtml(err.message)}</li>`;
    launchBtn.disabled = true;
  }
}

let queueSessionPeak = 0;

async function loadQueueStatus() {
  if (!isSystemAdmin()) {
    document.getElementById("queue-banner")?.classList.remove("visible");
    return;
  }
  try {
    const m = await fetchJson("/api/v1/saas/admin/jobs/metrics");
    const active = (m.pending || 0) + (m.processing || 0) + (m.delayed || 0);
    const pendingDiscovery = m.pending_discovery || 0;
    const nonDiscovery = Math.max(0, active - pendingDiscovery);
    const banner = document.getElementById("queue-banner");
    const cancelBannerBtn = document.getElementById("btn-cancel-discovery-banner");
    const step1Tab = document.getElementById("step-tab-1");
    const step2Tab = document.getElementById("step-tab-2");
    if (step1Tab) step1Tab.classList.toggle("is-running", pendingDiscovery > 0);
    if (step2Tab) step2Tab.classList.toggle("is-running", nonDiscovery > 0);
    if (cancelBannerBtn) {
      cancelBannerBtn.style.display = pendingDiscovery > 0 ? "inline-flex" : "none";
      cancelBannerBtn.textContent = `DataForSEO abbrechen (${pendingDiscovery})`;
    }
    const adminQueueEl = document.getElementById("admin-queue-summary");
    if (adminQueueEl) {
      adminQueueEl.textContent = `Aktive Worker: ${m.active_workers || 0} · Wartend: ${m.pending || 0} · In Arbeit: ${m.processing || 0} · Verzögert: ${m.delayed || 0} · Dead-Letter: ${m.dead_letter || 0}`;
    }

    updateBannerToLeadsVisibility();
    if (active > 0) {
      if (active > queueSessionPeak) queueSessionPeak = active;
      const completed = Math.max(0, queueSessionPeak - active);
      const pct = queueSessionPeak > 0
        ? Math.min(99, Math.max(5, Math.round((completed / queueSessionPeak) * 100)))
        : 5;
      const fillEl = document.getElementById("queue-progress-fill");
      const trackEl = document.getElementById("queue-progress-track");
      const pctEl = document.getElementById("queue-progress-pct");
      if (fillEl) fillEl.style.width = `${pct}%`;
      if (trackEl) trackEl.setAttribute("aria-valuenow", String(pct));
      if (pctEl) pctEl.textContent = `${pct} % (${completed}/${queueSessionPeak})`;

      banner.classList.add("visible");
      let statusMsg = "";
      if (pendingDiscovery > 0 && nonDiscovery > 0) {
        statusMsg = `Noch ${pendingDiscovery} Suchanfragen und ${nonDiscovery} Website-Analysen offen…`;
      } else if (pendingDiscovery > 0) {
        statusMsg = `Shop-Suche läuft (noch ${pendingDiscovery} Suchanfragen offen)…`;
      } else {
        statusMsg = `Websites werden analysiert (noch ${nonDiscovery} offen)…`;
      }
      if ((m.active_workers || 0) === 0 && (m.pending || 0) > 0) {
        statusMsg += " (Hintergrunddienst startet gerade…)";
      }
      document.getElementById("queue-status-text").textContent = statusMsg;
      if (!pollTimer) {
        pollTimer = setInterval(async () => {
          await loadQueueStatus();
          await loadOverview();
          if (currentTab === "leads") await loadLeads();
          if (currentTab === "discovery" && isSystemAdmin()) await loadQueriesHistory();
        }, 3500);
      }
    } else {
      queueSessionPeak = 0;
      banner.classList.remove("visible");
      if (pollTimer) {
        clearInterval(pollTimer);
        pollTimer = null;
      }
    }
  } catch (_err) {
    // Queue-Metrics optional
  }
}

function switchDiscoveryStep(stepNum) {
  const target = String(stepNum);
  document.querySelectorAll(".step-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.step === target);
  });
  document.querySelectorAll(".step-subview").forEach((el) => {
    el.classList.toggle("active", el.id === `discovery-step-${target}`);
  });
  loadOverview();
  if (target === "1" && isSystemAdmin()) {
    refreshCampaignPreview();
    loadQueriesHistory();
  }
}

async function loadOverview() {
  if (!currentUser) return;
  try {
    const data = await fetchJson("/api/v1/saas/overview");

    const dfsBadge = document.getElementById("step1-dfs-badge");
    if (dfsBadge) {
      dfsBadge.textContent = data.dataforseo_connected ? "DataForSEO aktiv" : "Kein API-Login";
      dfsBadge.className = data.dataforseo_connected ? "badge tier-A" : "badge tier-C";
    }
    const s1 = document.getElementById("step1-domains-count");
    if (s1) s1.textContent = `${data.shops_total} Shops`;

    const s2Badge = document.getElementById("step2-pending-badge");
    if (s2Badge) s2Badge.textContent = `${data.shops_unanalyzed} offen`;
    const s2Count = document.getElementById("step2-profiled-count");
    if (s2Count) s2Count.textContent = `${data.shops_crawled} gecrawlt`;

    const s2KpiUn = document.getElementById("step2-kpi-unanalyzed");
    if (s2KpiUn) s2KpiUn.textContent = data.shops_unanalyzed;
    const s2KpiProf = document.getElementById("step2-kpi-profiled");
    if (s2KpiProf) s2KpiProf.textContent = data.shops_crawled;
    const s2KpiCrawled = document.getElementById("step2-kpi-crawled");
    if (s2KpiCrawled) s2KpiCrawled.textContent = data.shops_total;
    const shopsEl = document.getElementById("kpi-shops-detected");
    if (shopsEl) shopsEl.textContent = data.shops_detected;

    const s3Badge = document.getElementById("step3-qualified-badge");
    if (s3Badge) s3Badge.textContent = `${data.qualified_leads_total} qualifiziert`;
    const s3Count = document.getElementById("step3-scored-count");
    if (s3Count) s3Count.textContent = `${data.leads_scored} bewertet`;

    const s3KpiProf = document.getElementById("step3-kpi-profiled");
    if (s3KpiProf) s3KpiProf.textContent = data.shops_crawled;
    const s3KpiScored = document.getElementById("step3-kpi-scored");
    if (s3KpiScored) s3KpiScored.textContent = data.leads_scored;
    const s3KpiQual = document.getElementById("step3-kpi-qualified");
    if (s3KpiQual) s3KpiQual.textContent = data.qualified_leads_total;

    const domSubEl = document.getElementById("kpi-domains-sub");
    if (domSubEl) {
      domSubEl.textContent = `Shops gesamt: ${data.shops_total} · Freigeschaltet: ${data.shops_unlocked} · Gesperrt: ${data.shops_blacklisted}`;
    }

    document.getElementById("nav-leads-badge").textContent = data.qualified_leads_total;
    const t = data.leads_by_tier || {};
    document.getElementById("kpi-tiers-sub").innerHTML =
      `Qualifiziert (A/B): <strong>${escapeHtml(data.qualified_leads_total)}</strong> · A: ${t.A ?? 0} · B: ${t.B ?? 0} · C: ${t.C ?? 0} · D: ${t.D ?? 0} · Disq.: ${t.disqualified ?? 0}`;

    const cpql = data.cost_per_qualified_lead !== null && data.cost_per_qualified_lead !== undefined
      ? `$${Number(data.cost_per_qualified_lead).toFixed(4)}`
      : "–";
    const cpqlSubEl = document.getElementById("kpi-cpql-sub");
    if (cpqlSubEl) {
      cpqlSubEl.innerHTML = `Kosten: <strong id="kpi-total-cost">$${Number(data.discovery_total_cost_usd || 0).toFixed(4)}</strong> · Cache-Queries: ${data.search_cache_entries_total} · CPQL: ${cpql}`;
    }

    const platformsEl = document.getElementById("top-platforms");
    if (!data.top_platforms || data.top_platforms.length === 0) {
      platformsEl.innerHTML = '<span class="muted">Noch keine Plattformdaten vorhanden.</span>';
    } else {
      platformsEl.innerHTML = data.top_platforms
        .map((p) => `<span class="pill"><strong>${escapeHtml(p.platform)}</strong> (${p.count})</span>`)
        .join("");
    }
  } catch (_err) {
    // Optional
  }
}

document.getElementById("saas-niche-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const queryText = document.getElementById("saas-niche-query").value.trim();
  if (!queryText) return;
  const btn = document.getElementById("btn-saas-niche-search");
  setButtonLoading(btn, true);
  try {
    const res = await fetchJson("/api/v1/saas/shops/discover", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        query_text: queryText,
        country_code: document.getElementById("saas-niche-country").value || "DE",
        language_code: "de",
        depth: Number(document.getElementById("saas-niche-depth").value || 20),
        allow_live_discovery: document.getElementById("saas-niche-allow-live").checked,
      }),
    });
    if (currentUser) {
      currentUser.remaining_live_searches_24h = res.remaining_live_searches_24h;
      updateSaasHeaderUI();
    }
    const statusLabel = res.cache_status === "hit" ? "30d-Cache-Treffer (0 €)" : `Live geladen (${res.cache_status})`;
    showToast(
      `Nischen-Suche „${res.query_text}“: ${res.items.length} Shops gefunden (${statusLabel}, ${res.enqueued_crawler_jobs} Crawler-Jobs gestartet).`
    );
    await refreshAll();
    switchTab("leads");
  } catch (err) {
    showToast(`Nischen-Suche fehlgeschlagen: ${err.message}`, "error");
  } finally {
    setButtonLoading(btn, false);
  }
});

document.getElementById("saas-domain-lookup-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const domainVal = document.getElementById("saas-lookup-domain").value.trim();
  if (!domainVal) return;
  const syncCrawl = document.getElementById("saas-lookup-sync-crawl").checked;
  const btn = document.getElementById("btn-saas-domain-lookup");
  setButtonLoading(btn, true);
  try {
    const res = await fetchJson("/api/v1/saas/shops/lookup-domain", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        domain_or_url: domainVal,
        prefer_async_refresh: !syncCrawl,
      }),
    });
    document.getElementById("saas-lookup-domain").value = "";
    showToast(`Domain ${res.shop.domain} geprüft (${res.cache_status}).`);
    await refreshAll();
    switchTab("leads");
    if (res.shop && res.shop.id) {
      await inspectLead(res.shop.id, res.shop.domain);
    }
  } catch (err) {
    showToast(`Domain-Prüfung fehlgeschlagen: ${err.message}`, "error");
  } finally {
    setButtonLoading(btn, false);
  }
});
