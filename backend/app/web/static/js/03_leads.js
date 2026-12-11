function updateExportLink() {
  const params = new URLSearchParams();
  const tier = document.getElementById("filter-tier").value;
  const platform = document.getElementById("filter-platform").value.trim();
  const qualifiedOnly = document.getElementById("filter-qualified").checked;
  const search = (document.getElementById("leads-search-input")?.value || "").trim();

  if (tier) params.set("tier", tier);
  if (platform) params.set("platform", platform);
  if (search) params.set("search", search);
  params.set("qualified_only", qualifiedOnly ? "true" : "false");
  params.set("delimiter", ";");

  document.getElementById("btn-export-csv").href =
    `/api/v1/scoring/leads/export?${params.toString()}`;
}

function renderActiveFilterChips() {
  const wrap = document.getElementById("active-filter-chips");
  if (!wrap) return;
  const chips = [];

  const search = (document.getElementById("leads-search-input")?.value || "").trim();
  const clearSearchBtn = document.getElementById("btn-clear-search");
  if (clearSearchBtn) clearSearchBtn.classList.toggle("visible", search.length > 0);
  if (search) {
    chips.push({ key: "search", label: `Suche: „${search}“` });
  }

  const tier = document.getElementById("filter-tier").value;
  if (tier) chips.push({ key: "tier", label: `Tier: ${tier}` });

  const platform = document.getElementById("filter-platform").value;
  if (platform) chips.push({ key: "platform", label: `Plattform: ${platform}` });

  const leadType = document.getElementById("filter-lead-type").value;
  if (leadType) chips.push({ key: "lead_type", label: `Typ: ${LEAD_TYPE_LABELS[leadType] || leadType}` });

  const skuSel = document.getElementById("filter-sku");
  if (skuSel && skuSel.value) {
    const skuText = skuSel.options[skuSel.selectedIndex]?.textContent || skuSel.value;
    chips.push({ key: "sku", label: `SKUs: ${skuText}` });
  }

  const minRev = document.getElementById("filter-min-revenue").value.trim();
  if (minRev !== "") chips.push({ key: "min_rev", label: `Min. Umsatz: ${minRev} €/Mon.` });

  if (document.getElementById("filter-qualified").checked) {
    chips.push({ key: "qualified", label: "Nur Qualifizierte (A/B)" });
  }

  if (document.getElementById("filter-strict-orders").checked) {
    chips.push({ key: "strict_orders", label: "Strenger Bestell-Korridor" });
  }

  if (chips.length === 0) {
    wrap.classList.remove("visible");
    wrap.innerHTML = "";
    return;
  }

  wrap.classList.add("visible");
  wrap.innerHTML =
    chips
      .map(
        (c) =>
          `<span class="active-filter-chip">${escapeHtml(c.label)}<button type="button" data-remove-filter="${escapeHtml(c.key)}" aria-label="${escapeHtml(c.label)} entfernen">&times;</button></span>`
      )
      .join("") +
    (chips.length > 1
      ? '<button type="button" class="active-filter-clear-all" data-remove-filter="all">Alle Filter löschen</button>'
      : "");
}

let leadsPage = 1;
let leadsTotalCount = 0;
let currentPageLeads = [];
const selectedLeadIds = new Set();
let leadsViewMode = localStorage.getItem("fli_leads_view_mode") === "table" ? "table" : "cards";

function updateViewModeToggleUI() {
  document.querySelectorAll("#view-mode-toggle .view-toggle-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.viewMode === leadsViewMode);
  });
}

function updateBulkActionBar() {
  const bar = document.getElementById("bulk-action-bar");
  const label = document.getElementById("bulk-selection-label");
  const selectAllCb = document.getElementById("bulk-select-all");
  const crmBtn = document.getElementById("btn-bulk-crm");
  if (!bar || !label || !selectAllCb) return;

  const count = selectedLeadIds.size;
  bar.classList.toggle("has-selection", count > 0);
  if (count > 0) {
    label.textContent = `${count} ${count === 1 ? "Lead" : "Leads"} ausgewählt`;
  } else {
    label.textContent = "Alle auf dieser Seite auswählen";
  }
  if (crmBtn) {
    crmBtn.textContent = `Ausgewählte (${count}) → ${getSelectedCrmLabel()}`;
  }
  const pageIds = currentPageLeads.map((l) => l.web_entity_public_id);
  const allOnPageSelected = pageIds.length > 0 && pageIds.every((id) => selectedLeadIds.has(id));
  const someOnPageSelected = pageIds.some((id) => selectedLeadIds.has(id));
  selectAllCb.checked = allOnPageSelected;
  selectAllCb.indeterminate = someOnPageSelected && !allOnPageSelected;
}

function setButtonLoading(btn, isLoading) {
  if (!btn) return;
  btn.disabled = isLoading;
  btn.classList.toggle("is-loading", isLoading);
}

function renderLeadsSkeleton(count = 3) {
  const listEl = document.getElementById("leads-cards");
  if (!listEl) return;
  listEl.innerHTML = Array.from({ length: count })
    .map(
      () => `
        <div class="skeleton-card" aria-hidden="true">
          <div style="display:flex;justify-content:space-between;gap:12px;">
            <div class="skeleton-line" style="width:42%;height:18px;"></div>
            <div class="skeleton-line" style="width:22%;height:18px;"></div>
          </div>
          <div class="skeleton-line" style="width:100%;height:46px;"></div>
          <div style="display:flex;justify-content:space-between;gap:12px;">
            <div class="skeleton-line" style="width:50%;"></div>
            <div class="skeleton-line" style="width:28%;"></div>
          </div>
        </div>
      `
    )
    .join("");
}

async function loadLeads(resetPage = false) {
  if (resetPage) leadsPage = 1;
  updateExportLink();
  renderActiveFilterChips();
  if (resetPage || currentPageLeads.length === 0) {
    renderLeadsSkeleton(3);
  }
  const params = new URLSearchParams();
  const tier = document.getElementById("filter-tier").value;
  const leadType = document.getElementById("filter-lead-type").value;
  const skuFilter = document.getElementById("filter-sku").value;
  const minRev = document.getElementById("filter-min-revenue").value.trim();
  const strictOrders = document.getElementById("filter-strict-orders").checked;
  const platform = document.getElementById("filter-platform").value.trim();
  const qualifiedOnly = document.getElementById("filter-qualified").checked;
  const search = (document.getElementById("leads-search-input")?.value || "").trim();
  const sortBy = document.getElementById("leads-sort-by").value || "score_desc";
  const pageSize = Number(document.getElementById("leads-page-size").value);

  if (tier) params.set("tier", tier);
  if (leadType) params.set("lead_type", leadType);
  if (skuFilter) params.set("sku_filter", skuFilter);
  if (minRev !== "") params.set("min_monthly_revenue_eur", minRev);
  if (strictOrders && selectedOrderBrackets.size === 1) {
    params.set("monthly_order_range", Array.from(selectedOrderBrackets)[0]);
  }
  if (platform) params.set("platform", platform);
  if (qualifiedOnly) params.set("qualified_only", "true");
  if (search) params.set("search", search);
  params.set("sort_by", sortBy);
  params.set("limit", String(pageSize));
  const offset = pageSize > 0 ? (leadsPage - 1) * pageSize : 0;
  params.set("offset", String(offset));

  const data = await fetchJson(`/api/v1/scoring/leads?${params.toString()}`);
  leadsTotalCount = data.total || 0;
  currentPageLeads = data.items || [];
  document.getElementById("leads-count").textContent = leadsTotalCount.toLocaleString("de-DE");
  const listEl = document.getElementById("leads-cards");

  const pageInfoEl = document.getElementById("leads-page-info");
  const pageNumEl = document.getElementById("leads-page-num");
  const pageNavEl = document.getElementById("leads-page-nav");
  const prevBtn = document.getElementById("btn-page-prev");
  const nextBtn = document.getElementById("btn-page-next");

  if (leadsTotalCount === 0) {
    pageInfoEl.textContent = "Zeige 0 von 0 Leads";
    pageNavEl.style.display = "none";
  } else if (pageSize === 0) {
    pageInfoEl.textContent = `Alle ${leadsTotalCount.toLocaleString("de-DE")} Leads angezeigt`;
    pageNavEl.style.display = "none";
  } else {
    const totalPages = Math.max(1, Math.ceil(leadsTotalCount / pageSize));
    if (leadsPage > totalPages) leadsPage = totalPages;
    const startIdx = (leadsPage - 1) * pageSize + 1;
    const endIdx = Math.min(leadsTotalCount, leadsPage * pageSize);
    pageInfoEl.textContent = `Zeige ${startIdx.toLocaleString("de-DE")}–${endIdx.toLocaleString("de-DE")} von ${leadsTotalCount.toLocaleString("de-DE")} Leads`;
    pageNumEl.textContent = `Seite ${leadsPage} / ${totalPages}`;
    prevBtn.disabled = leadsPage <= 1;
    nextBtn.disabled = leadsPage >= totalPages;
    pageNavEl.style.display = totalPages > 1 ? "flex" : "none";
  }

  if (!data.items || data.items.length === 0) {
    listEl.innerHTML = '<div class="panel muted">Keine passenden Leads für diese Filter gefunden. Passe links die Filter an oder starte unter „Shop-Suche“ eine neue Suche.</div>';
    updateBulkActionBar();
    return;
  }

  renderCurrentLeads();
}

function renderCurrentLeads() {
  const listEl = document.getElementById("leads-cards");
  if (!listEl) return;
  if (!currentPageLeads || currentPageLeads.length === 0) {
    listEl.innerHTML = '<div class="panel muted">Keine passenden Leads für diese Filter gefunden. Passe links die Filter an oder starte unter „Shop-Suche“ eine neue Suche.</div>';
    updateBulkActionBar();
    return;
  }

  const activeCrmLabel = getSelectedCrmLabel();

  if (leadsViewMode === "table") {
    const rowsHtml = currentPageLeads
      .map((lead) => {
        const loc = [lead.postal_code, lead.city].filter(Boolean).join(" ") || "–";
        const shopUrl = lead.canonical_url || `https://${lead.registrable_domain}`;
        let deltaHtml = "";
        if (lead.score_delta !== null && lead.score_delta !== undefined) {
          const d = Number(lead.score_delta);
          if (d > 0) deltaHtml = ` <span class="delta-pos">+${d.toFixed(1)}</span>`;
          else if (d < 0) deltaHtml = ` <span class="delta-neg">${d.toFixed(1)}</span>`;
        }
        const ordersLabel = lead.estimated_monthly_orders
          ? `~${lead.estimated_monthly_orders}/Mon.`
          : (ORDER_RANGE_LABELS[lead.monthly_order_range] || "–");
        const skuLabel = lead.estimated_sku_count ? `~${lead.estimated_sku_count}` : "–";
        const revText =
          lead.estimated_monthly_revenue_eur !== null &&
          lead.estimated_monthly_revenue_eur !== undefined
            ? formatEur(lead.estimated_monthly_revenue_eur)
            : "–";
        const isSelected = selectedLeadIds.has(lead.web_entity_public_id);
        return `
          <tr class="${isSelected ? "selected" : ""}" data-entity-id="${escapeHtml(lead.web_entity_public_id)}">
            <td>
              <input
                type="checkbox"
                class="lead-select-cb"
                data-select-entity="${escapeHtml(lead.web_entity_public_id)}"
                aria-label="${escapeHtml(lead.registrable_domain)} auswählen"
                ${isSelected ? "checked" : ""}
              />
            </td>
            <td><span class="badge tier-${escapeHtml(lead.tier)}">${escapeHtml(lead.tier)}</span></td>
            <td>
              <a class="lead-shop-link" style="font-size:0.9rem;" href="${escapeHtml(shopUrl)}" target="_blank" rel="noopener noreferrer">
                ${escapeHtml(lead.legal_name || lead.registrable_domain)} ↗
              </a>
              <div class="muted" style="font-size:0.75rem;">${escapeHtml(lead.registrable_domain)} · ${escapeHtml(loc)}</div>
            </td>
            <td><strong>${escapeHtml(Number(lead.total_score).toFixed(1))}</strong>${deltaHtml}</td>
            <td><strong style="color:var(--success-text);">${escapeHtml(revText)}</strong></td>
            <td><div>${escapeHtml(ordersLabel)}</div><div class="muted" style="font-size:0.74rem;">${escapeHtml(skuLabel)} SKUs</div></td>
            <td>${escapeHtml(lead.detected_platform || "–")}</td>
            <td>
              <div class="actions-cell">
                <button type="button" class="btn btn-secondary btn-sm btn-inspect"
                  data-entity-id="${escapeHtml(lead.web_entity_public_id)}"
                  data-domain="${escapeHtml(lead.registrable_domain)}">Details</button>
                <button type="button" class="btn btn-primary btn-sm btn-crm-single"
                  data-entity-id="${escapeHtml(lead.web_entity_public_id)}"
                  data-domain="${escapeHtml(lead.registrable_domain)}">→ CRM</button>
                <button type="button" class="btn btn-danger btn-exclude"
                  data-domain-id="${escapeHtml(lead.domain_public_id)}"
                  data-entity-id="${escapeHtml(lead.web_entity_public_id)}"
                  data-domain="${escapeHtml(lead.registrable_domain)}">Sperren</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
    listEl.innerHTML = `
      <div class="panel" style="padding:10px 12px;">
        <div class="table-wrap" style="margin-top:0;">
          <table class="leads-compact-table">
            <thead>
              <tr>
                <th style="width:32px;"></th>
                <th>Tier</th>
                <th>Shop / Standort</th>
                <th>Score</th>
                <th>Umsatz/Mon.</th>
                <th>Volumen / SKUs</th>
                <th>Plattform</th>
                <th>Aktionen</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      </div>
    `;
    updateBulkActionBar();
    return;
  }

  listEl.innerHTML = currentPageLeads
    .map((lead) => {
      const loc = [lead.postal_code, lead.city].filter(Boolean).join(" ") || "–";
      const shopUrl = lead.canonical_url || `https://${lead.registrable_domain}`;
      let deltaHtml = "";
      if (lead.score_delta !== null && lead.score_delta !== undefined) {
        const d = Number(lead.score_delta);
        if (d > 0) deltaHtml = ` <span class="delta-pos">+${d.toFixed(1)}</span>`;
        else if (d < 0) deltaHtml = ` <span class="delta-neg">${d.toFixed(1)}</span>`;
      }
      const promotedBadge = lead.promoted_to_tier_a
        ? ' <span class="badge tier-A">NEU A</span>'
        : "";
      const typeLabel = LEAD_TYPE_LABELS[lead.lead_type] || "Unbekannt";
      const ordersLabel = lead.estimated_monthly_orders
        ? `~${lead.estimated_monthly_orders}/Mon.`
        : (ORDER_RANGE_LABELS[lead.monthly_order_range] || "unbekannt");
      const skuLabel = lead.estimated_sku_count
        ? `~${lead.estimated_sku_count} SKUs`
        : "unbekannt";
      const revHtml =
        lead.estimated_monthly_revenue_eur !== null &&
        lead.estimated_monthly_revenue_eur !== undefined
          ? `<div class="lead-price-tag">${escapeHtml(formatEur(lead.estimated_monthly_revenue_eur))} / Mon.</div>`
          : `<div class="muted">Umsatz: Volumen unbekannt</div>`;

      const isSelected = selectedLeadIds.has(lead.web_entity_public_id);
      const scoreNum = Math.max(0, Math.min(100, Number(lead.total_score || 0)));
      const scoreTone = scoreNum >= 75 ? "score-high" : scoreNum >= 60 ? "score-mid" : scoreNum >= 40 ? "score-low" : "score-min";
      const hasEmail = (lead.contact_emails || []).length > 0;
      const hasPhone = (lead.contact_phones || []).length > 0;
      const dmCount = Number(lead.decision_makers_count || 0);
      const contactBadgesHtml = `
        <div class="contact-badges">
          <span class="contact-chip ${hasEmail ? "ready" : ""}" title="${hasEmail ? escapeHtml(lead.contact_emails[0]) : "Keine E-Mail erkannt"}">
            ${hasEmail ? "✓" : "–"} E-Mail
          </span>
          <span class="contact-chip ${hasPhone ? "ready" : ""}" title="${hasPhone ? escapeHtml(lead.contact_phones[0]) : "Keine Telefonnummer erkannt"}">
            ${hasPhone ? "✓" : "–"} Telefon
          </span>
          ${dmCount > 0 ? `<span class="contact-chip info">✓ ${dmCount} Entscheider</span>` : ""}
        </div>
      `;
      return `
        <article class="lead-card${isSelected ? " selected" : ""}" data-entity-id="${escapeHtml(lead.web_entity_public_id)}">
          <div class="lead-card-top">
            <div style="display:flex;align-items:flex-start;gap:10px;">
              <input
                type="checkbox"
                class="lead-select-cb"
                data-select-entity="${escapeHtml(lead.web_entity_public_id)}"
                aria-label="${escapeHtml(lead.registrable_domain)} auswählen"
                ${isSelected ? "checked" : ""}
              />
              <div>
                <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                  <span class="badge tier-${escapeHtml(lead.tier)}">Tier ${escapeHtml(lead.tier)}</span>${promotedBadge}
                  <a class="lead-shop-link" href="${escapeHtml(shopUrl)}" target="_blank" rel="noopener noreferrer">
                    ${escapeHtml(lead.legal_name || lead.registrable_domain)} ↗
                  </a>
                </div>
                <div class="muted" style="margin-top:2px;">
                  <a href="${escapeHtml(shopUrl)}" target="_blank" rel="noopener noreferrer" style="color:inherit;text-decoration:none;">
                    ${escapeHtml(lead.registrable_domain)}
                  </a>
                </div>
                ${contactBadgesHtml}
              </div>
            </div>
            <div class="lead-score-box">
              ${revHtml}
              <div style="font-size:0.86rem;">
                <strong>Score ${escapeHtml(scoreNum.toFixed(1))}/100</strong>${deltaHtml}
                <span class="muted"> · Fit ${Number(lead.fit_score || 0).toFixed(0)} · Int ${Number(lead.intent_score || 0).toFixed(0)} · Conf ${Number(lead.confidence_score || 0).toFixed(0)}</span>
              </div>
              <div class="score-meter" aria-label="Score ${scoreNum.toFixed(0)} von 100">
                <div class="score-meter-track">
                  <div class="score-meter-fill ${scoreTone}" style="width:${scoreNum}%;"></div>
                </div>
              </div>
            </div>
          </div>

          <div class="lead-specs">
            <div class="lead-spec-item"><span>Bestellungen / Monat</span><strong>${escapeHtml(ordersLabel)}</strong></div>
            <div class="lead-spec-item"><span>Unterschiedliche SKUs</span><strong>${escapeHtml(skuLabel)}</strong></div>
            <div class="lead-spec-item"><span>Plattform</span><strong>${escapeHtml(lead.detected_platform || "unbekannt")}</strong></div>
            <div class="lead-spec-item"><span>Fulfillment-Typ</span><strong>${escapeHtml(typeLabel)}</strong></div>
            <div class="lead-spec-item"><span>Standort</span><strong>${escapeHtml(loc)}</strong></div>
          </div>

          <div class="lead-card-foot">
            <div class="muted" style="font-size:0.8rem;max-width:65%;">
              ${escapeHtml(lead.sales_recommendation || "")}
            </div>
            <div class="actions-cell">
              <button type="button" class="btn btn-secondary btn-sm btn-inspect"
                data-entity-id="${escapeHtml(lead.web_entity_public_id)}"
                data-domain="${escapeHtml(lead.registrable_domain)}">
                Details &amp; Korrektur
              </button>
              <button type="button" class="btn btn-primary btn-sm btn-crm-single"
                data-entity-id="${escapeHtml(lead.web_entity_public_id)}"
                data-domain="${escapeHtml(lead.registrable_domain)}">
                → ${escapeHtml(activeCrmLabel)}
              </button>
              <button type="button" class="btn btn-danger btn-exclude"
                data-domain-id="${escapeHtml(lead.domain_public_id)}"
                data-entity-id="${escapeHtml(lead.web_entity_public_id)}"
                data-domain="${escapeHtml(lead.registrable_domain)}">
                Sperren
              </button>
            </div>
          </div>
        </article>
      `;
    })
    .join("");
  updateBulkActionBar();
}

async function loadQueriesHistory() {
  const queries = await fetchJson("/api/v1/discovery/queries?limit=100");
  document.getElementById("queries-count").textContent = queries.length;
  const tbody = document.getElementById("queries-tbody");
  if (!queries.length) {
    tbody.innerHTML = '<tr><td colspan="8" class="muted">Noch keine Suchanfragen gespeichert.</td></tr>';
    return;
  }
  tbody.innerHTML = queries
    .map((q) => {
      const cpql =
        q.kpis && q.kpis.cost_per_qualified_lead !== null
          ? `$${Number(q.kpis.cost_per_qualified_lead).toFixed(4)}`
          : "–";
      return `
        <tr>
          <td><strong>${escapeHtml(q.query_text)}</strong></td>
          <td>${escapeHtml(q.provider_code)}</td>
          <td>${q.total_runs}</td>
          <td>${q.total_domains}</td>
          <td>${q.total_shops}</td>
          <td><strong>${q.total_qualified_leads}</strong></td>
          <td>$${Number(q.total_cost || 0).toFixed(4)}</td>
          <td>${cpql}</td>
        </tr>
      `;
    })
    .join("");
}

function copyBtnHtml(value, label) {
  if (!value) return "";
  return `<button type="button" class="copy-btn" data-copy-value="${escapeHtml(value)}" title="${escapeHtml(label)} kopieren" aria-label="${escapeHtml(label)} kopieren"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg></button>`;
}

let currentInspectedEntityId = null;
let lastDrawerTrigger = null;

function closeLeadDrawer() {
  const backdrop = document.getElementById("drawer-backdrop");
  if (!backdrop || !backdrop.classList.contains("open")) return;
  backdrop.classList.remove("open");
  backdrop.setAttribute("aria-hidden", "true");
  currentInspectedEntityId = null;
  if (lastDrawerTrigger && typeof lastDrawerTrigger.focus === "function") {
    lastDrawerTrigger.focus();
    lastDrawerTrigger = null;
  }
}

async function inspectLead(entityId, domainName) {
  const backdrop = document.getElementById("drawer-backdrop");
  const content = document.getElementById("drawer-content");
  if (!backdrop.classList.contains("open")) {
    lastDrawerTrigger = document.activeElement;
  }
  currentInspectedEntityId = entityId;
  document.getElementById("drawer-title").textContent = domainName;
  document.getElementById("drawer-subtitle").textContent = `WebEntity: ${entityId} · Esc zum Schließen · ↑/↓ nächster Lead`;
  content.innerHTML = `
    <div class="skeleton-card" aria-hidden="true">
      <div class="skeleton-line" style="width:55%;height:20px;"></div>
      <div class="skeleton-line" style="width:100%;height:64px;"></div>
      <div class="skeleton-line" style="width:90%;height:14px;"></div>
      <div class="skeleton-line" style="width:80%;height:14px;"></div>
      <div class="skeleton-line" style="width:100%;height:110px;"></div>
    </div>
  `;
  backdrop.classList.add("open");
  backdrop.setAttribute("aria-hidden", "false");
  const closeBtn = document.getElementById("btn-close-drawer");
  if (closeBtn) closeBtn.focus();

  try {
    const [score, profile] = await Promise.all([
      fetchJson(`/api/v1/scoring/entities/${entityId}/score`),
      fetchJson(`/api/v1/extraction/entities/${entityId}/profile`),
    ]);

    const dimBars = Object.entries(score.dimension_scores || {})
      .map(([key, rawVal]) => {
        const meta = DIMENSION_META[key] || { label: key, max: 30 };
        const val = Number(rawVal || 0);
        const pct = Math.max(0, Math.min(100, (val / meta.max) * 100));
        return `
          <div class="dim-row">
            <span>${escapeHtml(meta.label)}</span>
            <div class="dim-bar-track"><div class="dim-bar-fill" style="width:${pct}%"></div></div>
            <strong>${val.toFixed(1)} / ${meta.max}</strong>
          </div>
        `;
      })
      .join("");

    const reasonsHtml = (score.score_reasons || [])
      .map(
        (r) => `
          <li class="reason-item">
            <div><strong>[${escapeHtml((DIMENSION_META[r.dimension] || {}).label || r.dimension)}]</strong> ${escapeHtml(r.reason)}</div>
            <strong>${r.points >= 0 ? "+" : ""}${Number(r.points).toFixed(1)}</strong>
          </li>
        `
      )
      .join("");

    const disqHtml =
      score.disqualification_reasons && score.disqualification_reasons.length > 0
        ? `<div class="toast visible error">Disqualifiziert: ${escapeHtml(score.disqualification_reasons.join(", "))}</div>`
        : "";

    const revHtml =
      score.estimated_monthly_revenue_eur !== null &&
      score.estimated_monthly_revenue_eur !== undefined
        ? `
          <div class="rev-box">
            <div style="display:flex;justify-content:space-between;align-items:center;">
              <div>
                <div class="muted">Geschätzter monatlicher Serviceumsatz</div>
                <div class="rev-amount">${escapeHtml(formatEur(score.estimated_monthly_revenue_eur))} / Monat</div>
              </div>
              <span class="badge tier-A">Revenue-Score ${Number(score.revenue_potential_score || 0).toFixed(0)}/100</span>
            </div>
            <div class="muted" style="margin-top:4px;">
              ${escapeHtml(score.estimated_monthly_parcels || 0)} Sendungen/Monat (${escapeHtml((score.revenue_calculation_breakdown || {}).daily_parcels || "–")}/Tag × ${escapeHtml((score.revenue_calculation_breakdown || {}).working_days_per_month || 22)} Tage) · Modellrechnung ohne Porto &amp; Zusatzleistungen.
            </div>
          </div>
        `
        : `
          <div class="info-callout" style="margin-bottom:0;">
            <strong>Umsatzpotenzial noch nicht berechenbar:</strong> Trage unten manuell die geschätzten Pakete/Tag oder einen Volumen-Korridor ein, um den monatlichen Serviceumsatz zu berechnen.
          </div>
        `;

    const growthHtml = (profile.growth_signals || []).length
      ? (profile.growth_signals || [])
          .map((g) => `<span class="badge tier-B" style="margin-right:4px;">${escapeHtml(g.label || g.key)}</span>`)
          .join("")
      : '<span class="muted">Keine erkannt</span>';

    const evidencesHtml = (profile.evidences || [])
      .map(
        (ev) => `
          <div class="evidence-card">
            <div>
              ${evBadge(ev.evidence_type)}
              <span class="badge tier-B">${escapeHtml(ev.signal_category)}</span>
              <strong>${escapeHtml(ev.signal_key)}</strong>: ${escapeHtml(ev.signal_value)}
              <span class="muted">(${escapeHtml(ev.confidence)})</span>
            </div>
            <div class="evidence-snippet">${escapeHtml(ev.evidence_snippet)}</div>
            <div class="muted">
              Seite (${escapeHtml(ev.page_category)}):
              <a href="${escapeHtml(ev.source_url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(ev.source_url)}</a>
            </div>
          </div>
        `
      )
      .join("");

    content.innerHTML = `
      ${disqHtml}
      <div>
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
          <h3 style="margin:0;">Priorität <span class="badge tier-${escapeHtml(score.tier)}">Tier ${escapeHtml(score.tier)}</span> · ${escapeHtml(Number(score.total_score).toFixed(1))} / 100</h3>
          <span class="badge tier-B">${escapeHtml(LEAD_TYPE_LABELS[score.lead_type] || "Unbekannt")}</span>
        </div>
        <div class="score-trio">
          <div class="score-pill-card"><div class="label">Fit-Score</div><div class="val">${Number(score.fit_score || 0).toFixed(0)}</div></div>
          <div class="score-pill-card"><div class="label">Intent-Score</div><div class="val">${Number(score.intent_score || 0).toFixed(0)}</div></div>
          <div class="score-pill-card"><div class="label">Confidence</div><div class="val">${Number(score.confidence_score || 0).toFixed(0)}</div></div>
        </div>
        ${score.sales_recommendation ? `<div class="info-callout" style="margin-bottom:12px;"><strong>Vertriebsempfehlung:</strong> ${escapeHtml(score.sales_recommendation)}</div>` : ""}
        ${dimBars}
      </div>

      <div>
        <h3>Wirtschaftlichkeit</h3>
        ${revHtml}
      </div>

      <div>
        <h3>Daten-Korrektur (Bestellungen, SKUs &amp; Fulfillment)</h3>
        <form id="qual-form" class="qual-form">
          <div class="qual-grid">
            <div>
              <label for="q-monthly-orders">Bestellungen / Monat (exakt, optional)</label>
              <input type="number" id="q-monthly-orders" min="0" max="1000000" value="${profile.estimated_monthly_orders !== null && profile.estimated_monthly_orders !== undefined ? escapeHtml(profile.estimated_monthly_orders) : ""}" placeholder="z. B. 1200" />
            </div>
            <div>
              <label for="q-order-range">Bestell-Korridor / Monat</label>
              <select id="q-order-range">
                <option value="unknown" ${profile.monthly_order_range === "unknown" ? "selected" : ""}>Unbekannt</option>
                <option value="under_500" ${profile.monthly_order_range === "under_500" ? "selected" : ""}>unter 500 / Monat</option>
                <option value="500_1500" ${profile.monthly_order_range === "500_1500" ? "selected" : ""}>500 – 1.500 / Monat</option>
                <option value="1500_4000" ${profile.monthly_order_range === "1500_4000" ? "selected" : ""}>1.500 – 4.000 / Monat</option>
                <option value="4000_plus" ${profile.monthly_order_range === "4000_plus" ? "selected" : ""}>4.000+ / Monat</option>
              </select>
            </div>
            <div>
              <label for="q-sku-count">Unterschiedliche SKUs (exakt, optional)</label>
              <input type="number" id="q-sku-count" min="0" max="100000" value="${profile.estimated_sku_count !== null && profile.estimated_sku_count !== undefined ? escapeHtml(profile.estimated_sku_count) : ""}" placeholder="z. B. 180" />
            </div>
            <div>
              <label for="q-fulfillment-status">Fulfillment-Status</label>
              <select id="q-fulfillment-status">
                <option value="unknown" ${profile.fulfillment_status === "unknown" ? "selected" : ""}>Unbekannt</option>
                <option value="self_fulfilled" ${profile.fulfillment_status === "self_fulfilled" ? "selected" : ""}>Eigenabwicklung (self_fulfilled)</option>
                <option value="mixed" ${profile.fulfillment_status === "mixed" ? "selected" : ""}>Mischform (mixed)</option>
                <option value="3pl" ${profile.fulfillment_status === "3pl" ? "selected" : ""}>Externer 3PL-Partner (3pl)</option>
              </select>
            </div>
          </div>
          <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <button type="button" class="btn btn-secondary" id="btn-drawer-hubspot">
              An HubSpot senden
            </button>
            <button type="submit" class="btn btn-primary" id="btn-save-qual">
              Speichern &amp; Neu bewerten
            </button>
          </div>
        </form>
      </div>

      <div>
        <h3>Unternehmens- &amp; Fulfillment-Profil</h3>
        <div class="meta-grid">
          <div><strong>Firma:</strong> ${escapeHtml(profile.legal_name || "–")}</div>
          <div><strong>Rechtsform:</strong> ${escapeHtml(profile.legal_form || "–")}</div>
          <div><strong>USt-IdNr.:</strong> ${escapeHtml(profile.vat_id || "–")}${copyBtnHtml(profile.vat_id, "USt-IdNr.")}</div>
          <div><strong>Register:</strong> ${escapeHtml([profile.registration_court, profile.registration_number].filter(Boolean).join(", ") || "–")}</div>
          <div><strong>Adresse:</strong> ${escapeHtml([profile.postal_code, profile.city, profile.country_code].filter(Boolean).join(" ") || "–")}</div>
          <div><strong>Unterschiedliche SKUs:</strong> ${escapeHtml(profile.estimated_sku_count ? `~${profile.estimated_sku_count} SKUs` : (profile.estimated_sku_bucket || "unknown"))} ${evBadge(profile.sku_count_evidence_type)}</div>
          <div><strong>Bestellungen / Monat:</strong> ${escapeHtml(profile.estimated_monthly_orders ? `~${profile.estimated_monthly_orders}/Mon.` : (ORDER_RANGE_LABELS[profile.monthly_order_range] || "unbekannt"))} ${evBadge(profile.monthly_order_evidence_type)}</div>
          <div><strong>Fulfillment-Status:</strong> ${escapeHtml(profile.fulfillment_status || "unknown")} ${evBadge(profile.fulfillment_status_evidence_type)}</div>
          <div><strong>Lagertyp / Retouren:</strong> ${escapeHtml(profile.warehouse_type || "unknown")} / ${escapeHtml(profile.return_process || "unknown")}</div>
          <div><strong>Carrier:</strong> ${escapeHtml((profile.shipping_carriers || []).join(", ") || "–")}</div>
          <div><strong>Marktplätze:</strong> ${escapeHtml((profile.marketplaces || []).join(", ") || "–")}</div>
          <div><strong>Entscheider:</strong> ${escapeHtml((profile.decision_makers || []).map((d) => `${d.name} (${d.role})`).join(", ") || "–")}</div>
          <div><strong>E-Mails:</strong> ${escapeHtml((profile.contact_emails || []).join(", ") || "–")}${copyBtnHtml((profile.contact_emails || [])[0] || "", "E-Mail")}</div>
          <div><strong>Telefon:</strong> ${escapeHtml((profile.contact_phones || []).join(", ") || "–")}${copyBtnHtml((profile.contact_phones || [])[0] || "", "Telefonnummer")}</div>
          <div style="grid-column: 1 / -1;"><strong>Wachstumssignale:</strong> ${growthHtml}</div>
        </div>
        <div class="uwg-note">
          <strong>Rechtlicher Hinweis (§ 7 UWG):</strong> Eine Impressums-E-Mail berechtigt nicht automatisch zum Versand von Werbe-E-Mails ohne vorherige Einwilligung. Die weitere Vertriebssteuerung erfolgt über HubSpot.
        </div>
      </div>

      <div>
        <h3>Score-Begründungen (${(score.score_reasons || []).length})</h3>
        <ul class="reason-list">${reasonsHtml || '<li class="muted">Keine Begründungen.</li>'}</ul>
      </div>

      <div>
        <h3>Extraktions-Evidenzen (${(profile.evidences || []).length})</h3>
        ${evidencesHtml || '<p class="muted">Keine Evidenzen vorhanden.</p>'}
      </div>
    `;

    document.getElementById("btn-drawer-hubspot").addEventListener("click", () => {
      syncSingleLeadToHubspot(entityId, domainName);
    });

    document.getElementById("qual-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = document.getElementById("btn-save-qual");
      btn.disabled = true;
      try {
        const rawOrders = document.getElementById("q-monthly-orders").value.trim();
        const rawSkus = document.getElementById("q-sku-count").value.trim();
        const overrides = {
          fulfillment_status: document.getElementById("q-fulfillment-status").value,
          monthly_order_range: document.getElementById("q-order-range").value,
        };
        if (rawOrders !== "") {
          overrides.estimated_monthly_orders = Number(rawOrders);
        }
        if (rawSkus !== "") {
          overrides.estimated_sku_count = Number(rawSkus);
        }
        await fetchJson(`/api/v1/scoring/entities/${entityId}/qualification`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            overrides,
            rescore: true,
          }),
        });
        showToast(`Daten für ${domainName} gespeichert und neu bewertet.`);
        await inspectLead(entityId, domainName);
        await refreshAll();
      } catch (err) {
        showToast(`Speichern fehlgeschlagen: ${err.message}`, "error");
        btn.disabled = false;
      }
    });
  } catch (err) {
    content.innerHTML = `<div class="toast visible error">Fehler beim Laden: ${escapeHtml(err.message)}</div>`;
  }
}

async function excludeDomain(domainId, entityId, domainName) {
  const ok = await confirmAction({
    title: "Domain sperren?",
    message: `Möchtest du „${domainName}“ wirklich sperren? Die Domain wird dauerhaft ausgeschlossen und als Disqualified markiert.`,
    confirmLabel: "Ja, sperren",
    danger: true,
  });
  if (!ok) return;
  try {
    await fetchJson(`/api/v1/domains/${domainId}/exclusions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        scope: "all",
        reason_code: "manual_dashboard_exclusion",
        reason_text: "Manuell im Lead-Review-Dashboard gesperrt",
        created_by: "dashboard_user",
      }),
    });
    await fetchJson(`/api/v1/scoring/entities/${entityId}/score`, { method: "POST" });
    showToast(`Domain ${domainName} wurde gesperrt und disqualifiziert.`);
    await refreshAll();
  } catch (err) {
    showToast(`Sperre fehlgeschlagen: ${err.message}`, "error");
  }
}

async function refreshAll() {
  const refreshBtn = document.getElementById("btn-refresh");
  if (refreshBtn) refreshBtn.classList.add("is-spinning");
  try {
    await Promise.all([loadOverview(), loadLeads(), loadQueueStatus()]);
  } catch (err) {
    showToast(`Fehler beim Aktualisieren: ${err.message}`, "error");
  } finally {
    if (refreshBtn) refreshBtn.classList.remove("is-spinning");
  }
}

async function cancelQueuedDataForSeoJobs() {
  const ok = await confirmAction({
    title: "DataForSEO-Jobs abbrechen?",
    message: "Alle wartenden DataForSEO-Suchanfragen in der Queue werden entfernt.",
    confirmLabel: "Jobs abbrechen",
    danger: true,
  });
  if (!ok) return;
  try {
    const res = await fetchJson("/api/v1/jobs/cancel-discovery?provider_code=dataforseo", {
      method: "POST",
    });
    if (res.cancelled_count > 0) {
      showToast(
        `${res.cancelled_count} wartende DataForSEO-Jobs abgebrochen (${res.cancelled_from_pending} pending, ${res.cancelled_from_delayed} delayed).`,
        "success"
      );
    } else {
      showToast("Keine wartenden DataForSEO-Jobs in der Queue gefunden.", "info");
    }
    await loadQueueStatus();
    await refreshCampaignPreview();
  } catch (err) {
    showToast(`Abbruch fehlgeschlagen: ${err.message}`, "error");
  }
}

async function cancelAllPipelineJobs() {
  const ok = await confirmAction({
    title: "Gesamte Pipeline stoppen?",
    message: "Alle laufenden und wartenden Hintergrund-Jobs (Discovery, Crawling, Scoring) werden abgebrochen.",
    confirmLabel: "Pipeline stoppen",
    danger: true,
  });
  if (!ok) return;
  try {
    const res = await fetchJson("/api/v1/jobs/cancel-all?clear_processing=true", {
      method: "POST",
    });
    document.getElementById("queue-banner").classList.remove("visible");
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    showToast(
      `Pipeline gestoppt (${res.cancelled_count} Jobs abgebrochen / bereinigt).`,
      "success"
    );
    await loadQueueStatus();
    await refreshCampaignPreview();
  } catch (err) {
    showToast(`Stoppen fehlgeschlagen: ${err.message}`, "error");
  }
}

document.getElementById("btn-cancel-discovery-banner").addEventListener("click", cancelQueuedDataForSeoJobs);
document.getElementById("btn-cancel-discovery-tab").addEventListener("click", cancelQueuedDataForSeoJobs);
document.getElementById("btn-cancel-all-banner").addEventListener("click", cancelAllPipelineJobs);
