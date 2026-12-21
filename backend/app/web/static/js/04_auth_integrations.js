// SaaS Auth, Profile, Billing, Agency & System-Admin Console
let lastDevResetToken = "";

const CLIENT_WEAK_PASSWORDS = new Set([
  "12345678",
  "123456789",
  "1234567890",
  "87654321",
  "00000000",
  "11111111",
  "password",
  "password1",
  "password123",
  "passwort",
  "passwort1",
  "passwort123",
  "qwertzui",
  "qwertz123",
  "qwertyui",
  "qwerty123",
  "abcdefgh",
  "iloveyou",
  "admin123",
  "admin1234",
  "welcome1",
  "letmein1",
  "changeme",
  "fulfillment",
]);

function evaluatePasswordStrength(pwd, emailHint = "") {
  if (!pwd) {
    return { level: 0, label: "Mindestens 8 Zeichen, kein häufiges Standardpasswort" };
  }
  const trimmed = pwd.trim();
  const lowered = trimmed.toLowerCase();
  if (pwd.length < 8 || !trimmed) {
    return { level: 1, label: "Zu kurz – mindestens 8 Zeichen erforderlich" };
  }
  if (CLIENT_WEAK_PASSWORDS.has(lowered) || new Set(lowered).size < 3) {
    return { level: 1, label: "Unsicher – häufiges oder zu einfaches Passwort" };
  }
  if (emailHint) {
    const normEmail = emailHint.trim().toLowerCase();
    const local = normEmail.split("@")[0] || "";
    if (lowered === normEmail || (local.length >= 4 && lowered === local)) {
      return { level: 1, label: "Unsicher – darf nicht der E-Mail entsprechen" };
    }
  }
  let classes = 0;
  if (/[a-z]/.test(pwd)) classes += 1;
  if (/[A-Z]/.test(pwd)) classes += 1;
  if (/[0-9]/.test(pwd)) classes += 1;
  if (/[^A-Za-z0-9]/.test(pwd)) classes += 1;

  if (pwd.length >= 16 || (pwd.length >= 12 && classes >= 3)) {
    return { level: 4, label: "Sehr starkes Passwort" };
  }
  if (pwd.length >= 11 || classes >= 3) {
    return { level: 3, label: "Starkes Passwort" };
  }
  return { level: 2, label: "Gültig – mehr Länge oder Sonderzeichen erhöhen den Schutz" };
}

function bindPasswordStrengthMeter(inputId, meterId, getEmailHint) {
  const input = document.getElementById(inputId);
  const meter = document.getElementById(meterId);
  if (!input || !meter) return;
  const labelEl = meter.querySelector(".pwd-meter-label");
  const update = () => {
    const res = evaluatePasswordStrength(input.value, getEmailHint ? getEmailHint() : "");
    if (res.level > 0) meter.setAttribute("data-level", String(res.level));
    else meter.removeAttribute("data-level");
    if (labelEl) labelEl.textContent = res.label;
  };
  input.addEventListener("input", update);
}

bindPasswordStrengthMeter("reg-password", "reg-pwd-meter", () => document.getElementById("reg-email")?.value || "");
bindPasswordStrengthMeter("reset-new-password", "reset-pwd-meter", () => document.getElementById("forgot-email")?.value || "");
bindPasswordStrengthMeter("pwd-new", "change-pwd-meter", () => currentUser?.email || "");

document.addEventListener("click", (e) => {
  const toggleBtn = e.target.closest(".pwd-toggle-btn[data-toggle-pwd]");
  if (!toggleBtn) return;
  const targetId = toggleBtn.dataset.togglePwd;
  const input = document.getElementById(targetId);
  if (!input) return;
  const reveal = input.type === "password";
  input.type = reveal ? "text" : "password";
  toggleBtn.textContent = reveal ? "Verbergen" : "Anzeigen";
  toggleBtn.setAttribute("aria-label", reveal ? "Passwort verbergen" : "Passwort anzeigen");
  toggleBtn.setAttribute("title", reveal ? "Passwort verbergen" : "Passwort anzeigen");
});

function formatDateTimeDe(iso) {
  if (!iso) return "–";
  try {
    return new Date(iso).toLocaleString("de-DE", {
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch (_e) {
    return iso;
  }
}

const AUTH_SUBTITLES = {
  login: "Melde dich in deinem SaaS-Mandanten an, um Leads zu filtern, freizuschalten und zu synchronisieren.",
  register: "Erstelle einen neuen Mandanten im Free-Plan (jederzeit auf Pro oder Agency erweiterbar).",
  forgot: "Passwort vergessen? Gib deine E-Mail-Adresse ein, um einen Reset-Link anzufordern.",
  reset: "Vergib jetzt ein neues Passwort für dein Konto.",
};

function clearAuthMessages() {
  ["auth-error", "auth-notice"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) {
      el.classList.remove("visible");
      el.textContent = "";
    }
  });
}

function showAuthError(message) {
  document.getElementById("auth-notice")?.classList.remove("visible");
  const errEl = document.getElementById("auth-error");
  if (errEl) {
    errEl.textContent = message;
    errEl.classList.add("visible");
  }
}

function showAuthNotice(message) {
  document.getElementById("auth-error")?.classList.remove("visible");
  const noticeEl = document.getElementById("auth-notice");
  if (noticeEl) {
    noticeEl.textContent = message;
    noticeEl.classList.add("visible");
  }
}

function setAuthMode(mode, options = {}) {
  const isTabMode = mode === "login" || mode === "register";
  const tabsBar = document.getElementById("auth-tabs-bar");
  if (tabsBar) tabsBar.style.display = isTabMode ? "grid" : "none";

  document.querySelectorAll(".auth-tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.mode === mode);
  });

  const subEl = document.getElementById("auth-subtitle");
  if (subEl && AUTH_SUBTITLES[mode]) subEl.textContent = AUTH_SUBTITLES[mode];

  document.getElementById("auth-form-login").style.display = mode === "login" ? "flex" : "none";
  document.getElementById("auth-form-register").style.display = mode === "register" ? "flex" : "none";
  document.getElementById("auth-form-forgot").style.display = mode === "forgot" ? "flex" : "none";
  document.getElementById("auth-form-reset").style.display = mode === "reset" ? "flex" : "none";

  if (!options.keepMessages) clearAuthMessages();
}

document.querySelectorAll(".auth-tab").forEach((btn) => {
  btn.addEventListener("click", () => setAuthMode(btn.dataset.mode));
});

function showAuthScreen(initialMode = "login", options = {}) {
  currentUser = null;
  document.getElementById("auth-screen").classList.add("visible");
  document.getElementById("app-shell").classList.remove("visible");
  setAuthMode(initialMode, options);
}

function updateHeaderProfileTooltip(fullName) {
  const btn = document.getElementById("btn-header-profile");
  if (!btn) return;
  const label = fullName
    ? `Profil, Billing & Integrationen (${fullName})`
    : "Profil, Billing & Integrationen";
  btn.setAttribute("aria-label", label);
  btn.setAttribute("title", label);
  btn.setAttribute("data-tooltip", label);
}

function showAppShell(user) {
  currentUser = user;
  document.getElementById("auth-screen").classList.remove("visible");
  document.getElementById("app-shell").classList.add("visible");
  updateHeaderProfileTooltip(user.full_name);
  updateSaasHeaderUI();
  renderChips();
  updateBannerToLeadsVisibility();
  loadActiveCrmOptions();
  loadIcpProfile();
  refreshAll();
}

async function checkAuthOnLoad() {
  const params = new URLSearchParams(window.location.search);
  const resetTokenFromUrl = (params.get("reset_token") || "").trim();
  const billingState = (params.get("billing") || "").trim();

  if (billingState) {
    params.delete("billing");
    const q = params.toString();
    window.history.replaceState({}, "", `${window.location.pathname}${q ? `?${q}` : ""}`);
  }

  if (resetTokenFromUrl) {
    params.delete("reset_token");
    const cleanQuery = params.toString();
    window.history.replaceState(
      {},
      "",
      `${window.location.pathname}${cleanQuery ? `?${cleanQuery}` : ""}${window.location.hash}`
    );
    document.getElementById("reset-token").value = resetTokenFromUrl;
    showAuthScreen("reset");
    document.getElementById("reset-new-password").focus();
    return;
  }

  try {
    const user = await fetchJson("/api/v1/saas/auth/me");
    showAppShell(user);
    if (billingState === "success") {
      showToast("Stripe-Zahlung erfolgreich verarbeitet – Guthaben & Plan aktualisiert.");
    }
  } catch (_err) {
    showAuthScreen("login");
  }
}

document.getElementById("auth-form-login").addEventListener("submit", async (e) => {
  e.preventDefault();
  clearAuthMessages();
  try {
    const user = await fetchJson("/api/v1/saas/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        email: document.getElementById("login-email").value.trim(),
        password: document.getElementById("login-password").value,
      }),
    });
    document.getElementById("login-password").value = "";
    showAppShell(user);
  } catch (err) {
    showAuthError(err.message);
  }
});

document.getElementById("auth-form-register").addEventListener("submit", async (e) => {
  e.preventDefault();
  clearAuthMessages();
  try {
    const fullName = document.getElementById("reg-name").value.trim();
    const tenantName = document.getElementById("reg-company").value.trim() || `${fullName} Workspace`;
    const user = await fetchJson("/api/v1/saas/auth/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        full_name: fullName,
        tenant_name: tenantName,
        email: document.getElementById("reg-email").value.trim(),
        password: document.getElementById("reg-password").value,
      }),
    });
    document.getElementById("reg-password").value = "";
    showAppShell(user);
  } catch (err) {
    showAuthError(err.message);
  }
});

document.getElementById("btn-forgot-password-link").addEventListener("click", () => {
  const loginEmail = document.getElementById("login-email").value.trim();
  if (loginEmail) document.getElementById("forgot-email").value = loginEmail;
  document.getElementById("auth-forgot-dev-box").style.display = "none";
  lastDevResetToken = "";
  setAuthMode("forgot");
  document.getElementById("forgot-email").focus();
});

document.getElementById("btn-back-to-login-from-forgot").addEventListener("click", () => setAuthMode("login"));
document.getElementById("btn-back-to-login-from-reset").addEventListener("click", () => setAuthMode("login"));
document.getElementById("btn-goto-reset-code").addEventListener("click", () => {
  setAuthMode("reset");
  document.getElementById("reset-token").focus();
});

document.getElementById("btn-dev-open-reset").addEventListener("click", () => {
  if (lastDevResetToken) document.getElementById("reset-token").value = lastDevResetToken;
  setAuthMode("reset");
  document.getElementById("reset-new-password").focus();
});

document.getElementById("auth-form-forgot").addEventListener("submit", async (e) => {
  e.preventDefault();
  clearAuthMessages();
  const devBox = document.getElementById("auth-forgot-dev-box");
  devBox.style.display = "none";
  lastDevResetToken = "";
  const btn = document.getElementById("btn-forgot-submit");
  btn.disabled = true;
  try {
    const email = document.getElementById("forgot-email").value.trim();
    const res = await fetchJson("/api/v1/saas/auth/forgot-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email }),
    });
    if (res.dev_reset_token) {
      lastDevResetToken = res.dev_reset_token;
      devBox.style.display = "flex";
    } else {
      showAuthNotice(res.message);
    }
  } catch (err) {
    showAuthError(err.message);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("auth-form-reset").addEventListener("submit", async (e) => {
  e.preventDefault();
  clearAuthMessages();
  const token = document.getElementById("reset-token").value.trim();
  const newPassword = document.getElementById("reset-new-password").value;
  const confirmPassword = document.getElementById("reset-confirm-password").value;

  if (newPassword !== confirmPassword) {
    showAuthError("Die neuen Passwörter stimmen nicht überein.");
    return;
  }

  const btn = document.getElementById("btn-reset-submit");
  btn.disabled = true;
  try {
    const res = await fetchJson("/api/v1/saas/auth/reset-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token, new_password: newPassword }),
    });
    const forgotEmail = document.getElementById("forgot-email").value.trim();
    if (forgotEmail) document.getElementById("login-email").value = forgotEmail;
    document.getElementById("auth-form-reset").reset();
    document.getElementById("auth-forgot-dev-box").style.display = "none";
    lastDevResetToken = "";
    setAuthMode("login", { keepMessages: true });
    showAuthNotice(res.message || "Passwort erfolgreich zurückgesetzt.");
    document.getElementById("login-password").focus();
  } catch (err) {
    showAuthError(err.message);
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("btn-logout").addEventListener("click", async () => {
  try {
    await fetch("/api/v1/saas/auth/logout", { method: "POST" });
  } catch (_err) {
    // Ignore
  }
  showAuthScreen();
});

document.getElementById("btn-header-profile").addEventListener("click", () => switchTab("profile"));

function renderProfileAccountMeta() {
  const metaEl = document.getElementById("profile-account-meta");
  if (!metaEl || !currentUser) return;
  const parts = [
    `Rolle: ${currentUser.role}${currentUser.is_system_admin ? " (System-Admin)" : ""}`,
  ];
  if (currentUser.created_at) parts.push(`Erstellt: ${formatDateTimeDe(currentUser.created_at)}`);
  if (currentUser.last_login_at) parts.push(`Letzte Anmeldung: ${formatDateTimeDe(currentUser.last_login_at)}`);
  metaEl.textContent = parts.join(" · ");
}

async function loadActiveSessions() {
  const listEl = document.getElementById("sessions-list");
  const revokeOthersBtn = document.getElementById("btn-revoke-other-sessions");
  if (!listEl) return;
  try {
    const sessions = await fetchJson("/api/v1/saas/auth/sessions");
    const otherCount = sessions.filter((s) => !s.is_current).length;
    if (revokeOthersBtn) revokeOthersBtn.disabled = otherCount === 0;
    if (!sessions.length) {
      listEl.innerHTML = `<p class="muted">Keine aktiven Sitzungen gefunden.</p>`;
      return;
    }
    listEl.innerHTML = sessions
      .map((sess) => {
        const badge = sess.is_current
          ? `<span class="badge tier-A">Dieses Gerät</span>`
          : `<span class="badge tier-D">Aktiv</span>`;
        const ipPart = sess.ip_address ? `IP: <code>${escapeHtml(sess.ip_address)}</code> · ` : "";
        const revokeBtn = sess.is_current
          ? ""
          : `<button type="button" class="btn btn-danger btn-sm btn-session-revoke" data-session-id="${escapeHtml(sess.id)}">Abmelden</button>`;
        return `
          <div class="session-card ${sess.is_current ? "current" : ""}">
            <div>
              <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <strong>${escapeHtml(sess.device_label)}</strong>
                ${badge}
              </div>
              <div class="muted" style="margin-top:3px;">
                ${ipPart}Zuletzt aktiv: ${escapeHtml(formatDateTimeDe(sess.last_used_at))} · Gültig bis: ${escapeHtml(formatDateTimeDe(sess.expires_at))}
              </div>
            </div>
            ${revokeBtn}
          </div>
        `;
      })
      .join("");
  } catch (err) {
    listEl.innerHTML = `<div class="toast visible error">Sitzungen konnten nicht geladen werden: ${escapeHtml(err.message)}</div>`;
  }
}

async function loadCreditLedgerAndBilling() {
  if (!currentUser) return;
  document.getElementById("billing-plan-val").textContent =
    (currentUser.is_system_admin ? "ADMIN / " : "") + String(currentUser.plan_tier).toUpperCase();
  document.getElementById("billing-credits-val").textContent = currentUser.credit_balance;
  document.getElementById("billing-live-val").textContent = isSystemAdmin()
    ? "Unbegrenzt"
    : `${currentUser.remaining_live_searches_24h} / ${currentUser.daily_live_search_limit}`;

  const tbody = document.getElementById("credit-ledger-tbody");
  if (!tbody) return;
  try {
    const data = await fetchJson("/api/v1/saas/credits/ledger?limit=30");
    currentUser.credit_balance = data.credit_balance;
    document.getElementById("billing-credits-val").textContent = data.credit_balance;
    updateSaasHeaderUI();
    if (!data.entries.length) {
      tbody.innerHTML = '<tr><td colspan="4" class="muted">Noch keine Credit-Buchungen vorhanden.</td></tr>';
      return;
    }
    tbody.innerHTML = data.entries
      .map(
        (e) => `
          <tr>
            <td>${escapeHtml(formatDateTimeDe(e.created_at))}</td>
            <td><strong style="color:${e.amount >= 0 ? "var(--success-text)" : "var(--danger-text)"};">${e.amount >= 0 ? `+${e.amount}` : e.amount}</strong></td>
            <td><code>${escapeHtml(e.reason)}</code></td>
            <td class="muted">${escapeHtml(e.note || e.external_payment_id || (e.reference_shop_id ? `Shop ${String(e.reference_shop_id).slice(0, 8)}…` : "–"))}</td>
          </tr>
        `
      )
      .join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="4" class="muted">${escapeHtml(err.message)}</td></tr>`;
  }
}

async function loadHubSpotAndAgencySettings() {
  const hsBadge = document.getElementById("hubspot-status-badge");
  const hsInfo = document.getElementById("hubspot-masked-info");
  const hsDiscBtn = document.getElementById("btn-hubspot-disconnect");

  if (!hasAgencyOrAdmin()) {
    if (hsBadge) {
      hsBadge.textContent = "Agency-Plan erforderlich";
      hsBadge.className = "badge tier-C";
    }
    if (hsInfo) hsInfo.textContent = "Upgrade auf den Agency-Plan für direkten HubSpot-Sync, Team-Seats, API-Keys & Webhooks.";
    document.getElementById("team-members-list").innerHTML = '<p class="muted">Im Agency-Plan verfügbar.</p>';
    document.getElementById("apikeys-list").innerHTML = "";
    document.getElementById("webhooks-list").innerHTML = "";
    return;
  }

  try {
    const hs = await fetchJson("/api/v1/saas/integrations/hubspot");
    if (hsBadge) {
      hsBadge.textContent = hs.is_connected ? "Verbunden" : "Nicht verbunden";
      hsBadge.className = hs.is_connected ? "badge tier-A" : "badge tier-D";
    }
    if (hsInfo) {
      hsInfo.innerHTML = hs.masked_token
        ? `Verschlüsseltes Token aktiv: <code>${escapeHtml(hs.masked_token)}</code>`
        : "Kein HubSpot Private-App-Token hinterlegt.";
    }
    if (hsDiscBtn) hsDiscBtn.style.display = hs.is_connected ? "inline-flex" : "none";
  } catch (_err) {
    // Ignore
  }

  try {
    const members = await fetchJson("/api/v1/saas/team/members");
    const teamEl = document.getElementById("team-members-list");
    teamEl.innerHTML = members
      .map((m) => {
        const isSelf = currentUser && String(m.id) === String(currentUser.user_id);
        const delBtn = !isSelf && currentUser?.role === "owner"
          ? `<button type="button" class="btn btn-danger btn-sm btn-remove-member" data-member-id="${escapeHtml(m.id)}">Entfernen</button>`
          : "";
        return `
          <div class="session-card">
            <div>
              <strong>${escapeHtml(m.full_name || m.email)}</strong>
              <span class="badge tier-${m.role === "owner" ? "A" : "B"}">${escapeHtml(m.role)}</span>
              <div class="muted">${escapeHtml(m.email)}</div>
            </div>
            ${delBtn}
          </div>
        `;
      })
      .join("");
  } catch (_err) {
    // Ignore
  }

  try {
    const keys = await fetchJson("/api/v1/saas/api-keys");
    document.getElementById("apikeys-list").innerHTML = keys.length
      ? keys
          .map(
            (k) => `
            <div class="session-card">
              <div>
                <strong>${escapeHtml(k.name)}</strong> · <code>${escapeHtml(k.key_prefix)}…</code>
                <div class="muted">Erstellt: ${escapeHtml(formatDateTimeDe(k.created_at))}</div>
              </div>
              <button type="button" class="btn btn-danger btn-sm btn-revoke-apikey" data-key-id="${escapeHtml(k.id)}">Widerrufen</button>
            </div>
          `
          )
          .join("")
      : '<p class="muted">Noch keine API-Keys angelegt.</p>';
  } catch (_err) {
    // Ignore
  }

  try {
    const hooks = await fetchJson("/api/v1/saas/webhooks");
    document.getElementById("webhooks-list").innerHTML = hooks.length
      ? hooks
          .map(
            (w) => `
            <div class="session-card">
              <div>
                <strong>${escapeHtml(w.target_url)}</strong>
                <div class="muted">Events: ${escapeHtml((w.events || []).join(", "))}${w.last_error ? ` · Fehler: ${escapeHtml(w.last_error)}` : ""}</div>
              </div>
              <button type="button" class="btn btn-danger btn-sm btn-delete-webhook" data-webhook-id="${escapeHtml(w.id)}">Löschen</button>
            </div>
          `
          )
          .join("")
      : '<p class="muted">Noch keine Webhooks registriert.</p>';
  } catch (_err) {
    // Ignore
  }
}

async function loadProfileAndIntegrations() {
  if (!currentUser) return;
  try {
    currentUser = await fetchJson("/api/v1/saas/auth/me");
    updateSaasHeaderUI();
  } catch (_err) {
    // Use cached
  }
  document.getElementById("prof-email").value = currentUser.email || "";
  document.getElementById("prof-name").value = currentUser.full_name || "";
  document.getElementById("prof-company").value = currentUser.tenant_name || "";
  renderProfileAccountMeta();

  await Promise.all([
    loadActiveSessions(),
    loadCreditLedgerAndBilling(),
    loadHubSpotAndAgencySettings(),
  ]);
}

document.getElementById("profile-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const updated = await fetchJson("/api/v1/saas/auth/me", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        full_name: document.getElementById("prof-name").value.trim(),
        tenant_name: document.getElementById("prof-company").value.trim() || null,
      }),
    });
    currentUser = updated;
    updateHeaderProfileTooltip(updated.full_name);
    updateSaasHeaderUI();
    renderProfileAccountMeta();
    showToast("Profil & Mandant gespeichert.");
  } catch (err) {
    showToast(`Profil-Fehler: ${err.message}`, "error");
  }
});

document.getElementById("email-change-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = document.getElementById("btn-change-email");
  btn.disabled = true;
  try {
    const updated = await fetchJson("/api/v1/saas/auth/change-email", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        new_email: document.getElementById("email-new").value.trim(),
        current_password: document.getElementById("email-current-pwd").value,
      }),
    });
    currentUser = updated;
    document.getElementById("prof-email").value = updated.email;
    document.getElementById("email-change-form").reset();
    updateSaasHeaderUI();
    renderProfileAccountMeta();
    showToast(`E-Mail-Adresse auf ${updated.email} geändert.`);
  } catch (err) {
    showToast(`E-Mail konnte nicht geändert werden: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("password-change-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const currentPassword = document.getElementById("pwd-current").value;
  const newPassword = document.getElementById("pwd-new").value;
  const confirmPassword = document.getElementById("pwd-confirm").value;

  if (newPassword !== confirmPassword) {
    showToast("Die neuen Passwörter stimmen nicht überein.", "error");
    return;
  }

  const btn = document.getElementById("btn-change-password");
  btn.disabled = true;
  try {
    const res = await fetchJson("/api/v1/saas/auth/change-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    });
    document.getElementById("password-change-form").reset();
    await loadActiveSessions();
    showToast(res.message || "Passwort erfolgreich geändert.");
  } catch (err) {
    showToast(`Passwort konnte nicht geändert werden: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("sessions-list").addEventListener("click", async (e) => {
  const revokeBtn = e.target.closest(".btn-session-revoke");
  if (!revokeBtn) return;
  revokeBtn.disabled = true;
  try {
    await fetchJson(`/api/v1/saas/auth/sessions/${revokeBtn.dataset.sessionId}`, { method: "DELETE" });
    showToast("Sitzung abgemeldet.");
    await loadActiveSessions();
  } catch (err) {
    showToast(`Abmelden fehlgeschlagen: ${err.message}`, "error");
    revokeBtn.disabled = false;
  }
});

document.getElementById("btn-revoke-other-sessions").addEventListener("click", async () => {
  const btn = document.getElementById("btn-revoke-other-sessions");
  btn.disabled = true;
  try {
    const res = await fetchJson("/api/v1/saas/auth/sessions/revoke-others", { method: "POST" });
    showToast(res.message || "Andere Geräte abgemeldet.");
    await loadActiveSessions();
  } catch (err) {
    showToast(`Fehler beim Abmelden: ${err.message}`, "error");
    btn.disabled = false;
  }
});

document.getElementById("delete-account-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const currentPassword = document.getElementById("delete-account-pwd").value;
  const ok = await confirmAction({
    title: "Konto wirklich dauerhaft löschen?",
    message: "Dein Benutzerkonto bzw. Mandant wird unwiderruflich gelöscht.",
    confirmLabel: "Konto endgültig löschen",
    danger: true,
  });
  if (!ok) return;
  const btn = document.getElementById("btn-delete-account");
  btn.disabled = true;
  try {
    await fetchJson("/api/v1/saas/auth/delete-account", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ current_password: currentPassword }),
    });
    document.getElementById("delete-account-form").reset();
    showAuthScreen("login", { keepMessages: true });
    showAuthNotice("Dein Konto wurde vollständig gelöscht.");
  } catch (err) {
    showToast(`Konto konnte nicht gelöscht werden: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
  }
});

// Stripe Checkout & Billing Portal
async function startStripeCheckout(payload) {
  try {
    const baseUrl = `${window.location.origin}/dashboard`;
    const res = await fetchJson("/api/v1/saas/billing/checkout-session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...payload,
        success_url: `${baseUrl}?billing=success`,
        cancel_url: `${baseUrl}?billing=cancel`,
      }),
    });
    window.location.href = res.checkout_url;
  } catch (err) {
    showToast(`Stripe Checkout nicht verfügbar: ${err.message}`, "error");
  }
}

document.getElementById("btn-stripe-upgrade-pro")?.addEventListener("click", () =>
  startStripeCheckout({ checkout_kind: "subscription", target_plan: "pro" })
);
document.getElementById("btn-stripe-upgrade-agency")?.addEventListener("click", () =>
  startStripeCheckout({ checkout_kind: "subscription", target_plan: "agency" })
);
document.getElementById("btn-stripe-topup-100")?.addEventListener("click", () =>
  startStripeCheckout({ checkout_kind: "topup", credits_amount: 100 })
);
document.getElementById("btn-stripe-portal")?.addEventListener("click", async () => {
  try {
    const res = await fetchJson("/api/v1/saas/billing/portal-session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ return_url: `${window.location.origin}/dashboard` }),
    });
    window.location.href = res.portal_url;
  } catch (err) {
    showToast(`Stripe Kundenportal: ${err.message}`, "error");
  }
});

// HubSpot, Team, API-Keys & Webhooks
document.getElementById("hubspot-connect-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const token = document.getElementById("hubspot-token-input").value.trim();
  if (!token) {
    showToast("Bitte einen HubSpot Private App Token eingeben.", "error");
    return;
  }
  try {
    await fetchJson("/api/v1/saas/integrations/hubspot", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ access_token: token }),
    });
    document.getElementById("hubspot-token-input").value = "";
    showToast("HubSpot verschlüsselt verbunden.");
    await loadHubSpotAndAgencySettings();
    await loadActiveCrmOptions();
  } catch (err) {
    showToast(`HubSpot-Verbindung fehlgeschlagen: ${err.message}`, "error");
  }
});

document.getElementById("btn-hubspot-disconnect")?.addEventListener("click", async () => {
  const ok = await confirmAction({
    title: "HubSpot trennen?",
    message: "Das verschlüsselte HubSpot-Token dieses Mandanten wird entfernt.",
    confirmLabel: "Trennen",
    danger: true,
  });
  if (!ok) return;
  try {
    await fetchJson("/api/v1/saas/integrations/hubspot", { method: "DELETE" });
    showToast("HubSpot getrennt.");
    await loadHubSpotAndAgencySettings();
    await loadActiveCrmOptions();
  } catch (err) {
    showToast(`Trennen fehlgeschlagen: ${err.message}`, "error");
  }
});

document.getElementById("team-invite-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await fetchJson("/api/v1/saas/team/members", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        full_name: document.getElementById("team-name").value.trim(),
        email: document.getElementById("team-email").value.trim(),
        password: document.getElementById("team-password").value,
        role: document.getElementById("team-role").value,
      }),
    });
    document.getElementById("team-invite-form").reset();
    showToast("Team-Mitglied angelegt.");
    await loadHubSpotAndAgencySettings();
  } catch (err) {
    showToast(`Team-Fehler: ${err.message}`, "error");
  }
});

document.getElementById("team-members-list")?.addEventListener("click", async (e) => {
  const btn = e.target.closest(".btn-remove-member");
  if (!btn) return;
  const ok = await confirmAction({
    title: "Team-Mitglied entfernen?",
    message: "Der Benutzerzugang wird aus deinem Mandanten entfernt.",
    confirmLabel: "Entfernen",
    danger: true,
  });
  if (!ok) return;
  try {
    await fetchJson(`/api/v1/saas/team/members/${btn.dataset.memberId}`, { method: "DELETE" });
    showToast("Team-Mitglied entfernt.");
    await loadHubSpotAndAgencySettings();
  } catch (err) {
    showToast(`Fehler: ${err.message}`, "error");
  }
});

document.getElementById("apikey-create-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await fetchJson("/api/v1/saas/api-keys", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: document.getElementById("apikey-name").value.trim() }),
    });
    document.getElementById("apikey-name").value = "";
    const box = document.getElementById("apikey-secret-reveal");
    box.style.display = "block";
    box.innerHTML = `<strong>Einmalig angezeigter API-Key:</strong> <code>${escapeHtml(res.plaintext_key)}</code>`;
    await loadHubSpotAndAgencySettings();
  } catch (err) {
    showToast(`API-Key Fehler: ${err.message}`, "error");
  }
});

document.getElementById("apikeys-list")?.addEventListener("click", async (e) => {
  const btn = e.target.closest(".btn-revoke-apikey");
  if (!btn) return;
  try {
    await fetchJson(`/api/v1/saas/api-keys/${btn.dataset.keyId}`, { method: "DELETE" });
    showToast("API-Key widerrufen.");
    await loadHubSpotAndAgencySettings();
  } catch (err) {
    showToast(`Fehler: ${err.message}`, "error");
  }
});

document.getElementById("webhook-create-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await fetchJson("/api/v1/saas/webhooks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_url: document.getElementById("webhook-url").value.trim(),
        events: ["lead.unlocked", "lead.hubspot_synced"],
      }),
    });
    document.getElementById("webhook-url").value = "";
    const box = document.getElementById("webhook-secret-reveal");
    box.style.display = "block";
    box.innerHTML = `<strong>HMAC Signing-Secret (einmalig sichtbar):</strong> <code>${escapeHtml(res.signing_secret)}</code>`;
    await loadHubSpotAndAgencySettings();
  } catch (err) {
    showToast(`Webhook-Fehler: ${err.message}`, "error");
  }
});

document.getElementById("webhooks-list")?.addEventListener("click", async (e) => {
  const btn = e.target.closest(".btn-delete-webhook");
  if (!btn) return;
  try {
    await fetchJson(`/api/v1/saas/webhooks/${btn.dataset.webhookId}`, { method: "DELETE" });
    showToast("Webhook gelöscht.");
    await loadHubSpotAndAgencySettings();
  } catch (err) {
    showToast(`Fehler: ${err.message}`, "error");
  }
});

// ============================================================================
// System-Admin-Konsole (Mandanten, Pläne, Credits, DSGVO & Queue)
// ============================================================================

async function loadAdminConsole() {
  if (!isSystemAdmin()) return;
  await Promise.all([loadAdminTenants(), loadQueueStatus()]);
}

async function loadAdminTenants() {
  if (!isSystemAdmin()) return;
  const tbody = document.getElementById("admin-tenants-tbody");
  if (!tbody) return;
  try {
    const tenants = await fetchJson("/api/v1/saas/admin/tenants");
    tbody.innerHTML = tenants
      .map(
        (t) => `
          <tr data-tenant-id="${escapeHtml(t.tenant_id)}">
            <td>
              <strong>${escapeHtml(t.tenant_name)}</strong>
              ${t.is_system_admin ? '<span class="badge tier-A">ADMIN</span>' : ""}
              <div class="muted" style="font-size:0.74rem;"><code>${escapeHtml(String(t.tenant_id).slice(0, 8))}…</code></div>
            </td>
            <td>${escapeHtml(t.owner_email || "–")}</td>
            <td><span class="badge tier-${t.plan_tier === "agency" ? "A" : t.plan_tier === "pro" ? "B" : "D"}">${escapeHtml(t.plan_tier.toUpperCase())}</span></td>
            <td><strong>${t.credit_balance}</strong></td>
            <td>${t.daily_live_search_limit}</td>
            <td>${t.users_count} Seats · ${t.unlocked_shops_count} Unlocks</td>
            <td>
              <div style="display:flex;gap:4px;align-items:center;">
                <select class="admin-plan-select" style="padding:4px 6px;font-size:0.8rem;">
                  <option value="free" ${t.plan_tier === "free" ? "selected" : ""}>free</option>
                  <option value="pro" ${t.plan_tier === "pro" ? "selected" : ""}>pro</option>
                  <option value="agency" ${t.plan_tier === "agency" ? "selected" : ""}>agency</option>
                </select>
                <button type="button" class="btn btn-secondary btn-sm btn-admin-set-plan" data-tenant-id="${escapeHtml(t.tenant_id)}">Setzen</button>
              </div>
            </td>
            <td>
              <div style="display:flex;gap:4px;align-items:center;">
                <input type="number" class="admin-credit-input" value="100" step="10" style="width:74px;padding:4px 6px;font-size:0.8rem;" />
                <button type="button" class="btn btn-primary btn-sm btn-admin-grant-credits" data-tenant-id="${escapeHtml(t.tenant_id)}">Buchen</button>
              </div>
            </td>
          </tr>
        `
      )
      .join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="8" class="muted">Fehler: ${escapeHtml(err.message)}</td></tr>`;
  }
}

document.getElementById("btn-admin-reload-tenants")?.addEventListener("click", loadAdminTenants);

document.getElementById("admin-tenants-tbody")?.addEventListener("click", async (e) => {
  const planBtn = e.target.closest(".btn-admin-set-plan");
  if (planBtn) {
    const row = planBtn.closest("tr");
    const planTier = row.querySelector(".admin-plan-select").value;
    try {
      await fetchJson(`/api/v1/saas/admin/tenants/${planBtn.dataset.tenantId}/plan`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ plan_tier: planTier }),
      });
      showToast(`Plan auf '${planTier}' aktualisiert.`);
      if (currentUser && String(currentUser.tenant_id) === planBtn.dataset.tenantId) {
        currentUser = await fetchJson("/api/v1/saas/auth/me");
        updateSaasHeaderUI();
      }
      await loadAdminTenants();
    } catch (err) {
      showToast(`Plan-Update fehlgeschlagen: ${err.message}`, "error");
    }
    return;
  }

  const credBtn = e.target.closest(".btn-admin-grant-credits");
  if (credBtn) {
    const row = credBtn.closest("tr");
    const amount = Number(row.querySelector(".admin-credit-input").value || 0);
    if (!amount) return;
    try {
      const res = await fetchJson(`/api/v1/saas/admin/tenants/${credBtn.dataset.tenantId}/credits`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          amount,
          reason: amount > 0 ? "manual_grant" : "admin_adjustment",
          note: "Manuelle Buchung über Admin-Konsole",
        }),
      });
      showToast(`Credits gebucht (${amount >= 0 ? `+${amount}` : amount}) · Neuer Saldo: ${res.new_balance}.`);
      if (currentUser && String(currentUser.tenant_id) === credBtn.dataset.tenantId) {
        currentUser.credit_balance = res.new_balance;
        updateSaasHeaderUI();
      }
      await loadAdminTenants();
    } catch (err) {
      showToast(`Credit-Buchung fehlgeschlagen: ${err.message}`, "error");
    }
  }
});

document.getElementById("admin-gdpr-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = document.getElementById("gdpr-optout-email").value.trim() || null;
  const domain = document.getElementById("gdpr-optout-domain").value.trim() || null;
  if (!email && !domain) {
    showToast("Bitte eine E-Mail oder Domain für den DSGVO-Widerspruch angeben.", "error");
    return;
  }
  try {
    const res = await fetchJson("/api/v1/saas/gdpr/opt-out", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, domain }),
    });
    document.getElementById("admin-gdpr-form").reset();
    showToast(`${res.message} (${res.opted_out_contacts} Kontakte gesperrt).`);
    await refreshAll();
  } catch (err) {
    showToast(`DSGVO-Sperre fehlgeschlagen: ${err.message}`, "error");
  }
});

document.getElementById("btn-admin-quick-crawl")?.addEventListener("click", async () => {
  try {
    const res = await fetchJson("/api/v1/saas/admin/pipeline/enqueue-unanalyzed?limit=50&max_subpages=3", {
      method: "POST",
    });
    showToast(`${res.enqueued_count} unanalysierte Shops in die Crawler-Queue eingereiht.`);
    await loadQueueStatus();
  } catch (err) {
    showToast(`Fehler: ${err.message}`, "error");
  }
});

document.getElementById("btn-admin-quick-rescore")?.addEventListener("click", async () => {
  try {
    const res = await fetchJson("/api/v1/saas/shops/score-all", { method: "POST" });
    showToast(`${res.rescored_count} Shops neu bewertet.`);
    await refreshAll();
  } catch (err) {
    showToast(`Fehler: ${err.message}`, "error");
  }
});

document.getElementById("btn-admin-quick-stop")?.addEventListener("click", cancelAllPipelineJobs);

// Navigation & Campaign Presets
document.querySelectorAll(".nav-tab").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});
document.getElementById("btn-banner-to-leads").addEventListener("click", () => switchTab("leads"));
document.getElementById("btn-refresh").addEventListener("click", refreshAll);

document.getElementById("category-chips")?.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-cat]");
  if (!btn) return;
  const cat = btn.dataset.cat;
  if (selectedCategories.has(cat)) selectedCategories.delete(cat);
  else selectedCategories.add(cat);
  renderChips();
  refreshCampaignPreview();
});

document.getElementById("intent-chips")?.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-intent]");
  if (!btn) return;
  const intent = btn.dataset.intent;
  if (selectedIntents.has(intent) && selectedIntents.size > 1) selectedIntents.delete(intent);
  else selectedIntents.add(intent);
  renderChips();
  refreshCampaignPreview();
});

document.getElementById("preset-d2c")?.addEventListener("click", () => {
  selectedCategories.clear();
  PRESET_CATEGORIES.slice(0, 10).forEach((c) => selectedCategories.add(c));
  document.getElementById("campaign-regions").value = "";
  document.getElementById("campaign-depth").value = "50";
  renderChips();
  refreshCampaignPreview();
});

document.getElementById("preset-de")?.addEventListener("click", () => {
  document.getElementById("campaign-regions").value = "";
  refreshCampaignPreview();
});

document.getElementById("preset-corridor")?.addEventListener("click", () => {
  document.getElementById("campaign-regions").value = "Speyer, Mannheim, Heidelberg, Karlsruhe, Frankfurt";
  refreshCampaignPreview();
});

document.getElementById("preset-clear")?.addEventListener("click", () => {
  selectedCategories.clear();
  document.getElementById("custom-categories").value = "";
  document.getElementById("campaign-regions").value = "";
  renderChips();
  refreshCampaignPreview();
});

["custom-categories", "campaign-regions"].forEach((id) => {
  document.getElementById(id)?.addEventListener("input", () => {
    clearTimeout(window.__prevTimer);
    window.__prevTimer = setTimeout(refreshCampaignPreview, 250);
  });
});

["campaign-depth", "campaign-provider", "campaign-skip-existing", "campaign-auto-enrich"].forEach((id) => {
  document.getElementById(id)?.addEventListener("change", refreshCampaignPreview);
});

document.getElementById("btn-launch-campaign")?.addEventListener("click", async () => {
  const payload = buildCampaignPayload();
  const btn = document.getElementById("btn-launch-campaign");
  btn.disabled = true;
  try {
    const res = await fetchJson("/api/v1/saas/admin/campaigns/launch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    showToast(
      `Kampagne gestartet: ${res.queries_enqueued} Suchanfragen eingereiht (${res.already_run_skipped} im 30d-Cache übersprungen).`,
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
