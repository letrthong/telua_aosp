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
  _aiLastPromptTokens = 0;
  _aiSessionCostUsd = 0;
  _aiSessionCachedTokens = 0;
  _aiSessionPromptTokens = 0;
  _aiCtxWarnedLevel = 0;
  try {
    localStorage.removeItem(AI_CHAT_HISTORY_KEY);
    localStorage.removeItem(AI_CHAT_LOG_KEY);
  } catch { /* ignore */ }
  fetch("/api/ai/session/new", { method: "POST" }).catch(() => {});
  if (typeof updateAIContextMeter === "function") updateAIContextMeter(0, null);
}

/* ---------------- Live Session Context Window Meter & Compact ---------------- */
let _aiContextWindow = 1000000;
let _aiLastPromptTokens = 0;
let _aiSessionCostUsd = 0;
let _aiSessionCachedTokens = 0;
let _aiSessionPromptTokens = 0;
let _aiCtxWarnedLevel = 0; // 0 = ok, 1 = >=60%, 2 = >=85%, 3 = >=100%

function aiFormatUsd(c) {
  const v = Number(c || 0);
  if (v <= 0) return "$0.00";
  if (v < 0.01) return `~$${v.toFixed(4)}`;
  return `~$${v.toFixed(2)}`;
}

function aiFormatCtxTokens(n) {
  const num = Math.max(0, Number(n) || 0);
  if (num >= 1000000) return `${(num / 1000000).toFixed(num % 1000000 === 0 ? 1 : 2)}M`;
  if (num >= 1000) return `${Math.round(num / 1000)}K`;
  return String(Math.round(num));
}

function _aiEstimateHistoryTokens() {
  if (!Array.isArray(_aiHistory) || !_aiHistory.length) return 0;
  let chars = 0;
  for (const m of _aiHistory) {
    chars += String(m?.content || "").length;
  }
  return Math.max(0, Math.round(chars / 4));
}

function updateAIContextMeter(exactPromptTokens = null, contextWindow = null) {
  if (contextWindow && Number(contextWindow) >= 4096) {
    _aiContextWindow = Number(contextWindow);
  }
  if (exactPromptTokens !== null && exactPromptTokens !== undefined && Number(exactPromptTokens) >= 0) {
    _aiLastPromptTokens = Number(exactPromptTokens);
  }
  const est = _aiEstimateHistoryTokens();
  const used = _aiLastPromptTokens > 0 ? Math.max(_aiLastPromptTokens, est) : est;
  const maxCtx = Math.max(4096, _aiContextWindow || 1000000);
  const pct = Math.round((used / maxCtx) * 100);

  const meter = $("#ai-ctx-meter");
  const compactBtn = $("#btn-ai-compact");
  if (meter) {
    meter.classList.remove("warn", "danger");
    let icon = "🧠";
    let suffix = "";
    if (pct >= 100) {
      meter.classList.add("danger");
      icon = "🚨";
      suffix = " — OVER";
    } else if (pct >= 85) {
      meter.classList.add("danger");
      icon = "🔴";
    } else if (pct >= 60) {
      meter.classList.add("warn");
      icon = "⚠️";
    }
    const costPart = _aiSessionCostUsd > 0 ? ` · ${aiFormatUsd(_aiSessionCostUsd)}` : "";
    const cachePct = _aiSessionPromptTokens > 0
      ? Math.round((_aiSessionCachedTokens / _aiSessionPromptTokens) * 100)
      : 0;
    const cachePart = _aiSessionCachedTokens > 0 ? ` · ⚡${cachePct}%` : "";
    meter.textContent = `${icon} ${aiFormatCtxTokens(used)} / ${aiFormatCtxTokens(maxCtx)} (${pct}%${suffix})${costPart}${cachePart}`;
    meter.title =
      `Session Context: ~${used.toLocaleString()} / ${maxCtx.toLocaleString()} tokens (${pct}%)` +
      (_aiSessionCostUsd > 0 ? ` · Chi phí session: ${aiFormatUsd(_aiSessionCostUsd)}` : "") +
      (_aiSessionCachedTokens > 0 ? ` · Prompt Cache hit: ${cachePct}% (${_aiSessionCachedTokens.toLocaleString()} cached tokens)` : "") +
      (_aiLastPromptTokens > 0 ? " · đo từ API prompt_tokens" : " · ước lượng từ lịch sử chat") +
      "\n≥ 60% (vd 0.6M/1M): Vàng cảnh báo · ≥ 85% / 100%: Đỏ (nên bấm 🗜 Compact hoặc New Chat)";
  }

  if (compactBtn) {
    const showCompact = _aiHistory.length >= 4 || pct >= 60;
    compactBtn.classList.toggle("hidden", !showCompact);
    compactBtn.classList.toggle("urgent", pct >= 85);
  }

  // One-time toast alerts when crossing 60%, 85%, or 100%
  if (pct >= 100 && _aiCtxWarnedLevel < 3) {
    _aiCtxWarnedLevel = 3;
    toast("Context Window Vượt 100% 🚨", `Session đã chạm ${aiFormatCtxTokens(used)} / ${aiFormatCtxTokens(maxCtx)}. Hãy bấm 🗜 Compact hoặc Clear chat để tránh lỗi tràn context!`, "danger", 7000);
  } else if (pct >= 85 && _aiCtxWarnedLevel < 2) {
    _aiCtxWarnedLevel = 2;
    toast("Context Sắp Tràn (85%+) 🔴", `Session đã dùng ${aiFormatCtxTokens(used)} / ${aiFormatCtxTokens(maxCtx)} (${pct}%). Nên bấm 🗜 Compact ngay!`, "danger", 6000);
  } else if (pct >= 60 && _aiCtxWarnedLevel < 1) {
    _aiCtxWarnedLevel = 1;
    toast("Cảnh báo Context (60%+) ⚠️", `Session đã dùng ${aiFormatCtxTokens(used)} / ${aiFormatCtxTokens(maxCtx)} (${pct}%). Bạn có thể bấm 🗜 Compact để tóm tắt gọn.`, "warn", 5000);
  }
}

async function compactAISession() {
  if (!Array.isArray(_aiHistory) || _aiHistory.length < 3) {
    toast("Compact Session", "Session còn ngắn (< 3 lượt), chưa cần compact.", "info", 2500);
    return;
  }
  const btn = $("#btn-ai-compact");
  if (btn) { btn.disabled = true; btn.textContent = "🗜 Compacting…"; }
  try {
    const res = await api("/api/ai/compact", {
      method: "POST",
      body: JSON.stringify({ history: _aiHistory }),
    });
    if (!res?.ok) throw new Error(res?.error || "Compact failed");
    if (!res.compacted) {
      toast("Compact Session", res.message || "Không cần compact.", "info", 2500);
      return;
    }
    _aiHistory = Array.isArray(res.history) ? res.history : _aiHistory;
    _aiLastPromptTokens = Number(res.after_tokens || 0);
    _aiCtxWarnedLevel = 0;
    saveAIChatCache();
    aiAppendMsg(
      "assistant",
      `🗜 **Đã Compact Session** (~${aiFormatCtxTokens(res.before_tokens)} → **${aiFormatCtxTokens(res.after_tokens)}** tokens, giải phóng ~${aiFormatCtxTokens(res.saved_tokens)} tokens)\n\n${res.summary || ""}`,
      true,
    );
    updateAIContextMeter(_aiLastPromptTokens, null);
    toast("Session Compacted 🗜", `Giảm từ ~${aiFormatCtxTokens(res.before_tokens)} xuống ~${aiFormatCtxTokens(res.after_tokens)} tokens.`, "ok", 4000);
  } catch (err) {
    toast("Compact Failed ❌", String(err.message || err), "danger", 5000);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "🗜 Compact"; }
  }
}

const _aiCodeBlockStore = new Map();
let _aiCodeBlockSeq = 0;

function _aiNormCodeLang(raw) {
  const s = String(raw || "").trim().toLowerCase();
  const map = {
    java: "java",
    kt: "kotlin",
    kotlin: "kotlin",
    py: "python",
    python: "python",
    c: "cpp",
    cc: "cpp",
    cpp: "cpp",
    "c++": "cpp",
    cxx: "cpp",
    h: "cpp",
    hpp: "cpp",
    js: "javascript",
    jsx: "javascript",
    ts: "javascript",
    tsx: "javascript",
    javascript: "javascript",
    typescript: "javascript",
    sh: "bash",
    bash: "bash",
    shell: "bash",
    zsh: "bash",
    json: "json",
    xml: "xml",
    html: "xml",
    css: "css",
    yaml: "yaml",
    yml: "yaml",
    bp: "bp",
    soong: "bp",
    mk: "makefile",
    makefile: "makefile",
    diff: "diff",
    patch: "diff",
  };
  return map[s] || s || "plaintext";
}

function _aiRenderInlineMd(escapedText) {
  // Inline code first (protect from bold/italic regexes)
  const inlineCodes = [];
  let s = escapedText.replace(/`([^`\n]+)`/g, (_, code) => {
    const idx = inlineCodes.length;
    inlineCodes.push(`<code class="ai-md-inline-code">${code}</code>`);
    return `\uE010${idx}\uE011`;
  });
  // Safe links [label](https://...)
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer" style="color:var(--accent);text-decoration:underline;">$1</a>');
  // Bold **...** and italic *...*
  s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
  // Restore inline code spans
  s = s.replace(/\uE010(\d+)\uE011/g, (_, idx) => inlineCodes[Number(idx)] || "");
  return s;
}

function _aiRenderProseMd(rawProse) {
  const lines = String(rawProse || "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    // Horizontal rule
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      out.push('<hr class="ai-md-hr">');
      i++;
      continue;
    }

    // Headings
    const hMatch = trimmed.match(/^(#{1,3})\s+(.+)$/);
    if (hMatch) {
      const lvl = hMatch[1].length;
      out.push(`<div class="ai-md-h${lvl}">${_aiRenderInlineMd(esc(hMatch[2]))}</div>`);
      i++;
      continue;
    }

    // Markdown table
    if (trimmed.includes("|") && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
      const parseRow = (r) => r.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => _aiRenderInlineMd(esc(c.trim())));
      const headers = parseRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        rows.push(parseRow(lines[i]));
        i++;
      }
      const thHtml = headers.map((h) => `<th>${h}</th>`).join("");
      const tbHtml = rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("");
      out.push(`<div class="ai-md-table-wrap"><table class="ai-md-table"><thead><tr>${thHtml}</tr></thead><tbody>${tbHtml}</tbody></table></div>`);
      continue;
    }

    // Blockquote
    if (trimmed.startsWith(">")) {
      const qLines = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        qLines.push(_aiRenderInlineMd(esc(lines[i].trim().replace(/^>\s?/, ""))));
        i++;
      }
      out.push(`<blockquote class="ai-md-quote">${qLines.join("<br>")}</blockquote>`);
      continue;
    }

    // Unordered list
    if (/^[-*+]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items.push(`<li>${_aiRenderInlineMd(esc(lines[i].replace(/^\s*[-*+]\s+/, "")))}</li>`);
        i++;
      }
      out.push(`<ul class="ai-md-list">${items.join("")}</ul>`);
      continue;
    }

    // Ordered list
    if (/^\d+\.\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li>${_aiRenderInlineMd(esc(lines[i].replace(/^\s*\d+\.\s+/, "")))}</li>`);
        i++;
      }
      out.push(`<ol class="ai-md-list">${items.join("")}</ol>`);
      continue;
    }

    // Normal paragraph (collect consecutive plain lines)
    const pLines = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^#{1,3}\s+/.test(lines[i].trim()) &&
      !/^[-*+]\s+/.test(lines[i].trim()) &&
      !/^\d+\.\s+/.test(lines[i].trim()) &&
      !lines[i].trim().startsWith(">") &&
      !/^(?:-{3,}|\*{3,}|_{3,})$/.test(lines[i].trim())
    ) {
      pLines.push(_aiRenderInlineMd(esc(lines[i])));
      i++;
    }
    out.push(`<div class="ai-md-p">${pLines.join("<br>")}</div>`);
  }
  return out.join("");
}

function _aiLastUserPromptWantsCodeEdit(turnUsedWriteTool = false) {
  if (turnUsedWriteTool) return true;
  let lastUser = "";
  for (let i = _aiHistory.length - 1; i >= 0; i--) {
    if (_aiHistory[i]?.role === "user") {
      lastUser = String(_aiHistory[i].content || "");
      break;
    }
  }
  if (!lastUser) return false;
  // Strip auto-injected "[Target File: ...]" line so file/folder names never trigger edit mode
  const cleanMsg = lastUser.replace(/^\[Target File:[^\]]*\]\s*/i, "").trim();
  if (!cleanMsg) return false;
  const low = cleanMsg.toLowerCase();

  // 1. Spec-Kit explicit stages
  if (/\/speckit\.implement\b/.test(low)) return true;
  if (/\/speckit\.(constitution|specify|clarify|plan|tasks)\b/.test(low)) return false;

  // 2. Explicit EDIT / GENERATE intent (English & Vietnamese)
  const hasExplicitEdit =
    /\b(implement|write\s+(?:a|the|new)?\s*(?:code|class|method|function|test|unit\s*test)|create\s+(?:a|the|new)?\s*(?:file|class|method|function|test)|edit\s+(?:this|the)?\s*(?:file|code)|fix\s+(?:this|the)?\s*(?:bug|error|code)|refactor|generate\s+(?:code|test|class)|patch|modify\s+(?:code|file)|rewrite|gen\s*code)\b|(?:viết\s+code|viết\s+hàm|viết\s+test|tạo\s+file|tạo\s+class|sửa\s+code|sửa\s+file|chỉnh\s+code|thêm\s+hàm|thêm\s+method|cập\s+nhật\s+code|sinh\s+code)/i.test(cleanMsg);
  if (hasExplicitEdit) return true;

  // 3. Default to VIEW mode (read-only: search, grep_search, explain, trace, review, question)
  return false;
}

function aiRenderMarkdown(mdText, opts = {}) {
  const src = String(mdText || "").replace(/\r\n/g, "\n");
  if (!src) return "";
  const allowApplyForTurn = typeof opts.allowApply === "boolean"
    ? opts.allowApply
    : _aiLastUserPromptWantsCodeEdit();

  const parts = [];
  const fenceRe = /```([a-zA-Z0-9_+#.-]*)[ \t]*\n([\s\S]*?)(?:```|$)/g;
  let lastIdx = 0;
  let match;

  while ((match = fenceRe.exec(src)) !== null) {
    if (match.index > lastIdx) {
      parts.push(_aiRenderProseMd(src.slice(lastIdx, match.index)));
    }
    const rawLang = (match[1] || "").trim();
    const normLang = _aiNormCodeLang(rawLang);
    const rawCode = match[2].replace(/\n$/, "");
    const codeId = `cb_${++_aiCodeBlockSeq}`;
    _aiCodeBlockStore.set(codeId, { code: rawCode, lang: normLang });
    if (_aiCodeBlockStore.size > 200) {
      const firstKey = _aiCodeBlockStore.keys().next().value;
      if (firstKey) _aiCodeBlockStore.delete(firstKey);
    }

    let highlightedHtml;
    if (normLang === "diff" && typeof vscodeRenderColoredDiff === "function") {
      highlightedHtml = vscodeRenderColoredDiff(rawCode);
    } else if (typeof vscodeHighlightCode === "function") {
      highlightedHtml = vscodeHighlightCode(rawCode, normLang);
    } else {
      highlightedHtml = esc(rawCode);
    }

    const langLabel = (rawLang || normLang || "TEXT").toUpperCase();
    const rawLangLow = rawLang.toLowerCase();
    const normLangLow = String(normLang || "").toLowerCase();
    const nonApplyLangs = new Set([
      "", "diff", "text", "txt", "plaintext", "plain",
      "mermaid", "mmd", "plantuml", "puml", "dot", "graphviz",
      "markdown", "md", "rst", "restructuredtext",
      "bash", "sh", "shell", "zsh", "powershell", "ps1", "cmd", "bat", "console", "log", "output",
    ]);
    const looksLikeDiagram = /^\s*(?:sequenceDiagram|flowchart\b|graph\s+(?:TD|TB|LR|RL|BT)\b|classDiagram|stateDiagram|erDiagram|@startuml\b)/i.test(rawCode);
    const showApplyBtn = allowApplyForTurn && !nonApplyLangs.has(rawLangLow) && !nonApplyLangs.has(normLangLow) && !looksLikeDiagram;
    const applyBtn = showApplyBtn
      ? `<button type="button" class="btn btn-xs ai-code-btn-apply" data-code-id="${codeId}" data-lang="${esc(normLang)}" title="Chèn / áp dụng đoạn code này vào file đang mở trong Visual Code">⚡ Apply to Visual Code</button>`
      : "";

    parts.push(
      `<div class="ai-code-card" data-code-id="${codeId}">` +
      `<div class="ai-code-head">` +
      `<span class="ai-code-lang mono">${esc(langLabel)}</span>` +
      `<div class="ai-code-actions">` +
      `<button type="button" class="btn btn-xs ghost ai-code-btn-copy" data-code-id="${codeId}" title="Copy code">📋 Copy</button>` +
      applyBtn +
      `</div></div>` +
      `<pre class="ai-code-pre mono"><code>${highlightedHtml}</code></pre>` +
      `</div>`
    );
    lastIdx = fenceRe.lastIndex;
  }

  if (lastIdx < src.length) {
    parts.push(_aiRenderProseMd(src.slice(lastIdx)));
  }
  return parts.join("");
}

function _aiDetectCodeKindAndTarget(code) {
  const src = String(code || "");
  const firstLine = (src.split(/\r?\n/, 3).join("\n") || "");
  const fileHintMatch = firstLine.match(/(?:\/\/|#|\/\*)\s*(?:File|Path)\s*:\s*([^\s*]+)/i);
  const hintedFile = fileHintMatch ? fileHintMatch[1].split(/[\\/]/).pop() : "";
  const classMatch = src.match(/\b(?:public\s+|final\s+|abstract\s+)?class\s+([A-Za-z_][A-Za-z0-9_]*)/);
  const className = classMatch ? classMatch[1] : "";
  const isTestCode = (
    /@Test\b|org\.junit\b|org\.mockito\b|androidx\.test\b|\bTEST_F?\s*\(|\bunittest\.TestCase\b|\bimport\s+pytest\b|\bdef\s+test_[a-zA-Z0-9_]*\s*\(/.test(src) ||
    /Test(s)?$/.test(className) ||
    /(?:^test_|_test\.|Test(s)?\.)/i.test(hintedFile)
  );
  return { isTestCode, className, hintedFile };
}

function _aiIsTestFilePath(tab) {
  const name = String(tab?.name || "");
  const full = String(tab?.path || tab?.name || "").replace(/\\/g, "/");
  return (
    /(?:^test_|_test\.|Test(s)?\.|Spec\.)/i.test(name) ||
    /\/(?:tests?|androidTest|unitTests?|unittests?|gtest)\//i.test(full)
  );
}

async function aiApplyCodeToVscode(rawCode) {
  const code = String(rawCode ?? "");
  if (!code) return;
  const tab = typeof vscodeGetActiveTab === "function" ? vscodeGetActiveTab() : null;
  const ta = $("#vscode-textarea");
  if (!tab || !ta) {
    toast("Visual Code", "Hãy mở 1 file trong tab Visual Code trước rồi bấm Apply.", "info", 3200);
    if (typeof switchTab === "function") switchTab("vscode");
    return;
  }
  if (tab.readonly) {
    toast("Read-only File", `'${tab.name}' đang ở chế độ chỉ đọc.`, "err", 3000);
    return;
  }

  // Guard against pasting Unit Test code into Production source file (or vice versa / wrong class file)
  const info = _aiDetectCodeKindAndTarget(code);
  const tabIsTest = _aiIsTestFilePath(tab);
  const tabStem = String(tab.name || "").replace(/\.[^.]+$/, "");
  const warnings = [];
  if (info.isTestCode && !tabIsTest) {
    warnings.push(`• Đoạn code có vẻ là **Unit Test**${info.className ? ` (${info.className})` : ""}, nhưng tab đang mở là file **Source Code** ('${tab.name}').`);
  } else if (!info.isTestCode && info.className && tabIsTest) {
    warnings.push(`• Đoạn code là class **Source Code** (${info.className}), nhưng tab đang mở là file **Unit Test** ('${tab.name}').`);
  }
  if (info.hintedFile && info.hintedFile.toLowerCase() !== String(tab.name || "").toLowerCase()) {
    warnings.push(`• File đích gợi ý là '${info.hintedFile}', khác với tab đang mở '${tab.name}'.`);
  } else if (info.className && tabStem && info.className !== tabStem && code.split("\n").length > 8) {
    warnings.push(`• Tên class trong code là '${info.className}', khác với tên file đang mở '${tab.name}'.`);
  }

  if (warnings.length > 0) {
    const proceedMismatch = typeof confirmDialog === "function"
      ? await confirmDialog({
          title: "⚠️ Cảnh báo có thể Apply nhầm file!",
          message:
            `${warnings.join("\n")}\n\n` +
            `Hãy chuyển sang đúng tab trong Visual Code trước khi Apply. Bạn vẫn chắc chắn muốn chèn vào '${tab.name}'?`,
          confirmText: "Vẫn chèn vào file này",
          icon: "⚠️",
        })
      : false;
    if (!proceedMismatch) {
      if (typeof switchTab === "function") switchTab("vscode");
      return;
    }
  }

  const start = ta.selectionStart || 0;
  const end = ta.selectionEnd || 0;
  const hasSel = end > start;
  const fullVal = ta.value || "";

  if (!hasSel && fullVal.trim().length > 0 && warnings.length === 0) {
    const ok = typeof confirmDialog === "function"
      ? await confirmDialog({
          title: "⚡ Apply Code vào Visual Code",
          message: `Chèn đoạn code vào vị trí con trỏ hiện tại trong '${tab.name}'?\n(Mẹo: bôi đen 1 đoạn trong Visual Code trước để thay thế đúng đoạn đó.)`,
          confirmText: "⚡ Chèn vào Visual Code",
          icon: "⚡",
        })
      : true;
    if (!ok) return;
  }

  const nextVal = fullVal.slice(0, start) + code + fullVal.slice(end);
  tab.content = nextVal;
  ta.value = nextVal;
  ta.selectionStart = start;
  ta.selectionEnd = start + code.length;
  if (typeof vscodeSyncEditorRender === "function") vscodeSyncEditorRender();
  if (typeof vscodeRenderOpenTabs === "function") vscodeRenderOpenTabs();
  if (typeof vscodeUpdateButtonsAndStatus === "function") vscodeUpdateButtonsAndStatus();
  if (typeof vscodeScheduleDiagnostics === "function") vscodeScheduleDiagnostics(true);
  if (typeof switchTab === "function") switchTab("vscode");
  setTimeout(() => ta.focus(), 60);
  toast(
    "Đã Apply vào Visual Code ⚡",
    hasSel
      ? `Đã thay thế vùng chọn trong '${tab.name}' (bấm Ctrl+S để lưu).`
      : `Đã chèn code vào '${tab.name}' (bấm Ctrl+S để lưu).`,
    "ok",
    3200
  );
}

function aiBindChatCodeActions() {
  const log = $("#ai-chat-log");
  if (!log || log.dataset.boundCodeActions) return;
  log.dataset.boundCodeActions = "1";
  log.addEventListener("click", async (e) => {
    const copyBtn = e.target.closest(".ai-code-btn-copy");
    if (copyBtn) {
      const card = copyBtn.closest(".ai-code-card");
      const id = copyBtn.dataset.codeId || card?.dataset.codeId || "";
      const stored = _aiCodeBlockStore.get(id);
      const raw = stored ? stored.code : (card?.querySelector("pre code")?.textContent || "");
      if (typeof vscodeCopyText === "function") {
        await vscodeCopyText(raw, "Code");
      } else {
        try { await navigator.clipboard.writeText(raw); } catch { /* ignore */ }
      }
      const oldText = copyBtn.textContent;
      copyBtn.textContent = "✓ Copied";
      setTimeout(() => { copyBtn.textContent = oldText; }, 1400);
      return;
    }
    const applyBtn = e.target.closest(".ai-code-btn-apply");
    if (applyBtn) {
      const card = applyBtn.closest(".ai-code-card");
      const id = applyBtn.dataset.codeId || card?.dataset.codeId || "";
      const stored = _aiCodeBlockStore.get(id);
      const raw = stored ? stored.code : (card?.querySelector("pre code")?.textContent || "");
      aiApplyCodeToVscode(raw);
    }
  });
}

function restoreAIChatCache() {
  aiBindChatCodeActions();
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
  if (typeof updateAIContextMeter === "function") updateAIContextMeter();
}

const _aiPendingAospCallbacks = [];

function _aiFormatAospCallbackPrompt(job) {
  const ok = job.exit_code === 0 && job.status === "done";
  const display = ok
    ? `✅ [AOSP Callback] \`${job.command}\` xong (exit 0 · ${job.elapsed_s || 0}s)`
    : `❌ [AOSP Callback] \`${job.command}\` lỗi (exit ${job.exit_code} · ${job.elapsed_s || 0}s) — xem full log ở Tab AOSP`;
  const parts = [
    `[AOSP Job Callback] job_id=${job.job_id} | command="${job.command}" | status=${job.status} | exit_code=${job.exit_code} | elapsed=${job.elapsed_s || 0}s`,
  ];
  if (job.callback_note) {
    parts.push(`Callback note: ${job.callback_note}`);
  }
  if (!ok) {
    const errs = Array.isArray(job.error_lines) ? job.error_lines.slice(-15) : [];
    if (errs.length > 0) {
      parts.push(`\n--- Error Lines (${errs.length}) ---\n${errs.join("\n")}`);
    } else {
      const tail = Array.isArray(job.tail_lines) ? job.tail_lines.slice(-20) : [];
      if (tail.length > 0) parts.push(`\n--- Tail Log (${tail.length} lines) ---\n${tail.join("\n")}`);
    }
    parts.push("\nJob bị lỗi. Hãy tóm tắt ngắn gọn nguyên nhân và đề xuất hướng sửa (gọi read_aosp_job_log nếu cần thêm chi tiết).");
  } else {
    parts.push("\nJob thành công (exit 0). Hãy báo kết quả ngắn gọn 1–2 câu.");
  }
  return { display, prompt: parts.join("\n") };
}

function _aiFormatLogcatCallbackPrompt(w) {
  const display = `🎯 [Logcat Callback] khớp \`${w.pattern}\` — đang phân tích…`;
  const parts = [
    `[Logcat Watch Callback] watch_id=${w.watch_id} | pattern="${w.pattern}" | device=${w.device || "(default)"}`,
  ];
  if (w.note) parts.push(`Watch note: ${w.note}`);
  if (w.matched_line) parts.push(`\n--- Matched Line ---\n${w.matched_line}`);
  const ctx = Array.isArray(w.context_lines) ? w.context_lines.slice(-25) : [];
  if (ctx.length > 0) {
    parts.push(`\n--- Surrounding Logcat Context (${ctx.length} lines) ---\n${ctx.join("\n")}`);
  }
  parts.push("\nHãy phân tích ngắn gọn sự kiện Logcat vừa bắt được.");
  return { display, prompt: parts.join("\n") };
}

function _aiDispatchNextAospCallback() {
  if (_aiBusy || _aiPendingAospCallbacks.length === 0) return;
  const item = _aiPendingAospCallbacks.shift();
  const formatted = item._kind === "logcat"
    ? _aiFormatLogcatCallbackPrompt(item)
    : _aiFormatAospCallbackPrompt(item);
  aiSend({ displayText: formatted.display, promptText: formatted.prompt });
}

window.aiHandleAospJobCallback = function (job) {
  if (!job || !job.job_id) return;
  const item = { ...job, _kind: "aosp_job" };
  if (_aiBusy) {
    _aiPendingAospCallbacks.push(item);
    toast(
      "📬 AOSP Callback Queued",
      `'${job.command}' đã xong (exit ${job.exit_code}) — AI Agent sẽ tự kiểm tra log ngay khi xong lượt hiện tại.`,
      "info",
      4500
    );
    return;
  }
  _aiPendingAospCallbacks.push(item);
  _aiDispatchNextAospCallback();
};

window.aiHandleLogcatWatchCallback = function (payload) {
  if (!payload || !payload.watch_id) return;
  const item = { ...payload, _kind: "logcat" };
  if (_aiBusy) {
    _aiPendingAospCallbacks.push(item);
    toast(
      "📬 Logcat Callback Queued",
      `Bắt được '${payload.pattern}' — AI Agent sẽ phân tích ngay khi xong lượt hiện tại.`,
      "info",
      4500
    );
    return;
  }
  _aiPendingAospCallbacks.push(item);
  _aiDispatchNextAospCallback();
};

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
  if (!busy && _aiPendingAospCallbacks.length > 0) {
    setTimeout(_aiDispatchNextAospCallback, 250);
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

function aiColorizeLogHtml(rawText) {
  const txt = String(rawText || "");
  if (!txt) return "";
  return txt.split("\n").map((line) => {
    const safe = esc(line);
    const hasExitZero = /\[exit_code:\s*0\]/i.test(line);
    const hasExitNonZero = /\[exit_code:\s*[1-9]\d*\]/i.test(line);
    if (
      hasExitNonZero ||
      /(?:\[ERROR\]|\[TIMEOUT\]|\[BLOCKED\]|\bERROR\b|\bFAILED\b|\bFATAL\b|\bException\b|Traceback \(most recent|AssertionError|NullPointerException|Compilation failed|✗|❌)/i.test(line) &&
      !/\b0\s+errors?\b/i.test(line)
    ) {
      return `<span style="color:#f85149;font-weight:600;">${safe}</span>`;
    }
    if (/(?:\[WARN(?:ING)?\]|\[NOTE\]|\bWARNING\b|\bWARN\b|⚠)/i.test(line)) {
      return `<span style="color:#e3b341;">${safe}</span>`;
    }
    if (hasExitZero || /(?:\[SUCCESS\]|\[OK\]|\bPASSED\b|\bBUILD SUCCESSFUL\b|✓|✅)/i.test(line)) {
      return `<span style="color:#3fb950;">${safe}</span>`;
    }
    if (/^\s*(?:\[INFO\]|\[cwd:|\$\s+)/i.test(line)) {
      return `<span style="color:#58a6ff;">${safe}</span>`;
    }
    return safe;
  }).join("\n");
}

function aiAppendToolTrace(tool, args, output, persist = true) {
  const log = $("#ai-chat-log");
  if (!log) return;
  const div = document.createElement("div");
  div.className = "ai-msg ai-msg-tool";
  const argStr = Object.entries(args || {}).map(([k, v]) => `${k}=${v}`).join(" ");
  const outClipped = String(output || "").slice(0, 1200);
  div.innerHTML =
    `<div class="ai-tool-head">🔧 <b>${esc(tool)}</b> <span class="mono">${esc(argStr)}</span></div>` +
    `<pre class="ai-tool-out">${outClipped ? aiColorizeLogHtml(outClipped) : "(no output)"}</pre>`;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
  if (persist) {
    _aiChatLog.push({ type: "tool", tool, args, output: outClipped });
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

function aiExtractChoiceOptions(rawText) {
  const cleaned = String(rawText || "").replace(/```[\s\S]*?```/g, "");
  const lines = cleaned.split(/\r?\n/);
  const optRe = /^\s*(?:[-*•]\s+)?(?:\*{1,2})?(?:\(([A-E])\)|([A-E])[.)])(?:\*{1,2})?[:\s-]+(.+)$/;
  let current = [];
  let best = [];

  for (const line of lines) {
    const m = line.match(optRe);
    if (!m) continue;
    const letter = (m[1] || m[2] || "").toUpperCase();
    let text = String(m[3] || "").trim();
    text = text.replace(/^\*{1,2}(.+?)\*{1,2}$/, "$1").replace(/\*\*/g, "").trim();
    if (!text) continue;

    if (letter === "A") {
      if (current.length >= 2) best = current;
      current = [{ letter, text }];
    } else if (current.length > 0) {
      const expected = String.fromCharCode(65 + current.length);
      if (letter === expected && current.length < 5) {
        current.push({ letter, text });
      }
    }
  }
  if (current.length >= 2) best = current;
  if (best.length < 2) return [];

  return best.map((opt) => ({
    letter: opt.letter,
    text: opt.text,
    isRecommended: /\b(recommended|khuyên dùng|khuyến nghị|mặc định|default)\b/i.test(opt.text),
    isOther: /(?:^|[\s(—–-])(other|khác|custom|tự nhập|mô tả khác)\b/i.test(opt.text),
  }));
}

function aiDisablePreviousChoiceBars() {
  const log = $("#ai-chat-log");
  if (!log) return;
  log.querySelectorAll(".ai-choice-bar:not(.is-locked)").forEach((bar) => {
    bar.classList.add("is-locked");
    bar.querySelectorAll("button, input").forEach((el) => { el.disabled = true; });
  });
}

function aiAttachChoiceButtons(bubble, rawText) {
  if (!bubble) return;
  const options = aiExtractChoiceOptions(rawText);
  if (options.length < 2) return;

  const bar = document.createElement("div");
  bar.className = "ai-choice-bar";

  const head = document.createElement("div");
  head.className = "ai-choice-head";
  head.textContent = "⚡ Chọn nhanh câu trả lời (click để gửi ngay):";
  bar.appendChild(head);

  const list = document.createElement("div");
  list.className = "ai-choice-list";

  const customRow = document.createElement("div");
  customRow.className = "ai-choice-custom hidden";
  customRow.innerHTML =
    `<input type="text" class="ai-choice-custom-input" placeholder="Nhập câu trả lời cụ thể của bạn rồi nhấn Enter…" />` +
    `<button type="button" class="btn btn-xs btn-primary ai-choice-custom-send">Gửi</button>`;

  let selectedOtherLetter = "";

  const lockAndSubmit = (answerText, clickedBtn) => {
    if (_aiBusy) return;
    bar.classList.add("is-locked");
    bar.querySelectorAll("button, input").forEach((el) => { el.disabled = true; });
    if (clickedBtn) clickedBtn.classList.add("is-selected");
    const input = $("#ai-input");
    if (input) {
      input.value = answerText;
      aiSend();
    }
  };

  const openCustomInput = (letter, btnEl) => {
    selectedOtherLetter = letter || "";
    customRow.classList.remove("hidden");
    const cInp = customRow.querySelector(".ai-choice-custom-input");
    if (cInp) {
      cInp.disabled = false;
      cInp.focus();
    }
    const cBtn = customRow.querySelector(".ai-choice-custom-send");
    if (cBtn) {
      cBtn.disabled = false;
      cBtn._sourceBtn = btnEl;
    }
  };

  options.forEach((opt) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ai-choice-btn" + (opt.isRecommended ? " is-recommended" : "");
    btn.innerHTML =
      `<span class="ai-choice-key">${esc(opt.letter)}</span>` +
      `<span class="ai-choice-label">${esc(opt.text)}</span>` +
      (opt.isRecommended ? `<span class="ai-choice-rec">Recommended</span>` : "");

    btn.addEventListener("click", () => {
      if (bar.classList.contains("is-locked") || _aiBusy) return;
      if (opt.isOther) {
        openCustomInput(opt.letter, btn);
      } else {
        const shortText = opt.text.length > 160 ? opt.text.slice(0, 157) + "…" : opt.text;
        lockAndSubmit(`(${opt.letter}) ${shortText}`, btn);
      }
    });
    list.appendChild(btn);
  });

  if (!options.some((o) => o.isOther)) {
    const otherBtn = document.createElement("button");
    otherBtn.type = "button";
    otherBtn.className = "ai-choice-btn ai-choice-other";
    otherBtn.innerHTML =
      `<span class="ai-choice-key">✎</span>` +
      `<span class="ai-choice-label">Khác (tự nhập câu trả lời…)</span>`;
    otherBtn.addEventListener("click", () => {
      if (bar.classList.contains("is-locked") || _aiBusy) return;
      openCustomInput("", otherBtn);
    });
    list.appendChild(otherBtn);
  }

  const submitCustom = () => {
    const cInp = customRow.querySelector(".ai-choice-custom-input");
    const cBtn = customRow.querySelector(".ai-choice-custom-send");
    const val = (cInp?.value || "").trim();
    if (!val) {
      cInp?.focus();
      return;
    }
    const payload = selectedOtherLetter ? `(${selectedOtherLetter}) ${val}` : val;
    lockAndSubmit(payload, cBtn?._sourceBtn || null);
  };

  customRow.querySelector(".ai-choice-custom-send")?.addEventListener("click", submitCustom);
  customRow.querySelector(".ai-choice-custom-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      submitCustom();
    }
  });

  bar.appendChild(list);
  bar.appendChild(customRow);
  bubble.appendChild(bar);
}

async function aiSend(override = null) {
  if (_aiBusy) return;
  const input = $("#ai-input");
  const hasOverride = Boolean(override && typeof override === "object" && override.promptText);
  const msg = hasOverride ? String(override.displayText || override.promptText).trim() : (input?.value || "").trim();
  const promptBody = hasOverride ? String(override.promptText).trim() : msg;
  if (!msg) return;
  if (!hasOverride && input) {
    input.value = "";
    try { localStorage.removeItem(AI_INPUT_DRAFT_KEY); } catch { /* ignore */ }
  }
  aiDisablePreviousChoiceBars();

  const targetInput = $("#ai-target-file");
  const targetFile = (targetInput?.value || "").trim();
  let fullMsg = promptBody;
  if (!hasOverride && targetFile && !msg.includes(targetFile)) {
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

    let liveToolCard = null;
    const clearLiveToolCard = () => {
      if (liveToolCard) {
        liveToolCard.remove();
        liveToolCard = null;
      }
    };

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
        clearLiveToolCard();
        const argHint = evt.args?.cmd || evt.args?.path || evt.args?.change_id || evt.args?.query || evt.args?.command || "";
        const hintStr = argHint ? ` (${String(argHint).slice(0, 48)})` : "";
        liveStatus?.update(`🔧 Running ${evt.tool}${hintStr}…`);
      } else if (evt.type === "tool_log" && evt.chunk) {
        if (log) {
          if (!liveToolCard) {
            liveToolCard = document.createElement("div");
            liveToolCard.className = "ai-msg ai-msg-tool";
            liveToolCard.innerHTML =
              `<div class="ai-tool-head">🔧 <b>${esc(evt.tool || "run_tel")}</b> <span class="meta" style="font-size:10.5px;">live output…</span></div>` +
              `<pre class="ai-tool-out ai-live-tool-out" style="max-height:260px;overflow:auto;white-space:pre-wrap;"></pre>`;
            if (liveStatus?.el && liveStatus.el.parentNode === log) log.insertBefore(liveToolCard, liveStatus.el);
            else log.appendChild(liveToolCard);
          }
          const pre = liveToolCard.querySelector(".ai-live-tool-out");
          if (pre) {
            const nextTxt = (pre._rawLog || "") + String(evt.chunk);
            const clipped = nextTxt.length > 14000 ? nextTxt.slice(-14000) : nextTxt;
            pre._rawLog = clipped;
            pre.innerHTML = aiColorizeLogHtml(clipped);
            pre.scrollTop = pre.scrollHeight;
          }
          log.scrollTop = log.scrollHeight;
        }
      } else if (evt.type === "tool_done") {
        clearLiveToolCard();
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
          bubble.innerHTML = aiRenderMarkdown(streamedAnswer);
          if (log) log.scrollTop = log.scrollHeight;
        }
      } else if (evt.type === "done") {
        gotDone = true;
        const finalAnswer = evt.answer || streamedAnswer || "(no answer)";
        const finalHtml = aiRenderMarkdown(finalAnswer);
        const hasPendingApprovals = Array.isArray(evt.pending_approvals) && evt.pending_approvals.length > 0;
        const bubble = ensureStreamBubble();
        if (bubble) {
          bubble.innerHTML = finalHtml;
          // Do not render clickable (A)/(B) chat buttons when real Approve & Write cards are pending
          // (prevents clicking "(A) Approve" as a chat message instead of the Approve & Write card).
          if (!hasPendingApprovals) {
            aiAttachChoiceButtons(bubble, finalAnswer);
          }
          if (log) log.scrollTop = log.scrollHeight;
        }
        _aiChatLog.push({ type: "msg", role: "assistant", html: finalHtml });
        _aiHistory.push({ role: "assistant", content: finalAnswer });
        (evt.pending_approvals || []).forEach(aiAppendApprovalCard);
        saveAIChatCache();
        loadAITokenUsage();
        if (typeof updateAIContextMeter === "function") {
          const lastPt = Number(evt.usage?.last_prompt_tokens || evt.usage?.prompt_tokens || 0);
          const ctxWin = Number(evt.usage?.context_window || 0) || null;
          const turnCost = Number(evt.usage?.cost_usd || 0);
          const turnPt = Number(evt.usage?.prompt_tokens || 0);
          const turnCached = Number(evt.usage?.cached_tokens || 0);
          if (turnCost > 0) _aiSessionCostUsd += turnCost;
          if (turnPt > 0) _aiSessionPromptTokens += turnPt;
          if (turnCached > 0) _aiSessionCachedTokens += turnCached;
          updateAIContextMeter(lastPt > 0 ? lastPt : null, ctxWin);
        }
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
      const finalHtml = aiRenderMarkdown(streamedAnswer);
      const bubble = ensureStreamBubble();
      if (bubble) {
        bubble.innerHTML = finalHtml;
        aiAttachChoiceButtons(bubble, streamedAnswer);
        if (log) log.scrollTop = log.scrollHeight;
      }
      _aiChatLog.push({ type: "msg", role: "assistant", html: finalHtml });
      _aiHistory.push({ role: "assistant", content: streamedAnswer });
      saveAIChatCache();
    }
  } catch (err) {
    if (err && err.name === "AbortError") {
      if (streamedAnswer) {
        const partialHtml = aiRenderMarkdown(streamedAnswer) + `<div class="meta" style="margin-top:6px;font-size:11px;color:#e3b341;">⏹ Đã dừng theo yêu cầu.</div>`;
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

