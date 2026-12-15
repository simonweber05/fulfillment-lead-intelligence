// Auth & Profile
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
    return {
      level: 0,
      label: "Mindestens 8 Zeichen, kein häufiges Standardpasswort",
    };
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
  login: "Melde dich an, um Leads zu filtern und mit deinem HubSpot-Account zu verbinden.",
  register: "Erstelle ein Konto, um Leads zu filtern und Integrationen einzurichten.",
  forgot: "Passwort vergessen? Gib deine E-Mail-Adresse ein, um einen Reset-Link anzufordern.",
  reset: "Vergib jetzt ein neues Passwort für dein Konto.",
};

function clearAuthMessages() {
  const errEl = document.getElementById("auth-error");
  const noticeEl = document.getElementById("auth-notice");
  if (errEl) {
    errEl.classList.remove("visible");
    errEl.textContent = "";
  }
  if (noticeEl) {
    noticeEl.classList.remove("visible");
    noticeEl.textContent = "";
  }
}

function showAuthError(message) {
  const noticeEl = document.getElementById("auth-notice");
  if (noticeEl) noticeEl.classList.remove("visible");
  const errEl = document.getElementById("auth-error");
  if (errEl) {
    errEl.textContent = message;
    errEl.classList.add("visible");
  }
}

function showAuthNotice(message) {
  const errEl = document.getElementById("auth-error");
  if (errEl) errEl.classList.remove("visible");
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
  if (subEl && AUTH_SUBTITLES[mode]) {
    subEl.textContent = AUTH_SUBTITLES[mode];
  }

  document.getElementById("auth-form-login").style.display = mode === "login" ? "flex" : "none";
  document.getElementById("auth-form-register").style.display = mode === "register" ? "flex" : "none";
  document.getElementById("auth-form-forgot").style.display = mode === "forgot" ? "flex" : "none";
  document.getElementById("auth-form-reset").style.display = mode === "reset" ? "flex" : "none";

  if (!options.keepMessages) {
    clearAuthMessages();
  }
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
  const params = new URLSearchParams(window.location.search);
  const resetTokenFromUrl = (params.get("reset_token") || "").trim();
  if (resetTokenFromUrl) {
    params.delete("reset_token");
    const cleanQuery = params.toString();
    const cleanUrl = `${window.location.pathname}${cleanQuery ? `?${cleanQuery}` : ""}${window.location.hash}`;
    window.history.replaceState({}, "", cleanUrl);
    document.getElementById("reset-token").value = resetTokenFromUrl;
    showAuthScreen("reset");
    document.getElementById("reset-new-password").focus();
    return;
  }

  try {
    const user = await fetchJson("/api/v1/auth/me");
    showAppShell(user);
  } catch (_err) {
    showAuthScreen("login");
  }
}

document.getElementById("auth-form-login").addEventListener("submit", async (e) => {
  e.preventDefault();
  clearAuthMessages();
  try {
    const user = await fetchJson("/api/v1/auth/login", {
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
    document.getElementById("reg-password").value = "";
    showAppShell(user);
  } catch (err) {
    showAuthError(err.message);
  }
});

document.getElementById("btn-forgot-password-link").addEventListener("click", () => {
  const loginEmail = document.getElementById("login-email").value.trim();
  if (loginEmail) {
    document.getElementById("forgot-email").value = loginEmail;
  }
  document.getElementById("auth-forgot-dev-box").style.display = "none";
  lastDevResetToken = "";
  setAuthMode("forgot");
  document.getElementById("forgot-email").focus();
});

document.getElementById("btn-back-to-login-from-forgot").addEventListener("click", () => {
  setAuthMode("login");
});

document.getElementById("btn-back-to-login-from-reset").addEventListener("click", () => {
  setAuthMode("login");
});

document.getElementById("btn-goto-reset-code").addEventListener("click", () => {
  setAuthMode("reset");
  document.getElementById("reset-token").focus();
});

document.getElementById("btn-dev-open-reset").addEventListener("click", () => {
  if (lastDevResetToken) {
    document.getElementById("reset-token").value = lastDevResetToken;
  }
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
    const res = await fetchJson("/api/v1/auth/forgot-password", {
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
    const res = await fetchJson("/api/v1/auth/reset-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        token,
        new_password: newPassword,
      }),
    });
    const forgotEmail = document.getElementById("forgot-email").value.trim();
    if (forgotEmail) {
      document.getElementById("login-email").value = forgotEmail;
    }
    document.getElementById("auth-form-reset").reset();
    document.getElementById("auth-forgot-dev-box").style.display = "none";
    lastDevResetToken = "";
    setAuthMode("login", { keepMessages: true });
    showAuthNotice(
      res.message || "Dein Passwort wurde erfolgreich zurückgesetzt. Du kannst dich jetzt anmelden."
    );
    document.getElementById("login-password").focus();
  } catch (err) {
    showAuthError(err.message);
  } finally {
    btn.disabled = false;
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

function renderProfileAccountMeta() {
  const metaEl = document.getElementById("profile-account-meta");
  if (!metaEl || !currentUser) return;
  const parts = [`Erstellt: ${formatDateTimeDe(currentUser.created_at)}`];
  if (currentUser.last_login_at) {
    parts.push(`Letzte Anmeldung: ${formatDateTimeDe(currentUser.last_login_at)}`);
  }
  if (currentUser.password_changed_at) {
    parts.push(`Passwort geändert: ${formatDateTimeDe(currentUser.password_changed_at)}`);
  }
  metaEl.textContent = parts.join(" · ");
}

async function loadActiveSessions() {
  const listEl = document.getElementById("sessions-list");
  const revokeOthersBtn = document.getElementById("btn-revoke-other-sessions");
  if (!listEl) return;
  try {
    const sessions = await fetchJson("/api/v1/auth/sessions");
    const otherCount = sessions.filter((s) => !s.is_current).length;
    if (revokeOthersBtn) {
      revokeOthersBtn.disabled = otherCount === 0;
    }
    if (sessions.length === 0) {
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
          : `<button type="button" class="btn btn-danger btn-sm btn-session-revoke" data-session-id="${escapeHtml(sess.public_id)}">Abmelden</button>`;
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

async function loadProfileAndIntegrations() {
  if (currentUser) {
    document.getElementById("prof-email").value = currentUser.email || "";
    document.getElementById("prof-name").value = currentUser.full_name || "";
    document.getElementById("prof-company").value = currentUser.company_name || "";
    renderProfileAccountMeta();
  }
  loadActiveSessions();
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
    renderProfileAccountMeta();
    showToast("Profil gespeichert.");
  } catch (err) {
    showToast(`Profil-Fehler: ${err.message}`, "error");
  }
});

document.getElementById("email-change-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const newEmail = document.getElementById("email-new").value.trim();
  const currentPassword = document.getElementById("email-current-pwd").value;
  const btn = document.getElementById("btn-change-email");
  btn.disabled = true;
  try {
    const updated = await fetchJson("/api/v1/auth/change-email", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        new_email: newEmail,
        current_password: currentPassword,
      }),
    });
    currentUser = updated;
    document.getElementById("prof-email").value = updated.email;
    document.getElementById("email-change-form").reset();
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
    const res = await fetchJson("/api/v1/auth/change-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        current_password: currentPassword,
        new_password: newPassword,
      }),
    });
    document.getElementById("password-change-form").reset();
    const meter = document.getElementById("change-pwd-meter");
    if (meter) {
      meter.removeAttribute("data-level");
      const lbl = meter.querySelector(".pwd-meter-label");
      if (lbl) lbl.textContent = "Mindestens 8 Zeichen, kein häufiges Standardpasswort";
    }
    try {
      currentUser = await fetchJson("/api/v1/auth/me");
      renderProfileAccountMeta();
    } catch (_err) {
      // Ignore refresh error
    }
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
  const sessionId = revokeBtn.dataset.sessionId;
  revokeBtn.disabled = true;
  try {
    await fetchJson(`/api/v1/auth/sessions/${sessionId}`, { method: "DELETE" });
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
    const res = await fetchJson("/api/v1/auth/sessions/revoke-others", { method: "POST" });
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
    message:
      "Dein Benutzerkonto, alle aktiven Sitzungen sowie deine gespeicherten App-Zugangsdaten werden unwiderruflich gelöscht.",
    confirmLabel: "Konto endgültig löschen",
    danger: true,
  });
  if (!ok) return;

  const btn = document.getElementById("btn-delete-account");
  btn.disabled = true;
  try {
    await fetchJson("/api/v1/auth/delete-account", {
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
