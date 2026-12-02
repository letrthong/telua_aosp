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
let _aiAbortController = null;
let _aiElapsedTimer = null;
let _aiResolvedDocsDir = "";
let _aiHistory = []; // [{ role: "user"|"assistant", content }]
let _aiChatLog = []; // [{ type: "msg", role, html } | { type: "tool", tool, args, output }]

function aiGetActiveDocsDir() {
  if (typeof _docsActiveDir === "string" && _docsActiveDir.trim()) return _docsActiveDir.trim();
  if (typeof _docsCustomDir === "string" && _docsCustomDir.trim()) return _docsCustomDir.trim();
  if (_aiResolvedDocsDir) return _aiResolvedDocsDir;
  try {
    return (localStorage.getItem("telua_web_docs_dir") || "").trim();
  } catch {
    return "";
  }
}

function aiSyncDocsPathChip(explicitDir = "") {
  if (explicitDir && String(explicitDir).trim()) {
    _aiResolvedDocsDir = String(explicitDir).trim();
  }
  const dir = aiGetActiveDocsDir();
  const chip = $("#ai-docs-path-chip");
  if (!chip) return;
  if (dir) {
    const norm = dir.replace(/\\/g, "/");
    const parts = norm.split("/").filter(Boolean);
    const shortLabel = parts.length > 2 ? `…/${parts.slice(-2).join("/")}` : norm;
    chip.textContent = `📚 Docs: ${shortLabel}`;
    chip.title = `Docs path (từ tab Docs): ${dir}\nAI Agent sẽ tạo file .rst vào thư mục này. Click để mở tab Docs / đổi thư mục.`;
  } else {
    chip.textContent = "📚 Docs: (default)";
    chip.title = "Chưa có thư mục Docs cụ thể — click để mở tab Docs chọn thư mục .rst";
  }
}

async function aiRefreshDocsPathFromServer() {
  const existing = aiGetActiveDocsDir();
  if (existing) {
    aiSyncDocsPathChip(existing);
    return;
  }
  try {
    const res = await api("/api/docs/files");
    if (res && res.dir) {
      aiSyncDocsPathChip(res.dir);
    } else {
      aiSyncDocsPathChip("");
    }
  } catch {
    aiSyncDocsPathChip("");
  }
}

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
  const stopBtn = $("#btn-ai-stop");
  const badge = $("#ai-status-badge");
  if (btn) {
    btn.disabled = busy;
    btn.textContent = busy ? "⏳ Running…" : "➤ Send";
  }
  if (stopBtn) {
    stopBtn.classList.toggle("hidden", !busy);
    stopBtn.disabled = !busy;
  }
  if (badge) {
    badge.textContent = busy ? "Agent streaming…" : "Idle";
    badge.className = busy ? "run-badge running" : "run-badge";
  }
}

function aiStop() {
  if (_aiAbortController) {
    try { _aiAbortController.abort(); } catch { /* ignore */ }
  }
}

function aiCreateLiveStatus() {
  const log = $("#ai-chat-log");
  if (!log) return null;
  const startMs = Date.now();
  const el = document.createElement("div");
  el.className = "ai-live-status";
  el.innerHTML =
    `<span class="ai-live-spinner"></span>` +
    `<span class="ai-live-text">Connecting to AI Agent…</span>` +
    `<span class="ai-live-elapsed mono">0s</span>`;
  log.appendChild(el);
  log.scrollTop = log.scrollHeight;

  if (_aiElapsedTimer) clearInterval(_aiElapsedTimer);
  _aiElapsedTimer = setInterval(() => {
    const sec = Math.floor((Date.now() - startMs) / 1000);
    const tEl = el.querySelector(".ai-live-elapsed");
    if (tEl) tEl.textContent = `${sec}s`;
  }, 500);

  return {
    el,
    update(text) {
      const span = el.querySelector(".ai-live-text");
      if (span) span.textContent = text;
      const badge = $("#ai-status-badge");
      if (badge) badge.textContent = text.slice(0, 42);
      log.scrollTop = log.scrollHeight;
    },
    remove() {
      if (_aiElapsedTimer) {
        clearInterval(_aiElapsedTimer);
        _aiElapsedTimer = null;
      }
      el.remove();
    },
  };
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

  const liveStatus = aiCreateLiveStatus();
  _aiAbortController = new AbortController();

  // Wire Stop button (idempotent)
  const stopBtn = $("#btn-ai-stop");
  if (stopBtn && !stopBtn.dataset.boundStop) {
    stopBtn.dataset.boundStop = "1";
    stopBtn.addEventListener("click", aiStop);
  }

  let streamDiv = null;
  let streamedAnswer = "";
  let gotDone = false;
  const log = $("#ai-chat-log");

  const ensureStreamBubble = () => {
    if (!streamDiv && log) {
      streamDiv = document.createElement("div");
      streamDiv.className = "ai-msg ai-msg-assistant";
      // Keep live status bar at the bottom while streaming
      if (liveStatus?.el && liveStatus.el.parentNode === log) {
        log.insertBefore(streamDiv, liveStatus.el);
      } else {
        log.appendChild(streamDiv);
      }
    }
    return streamDiv;
  };

  try {
    const chatProject = ($("#ai-chat-project")?.value || "").trim();
    const chatVersion = ($("#ai-chat-version")?.value || "").trim();
    const sphinxDocsDir = aiGetActiveDocsDir();
    aiSyncDocsPathChip(sphinxDocsDir);
    const autoConfirm = Boolean($("#ai-auto-confirm-coding")?.checked);

    const resp = await fetch("/api/ai/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: _aiAbortController.signal,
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

    if (!resp.ok) {
      let errMsg = `HTTP ${resp.status}`;
      try {
        const errJson = await resp.json();
        if (errJson?.error) errMsg = errJson.error;
      } catch { /* ignore */ }
      throw new Error(errMsg);
    }

    const reader = resp.body?.getReader();
    if (!reader) throw new Error("Streaming not supported by browser.");
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    const handleEvent = (evt) => {
      if (!evt || typeof evt !== "object") return;
      if (evt.type === "status") {
        liveStatus?.update(evt.message || "Thinking…");
      } else if (evt.type === "thought" && evt.text) {
        liveStatus?.update("Planning next step…");
        const thoughtEl = document.createElement("div");
        thoughtEl.className = "ai-msg ai-msg-assistant ai-thought-msg";
        thoughtEl.innerHTML = `<span class="meta" style="font-size:11px;">💭 ${esc(evt.text).replace(/\n/g, "<br>")}</span>`;
        if (log) {
          if (liveStatus?.el && liveStatus.el.parentNode === log) log.insertBefore(thoughtEl, liveStatus.el);
          else log.appendChild(thoughtEl);
          log.scrollTop = log.scrollHeight;
        }
      } else if (evt.type === "tool_start") {
        const argHint = evt.args?.path || evt.args?.change_id || evt.args?.query || evt.args?.command || "";
        const hintStr = argHint ? ` (${String(argHint).slice(0, 48)})` : "";
        liveStatus?.update(`🔧 Running ${evt.tool}${hintStr}…`);
      } else if (evt.type === "tool_done") {
        aiAppendToolTrace(evt.tool, evt.args, evt.output);
        // Move live status back to bottom after newly appended tool trace
        if (log && liveStatus?.el && liveStatus.el.parentNode === log) {
          log.appendChild(liveStatus.el);
          log.scrollTop = log.scrollHeight;
        }
        if ((evt.tool === "create_task" || evt.tool === "update_task" || evt.tool === "add_task_comment") && typeof loadTasks === "function") {
          loadTasks();
        }
        if (
          (evt.tool === "write_file" || evt.tool === "edit_file") &&
          String(evt.args?.path || "").toLowerCase().endsWith(".rst") &&
          !String(evt.output || "").startsWith("[ERROR") &&
          !String(evt.output || "").startsWith("[PENDING") &&
          typeof refreshDocsFiles === "function"
        ) {
          refreshDocsFiles(evt.args.path);
        }
      } else if (evt.type === "delta" && evt.text) {
        liveStatus?.update("✍️ Writing response…");
        streamedAnswer += evt.text;
        const bubble = ensureStreamBubble();
        if (bubble) {
          bubble.innerHTML = esc(streamedAnswer).replace(/\n/g, "<br>");
          if (log) log.scrollTop = log.scrollHeight;
        }
      } else if (evt.type === "done") {
        gotDone = true;
        const finalAnswer = evt.answer || streamedAnswer || "(no answer)";
        const finalHtml = esc(finalAnswer).replace(/\n/g, "<br>");
        const bubble = ensureStreamBubble();
        if (bubble) bubble.innerHTML = finalHtml;
        _aiChatLog.push({ type: "msg", role: "assistant", html: finalHtml });
        _aiHistory.push({ role: "assistant", content: finalAnswer });
        (evt.pending_approvals || []).forEach(aiAppendApprovalCard);
        saveAIChatCache();
        loadAITokenUsage();
      } else if (evt.type === "error") {
        throw new Error(evt.error || "Agent error");
      }
    };

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let sepIdx;
      while ((sepIdx = buffer.indexOf("\n\n")) !== -1) {
        const frame = buffer.slice(0, sepIdx);
        buffer = buffer.slice(sepIdx + 2);
        const dataLines = frame
          .split("\n")
          .filter((ln) => ln.startsWith("data:"))
          .map((ln) => ln.slice(5).trim());
        if (!dataLines.length) continue;
        const payloadStr = dataLines.join("\n");
        let parsed;
        try {
          parsed = JSON.parse(payloadStr);
        } catch {
          continue;
        }
        handleEvent(parsed);
      }
    }

    if (!gotDone && streamedAnswer) {
      const finalHtml = esc(streamedAnswer).replace(/\n/g, "<br>");
      _aiChatLog.push({ type: "msg", role: "assistant", html: finalHtml });
      _aiHistory.push({ role: "assistant", content: streamedAnswer });
      saveAIChatCache();
    }
  } catch (err) {
    if (err && err.name === "AbortError") {
      if (streamedAnswer) {
        const partialHtml = esc(streamedAnswer).replace(/\n/g, "<br>") + `<div class="meta" style="margin-top:6px;font-size:11px;color:#e3b341;">⏹ Đã dừng theo yêu cầu.</div>`;
        const bubble = ensureStreamBubble();
        if (bubble) bubble.innerHTML = partialHtml;
        _aiChatLog.push({ type: "msg", role: "assistant", html: partialHtml });
        _aiHistory.push({ role: "assistant", content: streamedAnswer });
        saveAIChatCache();
      } else {
        aiAppendMsg("assistant", `<span class="meta" style="color:#e3b341;">⏹ Đã dừng AI Agent theo yêu cầu.</span>`);
      }
    } else {
      aiAppendMsg("assistant", `⚠️ <b>Error:</b> ${esc(err?.message || String(err))}`);
    }
  } finally {
    liveStatus?.remove();
    _aiAbortController = null;
    aiSetBusy(false);
    input?.focus();
  }
}

