// Auth & Profile
function setAuthMode(mode) {
  document.querySelectorAll(".auth-tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.mode === mode);
  });
  document.getElementById("auth-form-login").style.display = mode === "login" ? "flex" : "none";
  document.getElementById("auth-form-register").style.display = mode === "register" ? "flex" : "none";
  const errEl = document.getElementById("auth-error");
  errEl.classList.remove("visible");
  errEl.textContent = "";
}

document.querySelectorAll(".auth-tab").forEach((btn) => {
  btn.addEventListener("click", () => setAuthMode(btn.dataset.mode));
});

function showAuthScreen() {
  currentUser = null;
  document.getElementById("auth-screen").classList.add("visible");
  document.getElementById("app-shell").classList.remove("visible");
}

function updateHeaderProfileTooltip(fullName) {
  const btn = document.getElementById("btn-header-profile");
  if (!btn) return;
  const label = fullName ? `Profil & Integrationen (${fullName})` : "Profil & Integrationen";
  btn.setAttribute("aria-label", label);
  btn.setAttribute("title", label);
  btn.setAttribute("data-tooltip", label);
}

function showAppShell(user) {
  currentUser = user;
  document.getElementById("auth-screen").classList.remove("visible");
  document.getElementById("app-shell").classList.add("visible");
  updateHeaderProfileTooltip(user.full_name);
  renderChips();
  updateBannerToLeadsVisibility();
  loadActiveCrmOptions();
  loadIcpProfile();
  loadPricingConfig();
  refreshAll();
}

async function checkAuthOnLoad() {
  try {
    const user = await fetchJson("/api/v1/auth/me");
    showAppShell(user);
  } catch (_err) {
    showAuthScreen();
  }
}

document.getElementById("auth-form-login").addEventListener("submit", async (e) => {
  e.preventDefault();
  const errEl = document.getElementById("auth-error");
  errEl.classList.remove("visible");
  try {
    const user = await fetchJson("/api/v1/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        email: document.getElementById("login-email").value.trim(),
        password: document.getElementById("login-password").value,
      }),
    });
    showAppShell(user);
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.add("visible");
  }
});

document.getElementById("auth-form-register").addEventListener("submit", async (e) => {
  e.preventDefault();
  const errEl = document.getElementById("auth-error");
  errEl.classList.remove("visible");
  try {
    const user = await fetchJson("/api/v1/auth/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        full_name: document.getElementById("reg-name").value.trim(),
        company_name: document.getElementById("reg-company").value.trim() || null,
        email: document.getElementById("reg-email").value.trim(),
        password: document.getElementById("reg-password").value,
      }),
    });
    showAppShell(user);
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.add("visible");
  }
});

document.getElementById("btn-logout").addEventListener("click", async () => {
  try {
    await fetch("/api/v1/auth/logout", { method: "POST" });
  } catch (_err) {
    // Ignore
  }
  showAuthScreen();
});

document.getElementById("btn-header-profile").addEventListener("click", () => switchTab("profile"));

async function loadProfileAndIntegrations() {
  if (currentUser) {
    document.getElementById("prof-email").value = currentUser.email || "";
    document.getElementById("prof-name").value = currentUser.full_name || "";
    document.getElementById("prof-company").value = currentUser.company_name || "";
  }
  const listEl = document.getElementById("integrations-list");
  try {
    const items = await fetchJson("/api/v1/integrations");
    listEl.innerHTML = items
      .map((item) => {
        const statusBadge = item.is_connected
          ? `<span class="badge tier-A">Verbunden</span>`
          : `<span class="badge tier-D">Nicht verbunden</span>`;
        const loginInfo = item.login
          ? `<div class="muted">Login: <code>${escapeHtml(item.login)}</code></div>`
          : "";
        const tokenInfo = item.masked_token
          ? `<div class="muted">Gespeichertes Token/Passwort: <code>${escapeHtml(item.masked_token)}</code></div>`
          : "";
        const loginInputHtml = item.requires_login
          ? `<div>
              <label style="display:block;font-size:0.75rem;font-weight:600;color:var(--text-muted);margin-bottom:3px;">${escapeHtml(item.login_label || "Login")}</label>
              <input type="text" class="int-login-input full-width" data-provider="${escapeHtml(item.provider)}" value="${escapeHtml(item.login || "")}" placeholder="${escapeHtml(item.login_placeholder || "")}" style="padding:7px 9px;border:1px solid #cbd5e1;border-radius:6px;" />
            </div>`
          : "";
        const disconnectBtn = item.is_connected
          ? `<button type="button" class="btn btn-danger btn-sm btn-int-disconnect" data-provider="${escapeHtml(item.provider)}">Trennen</button>`
          : "";
        return `
          <div class="integration-card ${item.is_connected ? "connected" : ""}">
            <div class="integration-head">
              <strong>${escapeHtml(item.display_name)}</strong>
              ${statusBadge}
            </div>
            <div class="muted">${escapeHtml(item.description)}</div>
            ${loginInfo}
            ${tokenInfo}
            ${loginInputHtml}
            <div>
              <label style="display:block;font-size:0.75rem;font-weight:600;color:var(--text-muted);margin-bottom:3px;">${escapeHtml(item.credential_label)}</label>
              <input type="password" class="int-token-input full-width" data-provider="${escapeHtml(item.provider)}" placeholder="${escapeHtml(item.credential_placeholder)}" style="padding:7px 9px;border:1px solid #cbd5e1;border-radius:6px;" />
            </div>
            <div style="display:flex;justify-content:space-between;gap:8px;">
              ${disconnectBtn}
              <button type="button" class="btn btn-primary btn-sm btn-int-connect" data-provider="${escapeHtml(item.provider)}">
                ${item.is_connected ? "Aktualisieren" : "Verbinden"}
              </button>
            </div>
          </div>
        `;
      })
      .join("");
  } catch (err) {
    listEl.innerHTML = `<div class="toast visible error">Integrationen konnten nicht geladen werden: ${escapeHtml(err.message)}</div>`;
  }
}

document.getElementById("profile-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const updated = await fetchJson("/api/v1/auth/me", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        full_name: document.getElementById("prof-name").value.trim(),
        company_name: document.getElementById("prof-company").value.trim() || null,
      }),
    });
    currentUser = updated;
    updateHeaderProfileTooltip(updated.full_name);
    showToast("Profil gespeichert.");
  } catch (err) {
    showToast(`Profil-Fehler: ${err.message}`, "error");
  }
});

document.getElementById("integrations-list").addEventListener("click", async (e) => {
  const connectBtn = e.target.closest(".btn-int-connect");
  if (connectBtn) {
    const provider = connectBtn.dataset.provider;
    const input = document.querySelector(`.int-token-input[data-provider="${provider}"]`);
    const loginInput = document.querySelector(`.int-login-input[data-provider="${provider}"]`);
    const token = input ? input.value.trim() : "";
    const login = loginInput ? loginInput.value.trim() : null;
    if (!token) {
      showToast("Bitte zuerst ein Token / Passwort eingeben.", "error");
      return;
    }
    if (loginInput && !login) {
      showToast("Bitte auch den Login (E-Mail) eingeben.", "error");
      return;
    }
    try {
      await fetchJson(`/api/v1/integrations/${provider}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ login, access_token: token }),
      });
      showToast(`${provider} erfolgreich verbunden.`);
      await loadProfileAndIntegrations();
      await loadActiveCrmOptions();
      await loadPipelineWorkflowStatus();
    } catch (err) {
      showToast(`Verbindung fehlgeschlagen: ${err.message}`, "error");
    }
    return;
  }

  const discBtn = e.target.closest(".btn-int-disconnect");
  if (discBtn) {
    const provider = discBtn.dataset.provider;
    const ok = await confirmAction({
      title: "Integration trennen?",
      message: `Möchtest du die Verbindung zu „${provider}“ wirklich trennen? Gespeicherte Zugangsdaten werden entfernt.`,
      confirmLabel: "Verbindung trennen",
      danger: true,
    });
    if (!ok) return;
    try {
      await fetch(`/api/v1/integrations/${provider}`, { method: "DELETE" });
      showToast(`${provider} getrennt.`);
      await loadProfileAndIntegrations();
      await loadActiveCrmOptions();
    } catch (err) {
      showToast(`Trennen fehlgeschlagen: ${err.message}`, "error");
    }
  }
});

// Navigation & Presets
document.querySelectorAll(".nav-tab").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});
document.getElementById("btn-banner-to-leads").addEventListener("click", () => switchTab("leads"));
document.getElementById("btn-refresh").addEventListener("click", refreshAll);

document.getElementById("category-chips").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-cat]");
  if (!btn) return;
  const cat = btn.dataset.cat;
  if (selectedCategories.has(cat)) selectedCategories.delete(cat);
  else selectedCategories.add(cat);
  renderChips();
  refreshCampaignPreview();
});

document.getElementById("intent-chips").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-intent]");
  if (!btn) return;
  const intent = btn.dataset.intent;
  if (selectedIntents.has(intent) && selectedIntents.size > 1) selectedIntents.delete(intent);
  else selectedIntents.add(intent);
  renderChips();
  refreshCampaignPreview();
});

document.getElementById("preset-d2c").addEventListener("click", () => {
  selectedCategories.clear();
  PRESET_CATEGORIES.slice(0, 10).forEach((c) => selectedCategories.add(c));
  document.getElementById("campaign-regions").value = "";
  document.getElementById("campaign-depth").value = "50";
  renderChips();
  refreshCampaignPreview();
});

document.getElementById("preset-de").addEventListener("click", () => {
  document.getElementById("campaign-regions").value = "";
  refreshCampaignPreview();
});

document.getElementById("preset-corridor").addEventListener("click", () => {
  document.getElementById("campaign-regions").value = "Speyer, Mannheim, Heidelberg, Karlsruhe, Frankfurt";
  refreshCampaignPreview();
});

document.getElementById("preset-clear").addEventListener("click", () => {
  selectedCategories.clear();
  document.getElementById("custom-categories").value = "";
  document.getElementById("campaign-regions").value = "";
  renderChips();
  refreshCampaignPreview();
});

["custom-categories", "campaign-regions"].forEach((id) => {
  document.getElementById(id).addEventListener("input", () => {
    clearTimeout(window.__prevTimer);
    window.__prevTimer = setTimeout(refreshCampaignPreview, 250);
  });
});

["campaign-depth", "campaign-provider", "campaign-skip-existing", "campaign-auto-enrich"].forEach((id) => {
  document.getElementById(id).addEventListener("change", refreshCampaignPreview);
});

document.getElementById("btn-launch-campaign").addEventListener("click", async () => {
  const payload = buildCampaignPayload();
  const btn = document.getElementById("btn-launch-campaign");
  btn.disabled = true;
  try {
    const res = await fetchJson("/api/v1/discovery/campaigns/launch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    showToast(
      `Kampagne gestartet: ${res.queries_enqueued} Suchanfragen eingereiht (${res.already_run_skipped} bereits erledigt übersprungen, ~${res.queries_enqueued * res.depth} Treffer erwartet).`,
      "success"
    );
    await loadQueueStatus();
    await loadQueriesHistory();
    await refreshCampaignPreview();
    switchTab("leads");
  } catch (err) {
    showToast(`Kampagnen-Start fehlgeschlagen: ${err.message}`, "error");
    btn.disabled = false;
  }
});
