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
/* AI Chat Module — Chat cache, message/tool rendering, diff approval & aiSend */
"use strict";

const AI_CHAT_HISTORY_KEY = "telua_web_ai_chat_history";
const AI_CHAT_LOG_KEY = "telua_web_ai_chat_log";
const AI_INPUT_DRAFT_KEY = "telua_web_ai_input_draft";
const AI_CHAT_PROJECT_KEY = "telua_web_ai_chat_project";
const AI_CHAT_VERSION_KEY = "telua_web_ai_chat_version";
const AI_AUTO_CONFIRM_KEY = "telua_web_ai_auto_confirm";

let _aiInitialized = false;
let _aiBusy = false;
let _aiHistory = []; // [{ role: "user"|"assistant", content }]
let _aiChatLog = []; // [{ type: "msg", role, html } | { type: "tool", tool, args, output }]

function saveAIChatCache() {
  try {
    if (_aiHistory.length > 60) _aiHistory = _aiHistory.slice(-60);
    if (_aiChatLog.length > 120) _aiChatLog = _aiChatLog.slice(-120);
    localStorage.setItem(AI_CHAT_HISTORY_KEY, JSON.stringify(_aiHistory));
    localStorage.setItem(AI_CHAT_LOG_KEY, JSON.stringify(_aiChatLog));
  } catch { /* ignore quota / storage errors */ }
}

function clearAIChatCache() {
  _aiHistory = [];
  _aiChatLog = [];
  try {
    localStorage.removeItem(AI_CHAT_HISTORY_KEY);
    localStorage.removeItem(AI_CHAT_LOG_KEY);
  } catch { /* ignore */ }
}

function restoreAIChatCache() {
  try {
    const savedHistory = JSON.parse(localStorage.getItem(AI_CHAT_HISTORY_KEY) || "[]");
    const savedLog = JSON.parse(localStorage.getItem(AI_CHAT_LOG_KEY) || "[]");
    if (Array.isArray(savedHistory)) _aiHistory = savedHistory;
    if (Array.isArray(savedLog) && savedLog.length) {
      _aiChatLog = savedLog;
      const log = $("#ai-chat-log");
      if (log) {
        log.innerHTML = "";
        for (const item of _aiChatLog) {
          if (item.type === "tool") {
            aiAppendToolTrace(item.tool, item.args, item.output, false);
          } else if (item.type === "msg") {
            aiAppendMsg(item.role, item.html, false);
          }
        }
      }
    }
  } catch { /* ignore corrupted cache */ }
}

function aiSetBusy(busy) {
  _aiBusy = busy;
  const btn = $("#btn-ai-send");
  const badge = $("#ai-status-badge");
  if (btn) {
    btn.disabled = busy;
    btn.textContent = busy ? "⏳ Thinking…" : "➤ Send";
  }
  if (badge) {
    badge.textContent = busy ? "Agent running" : "Idle";
    badge.className = busy ? "run-badge running" : "run-badge";
  }
}

function aiAppendMsg(role, html, persist = true) {
  const log = $("#ai-chat-log");
  if (!log) return;
  const div = document.createElement("div");
  div.className = `ai-msg ai-msg-${role === "user" ? "user" : "assistant"}`;
  div.innerHTML = html;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
  if (persist) {
    _aiChatLog.push({ type: "msg", role, html });
    saveAIChatCache();
  }
  return div;
}

function aiAppendToolTrace(tool, args, output, persist = true) {
  const log = $("#ai-chat-log");
  if (!log) return;
  const div = document.createElement("div");
  div.className = "ai-msg ai-msg-tool";
  const argStr = Object.entries(args || {}).map(([k, v]) => `${k}=${v}`).join(" ");
  const outEsc = esc(String(output || "")).slice(0, 1200);
  div.innerHTML =
    `<div class="ai-tool-head">🔧 <b>${esc(tool)}</b> <span class="mono">${esc(argStr)}</span></div>` +
    `<pre class="ai-tool-out">${outEsc || "(no output)"}</pre>`;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
  if (persist) {
    _aiChatLog.push({ type: "tool", tool, args, output: String(output || "").slice(0, 1200) });
    saveAIChatCache();
  }
}

function aiRenderDiffPreviewHtml(preview) {
  return String(preview || "").split("\n").map(line => {
    const safe = esc(line);
    if (line.startsWith("+") && !line.startsWith("+++")) {
      return `<span style="color:#3fb950;">${safe}</span>`;
    }
    if (line.startsWith("-") && !line.startsWith("---")) {
      return `<span style="color:#f85149;">${safe}</span>`;
    }
    if (line.startsWith("@@")) {
      return `<span style="color:#58a6ff;">${safe}</span>`;
    }
    return safe;
  }).join("\n");
}

function aiAppendApprovalCard(item) {
  const log = $("#ai-chat-log");
  if (!log || !item || !item.id) return;
  const card = document.createElement("div");
  card.className = "ai-msg ai-msg-tool";
  card.style.cssText = "border:1px solid rgba(210,153,34,0.55);background:rgba(210,153,34,0.07);border-radius:8px;padding:10px 12px;";
  const badge = item.is_new ? "NEW FILE" : item.tool.toUpperCase();
  card.innerHTML =
    `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px;">` +
    `<div style="display:flex;align-items:center;gap:6px;min-width:0;">` +
    `<span>📝</span>` +
    `<span class="chip" style="font-size:10px;padding:1px 6px;background:rgba(210,153,34,0.2);color:#e3b341;">${esc(badge)}</span>` +
    `<code class="mono" style="font-size:11px;font-weight:700;word-break:break-all;">${esc(item.path)}</code>` +
    `<span class="meta" style="font-size:11px;">— ${esc(item.summary || "")}</span>` +
    `</div>` +
    `<div class="ai-approval-actions" style="display:flex;gap:6px;flex-shrink:0;">` +
    `<button class="btn primary ai-btn-approve" style="font-size:11px;padding:4px 10px;">✅ Approve &amp; Write</button>` +
    `<button class="btn ai-btn-reject" style="font-size:11px;padding:4px 10px;">❌ Reject</button>` +
    `</div>` +
    `</div>` +
    `<pre class="ai-tool-out" style="max-height:260px;overflow:auto;margin:0;font-size:11px;line-height:1.45;">${aiRenderDiffPreviewHtml(item.preview)}</pre>` +
    `<div class="ai-approval-status meta" style="font-size:11px;margin-top:6px;">⏳ Waiting for your confirmation before writing to disk…</div>`;

  const approveBtn = card.querySelector(".ai-btn-approve");
  const rejectBtn = card.querySelector(".ai-btn-reject");
  const statusEl = card.querySelector(".ai-approval-status");

  const setPendingButtons = (disabled) => {
    if (approveBtn) approveBtn.disabled = disabled;
    if (rejectBtn) rejectBtn.disabled = disabled;
  };

  approveBtn?.addEventListener("click", async () => {
    setPendingButtons(true);
    if (statusEl) statusEl.textContent = "⏳ Writing file…";
    try {
      const res = await api(`/api/ai/approvals/${encodeURIComponent(item.id)}/approve`, { method: "POST" });
      card.style.borderColor = "rgba(63,185,80,0.55)";
      card.style.background = "rgba(63,185,80,0.07)";
      card.querySelector(".ai-approval-actions")?.remove();
      if (statusEl) statusEl.innerHTML = `<span style="color:#3fb950;font-weight:600;">✅ Approved &amp; written:</span> ${esc(res.result || item.path)}`;
      toast("File Written ✅", res.result || item.path, "ok", 3000);
      const writtenPath = String(res.path || item.path || "");
      if (writtenPath.toLowerCase().endsWith(".rst") && typeof refreshDocsFiles === "function") {
        refreshDocsFiles(writtenPath);
      }
    } catch (err) {
      setPendingButtons(false);
      if (statusEl) statusEl.innerHTML = `<span style="color:#f85149;">⚠️ Write failed:</span> ${esc(err.message)}`;
      toast("Approve Failed", err.message, "err");
    }
  });

  rejectBtn?.addEventListener("click", async () => {
    setPendingButtons(true);
    try {
      await api(`/api/ai/approvals/${encodeURIComponent(item.id)}/reject`, { method: "POST" });
      card.style.borderColor = "rgba(248,81,73,0.45)";
      card.style.background = "rgba(248,81,73,0.06)";
      card.querySelector(".ai-approval-actions")?.remove();
      if (statusEl) statusEl.innerHTML = `<span style="color:#f85149;font-weight:600;">❌ Rejected:</span> Discarded without modifying <code>${esc(item.path)}</code>.`;
      toast("Change Rejected", `Skipped writing ${item.path}`, "ok", 2500);
    } catch (err) {
      setPendingButtons(false);
      if (statusEl) statusEl.innerHTML = `<span style="color:#f85149;">⚠️ Reject failed:</span> ${esc(err.message)}`;
    }
  });

  log.appendChild(card);
  log.scrollTop = log.scrollHeight;
}

async function aiSend() {
  if (_aiBusy) return;
  const input = $("#ai-input");
  const msg = (input?.value || "").trim();
  if (!msg) return;
  input.value = "";
  try { localStorage.removeItem(AI_INPUT_DRAFT_KEY); } catch { /* ignore */ }

  const targetInput = $("#ai-target-file");
  const targetFile = (targetInput?.value || "").trim();
  let fullMsg = msg;
  if (targetFile && !msg.includes(targetFile)) {
    fullMsg = `[Target File: ${targetFile}]\n${msg}`;
  }

  aiAppendMsg("user", esc(msg));
  _aiHistory.push({ role: "user", content: fullMsg });
  saveAIChatCache();
  aiSetBusy(true);

  try {
    const chatProject = ($("#ai-chat-project")?.value || "").trim();
    const chatVersion = ($("#ai-chat-version")?.value || "").trim();
    let sphinxDocsDir = "";
    try { sphinxDocsDir = (localStorage.getItem("telua_web_docs_dir") || "").trim(); } catch { /* ignore */ }
    const autoConfirm = Boolean($("#ai-auto-confirm-coding")?.checked);
    const res = await api("/api/ai/chat", {
      method: "POST",
      body: JSON.stringify({
        message: fullMsg,
        history: _aiHistory.slice(-10),
        project: chatProject,
        aosp_version: chatVersion,
        docs_dir: sphinxDocsDir,
        target_path: targetFile,
        auto_confirm: autoConfirm,
      }),
    });
    (res.trace || []).forEach(t => aiAppendToolTrace(t.tool, t.args, t.output));
    if ((res.trace || []).some(t => t.tool === "create_task" || t.tool === "update_task" || t.tool === "add_task_comment") && typeof loadTasks === "function") {
      loadTasks();
    }
    const rstTrace = [...(res.trace || [])].reverse().find(
      t => (t.tool === "write_file" || t.tool === "edit_file")
        && String(t.args?.path || "").toLowerCase().endsWith(".rst")
        && !String(t.output || "").startsWith("[ERROR")
        && !String(t.output || "").startsWith("[PENDING")
    );
    if (rstTrace && typeof refreshDocsFiles === "function") {
      refreshDocsFiles(rstTrace.args.path);
    }
    const answer = res.answer || res.error || "(no answer)";
    aiAppendMsg("assistant", esc(answer).replace(/\n/g, "<br>"));
    (res.pending_approvals || []).forEach(aiAppendApprovalCard);
    _aiHistory.push({ role: "assistant", content: answer });
    saveAIChatCache();
    loadAITokenUsage();
  } catch (err) {
    aiAppendMsg("assistant", `⚠️ <b>Error:</b> ${esc(err.message)}`);
  } finally {
    aiSetBusy(false);
    input?.focus();
  }
}

