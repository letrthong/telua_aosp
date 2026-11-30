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
/* AI Notifications (Telegram & MS Teams) — Telegram bot config/Get Chat ID & Microsoft Teams Webhook/Graph */
"use strict";

  let _aiNotifyHasSavedToken = false;

  function _updateAIGetChatIdBtn() {
    const btn = $("#btn-ai-notify-get-chat-id");
    if (!btn) return;
    const typed = ($("#ai-notify-bot-token")?.value || "").trim();
    const hasToken = _aiNotifyHasSavedToken || Boolean(typed);
    btn.disabled = !hasToken;
    btn.title = hasToken
      ? "Call Telegram getUpdates with your Bot Token to detect Chat ID(s) and inspect raw JSON"
      : "Enter or save a Telegram Bot Token first";
  }

  function _renderAINotifyStatusBadge(n) {
    const badge = $("#ai-notify-status-badge");
    const tokStatus = $("#ai-notify-token-status");
    _aiNotifyHasSavedToken = Boolean(n && n.has_token);
    if (badge) {
      const active = Boolean(n && n.enabled && n.has_token && n.chat_id);
      badge.textContent = active ? "● Active" : (n && n.enabled ? "⚠ Incomplete" : "○ Disabled");
      badge.className = active ? "chip ok" : "chip";
    }
    if (tokStatus) {
      tokStatus.textContent = (n && n.has_token) ? `✓ Saved (${n.bot_token_masked || "***"})` : "Not set";
      tokStatus.style.color = (n && n.has_token) ? "#3fb950" : "";
    }
    _updateAIGetChatIdBtn();
  }

  async function loadAINotifyConfig() {
    try {
      const res = await api("/api/ai/notify");
      if (res && res.notify) {
        const n = res.notify;
        const en = $("#ai-notify-enabled");
        if (en) en.checked = Boolean(n.enabled);
        const cid = $("#ai-notify-chat-id");
        if (cid) cid.value = n.chat_id || "";
        const tok = $("#ai-notify-bot-token");
        if (tok) tok.value = "";
        const cbSafe = $("#ai-notify-safe-mode");
        if (cbSafe) cbSafe.checked = n.safe_mode !== false;
        const cbAgent = $("#ai-notify-on-agent-error");
        if (cbAgent) cbAgent.checked = n.notify_on_agent_error !== false;
        const cbTool = $("#ai-notify-on-tool-error");
        if (cbTool) cbTool.checked = n.notify_on_tool_error !== false;
        const cbGuard = $("#ai-notify-on-guardrail-stop");
        if (cbGuard) cbGuard.checked = Boolean(n.notify_on_guardrail_stop);
        const cbListen = $("#ai-notify-bot-listen");
        if (cbListen) cbListen.checked = Boolean(n.bot_listen_enabled);
        const testRes = $("#ai-notify-test-result");
        if (testRes) testRes.textContent = "";
        _renderAINotifyStatusBadge(n);
      }
    } catch { /* ignore */ }
  }

  async function saveAINotifyConfig() {
    const btn = $("#btn-ai-notify-save");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving..."; }
    try {
      const payload = {
        enabled: Boolean($("#ai-notify-enabled")?.checked),
        bot_token: ($("#ai-notify-bot-token")?.value || "").trim(),
        chat_id: ($("#ai-notify-chat-id")?.value || "").trim(),
        safe_mode: Boolean($("#ai-notify-safe-mode")?.checked),
        bot_listen_enabled: Boolean($("#ai-notify-bot-listen")?.checked),
        notify_on_agent_error: Boolean($("#ai-notify-on-agent-error")?.checked),
        notify_on_tool_error: Boolean($("#ai-notify-on-tool-error")?.checked),
        notify_on_guardrail_stop: Boolean($("#ai-notify-on-guardrail-stop")?.checked),
      };
      const res = await api("/api/ai/notify", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if ($("#ai-notify-bot-token")) $("#ai-notify-bot-token").value = "";
      if (res && res.notify) _renderAINotifyStatusBadge(res.notify);
      toast("Telegram Notify Saved 🔔", "Settings saved to config/overlay/ai_agent/ai_notify.json.", "ok", 3000);
    } catch (err) {
      toast("Save Notify Failed", err.message, "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "💾 Save Notify Settings"; }
    }
  }

  async function testAINotifyTelegram() {
    const btn = $("#btn-ai-notify-test");
    const out = $("#ai-notify-test-result");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Sending..."; }
    if (out) { out.textContent = "Sending test message…"; out.style.color = ""; }
    try {
      const res = await api("/api/ai/notify/test", {
        method: "POST",
        body: JSON.stringify({
          bot_token: ($("#ai-notify-bot-token")?.value || "").trim(),
          chat_id: ($("#ai-notify-chat-id")?.value || "").trim(),
        }),
      });
      if (out) { out.textContent = "✅ Test sent!"; out.style.color = "#3fb950"; }
      toast("Telegram Test Sent ✅", res.message || "Check your Telegram chat.", "ok", 3500);
    } catch (err) {
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("Telegram Test Failed", err.message, "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "🧪 Send Test Message"; }
    }
  }

  async function fetchAINotifyChatId() {
    const btn = $("#btn-ai-notify-get-chat-id");
    const box = $("#ai-notify-chatid-box");
    const cidInput = $("#ai-notify-chat-id");
    const out = $("#ai-notify-test-result");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Fetching…"; }
    try {
      const res = await api("/api/ai/notify/get-chat-id", {
        method: "POST",
        body: JSON.stringify({
          bot_token: ($("#ai-notify-bot-token")?.value || "").trim(),
        }),
      });
      const chats = res.chats || [];
      const rawJson = JSON.stringify(res.raw || {}, null, 2);

      if (chats.length > 0 && cidInput) {
        cidInput.value = chats[0].chat_id;
      }

      if (box) {
        box.classList.remove("hidden");
        const chatButtons = chats.length
          ? `<div style="margin-bottom:6px;">` +
              `<div class="meta" style="font-size:10px;margin-bottom:4px;">Detected Chat ID(s) — click to fill:</div>` +
              `<div style="display:flex;flex-wrap:wrap;gap:6px;">` +
              chats.map(c => {
                const label = c.username ? `${c.title} (@${c.username})` : c.title;
                const badge = c.type ? ` [${c.type}]` : "";
                return `<button type="button" class="btn btn-xs ai-tg-pick-cid" data-cid="${esc(c.chat_id)}" ` +
                  `title="${esc(c.last_text || 'Click to use this Chat ID')}">` +
                  `💬 <span class="mono">${esc(c.chat_id)}</span> — ${esc(label)}${esc(badge)}</button>`;
              }).join("") +
              `</div></div>`
          : `<div class="meta" style="margin-bottom:6px;color:#d29922;">` +
              `⚠ No chats found in <code>getUpdates</code> yet. Send any message (e.g. <code>/start</code>) to your bot on Telegram and click <b>🔍 Get Chat ID</b> again.` +
            `</div>`;

        const openAttr = chats.length === 0 ? " open" : "";
        box.innerHTML = chatButtons +
          `<details${openAttr}>` +
            `<summary class="meta" style="cursor:pointer;font-size:10px;">Raw Telegram <code>getUpdates</code> JSON (${(res.raw?.result || []).length} update(s))</summary>` +
            `<pre class="mono" style="margin:6px 0 0 0;max-height:180px;overflow:auto;font-size:10px;white-space:pre-wrap;word-break:break-all;">${esc(rawJson)}</pre>` +
          `</details>`;

        box.querySelectorAll(".ai-tg-pick-cid").forEach(pickBtn => {
          pickBtn.addEventListener("click", () => {
            const val = pickBtn.getAttribute("data-cid") || "";
            if (cidInput) cidInput.value = val;
            toast("Chat ID Selected 💬", `Filled Chat ID: ${val}`, "ok", 2500);
          });
        });
      }

      if (chats.length > 0) {
        if (out) { out.textContent = `✅ Found ${chats.length} chat(s), filled ${chats[0].chat_id}`; out.style.color = "#3fb950"; }
        toast("Chat ID Detected ✅", `Auto-filled Chat ID: ${chats[0].chat_id}`, "ok", 3500);
      } else {
        if (out) { out.textContent = "⚠ No updates yet — message your bot first"; out.style.color = "#d29922"; }
      }
    } catch (err) {
      if (box) {
        box.classList.remove("hidden");
        box.innerHTML = `<div style="color:#f85149;">❌ ${esc(err.message)}</div>`;
      }
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("Get Chat ID Failed", err.message, "err");
    } finally {
      if (btn) { btn.textContent = "🔍 Get Chat ID"; }
      _updateAIGetChatIdBtn();
    }
  }

  async function readAINotifyMessages() {
    const btn = $("#btn-ai-notify-read");
    const box = $("#ai-notify-messages-box");
    const out = $("#ai-notify-test-result");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Reading…"; }
    try {
      const res = await api("/api/ai/notify/messages?limit=10", { cache: "no-store" });
      const msgs = res.messages || [];
      if (box) {
        box.classList.remove("hidden");
        box.innerHTML = msgs.length
          ? msgs.map(m =>
              `<div style="padding:4px 0;border-bottom:1px solid rgba(255,255,255,0.06);">` +
                `<span class="mono meta" style="font-size:10px;">[${esc(m.date)}]</span> ` +
                `<b style="color:var(--accent);">@${esc(m.from)}</b>: ${esc(m.text)}` +
              `</div>`
            ).join("")
          : `<div class="meta">(No recent messages from your Chat ID yet. Send a message to your bot on Telegram and click 📥 Read Messages again.)</div>`;
      }
      if (out) { out.textContent = `📥 Loaded ${msgs.length} msg(s)`; out.style.color = "#3fb950"; }
    } catch (err) {
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("Read Telegram Failed", err.message, "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "📥 Read Messages"; }
    }
  }

  function switchAINotifySubtab(sub = "telegram") {
    const target = sub === "teams" ? "teams" : "telegram";
    $("#ai-notify-pane-telegram")?.classList.toggle("hidden", target !== "telegram");
    $("#ai-notify-pane-teams")?.classList.toggle("hidden", target !== "teams");
    $("#btn-ai-notify-subtab-telegram")?.classList.toggle("primary", target === "telegram");
    $("#btn-ai-notify-subtab-telegram")?.classList.toggle("active", target === "telegram");
    $("#btn-ai-notify-subtab-teams")?.classList.toggle("primary", target === "teams");
    $("#btn-ai-notify-subtab-teams")?.classList.toggle("active", target === "teams");
  }

  function _syncAITeamsModeUI() {
    const mode = $("#ai-teams-mode")?.value || "webhook";
    const showWebhook = mode === "webhook" || mode === "both";
    const showGraph = mode === "graph_api" || mode === "both";
    const whSec = $("#ai-teams-webhook-section");
    const grSec = $("#ai-teams-graph-section");
    if (whSec) whSec.style.display = showWebhook ? "" : "none";
    if (grSec) {
      grSec.classList.toggle("hidden", !showGraph);
      grSec.style.display = showGraph ? "flex" : "none";
    }
    $("#btn-ai-teams-test-webhook")?.classList.toggle("hidden", !showWebhook);
    $("#btn-ai-teams-test-graph")?.classList.toggle("hidden", !showGraph);
    $("#btn-ai-teams-chats")?.classList.toggle("hidden", !showGraph);
    if (!showGraph) $("#ai-teams-chats-box")?.classList.add("hidden");
  }

  function _renderAITeamsBadge(t) {
    const badge = $("#ai-teams-status-badge");
    const whStatus = $("#ai-teams-webhook-status");
    const tokStatus = $("#ai-teams-token-status");
    if (badge) {
      const active = Boolean(t && t.enabled && (t.has_webhook || t.has_token));
      badge.textContent = active ? "● Active" : (t && t.enabled ? "⚠ Incomplete" : "○ Disabled");
      badge.className = active ? "chip ok" : "chip";
    }
    if (whStatus) {
      whStatus.textContent = (t && t.has_webhook) ? `✓ Saved (${t.webhook_masked || "***"})` : "Not set";
      whStatus.style.color = (t && t.has_webhook) ? "#3fb950" : "";
    }
    if (tokStatus) {
      if (t && t.has_token) {
        const suffix = t.reuse_outlook_token ? " · Synced with Outlook" : "";
        tokStatus.textContent = `✓ Saved (${t.access_token_masked || "***"})${suffix}`;
        tokStatus.style.color = "#3fb950";
      } else if (t && t.reuse_outlook_token) {
        tokStatus.textContent = "🔗 Synced with Outlook (Not set)";
        tokStatus.style.color = "var(--accent)";
      } else {
        tokStatus.textContent = "Not set";
        tokStatus.style.color = "";
      }
    }
  }

  async function loadAITeamsConfig() {
    try {
      const res = await api("/api/ai/teams");
      const t = res?.teams;
      if (!t) return;
      const en = $("#ai-teams-enabled");
      if (en) en.checked = Boolean(t.enabled);
      const modeSel = $("#ai-teams-mode");
      if (modeSel && t.connection_mode) modeSel.value = t.connection_mode;
      const wh = $("#ai-teams-webhook-url");
      if (wh) wh.value = "";
      const tok = $("#ai-teams-token");
      if (tok) tok.value = "";
      const reuse = $("#ai-teams-reuse-outlook");
      if (reuse) reuse.checked = t.reuse_outlook_token !== false;
      const cid = $("#ai-teams-chat-id");
      if (cid) cid.value = t.default_chat_id || "";
      const safe = $("#ai-teams-safe-mode");
      if (safe) safe.checked = t.safe_mode !== false;
      const allow = $("#ai-teams-allow-send");
      if (allow) allow.checked = Boolean(t.allow_send);
      const out = $("#ai-teams-result");
      if (out) out.textContent = "";
      _syncAITeamsModeUI();
      _renderAITeamsBadge(t);
    } catch { /* ignore */ }
  }

  async function saveAITeamsConfig() {
    const btn = $("#btn-ai-teams-save");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving..."; }
    try {
      const tokVal = ($("#ai-teams-token")?.value || "").trim();
      const reuseVal = Boolean($("#ai-teams-reuse-outlook")?.checked);
      const payload = {
        enabled: Boolean($("#ai-teams-enabled")?.checked),
        connection_mode: ($("#ai-teams-mode")?.value || "webhook").trim(),
        webhook_url: ($("#ai-teams-webhook-url")?.value || "").trim(),
        access_token: tokVal,
        reuse_outlook_token: reuseVal,
        default_chat_id: ($("#ai-teams-chat-id")?.value || "").trim(),
        safe_mode: Boolean($("#ai-teams-safe-mode")?.checked),
        allow_send: Boolean($("#ai-teams-allow-send")?.checked),
      };
      const res = await api("/api/ai/teams", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if ($("#ai-teams-webhook-url")) $("#ai-teams-webhook-url").value = "";
      if ($("#ai-teams-token")) $("#ai-teams-token").value = "";
      if (res?.teams) _renderAITeamsBadge(res.teams);
      if (tokVal && reuseVal && typeof loadAIEmailConfig === "function") {
        loadAIEmailConfig();
      }
      toast(
        "MS Teams Settings Saved 💬",
        tokVal && reuseVal
          ? "Saved & synced Microsoft Graph Token with Email → Outlook."
          : "Saved to config/overlay/ai_agent/ai_teams.json.",
        "ok",
        3500
      );
    } catch (err) {
      toast("Save Teams Failed", err.message, "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "💾 Save Teams Settings"; }
    }
  }

  async function testAITeams(mode = "webhook") {
    const btn = mode === "webhook" ? $("#btn-ai-teams-test-webhook") : $("#btn-ai-teams-test-graph");
    const out = $("#ai-teams-result");
    const orig = btn ? btn.textContent : "";
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Testing..."; }
    if (out) { out.textContent = mode === "webhook" ? "Sending test card to Webhook…" : "Testing Microsoft Graph Teams API…"; out.style.color = ""; }
    try {
      const res = await api("/api/ai/teams/test", {
        method: "POST",
        body: JSON.stringify({
          mode,
          webhook_url: ($("#ai-teams-webhook-url")?.value || "").trim(),
          access_token: ($("#ai-teams-token")?.value || "").trim(),
          chat_id: ($("#ai-teams-chat-id")?.value || "").trim(),
        }),
      });
      if (out) { out.textContent = `✅ ${res.message || "OK"}`; out.style.color = "#3fb950"; }
      toast("MS Teams Test OK ✅", res.message || "Connected!", "ok", 4000);
    } catch (err) {
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("MS Teams Test Failed", err.message, "err", 6000);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = orig; }
    }
  }

  async function previewAITeamsChats() {
    const btn = $("#btn-ai-teams-chats");
    const box = $("#ai-teams-chats-box");
    const out = $("#ai-teams-result");
    const cidInput = $("#ai-teams-chat-id");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Loading…"; }
    try {
      const res = await api("/api/ai/teams/chats?limit=12", { cache: "no-store" });
      const chats = res.chats || [];
      if (box) {
        box.classList.remove("hidden");
        box.innerHTML = chats.length
          ? `<div class="meta" style="font-size:10px;margin-bottom:4px;">Click a chat to fill Default Teams Chat ID:</div>` +
            chats.map(c =>
              `<div class="ai-teams-pick-chat" data-cid="${esc(c.chat_id)}" ` +
                `style="padding:5px 6px;border-bottom:1px solid rgba(255,255,255,0.06);cursor:pointer;border-radius:4px;">` +
                `<div><span class="mono meta" style="font-size:10px;">[${esc(c.last_date)}]</span> ` +
                `<b style="color:var(--accent);">${esc(c.topic)}</b> <span class="meta" style="font-size:10px;">[${esc(c.chat_type)}]</span></div>` +
                `<div style="font-size:11px;opacity:0.85;margin-top:2px;">${esc(c.last_text || "(no preview)")}</div>` +
              `</div>`
            ).join("")
          : `<div class="meta">(No Teams chats found.)</div>`;
        box.querySelectorAll(".ai-teams-pick-chat").forEach(el => {
          el.addEventListener("click", () => {
            const val = el.getAttribute("data-cid") || "";
            if (cidInput) cidInput.value = val;
            toast("Teams Chat ID Filled 💬", val.slice(0, 36) + (val.length > 36 ? "…" : ""), "ok", 2500);
          });
        });
      }
      if (out) { out.textContent = `📥 Loaded ${chats.length} chat(s)`; out.style.color = "#3fb950"; }
    } catch (err) {
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("Load Teams Chats Failed", err.message, "err", 5500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "📥 Preview Chats"; }
    }
  }

