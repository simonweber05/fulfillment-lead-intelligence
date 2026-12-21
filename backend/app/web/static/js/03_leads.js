function updateExportLink() {
  const params = new URLSearchParams();
  const tier = document.getElementById("filter-tier").value;
  const platform = document.getElementById("filter-platform").value.trim();
  const qualifiedOnly = document.getElementById("filter-qualified").checked;
  const unlockedFilter = document.getElementById("filter-unlocked")?.checked;
  const search = (document.getElementById("leads-search-input")?.value || "").trim();

  if (tier) params.set("tier", tier);
  if (platform) params.set("shop_system", platform);
  if (search) params.set("search", search);
  if (qualifiedOnly) params.set("qualified_only", "true");
  params.set("unlocked_only", isSystemAdmin() ? (unlockedFilter ? "true" : "false") : "true");
  params.set("delimiter", ";");

  document.getElementById("btn-export-csv").href =
    `/api/v1/saas/shops/export/csv?${params.toString()}`;
}

async function loadTenantLists() {
  if (!currentUser) return;
  try {
    tenantListsCache = await fetchJson("/api/v1/saas/lists");
    const sel = document.getElementById("filter-list-id");
    if (!sel) return;
    const prevVal = sel.value;
    sel.innerHTML =
      '<option value="">Alle Shops im Cache</option>' +
      tenantListsCache
        .map(
          (l) =>
            `<option value="${escapeHtml(l.id)}">${escapeHtml(l.name)} (${l.items_count})</option>`
        )
        .join("");
    if (prevVal && tenantListsCache.some((l) => String(l.id) === prevVal)) {
      sel.value = prevVal;
    }
    const delBtn = document.getElementById("btn-delete-active-list");
    if (delBtn) delBtn.style.display = sel.value ? "block" : "none";
  } catch (_err) {
    // Optional
  }
}

document.getElementById("btn-create-list")?.addEventListener("click", async () => {
  const input = document.getElementById("new-list-name");
  const name = (input?.value || "").trim();
  if (!name) {
    showToast("Bitte einen Listennamen eingeben.", "error");
    return;
  }
  try {
    const created = await fetchJson("/api/v1/saas/lists", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    input.value = "";
    showToast(`Liste „${created.name}“ erstellt.`);
    await loadTenantLists();
  } catch (err) {
    showToast(`Liste konnte nicht erstellt werden: ${err.message}`, "error");
  }
});

document.getElementById("filter-list-id")?.addEventListener("change", () => {
  const val = document.getElementById("filter-list-id").value;
  const delBtn = document.getElementById("btn-delete-active-list");
  if (delBtn) delBtn.style.display = val ? "block" : "none";
  loadLeads(true);
});

document.getElementById("btn-delete-active-list")?.addEventListener("click", async () => {
  const sel = document.getElementById("filter-list-id");
  const listId = sel?.value;
  if (!listId) return;
  const listObj = tenantListsCache.find((l) => String(l.id) === listId);
  const ok = await confirmAction({
    title: "Liste löschen?",
    message: `Möchtest du die Liste „${listObj ? listObj.name : listId}“ wirklich löschen? Die Shops selbst bleiben erhalten.`,
    confirmLabel: "Liste löschen",
    danger: true,
  });
  if (!ok) return;
  try {
    await fetchJson(`/api/v1/saas/lists/${listId}`, { method: "DELETE" });
    sel.value = "";
    document.getElementById("btn-delete-active-list").style.display = "none";
    showToast("Liste gelöscht.");
    await loadTenantLists();
    await loadLeads(true);
  } catch (err) {
    showToast(`Löschen fehlgeschlagen: ${err.message}`, "error");
  }
});

function renderActiveFilterChips() {
  const wrap = document.getElementById("active-filter-chips");
  if (!wrap) return;
  const chips = [];

  const listSel = document.getElementById("filter-list-id");
  if (listSel && listSel.value) {
    const txt = listSel.options[listSel.selectedIndex]?.textContent || "Liste";
    chips.push({ key: "list_id", label: `Liste: ${txt}` });
  }

  const search = (document.getElementById("leads-search-input")?.value || "").trim();
  const clearSearchBtn = document.getElementById("btn-clear-search");
  if (clearSearchBtn) clearSearchBtn.classList.toggle("visible", search.length > 0);
  if (search) chips.push({ key: "search", label: `Suche: „${search}“` });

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
  if (document.getElementById("filter-unlocked")?.checked) {
    chips.push({ key: "unlocked", label: "Nur Freigeschaltete" });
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
    label.textContent = `${count} ${count === 1 ? "Shop" : "Shops"} ausgewählt`;
  } else {
    label.textContent = "Alle auf dieser Seite auswählen";
  }
  if (crmBtn) {
    crmBtn.textContent = `Ausgewählte (${count}) → HubSpot`;
  }
  const pageIds = currentPageLeads.map((l) => String(l.id));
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
  if (!currentUser) return;
  if (resetPage) leadsPage = 1;
  updateExportLink();
  renderActiveFilterChips();
  if (resetPage || currentPageLeads.length === 0) {
    renderLeadsSkeleton(3);
  }
  const params = new URLSearchParams();
  const listId = document.getElementById("filter-list-id")?.value || "";
  const tier = document.getElementById("filter-tier").value;
  const leadType = document.getElementById("filter-lead-type").value;
  const skuFilter = document.getElementById("filter-sku").value;
  const minRev = document.getElementById("filter-min-revenue").value.trim();
  const strictOrders = document.getElementById("filter-strict-orders").checked;
  const platform = document.getElementById("filter-platform").value.trim();
  const qualifiedOnly = document.getElementById("filter-qualified").checked;
  const unlockedOnly = Boolean(document.getElementById("filter-unlocked")?.checked);
  const search = (document.getElementById("leads-search-input")?.value || "").trim();
  const sortBy = document.getElementById("leads-sort-by").value || "score_desc";
  const pageSize = Number(document.getElementById("leads-page-size").value);

  if (listId) params.set("list_id", listId);
  if (tier) params.set("tier", tier);
  if (leadType) params.set("lead_type", leadType);
  if (skuFilter) params.set("sku_filter", skuFilter);
  if (minRev !== "") params.set("min_monthly_revenue_eur", minRev);
  if (strictOrders && selectedOrderBrackets.size === 1) {
    params.set("monthly_order_range", Array.from(selectedOrderBrackets)[0]);
  }
  if (platform) params.set("shop_system", platform);
  if (qualifiedOnly) params.set("qualified_only", "true");
  if (unlockedOnly) params.set("unlocked_only", "true");
  if (search) params.set("search", search);
  params.set("sort_by", sortBy);
  params.set("limit", String(pageSize));
  const offset = pageSize > 0 ? (leadsPage - 1) * pageSize : 0;
  params.set("offset", String(offset));

  try {
    const data = await fetchJson(`/api/v1/saas/shops?${params.toString()}`);
    leadsTotalCount = data.total || 0;
    currentPageLeads = data.items || [];
  } catch (err) {
    document.getElementById("leads-cards").innerHTML =
      `<div class="toast visible error">Leads konnten nicht geladen werden: ${escapeHtml(err.message)}</div>`;
    return;
  }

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

  if (!currentPageLeads.length) {
    listEl.innerHTML = '<div class="panel muted">Keine passenden Shops für diese Filter gefunden. Passe links die Filter an oder starte unter „Shop-Suche“ eine Nischen- oder Domain-Suche.</div>';
    updateBulkActionBar();
    return;
  }

  renderCurrentLeads();
}

function extractLeadViewModel(shop) {
  const prof = shop.tenant_profile || {};
  const bd = prof.icp_breakdown || {};
  const fs = shop.fulfillment_signals || {};
  const tier = bd.tier || "D";
  const totalScore = Number(prof.icp_score ?? bd.total_score ?? 0);
  const fitScore = Number(bd.fit_score ?? 0);
  const intentScore = Number(bd.intent_score ?? 0);
  const confScore = Number(bd.confidence_score ?? 0);
  const leadType = bd.lead_type || "unknown";
  const revEur = bd.estimated_monthly_revenue_eur;
  const salesRec = bd.sales_recommendation || "";
  const orders = fs.estimated_monthly_orders;
  const orderRange = fs.monthly_order_range || "unknown";
  const skus = fs.estimated_sku_count;
  const contacts = shop.contacts || [];
  const emails = contacts.map((c) => c.email).filter((e) => e && e !== "***");
  const phones = [
    ...contacts.map((c) => c.phone).filter((p) => p && p !== "***"),
    ...(fs.contact_phones || []).filter((p) => p && p !== "***"),
  ];
  const dms = contacts.filter((c) => c.full_name && c.full_name !== "***");

  return {
    id: String(shop.id),
    domain: shop.domain,
    canonicalUrl: shop.canonical_url || `https://${shop.domain}`,
    companyName: shop.company_name || shop.domain,
    postalCode: shop.postal_code,
    city: shop.city,
    platform: shop.shop_system,
    traffic: shop.traffic_estimate,
    tier,
    totalScore,
    fitScore,
    intentScore,
    confScore,
    leadType,
    revEur,
    salesRec,
    orders,
    orderRange,
    skus,
    contactsMasked: Boolean(shop.contacts_masked),
    contactsCount: Number(shop.contacts_available_count || 0),
    isUnlocked: Boolean(prof.is_unlocked || isSystemAdmin()),
    hubspotStatus: prof.hubspot_sync_status,
    emails,
    phones,
    dms,
  };
}

function renderCurrentLeads() {
  const listEl = document.getElementById("leads-cards");
  if (!listEl) return;
  if (!currentPageLeads || currentPageLeads.length === 0) {
    listEl.innerHTML = '<div class="panel muted">Keine passenden Leads gefunden.</div>';
    updateBulkActionBar();
    return;
  }

  if (leadsViewMode === "table") {
    const rowsHtml = currentPageLeads
      .map((rawShop) => {
        const vm = extractLeadViewModel(rawShop);
        const loc = [vm.postalCode, vm.city].filter(Boolean).join(" ") || "–";
        const ordersLabel = vm.orders
          ? `~${vm.orders}/Mon.`
          : (ORDER_RANGE_LABELS[vm.orderRange] || "–");
        const skuLabel = vm.skus ? `~${vm.skus}` : "–";
        const revText = vm.revEur !== null && vm.revEur !== undefined ? formatEur(vm.revEur) : "–";
        const isSelected = selectedLeadIds.has(vm.id);
        const unlockBtn = vm.contactsMasked
          ? `<button type="button" class="btn btn-primary btn-sm btn-unlock-shop" data-shop-id="${escapeHtml(vm.id)}" data-domain="${escapeHtml(vm.domain)}">🔓 1 Credit</button>`
          : `<button type="button" class="btn btn-primary btn-sm btn-crm-single" data-shop-id="${escapeHtml(vm.id)}" data-domain="${escapeHtml(vm.domain)}">→ HubSpot</button>`;
        return `
          <tr class="${isSelected ? "selected" : ""}" data-shop-id="${escapeHtml(vm.id)}">
            <td>
              <input
                type="checkbox"
                class="lead-select-cb"
                data-select-entity="${escapeHtml(vm.id)}"
                aria-label="${escapeHtml(vm.domain)} auswählen"
                ${isSelected ? "checked" : ""}
              />
            </td>
            <td><span class="badge tier-${escapeHtml(vm.tier)}">${escapeHtml(vm.tier)}</span></td>
            <td>
              <a class="lead-shop-link" style="font-size:0.9rem;" href="${escapeHtml(vm.canonicalUrl)}" target="_blank" rel="noopener noreferrer">
                ${escapeHtml(vm.companyName)} ↗
              </a>
              <div class="muted" style="font-size:0.75rem;">${escapeHtml(vm.domain)} · ${escapeHtml(loc)}</div>
            </td>
            <td><strong>${escapeHtml(vm.totalScore.toFixed(1))}</strong></td>
            <td><strong style="color:var(--success-text);">${escapeHtml(revText)}</strong></td>
            <td><div>${escapeHtml(ordersLabel)}</div><div class="muted" style="font-size:0.74rem;">${escapeHtml(skuLabel)} SKUs</div></td>
            <td>${escapeHtml(vm.platform || "–")}</td>
            <td>
              <div class="actions-cell">
                <button type="button" class="btn btn-secondary btn-sm btn-inspect"
                  data-shop-id="${escapeHtml(vm.id)}"
                  data-domain="${escapeHtml(vm.domain)}">Details</button>
                ${unlockBtn}
                <button type="button" class="btn btn-danger btn-exclude"
                  data-shop-id="${escapeHtml(vm.id)}"
                  data-domain="${escapeHtml(vm.domain)}">Sperren</button>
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
    .map((rawShop) => {
      const vm = extractLeadViewModel(rawShop);
      const loc = [vm.postalCode, vm.city].filter(Boolean).join(" ") || "–";
      const typeLabel = LEAD_TYPE_LABELS[vm.leadType] || "Unbekannt";
      const ordersLabel = vm.orders
        ? `~${vm.orders}/Mon.`
        : (ORDER_RANGE_LABELS[vm.orderRange] || "unbekannt");
      const skuLabel = vm.skus ? `~${vm.skus} SKUs` : "unbekannt";
      const revHtml =
        vm.revEur !== null && vm.revEur !== undefined
          ? `<div class="lead-price-tag">${escapeHtml(formatEur(vm.revEur))} / Mon.</div>`
          : `<div class="muted">Umsatz: Volumen unbekannt</div>`;

      const isSelected = selectedLeadIds.has(vm.id);
      const scoreNum = Math.max(0, Math.min(100, vm.totalScore));
      const scoreTone = scoreNum >= 75 ? "score-high" : scoreNum >= 60 ? "score-mid" : scoreNum >= 40 ? "score-low" : "score-min";

      let contactBadgesHtml = "";
      if (vm.contactsMasked) {
        contactBadgesHtml = `
          <div class="contact-badges">
            <span class="contact-chip masked">🔒 Kontakte maskiert (*** · ${vm.contactsCount} verfügbar)</span>
          </div>
        `;
      } else {
        const hasEmail = vm.emails.length > 0;
        const hasPhone = vm.phones.length > 0;
        contactBadgesHtml = `
          <div class="contact-badges">
            <span class="contact-chip ${hasEmail ? "ready" : ""}" title="${hasEmail ? escapeHtml(vm.emails[0]) : "Keine E-Mail erkannt"}">
              ${hasEmail ? `✓ ${escapeHtml(vm.emails[0])}` : "– E-Mail"}
            </span>
            <span class="contact-chip ${hasPhone ? "ready" : ""}" title="${hasPhone ? escapeHtml(vm.phones[0]) : "Keine Telefonnummer erkannt"}">
              ${hasPhone ? `✓ ${escapeHtml(vm.phones[0])}` : "– Telefon"}
            </span>
            ${vm.dms.length > 0 ? `<span class="contact-chip info">✓ ${vm.dms.length} Entscheider</span>` : ""}
            ${vm.hubspotStatus === "synced" ? '<span class="badge tier-A">HubSpot ✓</span>' : ""}
          </div>
        `;
      }

      const primaryActionBtn = vm.contactsMasked
        ? `<button type="button" class="btn btn-primary btn-sm btn-unlock-shop"
             data-shop-id="${escapeHtml(vm.id)}"
             data-domain="${escapeHtml(vm.domain)}">
             🔓 Freischalten (1 Credit)
           </button>`
        : `<button type="button" class="btn btn-primary btn-sm btn-crm-single"
             data-shop-id="${escapeHtml(vm.id)}"
             data-domain="${escapeHtml(vm.domain)}">
             → HubSpot
           </button>`;

      const trafficLabel = vm.traffic !== null && vm.traffic !== undefined
        ? `~${Number(vm.traffic).toLocaleString("de-DE")}/Mon.`
        : "–";

      return `
        <article class="lead-card${isSelected ? " selected" : ""}" data-shop-id="${escapeHtml(vm.id)}">
          <div class="lead-card-top">
            <div style="display:flex;align-items:flex-start;gap:10px;">
              <input
                type="checkbox"
                class="lead-select-cb"
                data-select-entity="${escapeHtml(vm.id)}"
                aria-label="${escapeHtml(vm.domain)} auswählen"
                ${isSelected ? "checked" : ""}
              />
              <div>
                <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                  <span class="badge tier-${escapeHtml(vm.tier)}">Tier ${escapeHtml(vm.tier)}</span>
                  <a class="lead-shop-link" href="${escapeHtml(vm.canonicalUrl)}" target="_blank" rel="noopener noreferrer">
                    ${escapeHtml(vm.companyName)} ↗
                  </a>
                </div>
                <div class="muted" style="margin-top:2px;">
                  <a href="${escapeHtml(vm.canonicalUrl)}" target="_blank" rel="noopener noreferrer" style="color:inherit;text-decoration:none;">
                    ${escapeHtml(vm.domain)}
                  </a>
                </div>
                ${contactBadgesHtml}
              </div>
            </div>
            <div class="lead-score-box">
              ${revHtml}
              <div style="font-size:0.86rem;">
                <strong>Score ${escapeHtml(scoreNum.toFixed(1))}/100</strong>
                <span class="muted"> · Fit ${vm.fitScore.toFixed(0)} · Int ${vm.intentScore.toFixed(0)} · Conf ${vm.confScore.toFixed(0)}</span>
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
            <div class="lead-spec-item"><span>Plattform</span><strong>${escapeHtml(vm.platform || "unbekannt")}</strong></div>
            <div class="lead-spec-item"><span>Fulfillment-Typ</span><strong>${escapeHtml(typeLabel)}</strong></div>
            <div class="lead-spec-item"><span>Standort / Traffic</span><strong>${escapeHtml(loc)} · ${escapeHtml(trafficLabel)}</strong></div>
          </div>

          <div class="lead-card-foot">
            <div class="muted" style="font-size:0.8rem;max-width:60%;">
              ${escapeHtml(vm.salesRec)}
            </div>
            <div class="actions-cell">
              <button type="button" class="btn btn-secondary btn-sm btn-inspect"
                data-shop-id="${escapeHtml(vm.id)}"
                data-domain="${escapeHtml(vm.domain)}">
                Details${isSystemAdmin() ? " &amp; Korrektur" : ""}
              </button>
              ${primaryActionBtn}
              <button type="button" class="btn btn-danger btn-exclude"
                data-shop-id="${escapeHtml(vm.id)}"
                data-domain="${escapeHtml(vm.domain)}">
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

async function unlockSingleShop(shopId, domainName) {
  if (!hasProOrAbove()) {
    showToast("Zum Freischalten von Kontaktdaten wird mindestens der Pro-Plan benötigt.", "error");
    switchTab("profile");
    return;
  }
  try {
    const res = await fetchJson(`/api/v1/saas/shops/${shopId}/unlock`, { method: "POST" });
    if (currentUser) {
      currentUser.credit_balance = res.remaining_credits;
      updateSaasHeaderUI();
    }
    const idx = currentPageLeads.findIndex((s) => String(s.id) === String(shopId));
    if (idx >= 0) currentPageLeads[idx] = res.shop;
    renderCurrentLeads();
    showToast(
      res.already_unlocked
        ? `${domainName} war bereits freigeschaltet (0 Credits abgezogen).`
        : `${domainName} freigeschaltet (${res.credits_charged} Credit · Restguthaben: ${res.remaining_credits}).`
    );
    if (currentInspectedShopId === String(shopId)) {
      await inspectLead(shopId, domainName);
    }
  } catch (err) {
    showToast(`Freischalten fehlgeschlagen: ${err.message}`, "error");
  }
}

async function loadQueriesHistory() {
  if (!isSystemAdmin()) return;
  try {
    const entries = await fetchJson("/api/v1/saas/admin/search-cache?limit=100");
    document.getElementById("queries-count").textContent = entries.length;
    const tbody = document.getElementById("queries-tbody");
    if (!entries.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="muted">Noch keine Suchanfragen im 30-Tage-Cache.</td></tr>';
      return;
    }
    tbody.innerHTML = entries
      .map(
        (q) => `
          <tr>
            <td><strong>${escapeHtml(q.query_text)}</strong></td>
            <td>${escapeHtml(q.country_code)}</td>
            <td>${q.depth}</td>
            <td><strong>${q.results_count}</strong></td>
            <td>$${Number(q.request_cost_usd || 0).toFixed(4)}</td>
            <td>${escapeHtml(formatDateTimeDe(q.fetched_at))}</td>
            <td>${escapeHtml(formatDateTimeDe(q.expires_at))}</td>
          </tr>
        `
      )
      .join("");
  } catch (_err) {
    // Optional
  }
}

function copyBtnHtml(value, label) {
  if (!value || value === "***") return "";
  return `<button type="button" class="copy-btn" data-copy-value="${escapeHtml(value)}" title="${escapeHtml(label)} kopieren" aria-label="${escapeHtml(label)} kopieren"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg></button>`;
}

let currentInspectedShopId = null;
let lastDrawerTrigger = null;

function closeLeadDrawer() {
  const backdrop = document.getElementById("drawer-backdrop");
  if (!backdrop || !backdrop.classList.contains("open")) return;
  backdrop.classList.remove("open");
  backdrop.setAttribute("aria-hidden", "true");
  currentInspectedShopId = null;
  if (lastDrawerTrigger && typeof lastDrawerTrigger.focus === "function") {
    lastDrawerTrigger.focus();
    lastDrawerTrigger = null;
  }
}

async function inspectLead(shopId, domainName) {
  const backdrop = document.getElementById("drawer-backdrop");
  const content = document.getElementById("drawer-content");
  if (!backdrop.classList.contains("open")) {
    lastDrawerTrigger = document.activeElement;
  }
  currentInspectedShopId = String(shopId);
  document.getElementById("drawer-title").textContent = domainName;
  document.getElementById("drawer-subtitle").textContent = `Shop-UUID: ${shopId} · Esc zum Schließen · ↑/↓ nächster Lead`;
  content.innerHTML = `
    <div class="skeleton-card" aria-hidden="true">
      <div class="skeleton-line" style="width:55%;height:20px;"></div>
      <div class="skeleton-line" style="width:100%;height:64px;"></div>
      <div class="skeleton-line" style="width:90%;height:14px;"></div>
      <div class="skeleton-line" style="width:100%;height:110px;"></div>
    </div>
  `;
  backdrop.classList.add("open");
  backdrop.setAttribute("aria-hidden", "false");
  document.getElementById("btn-close-drawer")?.focus();

  try {
    const shop = await fetchJson(`/api/v1/saas/shops/${shopId}`);
    const prof = shop.tenant_profile || {};
    const bd = prof.icp_breakdown || {};
    const fs = shop.fulfillment_signals || {};
    const tier = bd.tier || "D";
    const totalScore = Number(prof.icp_score ?? bd.total_score ?? 0);

    const dimBars = Object.entries(bd.dimension_scores || {})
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

    const reasonsHtml = (bd.reasons || [])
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
      bd.disqualification_reasons && bd.disqualification_reasons.length > 0
        ? `<div class="toast visible error">Disqualifiziert: ${escapeHtml(bd.disqualification_reasons.join(", "))}</div>`
        : "";

    const revVal = bd.estimated_monthly_revenue_eur;
    const revBreakdown = bd.revenue_calculation_breakdown || {};
    const revHtml =
      revVal !== null && revVal !== undefined
        ? `
          <div class="rev-box">
            <div style="display:flex;justify-content:space-between;align-items:center;">
              <div>
                <div class="muted">Geschätzter monatlicher Serviceumsatz</div>
                <div class="rev-amount">${escapeHtml(formatEur(revVal))} / Monat</div>
              </div>
              <span class="badge tier-A">Revenue-Score ${Number(bd.revenue_potential_score || 0).toFixed(0)}/100</span>
            </div>
            <div class="muted" style="margin-top:4px;">
              ${escapeHtml(bd.estimated_monthly_parcels || 0)} Sendungen/Monat (${escapeHtml(revBreakdown.daily_parcels || "–")}/Tag × ${escapeHtml(revBreakdown.working_days_per_month || 22)} Tage) · Modellrechnung ohne Porto.
            </div>
          </div>
        `
        : `
          <div class="info-callout" style="margin-bottom:0;">
            <strong>Umsatzpotenzial noch nicht berechenbar:</strong> Keine Bestellvolumendaten im Crawl erkannt.
          </div>
        `;

    const contactsSectionHtml = shop.contacts_masked
      ? `
        <div class="unlock-callout">
          <div>
            <strong>🔒 Kontaktdaten sind maskiert (***)</strong>
            <div class="muted">${shop.contacts_available_count} geprüfte Kontakte verfügbar. Nach Freischaltung dauerhaft ohne erneuten Credit-Abzug sichtbar.</div>
          </div>
          <button type="button" class="btn btn-primary btn-sm" id="btn-drawer-unlock">
            Für 1 Credit freischalten
          </button>
        </div>
      `
      : (shop.contacts || []).length > 0
        ? `
          <div class="session-list">
            ${(shop.contacts || [])
              .map(
                (c) => `
                <div class="session-card">
                  <div>
                    <strong>${escapeHtml(c.full_name || "Kontakt")}</strong>
                    ${c.role ? `<span class="muted"> · ${escapeHtml(c.role)}</span>` : ""}
                    <div class="muted" style="margin-top:3px;">
                      ${c.email ? `E-Mail: <code>${escapeHtml(c.email)}</code>${copyBtnHtml(c.email, "E-Mail")} ` : ""}
                      ${c.phone ? `· Tel.: <code>${escapeHtml(c.phone)}</code>${copyBtnHtml(c.phone, "Telefon")} ` : ""}
                      ${c.linkedin_url ? `· <a href="${escapeHtml(c.linkedin_url)}" target="_blank" rel="noopener noreferrer">LinkedIn ↗</a>` : ""}
                    </div>
                  </div>
                </div>
              `
              )
              .join("")}
          </div>
        `
        : '<p class="muted">Noch keine Kontakte aus dem Impressum extrahiert.</p>';

    const listOptionsHtml = tenantListsCache.length
      ? `
        <div style="display:flex;gap:8px;margin-top:8px;">
          <select id="drawer-list-select" style="flex:1;">
            ${tenantListsCache.map((l) => `<option value="${escapeHtml(l.id)}">${escapeHtml(l.name)}</option>`).join("")}
          </select>
          <button type="button" class="btn btn-secondary btn-sm" id="btn-drawer-add-list">+ Zur Liste</button>
        </div>
      `
      : "";

    const adminCorrectionHtml = isSystemAdmin()
      ? `
        <div>
          <h3>System-Admin: Daten-Korrektur &amp; Live-Crawler</h3>
          <form id="qual-form" class="qual-form">
            <div class="qual-grid">
              <div>
                <label for="q-company-name">Firmenname</label>
                <input type="text" id="q-company-name" value="${escapeHtml(shop.company_name || "")}" placeholder="Firma GmbH" />
              </div>
              <div>
                <label for="q-shop-system">Shopsystem</label>
                <input type="text" id="q-shop-system" value="${escapeHtml(shop.shop_system || "")}" placeholder="shopify, shopware, …" />
              </div>
              <div>
                <label for="q-monthly-orders">Bestellungen / Monat (exakt)</label>
                <input type="number" id="q-monthly-orders" min="0" max="1000000" value="${fs.estimated_monthly_orders !== null && fs.estimated_monthly_orders !== undefined ? escapeHtml(fs.estimated_monthly_orders) : ""}" placeholder="z. B. 1200" />
              </div>
              <div>
                <label for="q-order-range">Bestell-Korridor / Monat</label>
                <select id="q-order-range">
                  <option value="unknown" ${(fs.monthly_order_range || "unknown") === "unknown" ? "selected" : ""}>Unbekannt</option>
                  <option value="under_500" ${fs.monthly_order_range === "under_500" ? "selected" : ""}>unter 500 / Monat</option>
                  <option value="500_1500" ${fs.monthly_order_range === "500_1500" ? "selected" : ""}>500 – 1.500 / Monat</option>
                  <option value="1500_4000" ${fs.monthly_order_range === "1500_4000" ? "selected" : ""}>1.500 – 4.000 / Monat</option>
                  <option value="4000_plus" ${fs.monthly_order_range === "4000_plus" ? "selected" : ""}>4.000+ / Monat</option>
                </select>
              </div>
              <div>
                <label for="q-sku-count">Unterschiedliche SKUs</label>
                <input type="number" id="q-sku-count" min="0" max="100000" value="${fs.estimated_sku_count !== null && fs.estimated_sku_count !== undefined ? escapeHtml(fs.estimated_sku_count) : ""}" placeholder="z. B. 180" />
              </div>
              <div>
                <label for="q-fulfillment-status">Fulfillment-Status</label>
                <select id="q-fulfillment-status">
                  <option value="unknown" ${(fs.fulfillment_status || "unknown") === "unknown" ? "selected" : ""}>Unbekannt</option>
                  <option value="self_fulfilled" ${fs.fulfillment_status === "self_fulfilled" ? "selected" : ""}>Eigenabwicklung (self_fulfilled)</option>
                  <option value="mixed" ${fs.fulfillment_status === "mixed" ? "selected" : ""}>Mischform (mixed)</option>
                  <option value="3pl" ${fs.fulfillment_status === "3pl" ? "selected" : ""}>Externer 3PL-Partner (3pl)</option>
                </select>
              </div>
            </div>
            <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
              <button type="button" class="btn btn-secondary btn-sm" id="btn-drawer-recrawl">
                Website jetzt neu crawlen
              </button>
              <button type="submit" class="btn btn-primary btn-sm" id="btn-save-qual">
                Daten speichern &amp; Neu bewerten
              </button>
            </div>
          </form>
        </div>
      `
      : "";

    const growthSignals = fs.growth_signals || [];
    const growthHtml = growthSignals.length
      ? growthSignals
          .map((g) => `<span class="badge tier-B" style="margin-right:4px;">${escapeHtml(typeof g === "object" ? (g.label || g.key) : g)}</span>`)
          .join("")
      : '<span class="muted">Keine erkannt</span>';

    content.innerHTML = `
      ${disqHtml}
      <div>
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
          <h3 style="margin:0;">Priorität <span class="badge tier-${escapeHtml(tier)}">Tier ${escapeHtml(tier)}</span> · ${escapeHtml(totalScore.toFixed(1))} / 100</h3>
          <span class="badge tier-B">${escapeHtml(LEAD_TYPE_LABELS[bd.lead_type] || "Unbekannt")}</span>
        </div>
        <div class="score-trio">
          <div class="score-pill-card"><div class="label">Fit-Score</div><div class="val">${Number(bd.fit_score || 0).toFixed(0)}</div></div>
          <div class="score-pill-card"><div class="label">Intent-Score</div><div class="val">${Number(bd.intent_score || 0).toFixed(0)}</div></div>
          <div class="score-pill-card"><div class="label">Confidence</div><div class="val">${Number(bd.confidence_score || 0).toFixed(0)}</div></div>
        </div>
        ${bd.sales_recommendation ? `<div class="info-callout" style="margin-bottom:12px;"><strong>Vertriebsempfehlung:</strong> ${escapeHtml(bd.sales_recommendation)}</div>` : ""}
        ${dimBars}
      </div>

      <div>
        <h3>Kontakte &amp; Entscheider (${shop.contacts_available_count})</h3>
        ${contactsSectionHtml}
      </div>

      <div>
        <h3>Wirtschaftlichkeit</h3>
        ${revHtml}
      </div>

      <div>
        <h3>Mandanten-Notizen, Listen &amp; HubSpot</h3>
        <form id="overlay-notes-form" class="qual-form">
          <textarea id="drawer-notes-input" rows="2" placeholder="Interne Vertriebsnotizen (RLS-isoliert für deinen Mandanten)…" style="width:100%;padding:8px;border-radius:8px;border:1px solid var(--border);">${escapeHtml(prof.notes || "")}</textarea>
          <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <button type="button" class="btn btn-secondary btn-sm" id="btn-drawer-hubspot">
              An HubSpot senden ${prof.hubspot_company_id ? `(ID: ${escapeHtml(prof.hubspot_company_id)})` : ""}
            </button>
            <button type="submit" class="btn btn-primary btn-sm" id="btn-save-notes">Notiz speichern</button>
          </div>
        </form>
        ${listOptionsHtml}
      </div>

      ${adminCorrectionHtml}

      <div>
        <h3>Unternehmens- &amp; Fulfillment-Profil</h3>
        <div class="meta-grid">
          <div><strong>Firma:</strong> ${escapeHtml(shop.company_name || "–")}</div>
          <div><strong>Rechtsform:</strong> ${escapeHtml(shop.legal_form || "–")}</div>
          <div><strong>USt-IdNr.:</strong> ${escapeHtml(shop.vat_id || "–")}${copyBtnHtml(shop.vat_id, "USt-IdNr.")}</div>
          <div><strong>Adresse:</strong> ${escapeHtml([shop.postal_code, shop.city, shop.country_code].filter(Boolean).join(" ") || "–")}</div>
          <div><strong>Shopsystem:</strong> ${escapeHtml(shop.shop_system || "unbekannt")}</div>
          <div><strong>Traffic (Schätzung):</strong> ${shop.traffic_estimate !== null && shop.traffic_estimate !== undefined ? `${Number(shop.traffic_estimate).toLocaleString("de-DE")}/Mon.` : "–"}</div>
          <div><strong>Unterschiedliche SKUs:</strong> ${escapeHtml(fs.estimated_sku_count ? `~${fs.estimated_sku_count} SKUs` : (fs.estimated_sku_bucket || "unknown"))} ${evBadge(fs.sku_count_evidence_type)}</div>
          <div><strong>Bestellungen / Monat:</strong> ${escapeHtml(fs.estimated_monthly_orders ? `~${fs.estimated_monthly_orders}/Mon.` : (ORDER_RANGE_LABELS[fs.monthly_order_range] || "unbekannt"))} ${evBadge(fs.monthly_order_evidence_type)}</div>
          <div><strong>Fulfillment-Status:</strong> ${escapeHtml(fs.fulfillment_status || "unknown")} ${evBadge(fs.fulfillment_status_evidence_type)}</div>
          <div><strong>Lagertyp / Retouren:</strong> ${escapeHtml(fs.warehouse_type || "unknown")} / ${escapeHtml(fs.return_process || "unknown")}</div>
          <div><strong>Carrier:</strong> ${escapeHtml((fs.shipping_carriers || []).join(", ") || "–")}</div>
          <div><strong>Marktplätze:</strong> ${escapeHtml((fs.marketplaces || []).join(", ") || "–")}</div>
          <div style="grid-column: 1 / -1;"><strong>Wachstumssignale:</strong> ${growthHtml}</div>
        </div>
        <div class="uwg-note">
          <strong>Rechtlicher Hinweis (§ 7 UWG &amp; DSGVO):</strong> Widersprochene Kontakte werden automatisch systemweit ausgeblendet. Eine Impressums-E-Mail ersetzt keine Werbe-Einwilligung.
        </div>
      </div>

      <div>
        <h3>Score-Begründungen (${(bd.reasons || []).length})</h3>
        <ul class="reason-list">${reasonsHtml || '<li class="muted">Keine Begründungen.</li>'}</ul>
      </div>
    `;

    document.getElementById("btn-drawer-unlock")?.addEventListener("click", () => {
      unlockSingleShop(shop.id, shop.domain);
    });

    document.getElementById("btn-drawer-hubspot")?.addEventListener("click", () => {
      syncSingleLeadToHubspot(shop.id, shop.domain);
    });

    document.getElementById("overlay-notes-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!hasProOrAbove()) {
        showToast("Mandanten-Notizen sind ab dem Pro-Plan verfügbar.", "error");
        return;
      }
      const btn = document.getElementById("btn-save-notes");
      setButtonLoading(btn, true);
      try {
        await fetchJson(`/api/v1/saas/shops/${shop.id}/profile`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ notes: document.getElementById("drawer-notes-input").value }),
        });
        showToast("Notiz gespeichert.");
        await loadLeads(false);
      } catch (err) {
        showToast(`Notiz-Fehler: ${err.message}`, "error");
      } finally {
        setButtonLoading(btn, false);
      }
    });

    document.getElementById("btn-drawer-add-list")?.addEventListener("click", async () => {
      const listId = document.getElementById("drawer-list-select")?.value;
      if (!listId) return;
      try {
        await fetchJson(`/api/v1/saas/lists/${listId}/items`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ shop_id: shop.id }),
        });
        showToast(`${shop.domain} zur Liste hinzugefügt.`);
        await loadTenantLists();
      } catch (err) {
        showToast(`Hinzufügen fehlgeschlagen: ${err.message}`, "error");
      }
    });

    document.getElementById("btn-drawer-recrawl")?.addEventListener("click", async () => {
      const btn = document.getElementById("btn-drawer-recrawl");
      setButtonLoading(btn, true);
      try {
        await fetchJson(`/api/v1/saas/admin/shops/${shop.id}/recrawl`, { method: "POST" });
        showToast(`Website ${shop.domain} neu gecrawlt und bewertet.`);
        await inspectLead(shop.id, shop.domain);
        await refreshAll();
      } catch (err) {
        showToast(`Recrawl fehlgeschlagen: ${err.message}`, "error");
      } finally {
        setButtonLoading(btn, false);
      }
    });

    document.getElementById("qual-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = document.getElementById("btn-save-qual");
      setButtonLoading(btn, true);
      try {
        const rawOrders = document.getElementById("q-monthly-orders").value.trim();
        const rawSkus = document.getElementById("q-sku-count").value.trim();
        const payload = {
          company_name: document.getElementById("q-company-name").value.trim(),
          shop_system: document.getElementById("q-shop-system").value.trim(),
          fulfillment_status: document.getElementById("q-fulfillment-status").value,
          monthly_order_range: document.getElementById("q-order-range").value,
        };
        if (rawOrders !== "") payload.estimated_monthly_orders = Number(rawOrders);
        if (rawSkus !== "") payload.estimated_sku_count = Number(rawSkus);

        await fetchJson(`/api/v1/saas/admin/shops/${shop.id}/qualification`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        showToast(`Daten für ${shop.domain} gespeichert und neu bewertet.`);
        await inspectLead(shop.id, shop.domain);
        await refreshAll();
      } catch (err) {
        showToast(`Speichern fehlgeschlagen: ${err.message}`, "error");
      } finally {
        setButtonLoading(btn, false);
      }
    });
  } catch (err) {
    content.innerHTML = `<div class="toast visible error">Fehler beim Laden: ${escapeHtml(err.message)}</div>`;
  }
}

async function excludeDomain(shopId, domainName) {
  if (!hasProOrAbove()) {
    showToast("Blacklisting ist ab dem Pro-Plan verfügbar.", "error");
    return;
  }
  const ok = await confirmAction({
    title: "Shop auf Blacklist setzen?",
    message: `Möchtest du „${domainName}“ für deinen Mandanten sperren? Der Shop wird ausgeblendet und als Disqualified markiert.`,
    confirmLabel: "Ja, sperren",
    danger: true,
  });
  if (!ok) return;
  try {
    await fetchJson(`/api/v1/saas/shops/${shopId}/profile`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ is_blacklisted: true }),
    });
    showToast(`${domainName} wurde auf deine Blacklist gesetzt.`);
    await refreshAll();
  } catch (err) {
    showToast(`Sperre fehlgeschlagen: ${err.message}`, "error");
  }
}

async function refreshAll() {
  const refreshBtn = document.getElementById("btn-refresh");
  if (refreshBtn) refreshBtn.classList.add("is-spinning");
  try {
    const tasks = [loadOverview(), loadLeads(), loadTenantLists()];
    if (isSystemAdmin()) tasks.push(loadQueueStatus());
    await Promise.all(tasks);
  } catch (err) {
    showToast(`Fehler beim Aktualisieren: ${err.message}`, "error");
  } finally {
    if (refreshBtn) refreshBtn.classList.remove("is-spinning");
  }
}

async function cancelQueuedDataForSeoJobs() {
  const ok = await confirmAction({
    title: "DataForSEO-Jobs abbrechen?",
    message: "Alle wartenden Suchanfragen in der Queue werden entfernt.",
    confirmLabel: "Jobs abbrechen",
    danger: true,
  });
  if (!ok) return;
  try {
    const res = await fetchJson("/api/v1/saas/admin/jobs/cancel-discovery", {
      method: "POST",
    });
    showToast(`${res.cancelled_count} wartende Discovery-Jobs abgebrochen.`, "success");
    await loadQueueStatus();
    await refreshCampaignPreview();
  } catch (err) {
    showToast(`Abbruch fehlgeschlagen: ${err.message}`, "error");
  }
}

async function cancelAllPipelineJobs() {
  const ok = await confirmAction({
    title: "Gesamte Pipeline stoppen?",
    message: "Alle laufenden und wartenden Hintergrund-Jobs werden abgebrochen.",
    confirmLabel: "Pipeline stoppen",
    danger: true,
  });
  if (!ok) return;
  try {
    const res = await fetchJson("/api/v1/saas/admin/jobs/cancel-all?clear_processing=true", {
      method: "POST",
    });
    document.getElementById("queue-banner").classList.remove("visible");
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    showToast(`Pipeline gestoppt (${res.cancelled_count} Jobs abgebrochen / bereinigt).`, "success");
    await loadQueueStatus();
    await refreshCampaignPreview();
  } catch (err) {
    showToast(`Stoppen fehlgeschlagen: ${err.message}`, "error");
  }
}

document.getElementById("btn-cancel-discovery-banner")?.addEventListener("click", cancelQueuedDataForSeoJobs);
document.getElementById("btn-cancel-discovery-tab")?.addEventListener("click", cancelQueuedDataForSeoJobs);
document.getElementById("btn-cancel-all-banner")?.addEventListener("click", cancelAllPipelineJobs);
