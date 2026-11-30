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
/* ==============================================================================
   Telua Web - Visual Code Tab (AOSP Folder Explorer + Syntax-Highlighted Editor)
   ============================================================================== */
"use strict";

const vscodeState = {
  initialized: false,
  roots: [],
  activeRoot: "",
  selectedDir: "",             // currently selected folder rel path ("" = root)
  ctxDir: "",                  // folder target for right-click context menu
  expandedDirs: new Set(),     // rel paths of expanded folders
  dirCache: new Map(),         // rel path -> items[]
  openTabs: [],                // [{ key, root, path, name, lang, content, savedContent, readonly, size }]
  activeTabKey: null,
  fontSize: 13,
  searchTimer: null,
  searchQuery: "",
  searchResults: [],
};

const VSCODE_LANG_LABELS = {
  java: "Java",
  kotlin: "Kotlin",
  python: "Python",
  cpp: "C / C++",
  javascript: "JavaScript",
  xml: "XML / HTML",
  json: "JSON",
  bash: "Shell / Bash",
  bp: "Android.bp",
  makefile: "Makefile",
  css: "CSS",
  yaml: "YAML",
  markdown: "Markdown",
  plaintext: "Plain Text",
};

function vscodeFileIcon(lang, isDir, isOpen) {
  if (isDir) return isOpen ? "📂" : "📁";
  switch (lang) {
    case "java": return "☕";
    case "kotlin": return "🟣";
    case "python": return "🐍";
    case "cpp": return "⚙️";
    case "xml": return "🏷️";
    case "json": return "{}";
    case "bash": return "💲";
    case "bp":
    case "makefile": return "🔧";
    case "javascript": return "📜";
    case "css": return "🎨";
    case "markdown": return "📝";
    default: return "📄";
  }
}

function vscodeEscapeHtml(s) {
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/* ---------------- Single-Pass Safe Syntax Highlighter ---------------- */
const VSCODE_KEYWORDS = {
  java: new Set([
    "abstract","assert","boolean","break","byte","case","catch","char","class","const","continue",
    "default","do","double","else","enum","extends","final","finally","float","for","goto","if",
    "implements","import","instanceof","int","interface","long","native","new","package","private",
    "protected","public","return","short","static","strictfp","super","switch","synchronized","this",
    "throw","throws","transient","try","void","volatile","while","true","false","null","var","record"
  ]),
  kotlin: new Set([
    "package","import","class","interface","object","fun","val","var","if","else","when","for","while",
    "do","return","break","continue","try","catch","finally","throw","in","is","as","override","open",
    "private","protected","public","internal","companion","data","sealed","enum","suspend","lateinit",
    "null","true","false","this","super","by","get","set","init","constructor"
  ]),
  python: new Set([
    "False","None","True","and","as","assert","async","await","break","class","continue","def","del",
    "elif","else","except","finally","for","from","global","if","import","in","is","lambda","nonlocal",
    "not","or","pass","raise","return","try","while","with","yield","self","cls"
  ]),
  cpp: new Set([
    "alignas","auto","bool","break","case","catch","char","class","const","constexpr","continue",
    "default","delete","do","double","else","enum","explicit","extern","false","float","for","friend",
    "goto","if","inline","int","long","mutable","namespace","new","noexcept","nullptr","operator",
    "private","protected","public","return","short","signed","sizeof","static","struct","switch",
    "template","this","throw","true","try","typedef","typename","union","unsigned","using","virtual",
    "void","volatile","while","#include","#define","#ifdef","#ifndef","#endif","#pragma","#if","#else"
  ]),
  javascript: new Set([
    "async","await","break","case","catch","class","const","continue","debugger","default","delete",
    "do","else","export","extends","false","finally","for","function","if","import","in","instanceof",
    "let","new","null","of","return","static","super","switch","this","throw","true","try","typeof",
    "undefined","var","void","while","yield"
  ]),
  bash: new Set([
    "if","then","else","elif","fi","for","in","do","done","while","until","case","esac","function",
    "local","export","readonly","return","exit","break","continue","echo","printf","source","eval",
    "set","unset","shift","true","false"
  ]),
  bp: new Set([
    "true","false","android_app","android_library","java_library","cc_library","cc_binary","prebuilt_etc",
    "filegroup","genrule","name","srcs","deps","static_libs","libs","sdk_version","platform_apis",
    "privileged","certificate","manifest","resource_dirs","overrides","required","defaults"
  ]),
  makefile: new Set([
    "include","ifeq","ifneq","ifdef","ifndef","else","endif","define","endef","export","override",
    "LOCAL_PATH","LOCAL_MODULE","LOCAL_SRC_FILES","LOCAL_PACKAGE_NAME","CLEAR_VARS","BUILD_PACKAGE"
  ]),
};

function vscodeHighlightCode(code, lang) {
  const src = String(code || "");
  if (!src) return "";
  if (lang === "plaintext" || src.length > 350000) {
    return vscodeEscapeHtml(src);
  }

  if (lang === "xml") {
    return src.replace(
      /(<!--[\s\S]*?-->)|(<\/?[A-Za-z0-9_.:-]+)|(\s[A-Za-z0-9_.:-]+)(?==)|("[^"]*"|'[^']*')|(\/?>)/g,
      (m, cmt, tag, attr, str, close) => {
        if (cmt) return `<span class="tok-cmt">${vscodeEscapeHtml(cmt)}</span>`;
        if (tag) return `<span class="tok-tag">${vscodeEscapeHtml(tag)}</span>`;
        if (attr) return `<span class="tok-attr">${vscodeEscapeHtml(attr)}</span>`;
        if (str) return `<span class="tok-str">${vscodeEscapeHtml(str)}</span>`;
        if (close) return `<span class="tok-tag">${vscodeEscapeHtml(close)}</span>`;
        return vscodeEscapeHtml(m);
      }
    );
  }

  if (lang === "json") {
    return src.replace(
      /("(?:\\.|[^"\\])*")\s*:|("(?:\\.|[^"\\])*")|\b(true|false|null)\b|(-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)/g,
      (m, key, str, kw, num) => {
        if (key) return `<span class="tok-key">${vscodeEscapeHtml(key)}</span>:`;
        if (str) return `<span class="tok-str">${vscodeEscapeHtml(str)}</span>`;
        if (kw) return `<span class="tok-kw">${kw}</span>`;
        if (num) return `<span class="tok-num">${num}</span>`;
        return vscodeEscapeHtml(m);
      }
    );
  }

  if (lang === "css") {
    return src.replace(
      /(\/\*[\s\S]*?\*\/)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|([.#][A-Za-z_-][A-Za-z0-9_-]*)|([a-z-]+)(?=\s*:)|(#(?:[0-9a-fA-F]{3,8})\b|\b\d+(?:\.\d+)?(?:px|em|rem|%|vh|vw|s|ms)?\b)/g,
      (m, cmt, str, sel, prop, num) => {
        if (cmt) return `<span class="tok-cmt">${vscodeEscapeHtml(cmt)}</span>`;
        if (str) return `<span class="tok-str">${vscodeEscapeHtml(str)}</span>`;
        if (sel) return `<span class="tok-ty">${vscodeEscapeHtml(sel)}</span>`;
        if (prop) return `<span class="tok-attr">${vscodeEscapeHtml(prop)}</span>`;
        if (num) return `<span class="tok-num">${vscodeEscapeHtml(num)}</span>`;
        return vscodeEscapeHtml(m);
      }
    );
  }

  const kwSet = VSCODE_KEYWORDS[lang] || VSCODE_KEYWORDS.java;
  const isHashComment = (lang === "python" || lang === "bash" || lang === "makefile" || lang === "yaml");

  const re = isHashComment
    ? /(#[^\n]*)|("""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|(@[A-Za-z_]\w*)|(\$\{?[A-Za-z_]\w*\}?)|(\b\d+(?:\.\d+)?\b)|(\b[A-Za-z_]\w*\b)/g
    : /(\/\/[^\n]*|\/\*[\s\S]*?\*\/)|("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|(@[A-Za-z_]\w*|#[a-zA-Z_]\w*)|(\b0x[0-9a-fA-F]+\b|\b\d+(?:\.\d+)?[fFdDlL]?\b)|(\b[A-Za-z_]\w*\b)/g;

  return src.replace(re, (m, cmt, str, ann, numOrVar, ident, extraIdent) => {
    if (cmt) return `<span class="tok-cmt">${vscodeEscapeHtml(cmt)}</span>`;
    if (str) return `<span class="tok-str">${vscodeEscapeHtml(str)}</span>`;
    if (ann) {
      if (kwSet.has(ann)) return `<span class="tok-kw">${vscodeEscapeHtml(ann)}</span>`;
      return `<span class="tok-ann">${vscodeEscapeHtml(ann)}</span>`;
    }
    if (isHashComment) {
      // groups: cmt, str, ann, $var, num, ident
      if (numOrVar) return `<span class="tok-attr">${vscodeEscapeHtml(numOrVar)}</span>`;
      if (ident) return `<span class="tok-num">${vscodeEscapeHtml(ident)}</span>`;
      if (extraIdent) {
        if (kwSet.has(extraIdent)) return `<span class="tok-kw">${vscodeEscapeHtml(extraIdent)}</span>`;
        if (/^[A-Z][A-Za-z0-9_]*$/.test(extraIdent)) return `<span class="tok-ty">${vscodeEscapeHtml(extraIdent)}</span>`;
        return vscodeEscapeHtml(extraIdent);
      }
      return vscodeEscapeHtml(m);
    }
    if (numOrVar) return `<span class="tok-num">${vscodeEscapeHtml(numOrVar)}</span>`;
    if (ident) {
      if (kwSet.has(ident)) return `<span class="tok-kw">${vscodeEscapeHtml(ident)}</span>`;
      if (/^[A-Z][A-Za-z0-9_]*$/.test(ident)) return `<span class="tok-ty">${vscodeEscapeHtml(ident)}</span>`;
      return vscodeEscapeHtml(ident);
    }
    return vscodeEscapeHtml(m);
  });
}

/* ---------------- Tab Initialization & Wiring ---------------- */
async function initVscodeTab() {
  if (!vscodeState.initialized) {
    vscodeState.initialized = true;
    vscodeWireEvents();
    await vscodeLoadInfo();
  }
}

function vscodeWireEvents() {
  $("#vscode-root-select")?.addEventListener("change", async (e) => {
    vscodeState.activeRoot = e.target.value;
    vscodeState.expandedDirs.clear();
    vscodeState.dirCache.clear();
    vscodeState.searchQuery = "";
    const sEl = $("#vscode-search");
    if (sEl) sEl.value = "";
    vscodeUpdateRootPathLabel();
    await vscodeLoadDir("");
  });

  $("#btn-vscode-refresh")?.addEventListener("click", async () => {
    vscodeState.dirCache.clear();
    await vscodeLoadInfo(vscodeState.activeRoot);
    toast("Visual Code", "Đã tải lại cấu trúc thư mục.", "info", 1800);
  });

  $("#btn-vscode-collapse-all")?.addEventListener("click", () => {
    vscodeState.expandedDirs.clear();
    vscodeState.selectedDir = "";
    vscodeRenderTree();
  });

  $("#btn-vscode-new-file")?.addEventListener("click", () => {
    vscodePromptCreate(vscodeState.selectedDir, false);
  });

  $("#btn-vscode-new-folder")?.addEventListener("click", () => {
    vscodePromptCreate(vscodeState.selectedDir, true);
  });

  // Right-click context menu on Explorer empty space
  $("#vscode-tree")?.addEventListener("contextmenu", (e) => {
    if (e.target.closest(".vscode-tree-row")) return;
    e.preventDefault();
    vscodeShowContextMenu(e.clientX, e.clientY, "");
  });

  $("#btn-vscode-ctx-new-file")?.addEventListener("click", () => {
    vscodeHideContextMenu();
    vscodePromptCreate(vscodeState.ctxDir, false);
  });

  $("#btn-vscode-ctx-new-folder")?.addEventListener("click", () => {
    vscodeHideContextMenu();
    vscodePromptCreate(vscodeState.ctxDir, true);
  });

  $("#btn-vscode-ctx-refresh")?.addEventListener("click", async () => {
    const dir = vscodeState.ctxDir || "";
    vscodeHideContextMenu();
    vscodeState.dirCache.delete(dir);
    await vscodeLoadDir(dir);
  });

  document.addEventListener("click", (e) => {
    if (!e.target.closest("#vscode-ctx-menu")) vscodeHideContextMenu();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") vscodeHideContextMenu();
  });

  $("#vscode-search")?.addEventListener("input", (e) => {
    const q = (e.target.value || "").trim();
    vscodeState.searchQuery = q;
    if (vscodeState.searchTimer) clearTimeout(vscodeState.searchTimer);
    if (!q) {
      vscodeState.searchResults = [];
      vscodeRenderTree();
      return;
    }
    vscodeState.searchTimer = setTimeout(() => vscodeRunSearch(q), 250);
  });

  $("#btn-vscode-save")?.addEventListener("click", () => vscodeSaveActiveFile());
  $("#btn-vscode-reload")?.addEventListener("click", () => vscodeReloadActiveFile());

  $("#btn-vscode-font-inc")?.addEventListener("click", () => vscodeSetFontSize(vscodeState.fontSize + 1));
  $("#btn-vscode-font-dec")?.addEventListener("click", () => vscodeSetFontSize(vscodeState.fontSize - 1));

  const ta = $("#vscode-textarea");
  const hi = $("#vscode-highlight");
  const gutter = $("#vscode-gutter");

  ta?.addEventListener("input", () => {
    const tab = vscodeGetActiveTab();
    if (!tab) return;
    tab.content = ta.value;
    vscodeSyncEditorRender();
    vscodeRenderOpenTabs();
    vscodeUpdateButtonsAndStatus();
  });

  ta?.addEventListener("scroll", () => {
    if (hi) {
      hi.scrollTop = ta.scrollTop;
      hi.scrollLeft = ta.scrollLeft;
    }
    if (gutter) {
      gutter.scrollTop = ta.scrollTop;
    }
  });

  ta?.addEventListener("keyup", () => vscodeUpdateCursorPos());
  ta?.addEventListener("click", () => vscodeUpdateCursorPos());

  ta?.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      vscodeSaveActiveFile();
      return;
    }
    if (e.key === "Tab") {
      e.preventDefault();
      const start = ta.selectionStart;
      const end = ta.selectionEnd;
      const val = ta.value;
      ta.value = val.substring(0, start) + "    " + val.substring(end);
      ta.selectionStart = ta.selectionEnd = start + 4;
      ta.dispatchEvent(new Event("input"));
    }
  });
}

function vscodeSetFontSize(sz) {
  const clamped = Math.max(10, Math.min(22, sz));
  vscodeState.fontSize = clamped;
  const wrap = $("#vscode-editor-wrap");
  if (wrap) {
    wrap.style.setProperty("--vscode-font-size", `${clamped}px`);
    wrap.style.setProperty("--vscode-line-height", `${Math.round(clamped * 1.54)}px`);
  }
}

/* ---------------- Explorer API & Tree Rendering ---------------- */
async function vscodeLoadInfo(keepRoot = "") {
  try {
    const data = await api("/api/code/info");
    vscodeState.roots = data.roots || [];
    const sel = $("#vscode-root-select");
    if (sel) {
      sel.innerHTML = vscodeState.roots.map((r) => {
        const badge = r.exists ? "" : " [không tồn tại]";
        return `<option value="${r.id}">${vscodeEscapeHtml(r.label + badge)}</option>`;
      }).join("");
    }
    const targetRoot = (keepRoot && vscodeState.roots.some((r) => r.id === keepRoot))
      ? keepRoot
      : (data.default_root || vscodeState.roots[0]?.id || "toolkit");
    vscodeState.activeRoot = targetRoot;
    if (sel) sel.value = targetRoot;
    vscodeUpdateRootPathLabel();
    await vscodeLoadDir("");
  } catch (err) {
    const treeEl = $("#vscode-tree");
    if (treeEl) treeEl.innerHTML = `<div class="meta" style="padding:12px;color:#f87171;">Lỗi tải workspace: ${vscodeEscapeHtml(err.message)}</div>`;
  }
}

function vscodeUpdateRootPathLabel() {
  const r = vscodeState.roots.find((x) => x.id === vscodeState.activeRoot);
  const el = $("#vscode-root-path");
  if (el) {
    el.textContent = r ? r.path : "";
    el.title = r ? r.path : "";
  }
}

async function vscodeLoadDir(relPath) {
  const treeEl = $("#vscode-tree");
  try {
    const qs = new URLSearchParams({ root: vscodeState.activeRoot, path: relPath || "" });
    const data = await api(`/api/code/tree?${qs.toString()}`);
    vscodeState.dirCache.set(relPath || "", data.items || []);
    vscodeRenderTree();
  } catch (err) {
    if (!relPath && treeEl) {
      treeEl.innerHTML = `<div class="meta" style="padding:12px;color:#fbbf24;">⚠️ ${vscodeEscapeHtml(err.message)}<br><br>Hãy chọn root khác ở menu phía trên (ví dụ: <b>Telua Toolkit</b> hoặc kiểm tra đường dẫn AOSP trong tab AOSP).</div>`;
    } else {
      toast("Explorer Error", err.message, "err", 3500);
    }
  }
}

async function vscodeRunSearch(q) {
  const treeEl = $("#vscode-tree");
  if (treeEl) treeEl.innerHTML = `<div class="meta" style="padding:12px;">🔍 Đang tìm "${vscodeEscapeHtml(q)}"…</div>`;
  try {
    const qs = new URLSearchParams({ root: vscodeState.activeRoot, q });
    const data = await api(`/api/code/tree?${qs.toString()}`);
    vscodeState.searchResults = data.items || [];
    vscodeRenderTree();
  } catch (err) {
    if (treeEl) treeEl.innerHTML = `<div class="meta" style="padding:12px;color:#f87171;">${vscodeEscapeHtml(err.message)}</div>`;
  }
}

function vscodeRenderTree() {
  const treeEl = $("#vscode-tree");
  if (!treeEl) return;

  const activeTab = vscodeGetActiveTab();

  if (vscodeState.searchQuery) {
    const res = vscodeState.searchResults || [];
    if (!res.length) {
      treeEl.innerHTML = `<div class="meta" style="padding:12px;">Không tìm thấy file khớp "${vscodeEscapeHtml(vscodeState.searchQuery)}".</div>`;
      return;
    }
    treeEl.innerHTML = res.map((it) => {
      const isActive = activeTab && activeTab.root === vscodeState.activeRoot && activeTab.path === it.path;
      const dirPart = it.path.includes("/") ? it.path.slice(0, it.path.lastIndexOf("/")) : "";
      return `
        <div class="vscode-tree-row${isActive ? " active" : ""}" data-path="${vscodeEscapeHtml(it.path)}" data-isdir="0" title="${vscodeEscapeHtml(it.path)}">
          <span class="vscode-tree-icon">${vscodeFileIcon(it.lang, false, false)}</span>
          <span class="vscode-tree-name">${vscodeEscapeHtml(it.name)}</span>
          <span class="vscode-tree-subpath">${vscodeEscapeHtml(dirPart)}</span>
        </div>
      `;
    }).join("");
    vscodeWireTreeRows(treeEl);
    return;
  }

  const rows = [];
  const renderLevel = (dirPath, depth) => {
    const items = vscodeState.dirCache.get(dirPath) || [];
    for (const it of items) {
      const padLeft = 8 + depth * 14;
      if (it.is_dir) {
        const isOpen = vscodeState.expandedDirs.has(it.path);
        const isDirSel = vscodeState.selectedDir === it.path;
        rows.push(`
          <div class="vscode-tree-row${isDirSel ? " dir-selected" : ""}" style="padding-left:${padLeft}px" data-path="${vscodeEscapeHtml(it.path)}" data-isdir="1" title="${vscodeEscapeHtml(it.path)}">
            <span class="vscode-tree-chevron">${isOpen ? "▾" : "▸"}</span>
            <span class="vscode-tree-icon">${vscodeFileIcon("", true, isOpen)}</span>
            <span class="vscode-tree-name">${vscodeEscapeHtml(it.name)}</span>
          </div>
        `);
        if (isOpen) {
          renderLevel(it.path, depth + 1);
        }
      } else {
        const isActive = activeTab && activeTab.root === vscodeState.activeRoot && activeTab.path === it.path;
        rows.push(`
          <div class="vscode-tree-row${isActive ? " active" : ""}" style="padding-left:${padLeft + 14}px" data-path="${vscodeEscapeHtml(it.path)}" data-isdir="0" title="${vscodeEscapeHtml(it.path)}">
            <span class="vscode-tree-icon">${vscodeFileIcon(it.lang, false, false)}</span>
            <span class="vscode-tree-name">${vscodeEscapeHtml(it.name)}</span>
          </div>
        `);
      }
    }
  };

  renderLevel("", 0);
  if (!rows.length) {
    treeEl.innerHTML = `<div class="meta" style="padding:12px;">Thư mục trống.</div>`;
    return;
  }
  treeEl.innerHTML = rows.join("");
  vscodeWireTreeRows(treeEl);
}

function vscodeWireTreeRows(treeEl) {
  treeEl.querySelectorAll(".vscode-tree-row").forEach((row) => {
    row.addEventListener("click", async () => {
      const path = row.dataset.path;
      const isDir = row.dataset.isdir === "1";
      if (isDir) {
        vscodeState.selectedDir = path;
        if (vscodeState.expandedDirs.has(path)) {
          vscodeState.expandedDirs.delete(path);
          vscodeRenderTree();
        } else {
          vscodeState.expandedDirs.add(path);
          if (!vscodeState.dirCache.has(path)) {
            await vscodeLoadDir(path);
          } else {
            vscodeRenderTree();
          }
        }
      } else {
        vscodeState.selectedDir = path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
        await vscodeOpenFile(vscodeState.activeRoot, path);
      }
    });

    row.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const path = row.dataset.path || "";
      const isDir = row.dataset.isdir === "1";
      const targetDir = isDir ? path : (path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "");
      vscodeState.selectedDir = targetDir;
      vscodeShowContextMenu(e.clientX, e.clientY, targetDir);
    });
  });
}

function vscodeShowContextMenu(x, y, targetDir) {
  const menu = $("#vscode-ctx-menu");
  if (!menu) return;
  vscodeState.ctxDir = targetDir || "";
  const hdr = $("#vscode-ctx-target");
  if (hdr) hdr.textContent = targetDir ? `📁 ${targetDir}` : "📁 / (Root)";
  menu.classList.remove("hidden");
  const mw = menu.offsetWidth || 190;
  const mh = menu.offsetHeight || 130;
  const left = Math.min(x, window.innerWidth - mw - 10);
  const top = Math.min(y, window.innerHeight - mh - 10);
  menu.style.left = `${Math.max(8, left)}px`;
  menu.style.top = `${Math.max(8, top)}px`;
}

function vscodeHideContextMenu() {
  $("#vscode-ctx-menu")?.classList.add("hidden");
}

async function vscodePromptCreate(parentDir, isDir) {
  const loc = parentDir ? `/${parentDir}` : "/ (Root)";
  const label = isDir ? "thư mục mới (New Folder)" : "file mới (New File, vd: Helper.java, utils.py)";
  const raw = window.prompt(`Tạo ${label} trong ${loc}:`, "");
  if (raw === null) return;
  const name = raw.trim();
  if (!name) return;

  try {
    const res = await api("/api/code/create", {
      method: "POST",
      body: JSON.stringify({
        root: vscodeState.activeRoot,
        parent: parentDir || "",
        name,
        is_dir: isDir,
      }),
    });
    if (parentDir) vscodeState.expandedDirs.add(parentDir);
    vscodeState.dirCache.delete(parentDir || "");
    await vscodeLoadDir(parentDir || "");

    if (isDir) {
      vscodeState.selectedDir = res.path;
      vscodeState.expandedDirs.add(res.path);
      await vscodeLoadDir(res.path);
      toast("Đã tạo thư mục 📁", res.path, "ok", 2500);
    } else {
      await vscodeOpenFile(vscodeState.activeRoot, res.path);
      toast("Đã tạo file mới 📄", res.path, "ok", 2500);
      setTimeout(() => $("#vscode-textarea")?.focus(), 40);
    }
  } catch (err) {
    toast("Tạo thất bại", err.message, "err", 4500);
  }
}

/* ---------------- Multi-Tab Editor, Highlight & Save ---------------- */
function vscodeGetActiveTab() {
  return vscodeState.openTabs.find((t) => t.key === vscodeState.activeTabKey) || null;
}

async function vscodeOpenFile(rootId, relPath) {
  const key = `${rootId}::${relPath}`;
  const existing = vscodeState.openTabs.find((t) => t.key === key);
  if (existing) {
    vscodeState.activeTabKey = key;
    vscodeActivateTabUI();
    return;
  }

  try {
    const qs = new URLSearchParams({ root: rootId, path: relPath });
    const data = await api(`/api/code/file?${qs.toString()}`);
    const tab = {
      key,
      root: rootId,
      path: data.path || relPath,
      name: data.name || relPath.split("/").pop(),
      lang: data.language || "plaintext",
      content: data.content ?? "",
      savedContent: data.content ?? "",
      readonly: Boolean(data.readonly),
      size: data.size || 0,
    };
    vscodeState.openTabs.push(tab);
    vscodeState.activeTabKey = key;
    vscodeActivateTabUI();
  } catch (err) {
    toast("Không thể mở file", err.message, "err", 4000);
  }
}

function vscodeActivateTabUI() {
  const tab = vscodeGetActiveTab();
  const emptyEl = $("#vscode-empty-state");
  const wrapEl = $("#vscode-editor-wrap");
  const ta = $("#vscode-textarea");
  const bcEl = $("#vscode-breadcrumb-path");
  const badgeEl = $("#vscode-lang-badge");

  vscodeRenderOpenTabs();
  vscodeRenderTree();

  if (!tab) {
    emptyEl?.classList.remove("hidden");
    wrapEl?.classList.add("hidden");
    if (bcEl) bcEl.textContent = "—";
    badgeEl?.classList.add("hidden");
    vscodeUpdateButtonsAndStatus();
    return;
  }

  emptyEl?.classList.add("hidden");
  wrapEl?.classList.remove("hidden");
  if (bcEl) bcEl.textContent = `${tab.root} › ${tab.path.split("/").join(" › ")}`;
  if (badgeEl) {
    badgeEl.textContent = (VSCODE_LANG_LABELS[tab.lang] || tab.lang).toUpperCase();
    badgeEl.classList.remove("hidden");
  }
  if (ta) {
    ta.value = tab.content;
    ta.readOnly = tab.readonly;
    ta.scrollTop = 0;
    ta.scrollLeft = 0;
  }
  vscodeSyncEditorRender();
  vscodeUpdateButtonsAndStatus();
  vscodeUpdateCursorPos();
}

function vscodeSyncEditorRender() {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  const codeEl = $("#vscode-highlight-code");
  const hi = $("#vscode-highlight");
  const gutter = $("#vscode-gutter");
  if (!tab || !ta || !codeEl) return;

  const text = ta.value;
  // Append trailing newline so <pre> height always matches <textarea> on empty final line
  const rendered = vscodeHighlightCode(text, tab.lang) + (text.endsWith("\n") ? " " : "");
  codeEl.innerHTML = rendered;

  const lineCount = text.split("\n").length;
  if (gutter) {
    const nums = [];
    for (let i = 1; i <= lineCount; i++) nums.push(i);
    gutter.textContent = nums.join("\n");
    gutter.scrollTop = ta.scrollTop;
  }
  if (hi) {
    hi.scrollTop = ta.scrollTop;
    hi.scrollLeft = ta.scrollLeft;
  }
}

function vscodeRenderOpenTabs() {
  const bar = $("#vscode-open-tabs");
  if (!bar) return;
  if (!vscodeState.openTabs.length) {
    bar.innerHTML = `<span class="meta" style="padding:6px 12px;font-size:11.5px;">Chọn file bên trái để xem &amp; chỉnh sửa code</span>`;
    return;
  }
  bar.innerHTML = vscodeState.openTabs.map((t) => {
    const isActive = t.key === vscodeState.activeTabKey;
    const isDirty = t.content !== t.savedContent;
    return `
      <div class="vscode-file-tab${isActive ? " active" : ""}" data-key="${vscodeEscapeHtml(t.key)}" title="${vscodeEscapeHtml(t.path)}">
        <span>${vscodeFileIcon(t.lang, false, false)}</span>
        <span>${vscodeEscapeHtml(t.name)}</span>
        ${isDirty ? `<span style="color:#fbbf24;font-weight:700;">●</span>` : ""}
        <button type="button" class="vscode-tab-close" data-close-key="${vscodeEscapeHtml(t.key)}" title="Đóng tab">×</button>
      </div>
    `;
  }).join("");

  bar.querySelectorAll(".vscode-file-tab").forEach((el) => {
    el.addEventListener("click", (e) => {
      if (e.target.closest(".vscode-tab-close")) return;
      vscodeState.activeTabKey = el.dataset.key;
      vscodeActivateTabUI();
    });
  });

  bar.querySelectorAll(".vscode-tab-close").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const key = btn.dataset.closeKey;
      const idx = vscodeState.openTabs.findIndex((t) => t.key === key);
      if (idx === -1) return;
      const tab = vscodeState.openTabs[idx];
      if (tab.content !== tab.savedContent) {
        const ok = await confirmDialog({
          title: "Đóng file chưa lưu?",
          message: `File '${tab.name}' có thay đổi chưa lưu. Bạn có chắc muốn đóng?`,
          confirmText: "Đóng & bỏ thay đổi",
          icon: "⚠️",
        });
        if (!ok) return;
      }
      vscodeState.openTabs.splice(idx, 1);
      if (vscodeState.activeTabKey === key) {
        vscodeState.activeTabKey = vscodeState.openTabs[Math.max(0, idx - 1)]?.key || null;
      }
      vscodeActivateTabUI();
    });
  });
}

function vscodeUpdateButtonsAndStatus() {
  const tab = vscodeGetActiveTab();
  const btnSave = $("#btn-vscode-save");
  const btnReload = $("#btn-vscode-reload");
  const sbStatus = $("#vscode-sb-status");
  const sbDirty = $("#vscode-sb-dirty");
  const sbStats = $("#vscode-sb-stats");
  const sbLang = $("#vscode-sb-lang");

  if (!tab) {
    if (btnSave) btnSave.disabled = true;
    if (btnReload) btnReload.disabled = true;
    if (sbStatus) sbStatus.textContent = "Ready";
    sbDirty?.classList.add("hidden");
    if (sbStats) sbStats.textContent = "0 lines · 0 B";
    if (sbLang) sbLang.textContent = "Plain Text";
    return;
  }

  const isDirty = tab.content !== tab.savedContent;
  const lines = tab.content ? tab.content.split("\n").length : 0;
  const bytes = new Blob([tab.content]).size;
  const sizeStr = bytes >= 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${bytes} B`;

  if (btnSave) btnSave.disabled = tab.readonly || !isDirty;
  if (btnReload) btnReload.disabled = false;
  if (sbStatus) sbStatus.textContent = tab.readonly ? "Read-only" : (isDirty ? "Editing" : "Saved ✓");
  sbDirty?.classList.toggle("hidden", !isDirty);
  if (sbStats) sbStats.textContent = `${lines} lines · ${sizeStr}`;
  if (sbLang) sbLang.textContent = VSCODE_LANG_LABELS[tab.lang] || tab.lang;
}

function vscodeUpdateCursorPos() {
  const ta = $("#vscode-textarea");
  const el = $("#vscode-sb-cursor");
  if (!ta || !el) return;
  const pos = ta.selectionStart || 0;
  const before = ta.value.slice(0, pos);
  const lines = before.split("\n");
  el.textContent = `Ln ${lines.length}, Col ${lines[lines.length - 1].length + 1}`;
}

async function vscodeSaveActiveFile() {
  const tab = vscodeGetActiveTab();
  if (!tab || tab.readonly) return;
  if (tab.content === tab.savedContent) {
    toast("Visual Code", `'${tab.name}' không có thay đổi mới.`, "info", 1800);
    return;
  }
  try {
    const res = await api("/api/code/file", {
      method: "POST",
      body: JSON.stringify({
        root: tab.root,
        path: tab.path,
        content: tab.content,
      }),
    });
    tab.savedContent = tab.content;
    tab.size = res.size || tab.size;
    vscodeRenderOpenTabs();
    vscodeUpdateButtonsAndStatus();
    toast("Đã lưu file 💾", `${tab.path} (${res.lines} lines)`, "ok", 2500);
  } catch (err) {
    toast("Lưu file thất bại", err.message, "err", 4500);
  }
}

async function vscodeReloadActiveFile() {
  const tab = vscodeGetActiveTab();
  if (!tab) return;
  try {
    const qs = new URLSearchParams({ root: tab.root, path: tab.path });
    const data = await api(`/api/code/file?${qs.toString()}`);
    tab.content = data.content ?? "";
    tab.savedContent = data.content ?? "";
    vscodeActivateTabUI();
    toast("Đã tải lại ↺", tab.path, "info", 2000);
  } catch (err) {
    toast("Reload thất bại", err.message, "err", 3500);
  }
}
