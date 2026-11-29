/* ==============================================================================
 * Copyright (C) 2026 Thong Le <letrthong@gmail.com>
 * Author & Maintainer: Thong Le <letrthong@gmail.com>
 *
 * Contribution History:
 *   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
 *   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 * ============================================================================== */
/* AI Email Integration (Gmail & Outlook) — Gmail IMAP/SMTP & Corporate Outlook Graph API / Desktop COM */
"use strict";

  function switchAIEmailSubtab(sub = "gmail") {
    const target = sub === "outlook" ? "outlook" : "gmail";
    $("#ai-email-pane-gmail")?.classList.toggle("hidden", target !== "gmail");
    $("#ai-email-pane-outlook")?.classList.toggle("hidden", target !== "outlook");
    $("#btn-ai-email-subtab-gmail")?.classList.toggle("primary", target === "gmail");
    $("#btn-ai-email-subtab-outlook")?.classList.toggle("primary", target === "outlook");
  }

  function _syncAIOutlookModeUI() {
    const mode = $("#ai-email-outlook-mode")?.value || "graph_api";
    const tokInput = $("#ai-email-outlook-token");
    if (tokInput) {
      tokInput.placeholder = mode === "desktop_com"
        ? "Not required in Outlook Desktop COM mode"
        : "Paste Microsoft Graph Bearer token (leave empty to keep saved)";
      tokInput.disabled = mode === "desktop_com";
    }
  }

  function _renderAIEmailOutlookBadge(o) {
    const badge = $("#ai-email-outlook-badge");
    const tokStatus = $("#ai-email-outlook-token-status");
    if (badge) {
      const ready = Boolean(o && o.enabled && (o.mode === "desktop_com" || o.has_token));
      badge.textContent = ready ? "● Active" : (o && o.enabled ? "⚠ Incomplete" : "○ Disabled");
      badge.className = ready ? "chip ok" : "chip";
    }
    if (tokStatus) {
      if (o && o.mode === "desktop_com") {
        tokStatus.textContent = "Desktop COM (no token)";
        tokStatus.style.color = "#3fb950";
      } else {
        tokStatus.textContent = (o && o.has_token) ? `✓ Saved (${o.access_token_masked || "***"})` : "Not set";
        tokStatus.style.color = (o && o.has_token) ? "#3fb950" : "";
      }
    }
  }

  function _renderAIEmailGmailBadge(g) {
    const badge = $("#ai-email-gmail-badge");
    const pwStatus = $("#ai-email-gmail-pw-status");
    if (badge) {
      const active = Boolean(g && g.enabled && g.address && g.has_password);
      badge.textContent = active ? "● Active" : (g && g.enabled ? "⚠ Incomplete" : "○ Disabled");
      badge.className = active ? "chip ok" : "chip";
    }
    if (pwStatus) {
      pwStatus.textContent = (g && g.has_password) ? `✓ Saved (${g.app_password_masked || "***"})` : "Not set";
      pwStatus.style.color = (g && g.has_password) ? "#3fb950" : "";
    }
  }

  async function loadAIEmailConfig() {
    try {
      const res = await api("/api/ai/email");
      const em = res?.email;
      if (!em) return;
      const activeSel = $("#ai-email-active-provider");
      if (activeSel) activeSel.value = em.active_provider || "gmail";
      switchAIEmailSubtab(em.active_provider || "gmail");

      const g = em.gmail;
      if (g) {
        const en = $("#ai-email-gmail-enabled");
        if (en) en.checked = Boolean(g.enabled);
        const addr = $("#ai-email-gmail-address");
        if (addr) addr.value = g.address || "";
        const pw = $("#ai-email-gmail-password");
        if (pw) pw.value = "";
        const ih = $("#ai-email-gmail-imap-host");
        if (ih) ih.value = g.imap_host || "imap.gmail.com";
        const ip = $("#ai-email-gmail-imap-port");
        if (ip) ip.value = String(g.imap_port || 993);
        const sh = $("#ai-email-gmail-smtp-host");
        if (sh) sh.value = g.smtp_host || "smtp.gmail.com";
        const sp = $("#ai-email-gmail-smtp-port");
        if (sp) sp.value = String(g.smtp_port || 587);
        const safe = $("#ai-email-gmail-safe-mode");
        if (safe) safe.checked = g.safe_mode !== false;
        const allow = $("#ai-email-gmail-allow-send");
        if (allow) allow.checked = Boolean(g.allow_send);
        const resEl = $("#ai-email-gmail-result");
        if (resEl) resEl.textContent = "";
        _renderAIEmailGmailBadge(g);
      }

      const o = em.outlook;
      if (o) {
        const oen = $("#ai-email-outlook-enabled");
        if (oen) oen.checked = Boolean(o.enabled);
        const omode = $("#ai-email-outlook-mode");
        if (omode) omode.value = o.mode || "graph_api";
        const oaddr = $("#ai-email-outlook-address");
        if (oaddr) oaddr.value = o.address || "";
        const otok = $("#ai-email-outlook-token");
        if (otok) otok.value = "";
        const osafe = $("#ai-email-outlook-safe-mode");
        if (osafe) osafe.checked = o.safe_mode !== false;
        const odraft = $("#ai-email-outlook-draft-only");
        if (odraft) odraft.checked = o.draft_only !== false;
        const oallow = $("#ai-email-outlook-allow-send");
        if (oallow) oallow.checked = Boolean(o.allow_send);
        const ores = $("#ai-email-outlook-result");
        if (ores) ores.textContent = "";
        _syncAIOutlookModeUI();
        _renderAIEmailOutlookBadge(o);
      }
    } catch { /* ignore */ }
  }

  async function saveAIEmailOutlookConfig() {
    const btn = $("#btn-ai-email-outlook-save");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving..."; }
    try {
      const payload = {
        active_provider: $("#ai-email-active-provider")?.value || "outlook",
        outlook: {
          enabled: Boolean($("#ai-email-outlook-enabled")?.checked),
          mode: ($("#ai-email-outlook-mode")?.value || "graph_api").trim(),
          address: ($("#ai-email-outlook-address")?.value || "").trim(),
          access_token: ($("#ai-email-outlook-token")?.value || "").trim(),
          safe_mode: Boolean($("#ai-email-outlook-safe-mode")?.checked),
          draft_only: Boolean($("#ai-email-outlook-draft-only")?.checked),
          allow_send: Boolean($("#ai-email-outlook-allow-send")?.checked),
        },
      };
      const res = await api("/api/ai/email", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if ($("#ai-email-outlook-token")) $("#ai-email-outlook-token").value = "";
      if (res?.email?.outlook) _renderAIEmailOutlookBadge(res.email.outlook);
      toast("Outlook Settings Saved 🏢", "Saved to config/overlay/ai_agent/ai_email.json.", "ok", 3000);
    } catch (err) {
      toast("Save Outlook Failed", err.message, "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "💾 Save Outlook Settings"; }
    }
  }

  async function testAIEmailOutlook(createDraft = false) {
    const btn = createDraft ? $("#btn-ai-email-outlook-test-draft") : $("#btn-ai-email-outlook-test");
    const out = $("#ai-email-outlook-result");
    const origLabel = btn ? btn.textContent : "";
    if (btn) { btn.disabled = true; btn.textContent = createDraft ? "⏳ Creating..." : "⏳ Testing..."; }
    if (out) { out.textContent = createDraft ? "Testing & creating test Draft…" : "Testing Corporate Outlook connection…"; out.style.color = ""; }
    try {
      const res = await api("/api/ai/email/outlook/test", {
        method: "POST",
        body: JSON.stringify({
          mode: ($("#ai-email-outlook-mode")?.value || "graph_api").trim(),
          address: ($("#ai-email-outlook-address")?.value || "").trim(),
          access_token: ($("#ai-email-outlook-token")?.value || "").trim(),
          create_draft: Boolean(createDraft),
        }),
      });
      if (out) { out.textContent = `✅ ${res.message || "OK"}`; out.style.color = "#3fb950"; }
      toast("Outlook Test OK ✅", res.message || "Connected!", "ok", 4500);
    } catch (err) {
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("Outlook Test Failed", err.message, "err", 6000);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = origLabel; }
    }
  }

  async function previewAIEmailOutlookInbox() {
    const btn = $("#btn-ai-email-outlook-inbox");
    const box = $("#ai-email-outlook-inbox-box");
    const out = $("#ai-email-outlook-result");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Loading…"; }
    try {
      const res = await api("/api/ai/email/outlook/inbox?limit=8", { cache: "no-store" });
      const msgs = res.messages || [];
      if (box) {
        box.classList.remove("hidden");
        box.innerHTML = msgs.length
          ? msgs.map(m =>
              `<div style="padding:5px 0;border-bottom:1px solid rgba(255,255,255,0.06);">` +
                `<div><span class="mono meta" style="font-size:10px;">[${esc(m.date)}]</span> ` +
                `<b style="color:var(--accent);">${esc(m.subject)}</b></div>` +
                `<div class="meta" style="font-size:10px;">From: ${esc(m.from)}</div>` +
                `<div style="font-size:11px;opacity:0.88;margin-top:2px;">${esc(m.snippet)}</div>` +
              `</div>`
            ).join("")
          : `<div class="meta">(Outlook Inbox is empty.)</div>`;
      }
      if (out) { out.textContent = `📥 Loaded ${msgs.length} email(s)`; out.style.color = "#3fb950"; }
    } catch (err) {
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("Load Outlook Inbox Failed", err.message, "err", 5500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "📥 Preview Inbox"; }
    }
  }

  async function saveAIEmailGmailConfig() {
    const btn = $("#btn-ai-email-gmail-save");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving..."; }
    try {
      const payload = {
        active_provider: "gmail",
        gmail: {
          enabled: Boolean($("#ai-email-gmail-enabled")?.checked),
          address: ($("#ai-email-gmail-address")?.value || "").trim(),
          app_password: ($("#ai-email-gmail-password")?.value || "").trim(),
          imap_host: ($("#ai-email-gmail-imap-host")?.value || "imap.gmail.com").trim(),
          imap_port: parseInt($("#ai-email-gmail-imap-port")?.value || "993", 10) || 993,
          smtp_host: ($("#ai-email-gmail-smtp-host")?.value || "smtp.gmail.com").trim(),
          smtp_port: parseInt($("#ai-email-gmail-smtp-port")?.value || "587", 10) || 587,
          safe_mode: Boolean($("#ai-email-gmail-safe-mode")?.checked),
          allow_send: Boolean($("#ai-email-gmail-allow-send")?.checked),
        },
      };
      const res = await api("/api/ai/email", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if ($("#ai-email-gmail-password")) $("#ai-email-gmail-password").value = "";
      if (res?.email?.gmail) _renderAIEmailGmailBadge(res.email.gmail);
      toast("Gmail Settings Saved 📧", "Saved to config/overlay/ai_agent/ai_email.json.", "ok", 3000);
    } catch (err) {
      toast("Save Gmail Failed", err.message, "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "💾 Save Gmail Settings"; }
    }
  }

  async function testAIEmailGmail(sendTest = false) {
    const btn = sendTest ? $("#btn-ai-email-gmail-test-send") : $("#btn-ai-email-gmail-test");
    const out = $("#ai-email-gmail-result");
    const origLabel = btn ? btn.textContent : "";
    if (btn) { btn.disabled = true; btn.textContent = sendTest ? "⏳ Sending..." : "⏳ Testing..."; }
    if (out) { out.textContent = sendTest ? "Testing IMAP & sending test email…" : "Testing Gmail IMAP login…"; out.style.color = ""; }
    try {
      const res = await api("/api/ai/email/test", {
        method: "POST",
        body: JSON.stringify({
          address: ($("#ai-email-gmail-address")?.value || "").trim(),
          app_password: ($("#ai-email-gmail-password")?.value || "").trim(),
          imap_host: ($("#ai-email-gmail-imap-host")?.value || "").trim(),
          imap_port: parseInt($("#ai-email-gmail-imap-port")?.value || "993", 10) || 993,
          send_test: Boolean(sendTest),
        }),
      });
      if (out) { out.textContent = `✅ ${res.message || "OK"}`; out.style.color = "#3fb950"; }
      toast("Gmail Test OK ✅", res.message || "Connected!", "ok", 4000);
    } catch (err) {
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("Gmail Test Failed", err.message, "err", 5500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = origLabel; }
    }
  }

  async function previewAIEmailGmailInbox() {
    const btn = $("#btn-ai-email-gmail-inbox");
    const box = $("#ai-email-inbox-box");
    const out = $("#ai-email-gmail-result");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Loading…"; }
    try {
      const res = await api("/api/ai/email/inbox?limit=8", { cache: "no-store" });
      const msgs = res.messages || [];
      if (box) {
        box.classList.remove("hidden");
        box.innerHTML = msgs.length
          ? msgs.map(m =>
              `<div style="padding:5px 0;border-bottom:1px solid rgba(255,255,255,0.06);">` +
                `<div><span class="mono meta" style="font-size:10px;">[${esc(m.date)}]</span> ` +
                `<b style="color:var(--accent);">${esc(m.subject)}</b></div>` +
                `<div class="meta" style="font-size:10px;">From: ${esc(m.from)}</div>` +
                `<div style="font-size:11px;opacity:0.88;margin-top:2px;">${esc(m.snippet)}</div>` +
              `</div>`
            ).join("")
          : `<div class="meta">(Inbox is empty.)</div>`;
      }
      if (out) { out.textContent = `📥 Loaded ${msgs.length} email(s)`; out.style.color = "#3fb950"; }
    } catch (err) {
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("Load Inbox Failed", err.message, "err", 5000);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "📥 Preview Inbox"; }
    }
  }

