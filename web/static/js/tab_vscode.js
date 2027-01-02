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
  ctxPath: "",                 // exact file or folder rel path for Copy Path / Cut / Copy / Rename / Delete
  ctxIsDir: true,
  clipboard: null,             // { root, path, name, isDir, action: "copy" | "cut" }
  expandedDirs: new Set(),     // rel paths of expanded folders
  dirCache: new Map(),         // rel path -> items[]
  openTabs: [],                // [{ key, root, path, name, lang, content, savedContent, readonly, size }]
  openingFiles: new Map(),     // key -> in-flight Promise to prevent duplicate tabs on rapid clicks
  activeTabKey: null,
  fontSize: 13,
  searchTimer: null,
  searchQuery: "",
  searchResults: [],
  navHistory: [],              // [{ root, path, line, col }] for Go Back (Alt+Left)
  workspaceSymbols: new Map(), // "root::lang" -> [{ label, kind, detail, insertText, source }]
  acItems: [],
  acIndex: 0,
  acWordStart: 0,
  acVisible: false,
  edCtxSymbol: "",
  edCtxSel: { start: 0, end: 0 },
  diffTargetPath: "",
  diffMode: "working",
  diffRawText: "",
  diagnostics: [],
  diagTimer: null,
  problemsOpen: false,
  editorCfg: {
    trimTrailingWhitespace: "off", // "off" (default) | "on_save"
    insertFinalNewline: "off",     // "off" (default) | "on_save"
    tabSize: 4,
    fontSize: 13,
    eol: "auto",                   // "auto" | "lf" | "crlf"
    autoFormatCode: "off",         // "off" (default) | "manual" (never auto-formats on normal Ctrl+S)
    formatScope: "full",           // "full" (indent + braces + newlines + spacing) | "spacing"
    formatLangs: {
      java: true,
      kotlin: true,
      cpp: true,
      javascript: true,
      python: true,
      json: false,
    },
  },
};

const VSCODE_EDITOR_CFG_KEY = "telua_vscode_editor_cfg";
const VSCODE_FORMATTABLE_LANGS = ["java", "kotlin", "cpp", "javascript", "python", "json"];

function vscodeLoadEditorConfig() {
  try {
    const raw = localStorage.getItem(VSCODE_EDITOR_CFG_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") {
        // Only restore save-cleanup / auto-format flags if explicitly saved under v2 defaults
        if (parsed.cfgVersion >= 2) {
          if (parsed.trimTrailingWhitespace === "on_save" || parsed.trimTrailingWhitespace === "off") {
            vscodeState.editorCfg.trimTrailingWhitespace = parsed.trimTrailingWhitespace;
          }
          if (parsed.insertFinalNewline === "on_save" || parsed.insertFinalNewline === "off") {
            vscodeState.editorCfg.insertFinalNewline = parsed.insertFinalNewline;
          }
          if (parsed.autoFormatCode === "manual" || parsed.autoFormatCode === "off") {
            vscodeState.editorCfg.autoFormatCode = parsed.autoFormatCode;
          }
        }
        if ([2, 4, 8].includes(Number(parsed.tabSize))) {
          vscodeState.editorCfg.tabSize = Number(parsed.tabSize);
        }
        const fs = Number(parsed.fontSize);
        if (Number.isFinite(fs) && fs >= 10 && fs <= 22) {
          vscodeState.editorCfg.fontSize = Math.round(fs);
          vscodeState.fontSize = Math.round(fs);
        }
        if (["auto", "lf", "crlf"].includes(parsed.eol)) {
          vscodeState.editorCfg.eol = parsed.eol;
        }
        if (["full", "spacing"].includes(parsed.formatScope)) {
          vscodeState.editorCfg.formatScope = parsed.formatScope;
        }
        if (parsed.formatLangs && typeof parsed.formatLangs === "object") {
          for (const lang of VSCODE_FORMATTABLE_LANGS) {
            if (typeof parsed.formatLangs[lang] === "boolean") {
              vscodeState.editorCfg.formatLangs[lang] = parsed.formatLangs[lang];
            }
          }
        }
      }
    }
  } catch { /* ignore storage errors */ }
  vscodeApplyEditorConfig();
}

function vscodeApplyEditorConfig() {
  const ts = String(vscodeState.editorCfg.tabSize || 4);
  const ta = $("#vscode-textarea");
  const hl = $("#vscode-highlight");
  if (ta) ta.style.tabSize = ts;
  if (hl) hl.style.tabSize = ts;
  vscodeSetFontSize(vscodeState.editorCfg.fontSize || vscodeState.fontSize || 13, false);
}

/* ---------------- Token-Safe Language-Aware Code Formatter ---------------- */
function vscodeMaskProtectedTokens(src, lang) {
  const tokens = [];
  const pushTok = (str) => {
    const idx = tokens.length;
    tokens.push(str);
    return `\uE000${idx}\uE001`;
  };

  const isPy = lang === "python";
  const isJs = lang === "javascript";
  const isCpp = lang === "cpp";
  const isJavaKt = lang === "java" || lang === "kotlin";

  let out = "";
  let i = 0;
  const n = src.length;

  while (i < n) {
    const ch = src[i];
    const next = i + 1 < n ? src[i + 1] : "";

    if (isPy) {
      // Python line comment
      if (ch === "#") {
        const start = i;
        while (i < n && src[i] !== "\n" && src[i] !== "\r") i++;
        out += pushTok(src.slice(start, i));
        continue;
      }
      // Python triple-quoted strings (""" or ''')
      if ((ch === '"' && src.startsWith('"""', i)) || (ch === "'" && src.startsWith("'''", i))) {
        const q = src.slice(i, i + 3);
        const start = i;
        i += 3;
        while (i < n) {
          if (src[i] === "\\") { i += 2; continue; }
          if (src.startsWith(q, i)) { i += 3; break; }
          i++;
        }
        out += pushTok(src.slice(start, i));
        continue;
      }
      // Python single/double-quoted strings
      if (ch === '"' || ch === "'") {
        const q = ch;
        const start = i;
        i++;
        while (i < n && src[i] !== "\n" && src[i] !== "\r") {
          if (src[i] === "\\") { i += 2; continue; }
          if (src[i] === q) { i++; break; }
          i++;
        }
        out += pushTok(src.slice(start, i));
        continue;
      }
      out += ch;
      i++;
      continue;
    }

    // C-style: Java / Kotlin / C++ / JavaScript
    // Line comment //
    if (ch === "/" && next === "/") {
      const start = i;
      while (i < n && src[i] !== "\n" && src[i] !== "\r") i++;
      out += pushTok(src.slice(start, i));
      continue;
    }
    // Block comment /* ... */
    if (ch === "/" && next === "*") {
      const start = i;
      i += 2;
      while (i < n) {
        if (src[i] === "*" && src[i + 1] === "/") { i += 2; break; }
        i++;
      }
      out += pushTok(src.slice(start, i));
      continue;
    }
    // C++ #include lines (protect header paths like <vector> or "foo.h")
    if (isCpp && ch === "#") {
      const lineStart = out.lastIndexOf("\n") + 1;
      if (/^[ \t]*$/.test(out.slice(lineStart)) && /^#[ \t]*include\b/.test(src.slice(i))) {
        const start = i;
        while (i < n && src[i] !== "\n" && src[i] !== "\r") i++;
        out += pushTok(src.slice(start, i));
        continue;
      }
    }
    // C++ raw string literal R"delim(...)delim"
    if (isCpp && ch === "R" && next === '"') {
      const parenIdx = src.indexOf("(", i + 2);
      if (parenIdx !== -1 && parenIdx - (i + 2) <= 16) {
        const delim = src.slice(i + 2, parenIdx);
        const endMarker = `)${delim}"`;
        const endIdx = src.indexOf(endMarker, parenIdx + 1);
        if (endIdx !== -1) {
          out += pushTok(src.slice(i, endIdx + endMarker.length));
          i = endIdx + endMarker.length;
          continue;
        }
      }
    }
    // Java / Kotlin triple-quoted text blocks """..."""
    if (isJavaKt && ch === '"' && src.startsWith('"""', i)) {
      const start = i;
      i += 3;
      while (i < n) {
        if (lang === "java" && src[i] === "\\") { i += 2; continue; }
        if (src.startsWith('"""', i)) { i += 3; break; }
        i++;
      }
      out += pushTok(src.slice(start, i));
      continue;
    }
    // Double / single quoted string or char literal
    if (ch === '"' || ch === "'") {
      const q = ch;
      const start = i;
      i++;
      while (i < n && src[i] !== "\n" && src[i] !== "\r") {
        if (src[i] === "\\") { i += 2; continue; }
        if (src[i] === q) { i++; break; }
        i++;
      }
      out += pushTok(src.slice(start, i));
      continue;
    }
    // JavaScript template literal `...`
    if (isJs && ch === "`") {
      const start = i;
      i++;
      while (i < n) {
        if (src[i] === "\\") { i += 2; continue; }
        if (src[i] === "`") { i++; break; }
        i++;
      }
      out += pushTok(src.slice(start, i));
      continue;
    }
    // JavaScript regex literal /.../flags
    if (isJs && ch === "/" && next !== "/" && next !== "*") {
      const prevTrim = out.trimEnd();
      const prevChar = prevTrim.slice(-1);
      const canStartRegex =
        !prevTrim ||
        "([{:;,=!&|?+-*%^~\n".includes(prevChar) ||
        /\b(?:return|case|throw|in|of|typeof|instanceof|void|delete|await|yield)$/.test(prevTrim);
      if (canStartRegex) {
        const start = i;
        let j = i + 1;
        let inClass = false;
        let closed = false;
        while (j < n && src[j] !== "\n" && src[j] !== "\r") {
          if (src[j] === "\\") { j += 2; continue; }
          if (src[j] === "[") inClass = true;
          else if (src[j] === "]") inClass = false;
          else if (src[j] === "/" && !inClass) { closed = true; j++; break; }
          j++;
        }
        if (closed) {
          while (j < n && /[a-z]/i.test(src[j])) j++;
          out += pushTok(src.slice(start, j));
          i = j;
          continue;
        }
      }
    }

    out += ch;
    i++;
  }

  return { masked: out, tokens };
}

function vscodeRestoreProtectedTokens(masked, tokens) {
  if (!tokens.length) return masked;
  return masked.replace(/\uE000(\d+)\uE001/g, (_, idx) => tokens[Number(idx)] ?? "");
}

function vscodeFormatCStyleLayout(masked, lang, tabSize = 4) {
  const hasCrlf = masked.includes("\r\n");
  let text = masked.replace(/\r\n/g, "\n").replace(/\r/g, "\n");

  // 1. Collapse excessive blank lines (3+ newlines -> max 1 blank line)
  text = text.replace(/\n{3,}/g, "\n\n");

  // 2. Join Allman-style standalone '{' onto previous control/method/class/arrow line (skip if prev line ends with comment token)
  text = text.replace(
    /(\)|=>|\b(?:else|try|do|finally)|\b(?:class|interface|enum|struct|namespace|object|throws)\s+[^\n{};\uE000]+)[ \t]*\n[ \t]*\{/g,
    (_, p1) => `${p1.trimEnd()} {`
  );

  // 3. Join standalone else/catch/finally onto closing '}' line
  text = text.replace(/\}[ \t]*\n[ \t]*(else|catch|finally)\b/g, "} $1");

  // 4. Split uneven inline braces onto separate lines (preserve empty {} and object/initializer literals without ';')
  const preLines = text.split("\n");
  const expandedLines = [];
  for (const rawLine of preLines) {
    const trimmed = rawLine.trim();
    if (!trimmed || (lang === "cpp" && trimmed.startsWith("#"))) {
      expandedLines.push(rawLine);
      continue;
    }

    // Single-line statement block with ';' inside: e.g. if (a) { foo(); bar(); } -> split across lines
    const singleBlock = trimmed.match(/^(.+?)\{[ \t]*([^\n{}]*;[^\n{}]*?)[ \t]*\}(;?[ \t]*(?:\uE000\d+\uE001)?)$/);
    if (singleBlock && !/\bfor[ \t]*\(/.test(singleBlock[2])) {
      const head = singleBlock[1].trimEnd();
      const body = singleBlock[2].trim();
      const tail = singleBlock[3] || "";
      expandedLines.push(`${head} {`);
      for (const part of body.split(/;[ \t]*/).map((s) => s.trim()).filter(Boolean)) {
        const stmt = part.endsWith(";") ? part : `${part};`;
        expandedLines.push(stmt);
      }
      expandedLines.push(`}${tail}`);
      continue;
    }

    // Opening '{' followed by non-comment code with no matching '}' on the same line: e.g. if (a) { foo();
    const openIdx = trimmed.indexOf("{");
    if (openIdx !== -1 && trimmed.indexOf("}", openIdx) === -1) {
      const afterOpen = trimmed.slice(openIdx + 1).trim();
      if (afterOpen && !/^\uE000\d+\uE001$/.test(afterOpen)) {
        expandedLines.push(trimmed.slice(0, openIdx + 1).trimEnd());
        expandedLines.push(afterOpen);
        continue;
      }
    }

    // Code followed by closing '}' with no '{' on the same line: e.g. foo(); }
    const closeIdx = trimmed.lastIndexOf("}");
    if (closeIdx > 0 && trimmed.indexOf("{") === -1) {
      const beforeClose = trimmed.slice(0, closeIdx).trim();
      const afterClose = trimmed.slice(closeIdx).trim();
      if (beforeClose && !/^[\}\)\]]+$/.test(beforeClose)) {
        expandedLines.push(beforeClose);
        expandedLines.push(afterClose);
        continue;
      }
    }

    expandedLines.push(rawLine);
  }

  // 5. Stack-based comprehensive indentation
  const indentUnit = " ".repeat(tabSize || 4);
  const stack = []; // [{ ch: '{'|'('|'[', baseIndent: number, inCase: boolean }]
  let singleStmtExtra = 0;
  const outLines = [];

  for (const rawLine of expandedLines) {
    const trimmed = rawLine.trim();
    if (!trimmed) {
      outLines.push("");
      singleStmtExtra = 0;
      continue;
    }

    // C++ preprocessor directives stay at column 0
    if (lang === "cpp" && trimmed.startsWith("#")) {
      outLines.push(trimmed);
      continue;
    }

    // Count leading closing brackets: '}', ')', ']'
    let leadClose = 0;
    while (leadClose < trimmed.length && "})]".includes(trimmed[leadClose])) {
      leadClose++;
    }

    let lineIndent;
    if (leadClose > 0) {
      singleStmtExtra = 0;
      let poppedBase = stack.length > 0 ? Math.max(0, stack[stack.length - 1].baseIndent) : 0;
      for (let k = 0; k < leadClose; k++) {
        const closer = trimmed[k];
        const expectedOpen = closer === "}" ? "{" : (closer === ")" ? "(" : "[");
        if (stack.length > 0) {
          // Pop matching opener if present on stack
          let matchIdx = -1;
          for (let s = stack.length - 1; s >= 0; s--) {
            if (stack[s].ch === expectedOpen) { matchIdx = s; break; }
          }
          if (matchIdx !== -1) {
            poppedBase = stack[matchIdx].baseIndent;
            stack.splice(matchIdx);
          } else {
            poppedBase = stack.pop().baseIndent;
          }
        } else {
          poppedBase = 0;
        }
      }
      lineIndent = Math.max(0, poppedBase);
    } else {
      const top = stack.length > 0 ? stack[stack.length - 1] : null;
      const base = top ? top.baseIndent + 1 : 0;
      const isCaseLabel = /^(?:case\b[^:]*|default)[ \t]*:/.test(trimmed);
      const isCppAccess = lang === "cpp" && /^(?:public|private|protected)[ \t]*:/.test(trimmed);

      if (isCaseLabel && top && top.ch === "{") {
        lineIndent = base;
        top.inCase = true;
      } else if (isCppAccess && top && top.ch === "{") {
        lineIndent = Math.max(0, base - 1);
      } else {
        const caseExtra = (top && top.ch === "{" && top.inCase) ? 1 : 0;
        const stmtExtra = trimmed.startsWith("{") ? 0 : singleStmtExtra;
        lineIndent = base + caseExtra + stmtExtra;
      }
    }

    outLines.push(indentUnit.repeat(lineIndent) + trimmed);

    // Update bracket stack from the remainder of the line
    for (let k = leadClose; k < trimmed.length; k++) {
      const ch = trimmed[k];
      if (ch === "{" || ch === "(" || ch === "[") {
        stack.push({ ch, baseIndent: lineIndent, inCase: false });
      } else if (ch === "}" || ch === ")" || ch === "]") {
        const expectedOpen = ch === "}" ? "{" : (ch === ")" ? "(" : "[");
        let matchIdx = -1;
        for (let s = stack.length - 1; s >= 0; s--) {
          if (stack[s].ch === expectedOpen) { matchIdx = s; break; }
        }
        if (matchIdx !== -1) stack.splice(matchIdx);
        else if (stack.length > 0) stack.pop();
      }
    }

    // Track single-statement braceless control flow: if (a)\n    foo();
    const codeOnly = trimmed.replace(/\uE000\d+\uE001/g, "").trim();
    if (
      /^(?:(?:else[ \t]+)?if|for|while)[ \t]*\(.*\)$/.test(codeOnly) ||
      /^else$/.test(codeOnly)
    ) {
      singleStmtExtra = 1;
    } else {
      singleStmtExtra = 0;
    }
  }

  let res = outLines.join("\n");
  if (hasCrlf) res = res.replace(/\n/g, "\r\n");
  return res;
}

function vscodeFormatPythonLayout(masked, tabSize = 4) {
  const hasCrlf = masked.includes("\r\n");
  let text = masked.replace(/\r\n/g, "\n").replace(/\r/g, "\n");

  // PEP 8 allows up to 2 blank lines between top-level defs/classes
  text = text.replace(/\n{4,}/g, "\n\n\n");

  const indentUnit = " ".repeat(tabSize || 4);
  const lines = text.split("\n");
  const indentStack = [0]; // raw space widths of active Python block levels
  let bracketDepth = 0;
  const outLines = [];

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed) {
      outLines.push("");
      continue;
    }

    // Measure raw leading indentation (expanding tabs to tabSize)
    let rawIndent = 0;
    for (let i = 0; i < rawLine.length; i++) {
      if (rawLine[i] === " ") rawIndent += 1;
      else if (rawLine[i] === "\t") rawIndent += (tabSize || 4);
      else break;
    }

    let level;
    if (bracketDepth > 0) {
      // Inside multiline (), [], {}
      const startsCloser = /^[\)\]\}]/.test(trimmed);
      level = startsCloser ? Math.max(0, indentStack.length - 1) : indentStack.length;
    } else {
      const isDedentKw = /^(?:elif\b|else\s*:|except\b|finally\s*:)/.test(trimmed);
      const topRaw = indentStack[indentStack.length - 1];
      if (rawIndent > topRaw) {
        indentStack.push(rawIndent);
      } else if (rawIndent < topRaw) {
        while (indentStack.length > 1 && rawIndent < indentStack[indentStack.length - 1]) {
          const prevRaw = indentStack[indentStack.length - 2];
          const currRaw = indentStack[indentStack.length - 1];
          // Snap slightly uneven indent to nearest block level (unless dedent keyword)
          if (!isDedentKw && rawIndent > prevRaw && (currRaw - rawIndent) < (rawIndent - prevRaw)) {
            break;
          }
          indentStack.pop();
        }
      }
      level = indentStack.length - 1;
    }

    outLines.push(indentUnit.repeat(level) + trimmed);

    // Track open/close brackets for multiline expressions
    for (let i = 0; i < trimmed.length; i++) {
      const ch = trimmed[i];
      if (ch === "(" || ch === "[" || ch === "{") bracketDepth++;
      else if (ch === ")" || ch === "]" || ch === "}") bracketDepth = Math.max(0, bracketDepth - 1);
    }
  }

  let res = outLines.join("\n");
  if (hasCrlf) res = res.replace(/\n/g, "\r\n");
  return res;
}

function vscodeFormatCodeStyle(text, lang, cfg = vscodeState.editorCfg, forceLang = false) {
  const src = String(text ?? "");
  if (!src || !lang || !VSCODE_FORMATTABLE_LANGS.includes(lang)) return src;
  if (!forceLang && cfg.formatLangs && cfg.formatLangs[lang] === false) return src;

  if (lang === "json") {
    try {
      const parsed = JSON.parse(src);
      return JSON.stringify(parsed, null, cfg.tabSize || 4);
    } catch {
      return src;
    }
  }

  const { masked, tokens } = vscodeMaskProtectedTokens(src, lang);
  let out = masked;
  const fullMode = (cfg.formatScope || "full") === "full";

  if (lang === "python") {
    // 1. Space between Python control keywords and '(' : if(a): -> if (a): , if  ( a ): -> if (a):
    out = out.replace(/(?<![.\w])(if|elif|while|return|yield|assert|del|not)[ \t]*\(/g, "$1 (");
    // 2. Collapse multiple spaces after Python keywords: if   a: -> if a:, def   foo(): -> def foo():
    out = out.replace(/(?<![.\w])(if|elif|while|for|with|except|def|class)[ \t]{2,}/g, "$1 ");
    // 3. Remove horizontal spaces immediately inside '(' and ')' (preserves multiline indentation)
    for (let pass = 0; pass < 2; pass++) {
      out = out.replace(/\([ \t]+/g, "(");
      out = out.replace(/([^\s(])[ \t]+\)/g, "$1)");
    }
    // 4. Remove space before trailing ':' on block headers (not slices): if (a) : -> if (a):
    out = out.replace(/([^\s:])[ \t]+:(?=[ \t]*(?:\r?\n|$|\uE000))/g, "$1:");
    // 5. Normalize comma spacing: foo(a ,b) -> foo(a, b) (keeps single-element tuples (a,))
    out = out.replace(/([^\s,])[ \t]+,/g, "$1,");
    out = out.replace(/,([^\s\r\n,)\]}])/g, ", $1");
    if (fullMode) {
      out = vscodeFormatPythonLayout(out, cfg.tabSize || 4);
    }
  } else {
    // C-style languages with distinct keyword sets per language
    const kwByLang = {
      java: "if|for|while|switch|catch|synchronized|try",
      kotlin: "if|for|while|when|catch",
      cpp: "if|for|while|switch|catch",
      javascript: "if|for|while|switch|catch|with",
    };
    const kw = kwByLang[lang];
    if (kw) {
      const kwRe = new RegExp(`(?<![.\\w$>:])(${kw})[ \\t]*\\(`, "g");
      out = out.replace(kwRe, "$1 (");
    }
    if (lang === "cpp") {
      out = out.replace(/(?<![.\w$>:])if[ \t]+constexpr[ \t]*\(/g, "if constexpr (");
    }
    if (lang === "javascript") {
      out = out.replace(/(?<![.\w$>:])for[ \t]+await[ \t]*\(/g, "for await (");
    }
    // else if( -> else if (
    out = out.replace(/(?<![.\w$>:])else[ \t]+if[ \t]*\(/g, "else if (");

    // Remove horizontal spaces immediately inside '(' and ')' (preserves multiline indentation)
    for (let pass = 0; pass < 2; pass++) {
      out = out.replace(/\([ \t]+/g, "(");
      out = out.replace(/([^\s(])[ \t]+\)/g, "$1)");
    }

    // Space before opening brace '{': if (){ -> if () {, else{ -> else {, }else{ -> } else {
    out = out.replace(/\)[ \t]*\{/g, ") {");
    out = out.replace(/(?<![.\w$>:])(else|try|do|finally)[ \t]*\{/g, "$1 {");
    out = out.replace(/\}[ \t]*(else|catch|finally)\b/g, "} $1");
    if (lang === "javascript") {
      out = out.replace(/\)[ \t]*=>[ \t]*\{/g, ") => {");
    }

    // Normalize comma spacing: foo(a ,b) -> foo(a, b)
    out = out.replace(/([^\s,])[ \t]+,/g, "$1,");
    out = out.replace(/,([^\s\r\n,)\]}])/g, ", $1");

    // Remove stray spaces before semicolon: int a = 4   ; -> int a = 4;
    out = out.replace(/([^\s;(])[ \t]+;/g, "$1;");

    if (fullMode) {
      out = vscodeFormatCStyleLayout(out, lang, cfg.tabSize || 4);
    }
  }

  // Collapse 2+ consecutive inline spaces/tabs to a single space while preserving leading indentation
  // (strings & comments are already masked, so literals like "a   b" stay untouched)
  const outEol = out.includes("\r\n") ? "\r\n" : "\n";
  out = out
    .split(/\r?\n/)
    .map((line) => {
      const m = line.match(/^([ \t]*)(.*)$/);
      if (!m || !m[2]) return line;
      const collapsed = m[2].replace(/([^\s])[ \t]{2,}(?=[^\s])/g, "$1 ");
      return m[1] + collapsed;
    })
    .join(outEol);

  return vscodeRestoreProtectedTokens(out, tokens);
}

function vscodeFormatContent(text, cfg = vscodeState.editorCfg, lang = "", isManual = false) {
  let out = String(text ?? "");
  // Never auto-format code style on normal Ctrl+S; only format when explicitly triggered by user
  if (isManual && cfg.autoFormatCode !== "off" && lang) {
    out = vscodeFormatCodeStyle(out, lang, cfg, true);
  }
  if (cfg.trimTrailingWhitespace === "on_save") {
    out = out.replace(/[ \t]+(\r?\n)/g, "$1").replace(/[ \t]+$/, "");
  }
  if (cfg.eol === "lf") {
    out = out.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  } else if (cfg.eol === "crlf") {
    out = out.replace(/\r\n/g, "\n").replace(/\r/g, "\n").replace(/\n/g, "\r\n");
  }
  if (cfg.insertFinalNewline === "on_save" && out.length > 0 && !out.endsWith("\n")) {
    const nl = cfg.eol === "crlf" ? "\r\n" : "\n";
    out += nl;
  }
  return out;
}

function vscodeSwitchConfigTab(tabName = "format") {
  const target = ["format", "editor", "panels"].includes(tabName) ? tabName : "format";
  document.querySelectorAll("#vscode-cfg-tabs .vscode-cfg-tab").forEach((btn) => {
    const active = btn.dataset.vscodeCfgTab === target;
    btn.classList.toggle("active", active);
    btn.classList.toggle("primary", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  document.querySelectorAll("#modal-vscode-config .vscode-cfg-pane").forEach((pane) => {
    pane.classList.toggle("hidden", pane.dataset.vscodeCfgPane !== target);
  });
}

function vscodeOpenConfigModal() {
  const cfg = vscodeState.editorCfg;
  vscodeSwitchConfigTab("format");
  if ($("#vscode-cfg-trim-ws")) $("#vscode-cfg-trim-ws").value = cfg.trimTrailingWhitespace;
  if ($("#vscode-cfg-final-newline")) $("#vscode-cfg-final-newline").value = cfg.insertFinalNewline;
  if ($("#vscode-cfg-tab-size")) $("#vscode-cfg-tab-size").value = String(cfg.tabSize || 4);
  if ($("#vscode-cfg-font-val")) $("#vscode-cfg-font-val").textContent = `${cfg.fontSize || vscodeState.fontSize || 13}px`;
  if ($("#vscode-cfg-eol")) $("#vscode-cfg-eol").value = cfg.eol || "auto";
  if ($("#vscode-cfg-auto-format")) $("#vscode-cfg-auto-format").value = cfg.autoFormatCode === "off" ? "off" : "manual";
  if ($("#vscode-cfg-format-scope")) $("#vscode-cfg-format-scope").value = cfg.formatScope || "full";
  if ($("#vscode-cfg-struct-open")) $("#vscode-cfg-struct-open").checked = Boolean(_vscodeStructState.open);
  if ($("#vscode-cfg-struct-vis")) $("#vscode-cfg-struct-vis").value = _vscodeStructState.vis === "all" ? "all" : "public";
  if ($("#vscode-cfg-ai-inline")) $("#vscode-cfg-ai-inline").checked = Boolean(_vscodeInlineState.enabled);
  for (const lang of VSCODE_FORMATTABLE_LANGS) {
    const cb = $(`#vscode-cfg-fmt-lang-${lang}`);
    if (cb) cb.checked = !!(cfg.formatLangs && cfg.formatLangs[lang]);
  }
  const tab = vscodeGetActiveTab();
  const cleanBtn = $("#btn-vscode-cfg-clean-now");
  if (cleanBtn) cleanBtn.disabled = !tab || tab.readonly;
  const fmtBtn = $("#btn-vscode-cfg-format-now");
  if (fmtBtn) fmtBtn.disabled = !tab || tab.readonly;
  $("#modal-vscode-config")?.classList.remove("hidden");
}

function vscodeSaveConfigModal() {
  const formatLangs = {};
  for (const lang of VSCODE_FORMATTABLE_LANGS) {
    const cb = $(`#vscode-cfg-fmt-lang-${lang}`);
    formatLangs[lang] = cb ? !!cb.checked : !!vscodeState.editorCfg.formatLangs[lang];
  }
  const autoFmtVal = $("#vscode-cfg-auto-format")?.value;
  const fmtScopeVal = $("#vscode-cfg-format-scope")?.value;
  vscodeState.editorCfg = {
    cfgVersion: 2,
    trimTrailingWhitespace: $("#vscode-cfg-trim-ws")?.value === "on_save" ? "on_save" : "off",
    insertFinalNewline: $("#vscode-cfg-final-newline")?.value === "on_save" ? "on_save" : "off",
    tabSize: parseInt($("#vscode-cfg-tab-size")?.value || "4", 10) || 4,
    fontSize: vscodeState.fontSize || 13,
    eol: $("#vscode-cfg-eol")?.value || "auto",
    autoFormatCode: autoFmtVal === "manual" ? "manual" : "off",
    formatScope: ["full", "spacing"].includes(fmtScopeVal) ? fmtScopeVal : "full",
    formatLangs,
  };
  try {
    localStorage.setItem(VSCODE_EDITOR_CFG_KEY, JSON.stringify(vscodeState.editorCfg));
  } catch { /* ignore */ }
  // Sync Panels & AI Suggest settings from Tab 3
  const structOpenEl = $("#vscode-cfg-struct-open");
  const structVisEl = $("#vscode-cfg-struct-vis");
  if (structVisEl) {
    _vscodeStructState.vis = structVisEl.value === "all" ? "all" : "public";
    try { localStorage.setItem("telua_vscode_struct_vis", _vscodeStructState.vis); } catch { /* ignore */ }
  }
  if (structOpenEl) {
    vscodeToggleStructurePanel(Boolean(structOpenEl.checked), true);
  }
  const aiInlineEl = $("#vscode-cfg-ai-inline");
  if (aiInlineEl) {
    _vscodeInlineState.enabled = Boolean(aiInlineEl.checked);
    try { localStorage.setItem("telua_vscode_ai_inline", _vscodeInlineState.enabled ? "1" : "0"); } catch { /* ignore */ }
    vscodeApplyAIInlineFlagUI();
  }
  vscodeApplyEditorConfig();
  $("#modal-vscode-config")?.classList.add("hidden");
  const enabledLangs = VSCODE_FORMATTABLE_LANGS.filter((l) => formatLangs[l]).join(", ") || "none";
  toast(
    "Visual Code Config Saved ⚙",
    `Auto-Format: ${vscodeState.editorCfg.autoFormatCode.toUpperCase()} (${enabledLangs}) · Trim WS: ${vscodeState.editorCfg.trimTrailingWhitespace === "on_save" ? "ON" : "OFF"} · Tab: ${vscodeState.editorCfg.tabSize}`,
    "ok",
    3600
  );
}

async function vscodeFormatActiveFileNow(closeModal = false, alsoSave = false) {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || tab.readonly || !ta) return;
  const lang = tab.lang || "plaintext";
  const before = tab.content || "";
  const formatted = vscodeFormatContent(before, {
    ...vscodeState.editorCfg,
    autoFormatCode: "manual",
    trimTrailingWhitespace: "on_save",
  }, lang, true);
  if (closeModal) $("#modal-vscode-config")?.classList.add("hidden");
  if (formatted !== before) {
    const pos = Math.min(ta.selectionStart || 0, formatted.length);
    tab.content = formatted;
    ta.value = formatted;
    ta.selectionStart = ta.selectionEnd = pos;
    vscodeSyncEditorRender();
    vscodeRenderOpenTabs();
    vscodeUpdateButtonsAndStatus();
    vscodeScheduleDiagnostics(true);
  }
  if (alsoSave) {
    await vscodeSaveActiveFile();
    return;
  }
  const label = VSCODE_LANG_LABELS[lang] || lang;
  if (formatted === before) {
    toast("Visual Code ✨", `'${tab.name}' (${label}) đã chuẩn format.`, "info", 2200);
  } else {
    toast("Đã Format Code ✨", `'${tab.name}' (${label}) đã được format (bấm Ctrl+S để lưu).`, "ok", 3000);
  }
}

async function vscodeFormatSelectionAndSave(selStart, selEnd) {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || tab.readonly || !ta) return;
  const fullText = tab.content || "";
  let start = Math.max(0, Math.min(selStart, fullText.length));
  let end = Math.max(start, Math.min(selEnd, fullText.length));
  if (end <= start) {
    await vscodeFormatActiveFileNow(false, true);
    return;
  }

  // Expand start to line start if selection begins inside leading indentation
  const lineStart = fullText.lastIndexOf("\n", start - 1) + 1;
  const prefixOnFirstLine = fullText.slice(lineStart, start);
  if (/^[ \t]*$/.test(prefixOnFirstLine)) {
    start = lineStart;
  }

  const chunk = fullText.slice(start, end);
  const lang = tab.lang || "plaintext";

  // Capture base indentation of first non-empty line so formatted block stays aligned with surroundings
  const firstNonEmpty = chunk.split(/\r?\n/).find((ln) => ln.trim().length > 0) || "";
  const baseIndent = (firstNonEmpty.match(/^[ \t]*/) || [""])[0];

  let formattedChunk = vscodeFormatCodeStyle(chunk, lang, {
    ...vscodeState.editorCfg,
    autoFormatCode: "manual",
  }, true);

  if ((vscodeState.editorCfg.formatScope || "full") === "full" && baseIndent) {
    const eol = chunk.includes("\r\n") ? "\r\n" : "\n";
    formattedChunk = formattedChunk
      .split(/\r?\n/)
      .map((ln) => (ln.trim().length > 0 ? baseIndent + ln : ""))
      .join(eol);
  }

  // Always clean trailing whitespace & whitespace-only lines inside the selected block
  formattedChunk = formattedChunk
    .replace(/[ \t]+(\r?\n)/g, "$1")
    .replace(/[ \t]+$/, "");

  const nextText = fullText.slice(0, start) + formattedChunk + fullText.slice(end);
  if (nextText !== fullText) {
    tab.content = nextText;
    ta.value = nextText;
    ta.selectionStart = start;
    ta.selectionEnd = start + formattedChunk.length;
    vscodeSyncEditorRender();
    vscodeRenderOpenTabs();
    vscodeUpdateButtonsAndStatus();
    vscodeScheduleDiagnostics(true);
  }
  await vscodeSaveActiveFile();
}

function vscodeLineCommentPrefix(lang) {
  const l = String(lang || "").toLowerCase();
  if (["python", "py", "bash", "sh", "shell", "yaml", "yml", "makefile", "mk", "toml", "ini", "dockerfile", "cmake"].includes(l)) {
    return "#";
  }
  if (l === "rst") return "..";
  return "//";
}

function vscodeToggleLineComment(selStart, selEnd) {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || tab.readonly || !ta) return;
  const fullText = tab.content || "";
  const rawStart = Math.max(0, Math.min(selStart ?? ta.selectionStart ?? 0, fullText.length));
  const rawEnd = Math.max(rawStart, Math.min(selEnd ?? ta.selectionEnd ?? rawStart, fullText.length));
  const hadSelection = rawEnd > rawStart;

  const lineStart = fullText.lastIndexOf("\n", rawStart - 1) + 1;
  // If selection ends exactly at start of next line (right after \n), don't include that trailing line
  const effectiveEnd = (hadSelection && rawEnd > lineStart && fullText[rawEnd - 1] === "\n") ? rawEnd - 1 : rawEnd;
  const nextNl = fullText.indexOf("\n", effectiveEnd);
  const lineEnd = nextNl === -1 ? fullText.length : nextNl;

  const block = fullText.slice(lineStart, lineEnd);
  const eol = block.includes("\r\n") ? "\r\n" : "\n";
  const lines = block.split(/\r?\n/);
  const prefix = vscodeLineCommentPrefix(tab.lang);
  const escaped = prefix.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const commentedRe = new RegExp(`^([ \\t]*)${escaped}[ \\t]?`);

  const nonEmpty = lines.filter((ln) => ln.trim().length > 0);
  const allCommented = nonEmpty.length > 0 && nonEmpty.every((ln) => commentedRe.test(ln));

  let nextLines;
  if (allCommented) {
    // Uncomment every non-empty line
    nextLines = lines.map((ln) => (ln.trim().length > 0 ? ln.replace(commentedRe, "$1") : ln));
  } else {
    // Comment every non-empty line at the minimum common indentation
    let minIndent = Infinity;
    for (const ln of nonEmpty) {
      const m = ln.match(/^[ \t]*/);
      if (m && m[0].length < minIndent) minIndent = m[0].length;
    }
    if (!Number.isFinite(minIndent)) minIndent = 0;
    nextLines = lines.map((ln) => {
      if (ln.trim().length === 0) return ln;
      return ln.slice(0, minIndent) + prefix + " " + ln.slice(minIndent);
    });
  }

  const nextBlock = nextLines.join(eol);
  const nextText = fullText.slice(0, lineStart) + nextBlock + fullText.slice(lineEnd);
  tab.content = nextText;
  ta.value = nextText;
  if (hadSelection) {
    ta.selectionStart = lineStart;
    ta.selectionEnd = lineStart + nextBlock.length;
  } else {
    const delta = nextBlock.length - block.length;
    const pos = Math.max(lineStart, Math.min(rawStart + delta, lineStart + nextBlock.length));
    ta.selectionStart = ta.selectionEnd = pos;
  }
  vscodeSyncEditorRender();
  vscodeRenderOpenTabs();
  vscodeUpdateButtonsAndStatus();
  vscodeScheduleDiagnostics(true);
  ta.focus();
}

function vscodeCleanActiveTrailingSpaces() {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || tab.readonly || !ta) return;
  const before = tab.content || "";
  const cleaned = before.replace(/[ \t]+(\r?\n)/g, "$1").replace(/[ \t]+$/, "");
  if (cleaned === before) {
    toast("Visual Code 🧹", `'${tab.name}' không có khoảng trắng thừa cuối dòng.`, "info", 2200);
    return;
  }
  const pos = Math.min(ta.selectionStart || 0, cleaned.length);
  tab.content = cleaned;
  ta.value = cleaned;
  ta.selectionStart = ta.selectionEnd = pos;
  vscodeSyncEditorRender();
  vscodeRenderOpenTabs();
  vscodeUpdateButtonsAndStatus();
  $("#modal-vscode-config")?.classList.add("hidden");
  toast("Đã xóa khoảng trắng cuối dòng 🧹", `'${tab.name}' đã được làm sạch (bấm Ctrl+S để lưu).`, "ok", 3000);
}

/* ==============================================================================
   Lightweight Syntax Diagnostics / Linter (Problems Panel)
   ============================================================================== */
const VSCODE_LINTABLE_LANGS = new Set(["java", "kotlin", "cpp", "javascript", "python", "json"]);

function vscodeOffsetToLineCol(text, offset) {
  const safeOff = Math.max(0, Math.min(offset, text.length));
  const slice = text.slice(0, safeOff);
  const lines = slice.split("\n");
  return { line: lines.length, col: lines[lines.length - 1].length + 1 };
}

function vscodeRunDiagnostics(text, lang, tabSize = 4) {
  const src = String(text ?? "");
  const diags = [];
  if (!src || !lang || !VSCODE_LINTABLE_LANGS.has(lang) || src.length > 250000) return diags;

  const pushDiag = (severity, line, col, message) => {
    if (diags.length < 100) diags.push({ severity, line, col, message });
  };

  // 1. JSON syntax check
  if (lang === "json") {
    try {
      JSON.parse(src);
    } catch (err) {
      const msg = String(err?.message || "Invalid JSON");
      let line = 1;
      let col = 1;
      const posMatch = msg.match(/position\s+(\d+)/i);
      const lcMatch = msg.match(/line\s+(\d+)\s+column\s+(\d+)/i);
      if (lcMatch) {
        line = parseInt(lcMatch[1], 10) || 1;
        col = parseInt(lcMatch[2], 10) || 1;
      } else if (posMatch) {
        const lc = vscodeOffsetToLineCol(src, parseInt(posMatch[1], 10) || 0);
        line = lc.line;
        col = lc.col;
      }
      pushDiag("error", line, col, `JSON: ${msg}`);
    }
    return diags;
  }

  // 2. Scan for unclosed strings / block comments & build line-preserving masked code (replace literals/comments with spaces)
  const isPy = lang === "python";
  const isJs = lang === "javascript";
  const isCpp = lang === "cpp";
  const isJavaKt = lang === "java" || lang === "kotlin";
  const maskedChars = [];
  let i = 0;
  let line = 1;
  let col = 1;
  const n = src.length;

  const advance = (count, emitBlank = false) => {
    for (let k = 0; k < count && i < n; k++, i++) {
      const ch = src[i];
      if (ch === "\n") {
        maskedChars.push("\n");
        line++;
        col = 1;
      } else {
        maskedChars.push(emitBlank ? " " : ch);
        col++;
      }
    }
  };

  while (i < n) {
    const ch = src[i];
    const next = i + 1 < n ? src[i + 1] : "";

    if (isPy) {
      if (ch === "#") {
        while (i < n && src[i] !== "\n") advance(1, true);
        continue;
      }
      if ((ch === '"' && src.startsWith('"""', i)) || (ch === "'" && src.startsWith("'''", i))) {
        const q = src.slice(i, i + 3);
        const startLine = line;
        const startCol = col;
        advance(3, true);
        let closed = false;
        while (i < n) {
          if (src[i] === "\\") { advance(2, true); continue; }
          if (src.startsWith(q, i)) { advance(3, true); closed = true; break; }
          advance(1, true);
        }
        if (!closed) pushDiag("error", startLine, startCol, `Chuỗi ${q}...${q} chưa được đóng`);
        continue;
      }
      if (ch === '"' || ch === "'") {
        const q = ch;
        const startLine = line;
        const startCol = col;
        advance(1, true);
        let closed = false;
        while (i < n && src[i] !== "\n") {
          if (src[i] === "\\") { advance(2, true); continue; }
          if (src[i] === q) { advance(1, true); closed = true; break; }
          advance(1, true);
        }
        if (!closed) pushDiag("error", startLine, startCol, `Thiếu dấu đóng chuỗi ${q}`);
        continue;
      }
      advance(1, false);
      continue;
    }

    // C-style: Java / Kotlin / C++ / JavaScript
    if (ch === "/" && next === "/") {
      while (i < n && src[i] !== "\n") advance(1, true);
      continue;
    }
    if (ch === "/" && next === "*") {
      const startLine = line;
      const startCol = col;
      advance(2, true);
      let closed = false;
      while (i < n) {
        if (src[i] === "*" && src[i + 1] === "/") { advance(2, true); closed = true; break; }
        advance(1, true);
      }
      if (!closed) pushDiag("error", startLine, startCol, "Block comment /* chưa có dấu đóng */");
      continue;
    }
    if (isCpp && ch === "R" && next === '"') {
      const parenIdx = src.indexOf("(", i + 2);
      if (parenIdx !== -1 && parenIdx - (i + 2) <= 16) {
        const delim = src.slice(i + 2, parenIdx);
        const endMarker = `)${delim}"`;
        const endIdx = src.indexOf(endMarker, parenIdx + 1);
        if (endIdx !== -1) {
          advance(endIdx + endMarker.length - i, true);
          continue;
        }
      }
    }
    if (isJavaKt && ch === '"' && src.startsWith('"""', i)) {
      const startLine = line;
      const startCol = col;
      advance(3, true);
      let closed = false;
      while (i < n) {
        if (lang === "java" && src[i] === "\\") { advance(2, true); continue; }
        if (src.startsWith('"""', i)) { advance(3, true); closed = true; break; }
        advance(1, true);
      }
      if (!closed) pushDiag("error", startLine, startCol, 'Text block """ chưa được đóng');
      continue;
    }
    if (ch === '"' || ch === "'") {
      const q = ch;
      const startLine = line;
      const startCol = col;
      advance(1, true);
      let closed = false;
      while (i < n && src[i] !== "\n") {
        if (src[i] === "\\") { advance(2, true); continue; }
        if (src[i] === q) { advance(1, true); closed = true; break; }
        advance(1, true);
      }
      if (!closed) pushDiag("error", startLine, startCol, `Thiếu dấu đóng chuỗi ${q}`);
      continue;
    }
    if (isJs && ch === "`") {
      const startLine = line;
      const startCol = col;
      advance(1, true);
      let closed = false;
      while (i < n) {
        if (src[i] === "\\") { advance(2, true); continue; }
        if (src[i] === "`") { advance(1, true); closed = true; break; }
        advance(1, true);
      }
      if (!closed) pushDiag("error", startLine, startCol, "Template string `...` chưa được đóng");
      continue;
    }
    if (isJs && ch === "/" && next !== "/" && next !== "*") {
      const prevTrim = maskedChars.join("").trimEnd();
      const prevChar = prevTrim.slice(-1);
      const canStartRegex =
        !prevTrim ||
        "([{:;,=!&|?+-*%^~\n".includes(prevChar) ||
        /\b(?:return|case|throw|in|of|typeof|instanceof|void|delete|await|yield)$/.test(prevTrim);
      if (canStartRegex) {
        let j = i + 1;
        let inClass = false;
        let closed = false;
        while (j < n && src[j] !== "\n" && src[j] !== "\r") {
          if (src[j] === "\\") { j += 2; continue; }
          if (src[j] === "[") inClass = true;
          else if (src[j] === "]") inClass = false;
          else if (src[j] === "/" && !inClass) { closed = true; j++; break; }
          j++;
        }
        if (closed) {
          while (j < n && /[a-z]/i.test(src[j])) j++;
          advance(j - i, true);
          continue;
        }
      }
    }

    advance(1, false);
  }

  const masked = maskedChars.join("");
  const maskedLines = masked.split("\n");
  const rawLines = src.split("\n");

  // 3. Unmatched / mismatched brackets: {}, (), []
  const stack = [];
  const pairs = { "{": "}", "(": ")", "[": "]" };
  const openers = { "}": "{", ")": "(", "]": "[" };
  for (let ln = 0; ln < maskedLines.length; ln++) {
    const ml = maskedLines[ln];
    if (isCpp && ml.trimStart().startsWith("#")) continue;
    for (let c = 0; c < ml.length; c++) {
      const ch = ml[c];
      if (ch === "{" || ch === "(" || ch === "[") {
        stack.push({ ch, line: ln + 1, col: c + 1 });
      } else if (ch === "}" || ch === ")" || ch === "]") {
        const expected = openers[ch];
        if (!stack.length) {
          pushDiag("error", ln + 1, c + 1, `Dư ngoặc đóng '${ch}' (không có ngoặc mở tương ứng)`);
        } else if (stack[stack.length - 1].ch === expected) {
          stack.pop();
        } else {
          const top = stack[stack.length - 1];
          pushDiag(
            "error",
            ln + 1,
            c + 1,
            `Ngoặc đóng '${ch}' không khớp với '${top.ch}' ở dòng ${top.line}`
          );
          // Try to recover if matching opener exists deeper in stack
          const matchIdx = stack.map((s) => s.ch).lastIndexOf(expected);
          if (matchIdx !== -1) stack.splice(matchIdx);
        }
      }
    }
  }
  for (const unclosed of stack) {
    pushDiag(
      "error",
      unclosed.line,
      unclosed.col,
      `Thiếu ngoặc đóng '${pairs[unclosed.ch]}' cho '${unclosed.ch}' ở dòng ${unclosed.line}`
    );
  }

  // 4. Language-specific lightweight checks
  if (isPy) {
    let pyBracketDepth = 0;
    for (let ln = 0; ln < maskedLines.length; ln++) {
      const rawLine = rawLines[ln] || "";
      const trimmed = maskedLines[ln].trim();
      if (!trimmed) continue;

      const leadWs = (rawLine.match(/^[ \t]*/) || [""])[0];
      if (leadWs.includes("\t") && leadWs.includes(" ")) {
        pushDiag("warn", ln + 1, 1, "Trộn lẫn Tab và Space ở đầu dòng (dễ gây TabError trong Python)");
      } else if (pyBracketDepth === 0 && leadWs.length > 0 && !leadWs.includes("\t") && (leadWs.length % tabSize !== 0)) {
        pushDiag("warn", ln + 1, 1, `Thụt lề ${leadWs.length} spaces không phải bội số của ${tabSize}`);
      }

      // Check missing ':' on Python block headers (only when not inside multi-line brackets & not ending with '\')
      if (
        pyBracketDepth === 0 &&
        !trimmed.endsWith(":") &&
        !trimmed.endsWith("\\") &&
        /^(?:(?:async\s+)?def\s+\w+|class\s+\w+|if\s+.+|elif\s+.+|else|for\s+.+\s+in\s+.+|while\s+.+|try|except\b.*|finally|with\s+.+)$/.test(trimmed)
      ) {
        // Compute net brackets on this line — skip if this line opens a multiline header like `def foo(\n`
        let delta = 0;
        for (const ch of trimmed) {
          if (ch === "(" || ch === "[" || ch === "{") delta++;
          else if (ch === ")" || ch === "]" || ch === "}") delta--;
        }
        if (delta === 0) {
          pushDiag("error", ln + 1, trimmed.length + 1, "Thiếu dấu ':' ở cuối câu lệnh block Python");
        }
      }

      for (const ch of trimmed) {
        if (ch === "(" || ch === "[" || ch === "{") pyBracketDepth++;
        else if (ch === ")" || ch === "]" || ch === "}") pyBracketDepth = Math.max(0, pyBracketDepth - 1);
      }
    }
  } else if (lang === "java" || lang === "cpp") {
    // High-confidence missing ';' warning for Java / C++
    for (let ln = 0; ln < maskedLines.length; ln++) {
      const cur = maskedLines[ln].trim();
      if (!cur || (isCpp && cur.startsWith("#")) || cur.startsWith("@")) continue;
      if (/[{};,:(\[\\+\-*/&|?=.]$/.test(cur) || /(?:->|::|&&|\|\|)$/.test(cur)) continue;
      if (/^(?:if|else|for|while|switch|catch|try|do|finally|case\b|default\b|public\b|private\b|protected\b|class\b|interface\b|enum\b|struct\b|namespace\b|template\b)/.test(cur)) {
        continue;
      }
      // Look at next non-empty line
      let nextLine = "";
      for (let k = ln + 1; k < maskedLines.length; k++) {
        const t = maskedLines[k].trim();
        if (t) { nextLine = t; break; }
      }
      if (!nextLine) continue;
      const startsNewStmt =
        nextLine.startsWith("}") ||
        /^(?:return|break|continue|throw|if|else|for|while|switch|try|catch|finally|int|long|float|double|boolean|bool|char|byte|short|void|String|auto|const|final|static|public|private|protected)\b/.test(nextLine);
      const looksLikeCompleteStmt =
        /^(?:return\b|break$|continue$|throw\b|import\b|package\b)/.test(cur) ||
        /[\w\])]$/.test(cur);
      if (startsNewStmt && looksLikeCompleteStmt) {
        pushDiag("warn", ln + 1, cur.length + 1, "Có thể thiếu dấu ';' ở cuối dòng");
      }
    }
  }

  diags.sort((a, b) => a.line - b.line || a.col - b.col);
  return diags;
}

function vscodeScheduleDiagnostics(immediate = false) {
  if (vscodeState.diagTimer) {
    clearTimeout(vscodeState.diagTimer);
    vscodeState.diagTimer = null;
  }
  const run = () => {
    const tab = vscodeGetActiveTab();
    if (!tab) {
      vscodeState.diagnostics = [];
      vscodeRenderDiagnostics();
      return;
    }
    vscodeState.diagnostics = vscodeRunDiagnostics(
      tab.content || "",
      tab.lang || "plaintext",
      vscodeState.editorCfg.tabSize || 4
    );
    vscodeRenderDiagnostics();
  };
  if (immediate) run();
  else vscodeState.diagTimer = setTimeout(run, 250);
}

function vscodeRenderDiagnostics() {
  const diags = vscodeState.diagnostics || [];
  const errCount = diags.filter((d) => d.severity === "error").length;
  const warnCount = diags.filter((d) => d.severity === "warn").length;

  const badge = $("#vscode-sb-problems");
  if (badge) {
    badge.innerHTML = `<span class="diag-err">✕ ${errCount}</span> <span class="diag-warn">⚠ ${warnCount}</span>`;
    badge.classList.toggle("has-err", errCount > 0);
    badge.classList.toggle("has-warn", errCount === 0 && warnCount > 0);
    badge.title = errCount + warnCount > 0
      ? `${errCount} lỗi, ${warnCount} cảnh báo — bấm để mở bảng Problems`
      : "Không có lỗi cú pháp — bấm để mở/đóng bảng Problems";
  }

  const countEl = $("#vscode-problems-count");
  if (countEl) countEl.textContent = String(diags.length);

  const listEl = $("#vscode-problems-list");
  if (!listEl) return;
  if (!diags.length) {
    listEl.innerHTML = `<div class="vscode-problems-empty">✓ Không phát hiện lỗi cú pháp nào trong file hiện tại.</div>`;
    return;
  }

  listEl.innerHTML = diags
    .map((d, idx) => {
      const icon = d.severity === "error" ? "✕" : "⚠";
      const cls = d.severity === "error" ? "is-error" : "is-warn";
      return `<button type="button" class="vscode-problem-item ${cls}" data-diag-idx="${idx}">
        <span class="vscode-problem-icon">${icon}</span>
        <span class="vscode-problem-msg">${vscodeEscapeHtml(d.message)}</span>
        <span class="vscode-problem-loc mono">Ln ${d.line}, Col ${d.col}</span>
      </button>`;
    })
    .join("");

  listEl.querySelectorAll(".vscode-problem-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.getAttribute("data-diag-idx"));
      const item = diags[idx];
      const tab = vscodeGetActiveTab();
      if (item && tab) {
        vscodeJumpToLocation(tab.root, tab.path, item.line, item.col, false);
      }
    });
  });
}

function vscodeToggleProblemsPanel(forceState) {
  const panel = $("#vscode-problems-panel");
  if (!panel) return;
  const next = typeof forceState === "boolean" ? forceState : panel.classList.contains("hidden");
  vscodeState.problemsOpen = next;
  panel.classList.toggle("hidden", !next);
  if (next) vscodeScheduleDiagnostics(true);
}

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
    "abstract", "assert", "boolean", "break", "byte", "case", "catch", "char", "class", "const", "continue",
    "default", "do", "double", "else", "enum", "extends", "final", "finally", "float", "for", "goto", "if",
    "implements", "import", "instanceof", "int", "interface", "long", "native", "new", "package", "private",
    "protected", "public", "return", "short", "static", "strictfp", "super", "switch", "synchronized", "this",
    "throw", "throws", "transient", "try", "void", "volatile", "while", "true", "false", "null", "var", "record"
  ]),
  kotlin: new Set([
    "package", "import", "class", "interface", "object", "fun", "val", "var", "if", "else", "when", "for", "while",
    "do", "return", "break", "continue", "try", "catch", "finally", "throw", "in", "is", "as", "override", "open",
    "private", "protected", "public", "internal", "companion", "data", "sealed", "enum", "suspend", "lateinit",
    "null", "true", "false", "this", "super", "by", "get", "set", "init", "constructor"
  ]),
  python: new Set([
    "False", "None", "True", "and", "as", "assert", "async", "await", "break", "class", "continue", "def", "del",
    "elif", "else", "except", "finally", "for", "from", "global", "if", "import", "in", "is", "lambda", "nonlocal",
    "not", "or", "pass", "raise", "return", "try", "while", "with", "yield", "self", "cls"
  ]),
  cpp: new Set([
    "alignas", "auto", "bool", "break", "case", "catch", "char", "class", "const", "constexpr", "continue",
    "default", "delete", "do", "double", "else", "enum", "explicit", "extern", "false", "float", "for", "friend",
    "goto", "if", "inline", "int", "long", "mutable", "namespace", "new", "noexcept", "nullptr", "operator",
    "private", "protected", "public", "return", "short", "signed", "sizeof", "static", "struct", "switch",
    "template", "this", "throw", "true", "try", "typedef", "typename", "union", "unsigned", "using", "virtual",
    "void", "volatile", "while", "#include", "#define", "#ifdef", "#ifndef", "#endif", "#pragma", "#if", "#else"
  ]),
  javascript: new Set([
    "async", "await", "break", "case", "catch", "class", "const", "continue", "debugger", "default", "delete",
    "do", "else", "export", "extends", "false", "finally", "for", "function", "if", "import", "in", "instanceof",
    "let", "new", "null", "of", "return", "static", "super", "switch", "this", "throw", "true", "try", "typeof",
    "undefined", "var", "void", "while", "yield"
  ]),
  bash: new Set([
    "if", "then", "else", "elif", "fi", "for", "in", "do", "done", "while", "until", "case", "esac", "function",
    "local", "export", "readonly", "return", "exit", "break", "continue", "echo", "printf", "source", "eval",
    "set", "unset", "shift", "true", "false"
  ]),
  bp: new Set([
    "true", "false", "android_app", "android_library", "java_library", "cc_library", "cc_binary", "prebuilt_etc",
    "filegroup", "genrule", "name", "srcs", "deps", "static_libs", "libs", "sdk_version", "platform_apis",
    "privileged", "certificate", "manifest", "resource_dirs", "overrides", "required", "defaults"
  ]),
  makefile: new Set([
    "include", "ifeq", "ifneq", "ifdef", "ifndef", "else", "endif", "define", "endef", "export", "override",
    "LOCAL_PATH", "LOCAL_MODULE", "LOCAL_SRC_FILES", "LOCAL_PACKAGE_NAME", "CLEAR_VARS", "BUILD_PACKAGE"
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
      /(<!--[\s\S]*?-->)|(<\/?[A-Za-z0-9_.:-]+)|(\s[A-Za-z0-9_.:-]+)(?==)|("[^"]*"|'[^']*')|(\/?>)|([&<>])/g,
      (m, cmt, tag, attr, str, close, htmlCh) => {
        if (cmt) return `<span class="tok-cmt">${vscodeEscapeHtml(cmt)}</span>`;
        if (tag) return `<span class="tok-tag">${vscodeEscapeHtml(tag)}</span>`;
        if (attr) return `<span class="tok-attr">${vscodeEscapeHtml(attr)}</span>`;
        if (str) return `<span class="tok-str">${vscodeEscapeHtml(str)}</span>`;
        if (close) return `<span class="tok-tag">${vscodeEscapeHtml(close)}</span>`;
        if (htmlCh) return vscodeEscapeHtml(htmlCh);
        return vscodeEscapeHtml(m);
      }
    );
  }

  if (lang === "json") {
    return src.replace(
      /("(?:\\.|[^"\\])*")\s*:|("(?:\\.|[^"\\])*")|\b(true|false|null)\b|(-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|([&<>])/g,
      (m, key, str, kw, num, htmlCh) => {
        if (key) return `<span class="tok-key">${vscodeEscapeHtml(key)}</span>:`;
        if (str) return `<span class="tok-str">${vscodeEscapeHtml(str)}</span>`;
        if (kw) return `<span class="tok-kw">${kw}</span>`;
        if (num) return `<span class="tok-num">${num}</span>`;
        if (htmlCh) return vscodeEscapeHtml(htmlCh);
        return vscodeEscapeHtml(m);
      }
    );
  }

  if (lang === "css") {
    return src.replace(
      /(\/\*[\s\S]*?\*\/)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|([.#][A-Za-z_-][A-Za-z0-9_-]*)|([a-z-]+)(?=\s*:)|(#(?:[0-9a-fA-F]{3,8})\b|\b\d+(?:\.\d+)?(?:px|em|rem|%|vh|vw|s|ms)?\b)|([&<>])/g,
      (m, cmt, str, sel, prop, num, htmlCh) => {
        if (cmt) return `<span class="tok-cmt">${vscodeEscapeHtml(cmt)}</span>`;
        if (str) return `<span class="tok-str">${vscodeEscapeHtml(str)}</span>`;
        if (sel) return `<span class="tok-ty">${vscodeEscapeHtml(sel)}</span>`;
        if (prop) return `<span class="tok-attr">${vscodeEscapeHtml(prop)}</span>`;
        if (num) return `<span class="tok-num">${vscodeEscapeHtml(num)}</span>`;
        if (htmlCh) return vscodeEscapeHtml(htmlCh);
        return vscodeEscapeHtml(m);
      }
    );
  }

  const kwSet = VSCODE_KEYWORDS[lang] || VSCODE_KEYWORDS.java;
  const isHashComment = (lang === "python" || lang === "bash" || lang === "makefile" || lang === "yaml");

  const re = isHashComment
    ? /(#[^\n]*)|("""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|(@[A-Za-z_]\w*)|(\$\{?[A-Za-z_]\w*\}?)|(\b\d+(?:\.\d+)?\b)|(\b[A-Za-z_]\w*\b)|([&<>])/g
    : /(\/\/[^\n]*|\/\*[\s\S]*?\*\/)|("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|(@[A-Za-z_]\w*|#[a-zA-Z_]\w*)|(\b0x[0-9a-fA-F]+\b|\b\d+(?:\.\d+)?[fFdDlL]?\b)|(\b[A-Za-z_]\w*\b)|([&<>])/g;

  return src.replace(re, (m, cmt, str, ann, numOrVar, ident, extraIdent, htmlCh) => {
    if (cmt) return `<span class="tok-cmt">${vscodeEscapeHtml(cmt)}</span>`;
    if (str) return `<span class="tok-str">${vscodeEscapeHtml(str)}</span>`;
    if (ann) {
      if (kwSet.has(ann)) return `<span class="tok-kw">${vscodeEscapeHtml(ann)}</span>`;
      return `<span class="tok-ann">${vscodeEscapeHtml(ann)}</span>`;
    }
    if (isHashComment) {
      // groups: cmt, str, ann, $var, num, ident, htmlCh
      if (numOrVar) return `<span class="tok-attr">${vscodeEscapeHtml(numOrVar)}</span>`;
      if (ident) return `<span class="tok-num">${vscodeEscapeHtml(ident)}</span>`;
      if (extraIdent) {
        if (kwSet.has(extraIdent)) return `<span class="tok-kw">${vscodeEscapeHtml(extraIdent)}</span>`;
        if (/^[A-Z][A-Za-z0-9_]*$/.test(extraIdent)) return `<span class="tok-ty">${vscodeEscapeHtml(extraIdent)}</span>`;
        return vscodeEscapeHtml(extraIdent);
      }
      if (htmlCh) return vscodeEscapeHtml(htmlCh);
      return vscodeEscapeHtml(m);
    }
    // groups: cmt, str, ann, num, ident, htmlCh (extraIdent is htmlCh here)
    if (numOrVar) return `<span class="tok-num">${vscodeEscapeHtml(numOrVar)}</span>`;
    if (ident) {
      if (kwSet.has(ident)) return `<span class="tok-kw">${vscodeEscapeHtml(ident)}</span>`;
      if (/^[A-Z][A-Za-z0-9_]*$/.test(ident)) return `<span class="tok-ty">${vscodeEscapeHtml(ident)}</span>`;
      return vscodeEscapeHtml(ident);
    }
    if (extraIdent) return vscodeEscapeHtml(extraIdent);
    return vscodeEscapeHtml(m);
  });
}

/* ---------------- Tab Initialization & Wiring ---------------- */
async function initVscodeTab() {
  if (!vscodeState.initialized) {
    vscodeState.initialized = true;
    vscodeLoadEditorConfig();
    vscodeWireEvents();
    await vscodeLoadInfo();
  } else {
    vscodeRefreshAIAvailability();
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
    vscodeSaveSession();
    vscodeSyncActiveRootToAI(true);
    await vscodeLoadDir("");
  });

  $("#btn-vscode-open-folder")?.addEventListener("click", () => vscodeOpenFolderModal());
  $("#btn-vscode-remove-folder")?.addEventListener("click", () => {
    const r = vscodeState.roots.find((x) => x.id === vscodeState.activeRoot);
    if (r && r.custom) vscodeRemoveCustomWorkspace(r.id, r.label);
  });
  $("#btn-vscode-folder-close")?.addEventListener("click", () => $("#modal-vscode-folder")?.classList.add("hidden"));
  $("#modal-vscode-folder")?.addEventListener("click", (e) => {
    if (e.target === $("#modal-vscode-folder")) $("#modal-vscode-folder")?.classList.add("hidden");
  });
  $("#btn-vscode-folder-home")?.addEventListener("click", () => vscodeBrowseServerDir(""));
  $("#btn-vscode-folder-up")?.addEventListener("click", () => {
    if (_vscodeFolderState.parent) vscodeBrowseServerDir(_vscodeFolderState.parent);
  });
  $("#btn-vscode-folder-go")?.addEventListener("click", () => {
    vscodeBrowseServerDir($("#vscode-folder-path-input")?.value || "");
  });
  $("#vscode-folder-path-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      vscodeBrowseServerDir(e.target.value || "");
    }
  });
  $("#btn-vscode-folder-select")?.addEventListener("click", () => {
    const p = ($("#vscode-folder-path-input")?.value || _vscodeFolderState.current || "").trim();
    const lbl = ($("#vscode-folder-label-input")?.value || "").trim();
    vscodeAddAndOpenFolder(p, lbl);
  });

  async function vscodeReloadOpenTabs() {
    if (!vscodeState.openTabs.length) return { reloaded: 0, updated: 0, skippedDirty: 0, missing: 0 };
    const ta = $("#vscode-textarea");
    const prevScrollTop = ta ? ta.scrollTop : 0;
    const prevScrollLeft = ta ? ta.scrollLeft : 0;
    const prevSelStart = ta ? ta.selectionStart : 0;
    const prevSelEnd = ta ? ta.selectionEnd : 0;

    let reloaded = 0;
    let updated = 0;
    let skippedDirty = 0;
    let missing = 0;

    for (const tab of vscodeState.openTabs) {
      try {
        const qs = new URLSearchParams({ root: tab.root, path: tab.path });
        const data = await api(`/api/code/file?${qs.toString()}`, { cache: "no-store" });
        const diskContent = data.content ?? "";
        const isDirty = tab.content !== tab.savedContent;
        const diskChanged = diskContent !== tab.savedContent;

        if (isDirty) {
          if (diskChanged && diskContent !== tab.content) {
            const ok = typeof confirmDialog === "function"
              ? await confirmDialog({
                title: "Reload Unsaved File From Disk?",
                icon: "⟳",
                message: `File "${tab.name}" has unsaved edits in the editor, and the file on disk has changed.`,
                detail: `Path: ${tab.path}`,
                hint: "💡 Reloading from disk will discard your unsaved edits in this tab.",
                confirmText: "⟳ Reload From Disk",
                cancelText: "Keep My Edits",
              })
              : window.confirm(`"${tab.name}" has unsaved edits and changed on disk. Reload from disk?`);
            if (!ok) {
              skippedDirty += 1;
              continue;
            }
          } else {
            skippedDirty += 1;
            continue;
          }
        }

        if (diskContent !== tab.content) updated += 1;
        tab.content = diskContent;
        tab.savedContent = diskContent;
        tab.readonly = Boolean(data.readonly);
        tab.nonUtf8 = Boolean(data.non_utf8);
        tab.mtime = data.mtime ?? null;
        tab.size = data.size || 0;
        if (data.language) tab.lang = data.language;
        reloaded += 1;
      } catch {
        missing += 1;
      }
    }

    const activeTab = vscodeGetActiveTab();
    vscodeRenderOpenTabs();
    if (activeTab && ta) {
      ta.value = activeTab.content;
      ta.readOnly = activeTab.readonly;
      const maxPos = ta.value.length;
      try {
        ta.setSelectionRange(Math.min(prevSelStart, maxPos), Math.min(prevSelEnd, maxPos));
      } catch { /* ignore */ }
      ta.scrollTop = prevScrollTop;
      ta.scrollLeft = prevScrollLeft;
      vscodeSyncEditorRender();
      vscodeUpdateButtonsAndStatus();
      vscodeUpdateCursorPos();
      vscodePrefetchSymbols(activeTab);
      vscodeSyncAIContext(false);
      vscodeScheduleDiagnostics(true);
      if (typeof vscodeSyncDocPreviewUI === "function") vscodeSyncDocPreviewUI(activeTab);
    }

    return { reloaded, updated, skippedDirty, missing };
  }

  $("#btn-vscode-refresh")?.addEventListener("click", async () => {
    const keepExpanded = Array.from(vscodeState.expandedDirs);
    vscodeState.dirCache.clear();
    await vscodeLoadInfo(vscodeState.activeRoot);
    const sorted = keepExpanded.filter(Boolean).sort((a, b) => a.split("/").length - b.split("/").length);
    for (const d of sorted.slice(0, 20)) {
      vscodeState.expandedDirs.add(d);
      await vscodeLoadDir(d);
    }
    vscodeRenderTree();
    const res = await vscodeReloadOpenTabs();
    const parts = ["Reloaded folder tree"];
    if (res.reloaded > 0) {
      parts.push(
        res.updated > 0
          ? `updated ${res.updated}/${res.reloaded} open tab(s)`
          : `checked ${res.reloaded} open tab(s) (up to date)`
      );
    }
    if (res.skippedDirty > 0) parts.push(`kept ${res.skippedDirty} unsaved tab(s)`);
    if (res.missing > 0) parts.push(`${res.missing} tab(s) unreadable/deleted`);
    toast("Visual Code", parts.join(" · ") + ".", "info", 2400);
  });

  $("#btn-vscode-collapse-all")?.addEventListener("click", () => {
    vscodeState.expandedDirs.clear();
    vscodeState.selectedDir = "";
    vscodeSaveSession();
    vscodeRenderTree();
  });

  $("#btn-vscode-new-file")?.addEventListener("click", () => {
    vscodePromptCreate(vscodeState.selectedDir, false);
  });

  $("#btn-vscode-new-folder")?.addEventListener("click", () => {
    vscodePromptCreate(vscodeState.selectedDir, true);
  });

  // Right-click context menu on Explorer empty space, EXPLORER header, or Root path bar (Root folder)
  $("#vscode-tree")?.addEventListener("contextmenu", (e) => {
    if (e.target.closest(".vscode-tree-row")) return;
    e.preventDefault();
    vscodeShowContextMenu(e.clientX, e.clientY, "", "", true);
  });
  $("#vscode-root-path")?.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    vscodeShowContextMenu(e.clientX, e.clientY, "", "", true);
  });
  $(".vscode-sidebar-head")?.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    vscodeShowContextMenu(e.clientX, e.clientY, "", "", true);
  });

  $("#btn-vscode-ctx-new-file")?.addEventListener("click", () => {
    vscodeHideContextMenu();
    vscodePromptCreate(vscodeState.ctxDir, false);
  });

  $("#btn-vscode-ctx-new-folder")?.addEventListener("click", () => {
    vscodeHideContextMenu();
    vscodePromptCreate(vscodeState.ctxDir, true);
  });

  $("#btn-vscode-ctx-cut")?.addEventListener("click", () => {
    const rel = vscodeState.ctxPath || "";
    const isDir = vscodeState.ctxIsDir;
    vscodeHideContextMenu();
    if (rel) vscodeSetClipboard(rel, isDir, "cut");
  });

  $("#btn-vscode-ctx-copy")?.addEventListener("click", () => {
    const rel = vscodeState.ctxPath || "";
    const isDir = vscodeState.ctxIsDir;
    vscodeHideContextMenu();
    if (rel) vscodeSetClipboard(rel, isDir, "copy");
  });

  $("#btn-vscode-ctx-paste")?.addEventListener("click", () => {
    const dstDir = vscodeState.ctxDir || "";
    vscodeHideContextMenu();
    vscodePasteInto(dstDir);
  });

  $("#btn-vscode-ctx-reload")?.addEventListener("click", async () => {
    const rel = vscodeState.ctxPath || "";
    const isDir = vscodeState.ctxIsDir;
    const dir = vscodeState.ctxDir || "";
    vscodeHideContextMenu();
    if (isDir || !rel) {
      vscodeState.dirCache.delete(dir);
      await vscodeLoadDir(dir);
      toast("Reloaded Folder ↺", dir || "/", "info", 1800);
      return;
    }
    const norm = rel.replace(/\\/g, "/").replace(/^\/+/, "");
    const existing = vscodeState.openTabs.find((t) => t.root === vscodeState.activeRoot && t.path === norm);
    if (existing) {
      vscodeState.activeTabKey = existing.key;
      vscodeActivateTabUI();
      await vscodeReloadActiveFile();
    } else {
      await vscodeOpenFile(vscodeState.activeRoot, norm);
    }
  });

  $("#btn-vscode-ctx-refresh")?.addEventListener("click", async () => {
    const dir = vscodeState.ctxDir || "";
    vscodeHideContextMenu();
    vscodeState.dirCache.delete(dir);
    await vscodeLoadDir(dir);
  });

  $("#btn-vscode-ctx-copy-path")?.addEventListener("click", () => {
    const rel = vscodeState.ctxPath || "";
    vscodeHideContextMenu();
    const rootObj = vscodeState.roots.find((r) => r.id === vscodeState.activeRoot);
    const rootBase = String(rootObj?.path || "").replace(/[\\/]+$/, "");
    const fullPath = rootBase ? (rel ? `${rootBase}/${rel}` : rootBase) : (rel || "/");
    vscodeCopyText(fullPath, "Full Path");
  });

  $("#btn-vscode-ctx-copy-rel-path")?.addEventListener("click", () => {
    const rel = vscodeState.ctxPath || "";
    vscodeHideContextMenu();
    vscodeCopyText(rel || "/", "Relative Path");
  });

  $("#btn-vscode-ctx-preview")?.addEventListener("click", async () => {
    const rel = vscodeState.ctxPath || "";
    vscodeHideContextMenu();
    if (!rel) return;
    await vscodeOpenFile(vscodeState.activeRoot, rel);
    vscodeToggleDocPreview(true);
  });

  $("#btn-vscode-ctx-git-diff")?.addEventListener("click", () => {
    const rel = vscodeState.ctxPath || "";
    vscodeHideContextMenu();
    vscodeOpenGitDiffModal(rel, "working");
  });

  $("#btn-vscode-ctx-rename")?.addEventListener("click", () => {
    const rel = vscodeState.ctxPath || "";
    const isDir = vscodeState.ctxIsDir;
    vscodeHideContextMenu();
    if (rel) vscodePromptRename(rel, isDir);
  });

  $("#btn-vscode-ctx-delete")?.addEventListener("click", () => {
    const rel = vscodeState.ctxPath || "";
    const isDir = vscodeState.ctxIsDir;
    vscodeHideContextMenu();
    if (rel) vscodePromptDelete(rel, isDir);
  });

  // Open File Tab Right-Click Context Menu actions
  $("#btn-vscode-tab-close")?.addEventListener("click", async () => {
    const key = vscodeState.ctxTabKey;
    vscodeHideTabContextMenu();
    if (key) await vscodeCloseTabsByKeys([key]);
  });

  $("#btn-vscode-tab-close-others")?.addEventListener("click", async () => {
    const key = vscodeState.ctxTabKey;
    vscodeHideTabContextMenu();
    if (!key) return;
    const keys = vscodeState.openTabs.filter((t) => t.key !== key).map((t) => t.key);
    if (keys.length) await vscodeCloseTabsByKeys(keys, key);
  });

  $("#btn-vscode-tab-close-right")?.addEventListener("click", async () => {
    const key = vscodeState.ctxTabKey;
    vscodeHideTabContextMenu();
    if (!key) return;
    const idx = vscodeState.openTabs.findIndex((t) => t.key === key);
    if (idx === -1) return;
    const keys = vscodeState.openTabs.slice(idx + 1).map((t) => t.key);
    if (keys.length) await vscodeCloseTabsByKeys(keys);
  });

  $("#btn-vscode-tab-close-all")?.addEventListener("click", async () => {
    vscodeHideTabContextMenu();
    const keys = vscodeState.openTabs.map((t) => t.key);
    if (keys.length) await vscodeCloseTabsByKeys(keys);
  });

  $("#btn-vscode-tab-copy-path")?.addEventListener("click", () => {
    const tab = vscodeState.openTabs.find((t) => t.key === vscodeState.ctxTabKey);
    vscodeHideTabContextMenu();
    if (!tab) return;
    const rootObj = vscodeState.roots.find((r) => r.id === tab.root);
    const rootBase = String(rootObj?.path || "").replace(/[\\/]+$/, "");
    const rel = String(tab.path || "").replace(/^\/+/, "");
    const fullPath = rootBase ? (rel ? `${rootBase}/${rel}` : rootBase) : (tab.path || "/");
    vscodeCopyText(fullPath, "Full Path");
  });

  $("#btn-vscode-tab-copy-rel-path")?.addEventListener("click", () => {
    const tab = vscodeState.openTabs.find((t) => t.key === vscodeState.ctxTabKey);
    vscodeHideTabContextMenu();
    if (!tab) return;
    vscodeCopyText(tab.path || "/", "Relative Path");
  });

  // Right-click on active file breadcrumb path -> show Copy Path menu
  $("#vscode-breadcrumb-path")?.addEventListener("contextmenu", (e) => {
    const tab = vscodeGetActiveTab();
    if (!tab) return;
    e.preventDefault();
    const parentDir = tab.path.includes("/") ? tab.path.slice(0, tab.path.lastIndexOf("/")) : "";
    vscodeShowContextMenu(e.clientX, e.clientY, parentDir, tab.path, false);
  });

  document.addEventListener("click", (e) => {
    if (!e.target.closest("#vscode-ctx-menu")) vscodeHideContextMenu();
    if (!e.target.closest("#vscode-editor-ctx-menu")) vscodeHideEditorContextMenu();
    if (!e.target.closest("#vscode-tab-ctx-menu")) vscodeHideTabContextMenu();
    if (!e.target.closest("#vscode-ac-popup")) vscodeHideAutocomplete();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      vscodeHideContextMenu();
      vscodeHideEditorContextMenu();
      vscodeHideTabContextMenu();
      vscodeHideAutocomplete();
      vscodeHideHoverCard();
      $("#vscode-def-picker")?.classList.add("hidden");
      $("#modal-vscode-config")?.classList.add("hidden");
      $("#modal-vscode-git-diff")?.classList.add("hidden");
      $("#modal-vscode-folder")?.classList.add("hidden");
    }
  });

  $("#btn-vscode-diff-close")?.addEventListener("click", () => $("#modal-vscode-git-diff")?.classList.add("hidden"));
  $("#btn-vscode-diff-close-x")?.addEventListener("click", () => $("#modal-vscode-git-diff")?.classList.add("hidden"));
  $("#modal-vscode-git-diff")?.addEventListener("click", (e) => {
    if (e.target && e.target.id === "modal-vscode-git-diff") {
      $("#modal-vscode-git-diff")?.classList.add("hidden");
    }
  });
  document.querySelectorAll("#vscode-diff-mode-bar .src-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const m = btn.dataset.diffMode || "working";
      vscodeLoadGitDiff(m);
    });
  });
  $("#btn-vscode-diff-copy")?.addEventListener("click", () => {
    if (!vscodeState.diffRawText) {
      toast("Git Diff", "Không có nội dung diff để copy.", "info", 2000);
      return;
    }
    vscodeCopyText(vscodeState.diffRawText, "Git Diff");
  });
  $("#btn-vscode-diff-ask-ai")?.addEventListener("click", () => {
    if (!vscodeState.diffRawText) {
      toast("Git Diff", "Không có nội dung diff để gửi AI.", "info", 2000);
      return;
    }
    $("#modal-vscode-git-diff")?.classList.add("hidden");
    const modeLabel = vscodeState.diffMode === "head1" ? "git diff HEAD~1 HEAD" : (vscodeState.diffMode === "staged" ? "git diff --cached" : "git diff");
    const snippet = vscodeState.diffRawText.slice(0, 6000);
    const prompt =
      `Hãy review đoạn ${modeLabel} của \`${vscodeState.diffTargetPath || "/"}\` sau đây — chỉ ra lỗi tiềm ẩn, edge case hoặc gợi ý tối ưu:\n\n\`\`\`diff\n${snippet}\n\`\`\``;
    if (typeof switchTab === "function") switchTab("ai");
    setTimeout(() => {
      const inp = $("#ai-input");
      if (inp) {
        inp.value = prompt;
        inp.focus();
      }
    }, 80);
  });

  $("#btn-vscode-config")?.addEventListener("click", () => vscodeOpenConfigModal());
  $("#btn-vscode-cfg-cancel")?.addEventListener("click", () => $("#modal-vscode-config")?.classList.add("hidden"));
  $("#btn-vscode-cfg-save")?.addEventListener("click", () => vscodeSaveConfigModal());
  $("#btn-vscode-cfg-clean-now")?.addEventListener("click", () => vscodeCleanActiveTrailingSpaces());
  $("#btn-vscode-cfg-format-now")?.addEventListener("click", () => vscodeFormatActiveFileNow(true));
  $("#vscode-sb-problems")?.addEventListener("click", () => vscodeToggleProblemsPanel());
  $("#btn-vscode-problems-close")?.addEventListener("click", () => vscodeToggleProblemsPanel(false));
  $("#btn-vscode-problems-format")?.addEventListener("click", () => vscodeFormatActiveFileNow(false));
  $("#btn-vscode-goto-def")?.addEventListener("click", () => vscodeGoToDefinition());
  $("#btn-vscode-back")?.addEventListener("click", () => vscodeGoBack());
  $("#btn-vscode-tel-b")?.addEventListener("click", () => vscodeRunAospShortcut("tel b", "#btn-aosp-build"));
  $("#btn-vscode-tel-t")?.addEventListener("click", () => vscodeRunAospShortcut("tel t", "#btn-aosp-test"));
  $("#btn-vscode-ask-ai")?.addEventListener("click", () => vscodeAskAI());
  $("#ai-vscode-link-chip")?.addEventListener("click", () => switchTab("vscode"));
  $("#btn-vscode-def-picker-close")?.addEventListener("click", () => $("#vscode-def-picker")?.classList.add("hidden"));

  $("#btn-vscode-ed-goto-def")?.addEventListener("click", () => {
    const sym = vscodeState.edCtxSymbol;
    vscodeHideEditorContextMenu();
    vscodeGoToDefinition(sym);
  });
  $("#btn-vscode-ed-find-refs")?.addEventListener("click", () => {
    const sym = vscodeState.edCtxSymbol;
    vscodeHideEditorContextMenu();
    vscodeFindAllReferences(sym);
  });
  $("#btn-vscode-find")?.addEventListener("click", () => vscodeOpenFindBar(false));
  $("#btn-vscode-outline")?.addEventListener("click", () => vscodeOpenQuickPalette("outline"));
  $("#chk-vscode-structure")?.addEventListener("change", (e) => vscodeToggleStructurePanel(Boolean(e.target.checked)));
  $("#btn-vscode-grep")?.addEventListener("click", () => vscodeOpenQuickPalette("grep"));
  $("#btn-vscode-preview")?.addEventListener("click", () => vscodeToggleDocPreview());
  vscodeWireFindAndPaletteEvents();
  $("#btn-vscode-ed-suggest")?.addEventListener("click", () => {
    vscodeHideEditorContextMenu();
    vscodeTriggerAutocomplete(true);
    $("#vscode-textarea")?.focus();
  });
  $("#btn-vscode-ed-ask-ai")?.addEventListener("click", () => {
    vscodeHideEditorContextMenu();
    vscodeAskAI();
  });
  $("#btn-vscode-ed-git-diff")?.addEventListener("click", () => {
    const tab = vscodeGetActiveTab();
    vscodeHideEditorContextMenu();
    if (tab) vscodeOpenGitDiffModal(tab.path, "working");
  });
  $("#btn-vscode-ed-format")?.addEventListener("click", () => {
    const sel = vscodeState.edCtxSel || { start: 0, end: 0 };
    vscodeHideEditorContextMenu();
    if (sel.end > sel.start) {
      vscodeFormatSelectionAndSave(sel.start, sel.end);
    } else {
      vscodeFormatActiveFileNow(false, true);
    }
  });
  $("#btn-vscode-ed-toggle-comment")?.addEventListener("click", () => {
    const sel = vscodeState.edCtxSel || { start: 0, end: 0 };
    vscodeHideEditorContextMenu();
    vscodeToggleLineComment(sel.start, sel.end);
  });
  $("#btn-vscode-ed-gen-getset")?.addEventListener("click", () => {
    const sel = vscodeState.edCtxSel || { start: 0, end: 0 };
    const sym = vscodeState.edCtxSymbol || "";
    vscodeHideEditorContextMenu();
    vscodeOpenGenerateModal(sel.start, sel.end, sym);
  });
  $("#btn-vscode-ed-preview")?.addEventListener("click", () => {
    vscodeHideEditorContextMenu();
    vscodeToggleDocPreview();
  });
  $("#btn-vscode-ed-go-back")?.addEventListener("click", () => {
    vscodeHideEditorContextMenu();
    vscodeGoBack();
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
    vscodeTriggerAutocomplete(false);
    vscodeScheduleDiagnostics(false);
  });

  ta?.addEventListener("scroll", () => {
    if (hi) {
      hi.scrollTop = ta.scrollTop;
      hi.scrollLeft = ta.scrollLeft;
    }
    if (gutter) {
      gutter.scrollTop = ta.scrollTop;
    }
    vscodeHideAutocomplete();
    vscodeHideHoverCard();
  });

  ta?.addEventListener("mousemove", (e) => vscodeHandleEditorHoverMove(ta, e));
  ta?.addEventListener("mouseleave", () => vscodeHideHoverCard());
  document.addEventListener("keyup", (e) => {
    if (e.key === "Control" || e.key === "Meta") vscodeHideHoverCard();
  });

  ta?.addEventListener("keyup", () => vscodeUpdateCursorPos());
  ta?.addEventListener("click", (e) => {
    vscodeUpdateCursorPos();
    if (e.ctrlKey || e.metaKey) {
      // Ctrl+Click -> Go to Definition!
      const sym = _vscodeWordAtMouse(ta, e) || vscodeWordAtCursor();
      if (sym) {
        e.preventDefault();
        vscodeGoToDefinition(sym);
      }
    }
  });

  // Right-click inside code editor -> Go to Definition / Trigger Suggest / Format & Save
  ta?.addEventListener("contextmenu", (e) => {
    const tab = vscodeGetActiveTab();
    if (!tab) return;
    e.preventDefault();
    const fullText = ta.value || "";
    const selStart = ta.selectionStart || 0;
    const selEnd = ta.selectionEnd || 0;
    const selWord = selEnd > selStart ? fullText.slice(selStart, selEnd).trim() : "";
    let sym = "";
    let symLine = "";
    if (/^[A-Za-z_][A-Za-z0-9_]*$/.test(selWord)) {
      sym = selWord;
      symLine = _vscodeLineTextAtOffset(fullText, selStart);
    } else {
      const hit = _vscodeWordAndLineAtMouse(ta, e);
      if (hit.word) {
        sym = hit.word;
        symLine = hit.lineText;
      } else {
        sym = vscodeWordAtCursor();
        symLine = _vscodeLineTextAtOffset(fullText, selStart);
      }
    }
    const isDefSite = Boolean(sym && _vscodeIsSymbolDefinitionOnLine(symLine, sym, tab.lang));
    vscodeState.edCtxSymbol = sym;
    vscodeState.edCtxSel = { start: selStart, end: selEnd };
    vscodeShowEditorContextMenu(e.clientX, e.clientY, sym, isDefSite);
  });

  ta?.addEventListener("keydown", (e) => {
    // Autocomplete popup keyboard navigation
    if (vscodeState.acVisible) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        vscodeState.acIndex = (vscodeState.acIndex + 1) % vscodeState.acItems.length;
        vscodeRenderAutocomplete();
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        vscodeState.acIndex = (vscodeState.acIndex - 1 + vscodeState.acItems.length) % vscodeState.acItems.length;
        vscodeRenderAutocomplete();
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        vscodeAcceptAutocomplete(vscodeState.acIndex);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        vscodeHideAutocomplete();
        return;
      }
    }

    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      vscodeSaveActiveFile();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key === "/") {
      e.preventDefault();
      vscodeToggleLineComment(ta.selectionStart, ta.selectionEnd);
      return;
    }
    if (e.shiftKey && e.altKey && e.key.toLowerCase() === "f") {
      e.preventDefault();
      if (ta.selectionEnd > ta.selectionStart) {
        vscodeFormatSelectionAndSave(ta.selectionStart, ta.selectionEnd);
      } else {
        vscodeFormatActiveFileNow(false, true);
      }
      return;
    }
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "f") {
      e.preventDefault();
      vscodeOpenFindBar(false);
      return;
    }
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "h") {
      e.preventDefault();
      vscodeOpenFindBar(true);
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && !e.altKey && e.key.toLowerCase() === "f") {
      e.preventDefault();
      vscodeOpenQuickPalette("grep");
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && !e.altKey && e.key.toLowerCase() === "o") {
      e.preventDefault();
      vscodeOpenQuickPalette("outline");
      return;
    }
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "g") {
      e.preventDefault();
      vscodeOpenQuickPalette("line");
      return;
    }
    if (e.shiftKey && e.key === "F12") {
      e.preventDefault();
      vscodeFindAllReferences();
      return;
    }
    if (e.key === "F12") {
      e.preventDefault();
      vscodeGoToDefinition();
      return;
    }
    if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && (e.key === "ArrowUp" || e.key === "ArrowDown")) {
      e.preventDefault();
      vscodeMoveSelectedLines(e.key === "ArrowUp" ? -1 : 1);
      return;
    }
    if (e.altKey && e.shiftKey && !e.ctrlKey && !e.metaKey && e.key === "ArrowDown") {
      e.preventDefault();
      vscodeDuplicateSelectedLines();
      return;
    }
    if (e.altKey && e.key === "ArrowLeft") {
      e.preventDefault();
      vscodeGoBack();
      return;
    }
    if (e.ctrlKey && e.code === "Space") {
      e.preventDefault();
      vscodeTriggerAutocomplete(true);
      return;
    }
    if (e.shiftKey && !e.ctrlKey && !e.altKey && e.key === "F6") {
      e.preventDefault();
      vscodeRenameSymbolInFile();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.altKey && !e.shiftKey && e.key.toLowerCase() === "t") {
      e.preventDefault();
      vscodeSurroundSelectionWith(ta.selectionStart, ta.selectionEnd);
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.altKey && !e.shiftKey && e.key.toLowerCase() === "o") {
      e.preventDefault();
      vscodeOptimizeImports();
      return;
    }
    if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.key === "Enter") {
      if (_vscodeAutoImportState.candidates.length > 0) {
        e.preventDefault();
        vscodeInsertAutoImport(_vscodeAutoImportState.candidates[0].fqn);
        return;
      }
    }
    if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.key.toLowerCase() === "o") {
      e.preventDefault();
      vscodeSwitchHeaderSource();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "e") {
      e.preventDefault();
      vscodeOpenQuickPalette("recent");
      return;
    }
    if (e.key === "F11" && !e.ctrlKey && !e.altKey) {
      e.preventDefault();
      if (e.shiftKey) vscodeOpenQuickPalette("bookmarks");
      else vscodeToggleBookmarkAtCursor();
      return;
    }
    if (e.altKey && !e.ctrlKey && !e.metaKey && e.key === "Insert") {
      e.preventDefault();
      vscodeOpenGenerateModal(ta.selectionStart, ta.selectionEnd);
      return;
    }
    if (e.altKey && !e.ctrlKey && !e.metaKey && (e.key === "\\" || e.code === "Backslash")) {
      e.preventDefault();
      vscodeTriggerAIInlineSuggest();
      return;
    }
    if (e.key === "Escape" && _vscodeInlineState.active) {
      e.preventDefault();
      vscodeDismissAIInlineSuggest();
      return;
    }
    const tabSize = vscodeState.editorCfg.tabSize || 4;
    const indentUnit = " ".repeat(tabSize);

    if (e.key === "Tab") {
      e.preventDefault();
      // 1. Accept pending AI Inline Suggestion on Tab
      if (!e.shiftKey && _vscodeInlineState.active && _vscodeInlineState.text) {
        vscodeAcceptAIInlineSuggest();
        return;
      }
      const start = ta.selectionStart;
      const end = ta.selectionEnd;
      const val = ta.value;
      // 2. Try zero-token Code Snippet expansion (logd, fori, tryc, testm, ...)
      if (!e.shiftKey && start === end) {
        const tab = vscodeGetActiveTab();
        if (tab && !tab.readonly && vscodeTryExpandSnippet(ta, tab)) {
          return;
        }
      }
      const hasMultiLineSel = end > start && val.slice(start, end).includes("\n");
      if (hasMultiLineSel || e.shiftKey) {
        const lineStart = val.lastIndexOf("\n", start - 1) + 1;
        const effEnd = (end > lineStart && val[end - 1] === "\n") ? end - 1 : end;
        const nextNl = val.indexOf("\n", effEnd);
        const lineEnd = nextNl === -1 ? val.length : nextNl;
        const block = val.slice(lineStart, lineEnd);
        const eol = block.includes("\r\n") ? "\r\n" : "\n";
        const lines = block.split(/\r?\n/);
        let nextLines;
        if (e.shiftKey) {
          nextLines = lines.map((ln) => {
            if (ln.startsWith(indentUnit)) return ln.slice(tabSize);
            if (ln.startsWith("\t")) return ln.slice(1);
            const sp = (ln.match(/^ +/) || [""])[0].length;
            return sp > 0 ? ln.slice(Math.min(tabSize, sp)) : ln;
          });
        } else {
          nextLines = lines.map((ln) => (ln.length > 0 ? indentUnit + ln : ln));
        }
        const nextBlock = nextLines.join(eol);
        ta.value = val.slice(0, lineStart) + nextBlock + val.slice(lineEnd);
        if (end > start) {
          ta.selectionStart = lineStart;
          ta.selectionEnd = lineStart + nextBlock.length;
        } else {
          const delta = nextBlock.length - block.length;
          ta.selectionStart = ta.selectionEnd = Math.max(lineStart, start + delta);
        }
        ta.dispatchEvent(new Event("input"));
        return;
      }
      ta.value = val.substring(0, start) + indentUnit + val.substring(end);
      ta.selectionStart = ta.selectionEnd = start + indentUnit.length;
      ta.dispatchEvent(new Event("input"));
      return;
    }

    if (e.key === "Enter" && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const tab = vscodeGetActiveTab();
      if (tab && !tab.readonly) {
        e.preventDefault();
        const start = ta.selectionStart;
        const end = ta.selectionEnd;
        const val = ta.value;
        const lineStart = val.lastIndexOf("\n", start - 1) + 1;
        const beforeCursorOnLine = val.slice(lineStart, start);
        const baseIndent = (beforeCursorOnLine.match(/^[ \t]*/) || [""])[0];
        const trimmedBefore = beforeCursorOnLine.trimEnd();
        const afterCursor = val.slice(end);
        const nextBraceMatch = afterCursor.match(/^([ \t]*)\}/);
        const isPy = tab.lang === "python";

        // Case 1: Enter between '{' and '}' -> expand block & align '}' with opening line
        if (trimmedBefore.endsWith("{") && nextBraceMatch) {
          const skipSpaces = nextBraceMatch[1].length;
          const innerIndent = baseIndent + indentUnit;
          const insert = `\n${innerIndent}\n${baseIndent}`;
          ta.value = val.slice(0, start) + insert + val.slice(end + skipSpaces);
          const cursorPos = start + 1 + innerIndent.length;
          ta.selectionStart = ta.selectionEnd = cursorPos;
          ta.dispatchEvent(new Event("input"));
          return;
        }

        // Case 2: Line ends with block opener ('{', '(', '[', or Python ':') -> indent +1 level
        const opensBlock =
          trimmedBefore.endsWith("{") ||
          trimmedBefore.endsWith("(") ||
          trimmedBefore.endsWith("[") ||
          (isPy && trimmedBefore.endsWith(":"));
        const nextIndent = opensBlock ? baseIndent + indentUnit : baseIndent;
        ta.value = val.slice(0, start) + "\n" + nextIndent + afterCursor;
        const cursorPos = start + 1 + nextIndent.length;
        ta.selectionStart = ta.selectionEnd = cursorPos;
        ta.dispatchEvent(new Event("input"));
        return;
      }
    }

    if (e.key === "}" && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const tab = vscodeGetActiveTab();
      if (tab && !tab.readonly && ta.selectionStart === ta.selectionEnd) {
        const start = ta.selectionStart;
        const val = ta.value;
        const lineStart = val.lastIndexOf("\n", start - 1) + 1;
        const beforeCursorOnLine = val.slice(lineStart, start);
        // Only auto-align when '}' is the first non-whitespace char on the line
        if (/^[ \t]+$/.test(beforeCursorOnLine)) {
          e.preventDefault();
          // Find matching opening '{' backward to match its exact indentation
          let depth = 0;
          let targetIndent = null;
          for (let i = lineStart - 1; i >= 0; i--) {
            const ch = val[i];
            if (ch === "}") depth++;
            else if (ch === "{") {
              if (depth === 0) {
                const openLineStart = val.lastIndexOf("\n", i - 1) + 1;
                targetIndent = (val.slice(openLineStart, i).match(/^[ \t]*/) || [""])[0];
                break;
              }
              depth--;
            }
          }
          if (targetIndent === null) {
            // Fallback: dedent by one tabSize
            targetIndent = beforeCursorOnLine.endsWith(indentUnit)
              ? beforeCursorOnLine.slice(0, -tabSize)
              : beforeCursorOnLine.replace(/ {1,4}$|\t$/, "");
          }
          ta.value = val.slice(0, lineStart) + targetIndent + "}" + val.slice(start);
          ta.selectionStart = ta.selectionEnd = lineStart + targetIndent.length + 1;
          ta.dispatchEvent(new Event("input"));
          return;
        }
      }
    }
  });
}

async function vscodeRunAospShortcut(cmd, aospBtnSelector) {
  if (typeof runAospCommand !== "function") {
    toast("AOSP Center", `Không tìm thấy handler chạy lệnh '${cmd}'.`, "err", 3000);
    return;
  }
  const btnId = cmd === "tel b" ? "#btn-vscode-tel-b" : "#btn-vscode-tel-t";
  const btn = $(btnId);
  const origLabel = btn ? btn.textContent : cmd;
  if (btn) {
    btn.disabled = true;
    btn.textContent = `⏳ ${cmd}…`;
  }
  toast(`Đang chạy '${cmd}' 🔨`, "Log đang in trực tiếp bên tab AOSP — bạn cứ tiếp tục code tại đây.", "info", 2800);
  try {
    await runAospCommand(cmd, $(aospBtnSelector));
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = origLabel;
    }
  }
}

function vscodeSetFontSize(sz, persist = true) {
  const clamped = Math.max(10, Math.min(22, Number(sz) || 13));
  vscodeState.fontSize = clamped;
  vscodeState.editorCfg.fontSize = clamped;
  const wrap = $("#vscode-editor-wrap");
  if (wrap) {
    wrap.style.setProperty("--vscode-font-size", `${clamped}px`);
    wrap.style.setProperty("--vscode-line-height", `${Math.round(clamped * 1.54)}px`);
  }
  const lbl = $("#vscode-cfg-font-val");
  if (lbl) lbl.textContent = `${clamped}px`;
  if (persist) {
    try {
      localStorage.setItem(VSCODE_EDITOR_CFG_KEY, JSON.stringify(vscodeState.editorCfg));
    } catch { /* ignore */ }
  }
}

const VSCODE_SESSION_KEY = "telua_vscode_session_v1";

function vscodeSaveSession() {
  try {
    const activeTab = vscodeGetActiveTab();
    const payload = {
      activeRoot: vscodeState.activeRoot || "",
      activeFile: activeTab ? { root: activeTab.root, path: activeTab.path } : null,
      openFiles: (vscodeState.openTabs || [])
        .filter((t) => t.root && t.path)
        .map((t) => ({ root: t.root, path: t.path }))
        .slice(0, 20),
      expandedDirs: Array.from(vscodeState.expandedDirs).slice(0, 20),
    };
    localStorage.setItem(VSCODE_SESSION_KEY, JSON.stringify(payload));
  } catch { /* ignore */ }
}

function vscodeLoadSavedSession() {
  try {
    const raw = localStorage.getItem(VSCODE_SESSION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch {
    return null;
  }
}

/* ---------------- Explorer API & Tree Rendering ---------------- */
async function vscodeLoadInfo(keepRoot = "") {
  try {
    const saved = vscodeLoadSavedSession();
    const data = await api("/api/code/info");
    vscodeState.roots = data.roots || [];
    const sel = $("#vscode-root-select");
    if (sel) {
      sel.innerHTML = vscodeState.roots.map((r) => {
        const badge = r.exists ? "" : " [không tồn tại]";
        return `<option value="${r.id}">${vscodeEscapeHtml(r.label + badge)}</option>`;
      }).join("");
    }
    const preferredRoot = keepRoot || (saved?.activeRoot || "");
    const targetRoot = (preferredRoot && vscodeState.roots.some((r) => r.id === preferredRoot))
      ? preferredRoot
      : (data.default_root || vscodeState.roots[0]?.id || "toolkit");
    vscodeState.activeRoot = targetRoot;
    if (sel) sel.value = targetRoot;
    vscodeUpdateRootPathLabel();
    await vscodeLoadDir("");

    // Restore expanded folders & previously active file on initial page load / F5
    if (saved && saved.activeRoot === targetRoot && vscodeState.openTabs.length === 0) {
      const dirsToExpand = new Set(Array.isArray(saved.expandedDirs) ? saved.expandedDirs.slice(0, 15) : []);
      if (saved.activeFile && saved.activeFile.root === targetRoot && saved.activeFile.path) {
        const parts = String(saved.activeFile.path).replace(/\\/g, "/").split("/");
        let acc = "";
        for (let i = 0; i < parts.length - 1; i++) {
          acc = acc ? `${acc}/${parts[i]}` : parts[i];
          dirsToExpand.add(acc);
        }
      }
      // Sort shallowest first so parent dirs load before children
      const sortedDirs = Array.from(dirsToExpand).filter(Boolean).sort((a, b) => a.split("/").length - b.split("/").length);
      for (const d of sortedDirs) {
        vscodeState.expandedDirs.add(d);
        await vscodeLoadDir(d);
      }
      const openList = Array.isArray(saved.openFiles) ? saved.openFiles : [];
      for (const f of openList) {
        if (f && f.root === targetRoot && f.path) {
          await vscodeOpenFile(targetRoot, f.path);
        }
      }
      if (saved.activeFile && saved.activeFile.root === targetRoot && saved.activeFile.path) {
        await vscodeOpenFile(targetRoot, saved.activeFile.path);
        const activeRow = document.querySelector("#vscode-tree .vscode-tree-row.active");
        if (activeRow && typeof activeRow.scrollIntoView === "function") {
          activeRow.scrollIntoView({ block: "nearest" });
        }
      }
    }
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
  const rmBtn = $("#btn-vscode-remove-folder");
  if (rmBtn) rmBtn.classList.toggle("hidden", !(r && r.custom));

  // Only show AOSP build/test group (tel b / tel t) when working in an AOSP root;
  // hide it cleanly for custom opened folders (Python, JS, C++, general projects) & toolkit.
  const isAospRoot = Boolean(r && !r.custom && (r.id === "project" || r.id === "aosp"));
  $("#vscode-aosp-group")?.classList.toggle("hidden", !isAospRoot);
  $("#btn-vscode-tel-b")?.classList.toggle("hidden", !isAospRoot);
  $("#btn-vscode-tel-t")?.classList.toggle("hidden", !isAospRoot);
}

/* ---------------- Open / Add Custom Project Folder Browser ---------------- */
const _vscodeFolderState = {
  current: "",
  parent: "",
  home: "",
};

async function vscodeOpenFolderModal() {
  const modal = $("#modal-vscode-folder");
  if (!modal) return;
  modal.classList.remove("hidden");
  const lblInput = $("#vscode-folder-label-input");
  if (lblInput) lblInput.value = "";
  vscodeRenderSavedCustomWorkspaces();
  const activeR = vscodeState.roots.find((x) => x.id === vscodeState.activeRoot);
  const startPath = (activeR && activeR.exists && activeR.custom) ? activeR.path : "";
  await vscodeBrowseServerDir(startPath);
}

async function vscodeBrowseServerDir(dirPath) {
  const listEl = $("#vscode-folder-browser-list");
  const pathInput = $("#vscode-folder-path-input");
  if (listEl) listEl.innerHTML = `<div class="meta" style="padding:12px;">⏳ Đang đọc thư mục…</div>`;
  try {
    const qs = new URLSearchParams();
    if (dirPath && String(dirPath).trim()) qs.set("path", String(dirPath).trim());
    const data = await api(`/api/code/browse-dirs?${qs.toString()}`);
    _vscodeFolderState.current = data.current || "";
    _vscodeFolderState.parent = data.parent || "";
    _vscodeFolderState.home = data.home || "";
    if (pathInput) pathInput.value = _vscodeFolderState.current;
    const upBtn = $("#btn-vscode-folder-up");
    if (upBtn) upBtn.disabled = !_vscodeFolderState.parent;

    const dirs = data.dirs || [];
    if (!dirs.length) {
      if (listEl) listEl.innerHTML = `<div class="meta" style="padding:12px;">(Không có thư mục con nào. Bạn có thể bấm <b>📂 Open This Folder</b> để mở thư mục hiện tại.)</div>`;
      return;
    }
    if (listEl) {
      listEl.innerHTML = dirs.map((d) => `
        <div class="vscode-folder-item" data-dir-path="${vscodeEscapeHtml(d.path)}">
          <span class="mono">📁 ${vscodeEscapeHtml(d.name)}</span>
          <span style="display:inline-flex;align-items:center;gap:6px;">
            ${d.has_git ? `<span class="tag" style="font-size:9.5px;color:#3fb950;">git</span>` : ""}
            <button type="button" class="btn btn-xs ghost vscode-folder-pick-btn" data-pick-path="${vscodeEscapeHtml(d.path)}" title="Mở ngay thư mục này">Open</button>
          </span>
        </div>
      `).join("");
      listEl.querySelectorAll(".vscode-folder-item").forEach((row) => {
        row.addEventListener("click", (e) => {
          if (e.target.closest(".vscode-folder-pick-btn")) return;
          vscodeBrowseServerDir(row.dataset.dirPath);
        });
      });
      listEl.querySelectorAll(".vscode-folder-pick-btn").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const lbl = ($("#vscode-folder-label-input")?.value || "").trim();
          vscodeAddAndOpenFolder(btn.dataset.pickPath, lbl);
        });
      });
    }
  } catch (err) {
    if (listEl) listEl.innerHTML = `<div class="meta" style="padding:12px;color:#f85149;">⚠️ ${vscodeEscapeHtml(err.message)}</div>`;
  }
}

function vscodeRenderSavedCustomWorkspaces() {
  const wrap = $("#vscode-saved-ws-wrap");
  const list = $("#vscode-saved-ws-list");
  if (!wrap || !list) return;
  const customs = (vscodeState.roots || []).filter((r) => r.custom);
  if (!customs.length) {
    wrap.classList.add("hidden");
    list.innerHTML = "";
    return;
  }
  wrap.classList.remove("hidden");
  list.innerHTML = customs.map((r) => `
    <span class="vscode-saved-ws-chip" data-ws-id="${vscodeEscapeHtml(r.id)}" title="${vscodeEscapeHtml(r.path)}">
      <span>${vscodeEscapeHtml(r.label)}</span>
      <button type="button" class="vscode-saved-ws-del" data-ws-del="${vscodeEscapeHtml(r.id)}" data-ws-label="${vscodeEscapeHtml(r.label)}" title="Gỡ khỏi danh sách">✕</button>
    </span>
  `).join("");
  list.querySelectorAll(".vscode-saved-ws-chip").forEach((chip) => {
    chip.addEventListener("click", async (e) => {
      if (e.target.closest(".vscode-saved-ws-del")) return;
      $("#modal-vscode-folder")?.classList.add("hidden");
      vscodeState.expandedDirs.clear();
      vscodeState.dirCache.clear();
      await vscodeLoadInfo(chip.dataset.wsId);
      vscodeSaveSession();
      vscodeSyncActiveRootToAI(true);
    });
  });
  list.querySelectorAll(".vscode-saved-ws-del").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      await vscodeRemoveCustomWorkspace(btn.dataset.wsDel, btn.dataset.wsLabel);
      vscodeRenderSavedCustomWorkspaces();
    });
  });
}

async function vscodeAddAndOpenFolder(dirPath, label = "") {
  if (!dirPath) {
    toast("Open Folder", "Vui lòng chọn hoặc nhập đường dẫn thư mục.", "warn", 2500);
    return;
  }
  try {
    const res = await api("/api/code/workspaces", {
      method: "POST",
      body: JSON.stringify({ path: dirPath, label }),
    });
    if (!res?.ok || !res.workspace) throw new Error(res?.error || "Không thể mở thư mục.");
    $("#modal-vscode-folder")?.classList.add("hidden");
    vscodeState.expandedDirs.clear();
    vscodeState.dirCache.clear();
    await vscodeLoadInfo(res.workspace.id);
    vscodeSaveSession();
    vscodeSyncActiveRootToAI(true);
    toast("Workspace Opened 📂", `Đã mở ${res.workspace.path}`, "ok", 3000);
  } catch (err) {
    toast("Open Folder Failed ❌", err.message, "danger", 5000);
  }
}

async function vscodeRemoveCustomWorkspace(wsId, label = "") {
  const ok = await confirmDialog({
    title: "Gỡ Workspace tùy chỉnh?",
    message: `Gỡ '${label || wsId}' khỏi danh sách thư mục Visual Code? (File trên đĩa vẫn giữ nguyên.)`,
    confirmText: "Gỡ khỏi danh sách",
    icon: "🗑",
  });
  if (!ok) return;
  try {
    const res = await api(`/api/code/workspaces/${encodeURIComponent(wsId)}`, { method: "DELETE" });
    if (!res?.ok) throw new Error(res?.error || "Không thể gỡ workspace.");
    vscodeState.expandedDirs.clear();
    vscodeState.dirCache.clear();
    const nextRoot = vscodeState.activeRoot === wsId ? (res.default_root || "toolkit") : vscodeState.activeRoot;
    await vscodeLoadInfo(nextRoot);
    vscodeSaveSession();
    toast("Workspace Removed", `Đã gỡ '${label || wsId}'.`, "ok", 2500);
  } catch (err) {
    toast("Remove Failed ❌", err.message, "danger", 4000);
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
      vscodeShowContextMenu(e.clientX, e.clientY, targetDir, path, isDir);
    });
  });
}

async function vscodeCopyText(text, label = "Path") {
  const val = String(text || "");
  if (!val) return;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(val);
    } else {
      throw new Error("clipboard api unavailable");
    }
  } catch {
    const ta = document.createElement("textarea");
    ta.value = val;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); } catch { /* ignore */ }
    ta.remove();
  }
  toast(`Đã Copy ${label} 📋`, val, "ok", 2400);
}

function vscodeShowContextMenu(x, y, targetDir, itemPath = "", isDir = true) {
  const menu = $("#vscode-ctx-menu");
  if (!menu) return;
  vscodeState.ctxDir = targetDir || "";
  vscodeState.ctxPath = itemPath || targetDir || "";
  vscodeState.ctxIsDir = Boolean(isDir);
  const hdr = $("#vscode-ctx-target");
  if (hdr) {
    const displayPath = vscodeState.ctxPath;
    const icon = vscodeState.ctxIsDir ? "📁" : "📄";
    hdr.textContent = displayPath ? `${icon} ${displayPath}` : "📁 / (Root)";
  }
  const canModifyTarget = Boolean(vscodeState.ctxPath);
  const cutBtn = $("#btn-vscode-ctx-cut");
  if (cutBtn) cutBtn.disabled = !canModifyTarget;
  const copyBtn = $("#btn-vscode-ctx-copy");
  if (copyBtn) copyBtn.disabled = !canModifyTarget;
  const pasteBtn = $("#btn-vscode-ctx-paste");
  if (pasteBtn) {
    const cb = vscodeState.clipboard;
    const canPaste = Boolean(cb && cb.root === vscodeState.activeRoot && cb.path);
    pasteBtn.disabled = !canPaste;
    pasteBtn.textContent = canPaste
      ? `📥 Paste (${cb.action === "cut" ? "Move" : "Copy"} ${cb.name})`
      : "📥 Paste";
  }
  const prevBtn = $("#btn-vscode-ctx-preview");
  if (prevBtn) {
    const isDocFile = !isDir && /\.(md|markdown|rst)$/i.test(String(itemPath || ""));
    prevBtn.classList.toggle("hidden", !isDocFile);
  }
  const reloadBtn = $("#btn-vscode-ctx-reload");
  if (reloadBtn) {
    reloadBtn.textContent = isDir ? "↺ Reload Folder" : "↺ Reload File from Disk";
  }
  const diffBtn = $("#btn-vscode-ctx-git-diff");
  if (diffBtn) {
    if (!vscodeState.ctxPath) {
      diffBtn.textContent = "🔀 Git Diff (Toàn bộ Root / Repo)";
    } else if (vscodeState.ctxIsDir) {
      diffBtn.textContent = "🔀 Git Diff (Toàn bộ thư mục này)";
    } else {
      diffBtn.textContent = "🔀 Git Diff (Working / HEAD~1)";
    }
  }
  const renameBtn = $("#btn-vscode-ctx-rename");
  if (renameBtn) renameBtn.disabled = !canModifyTarget;
  const deleteBtn = $("#btn-vscode-ctx-delete");
  if (deleteBtn) deleteBtn.disabled = !canModifyTarget;
  menu.classList.remove("hidden");
  const mw = menu.offsetWidth || 210;
  const mh = menu.offsetHeight || 290;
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

function vscodeSetClipboard(relPath, isDir, action = "copy") {
  const cleanRel = String(relPath || "").replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
  if (!cleanRel) return;
  const name = cleanRel.includes("/") ? cleanRel.slice(cleanRel.lastIndexOf("/") + 1) : cleanRel;
  vscodeState.clipboard = {
    root: vscodeState.activeRoot,
    path: cleanRel,
    name,
    isDir: Boolean(isDir),
    action: action === "cut" ? "cut" : "copy",
  };
  toast(
    action === "cut" ? "Đã Cut ✂️" : "Đã Copy 📑",
    `${isDir ? "📁" : "📄"} ${cleanRel} — chuột phải vào thư mục đích chọn Paste.`,
    "info",
    2600
  );
}

async function vscodePasteInto(dstDir) {
  const cb = vscodeState.clipboard;
  if (!cb || cb.root !== vscodeState.activeRoot || !cb.path) {
    toast("Visual Code", "Chưa có file/thư mục nào được Cut hoặc Copy.", "info", 2200);
    return;
  }
  const cleanDst = String(dstDir || "").replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
  const oldParent = cb.path.includes("/") ? cb.path.slice(0, cb.path.lastIndexOf("/")) : "";

  try {
    const res = await api("/api/code/paste", {
      method: "POST",
      body: JSON.stringify({
        root: vscodeState.activeRoot,
        src_path: cb.path,
        dst_dir: cleanDst,
        action: cb.action,
      }),
    });
    const newRel = res.path;
    const rootId = vscodeState.activeRoot;

    if (cb.action === "cut") {
      // Update any open tabs affected by the move
      const oldPrefix = `${cb.path}/`;
      const newPrefix = `${newRel}/`;
      for (const t of vscodeState.openTabs) {
        if (t.root !== rootId) continue;
        if (t.path === cb.path) {
          const oldKey = t.key;
          t.path = newRel;
          t.name = res.name || t.name;
          t.key = `${rootId}::${newRel}`;
          if (vscodeState.activeTabKey === oldKey) vscodeState.activeTabKey = t.key;
        } else if (cb.isDir && t.path.startsWith(oldPrefix)) {
          const oldKey = t.key;
          t.path = newPrefix + t.path.slice(oldPrefix.length);
          t.key = `${rootId}::${t.path}`;
          if (vscodeState.activeTabKey === oldKey) vscodeState.activeTabKey = t.key;
        }
      }
      if (cb.isDir) {
        vscodeState.dirCache.delete(cb.path);
        if (vscodeState.expandedDirs.has(cb.path)) {
          vscodeState.expandedDirs.delete(cb.path);
          vscodeState.expandedDirs.add(newRel);
        }
      }
      vscodeState.clipboard = null;
      vscodeState.dirCache.delete(oldParent);
      if (oldParent !== cleanDst) await vscodeLoadDir(oldParent);
    }

    if (cleanDst) vscodeState.expandedDirs.add(cleanDst);
    vscodeState.dirCache.delete(cleanDst);
    await vscodeLoadDir(cleanDst);
    vscodeActivateTabUI();
    toast(
      cb.action === "cut" ? "Đã di chuyển (Move) 📥" : "Đã sao chép (Copy) 📥",
      `${cb.name} → ${newRel}`,
      "ok",
      2800
    );
  } catch (err) {
    toast("Paste thất bại", err.message, "err", 4500);
  }
}

async function vscodePromptRename(relPath, isDir) {
  const cleanRel = String(relPath || "").replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
  if (!cleanRel) return;
  const oldName = cleanRel.includes("/") ? cleanRel.slice(cleanRel.lastIndexOf("/") + 1) : cleanRel;
  const parentDir = cleanRel.includes("/") ? cleanRel.slice(0, cleanRel.lastIndexOf("/")) : "";
  const label = isDir ? "thư mục" : "file";
  const raw = window.prompt(`Đổi tên ${label} '${oldName}':`, oldName);
  if (raw === null) return;
  const newName = raw.trim();
  if (!newName || newName === oldName) return;

  try {
    const res = await api("/api/code/rename", {
      method: "POST",
      body: JSON.stringify({
        root: vscodeState.activeRoot,
        path: cleanRel,
        new_name: newName,
      }),
    });
    const newRel = res.path || (parentDir ? `${parentDir}/${newName}` : newName);

    // Update any open tabs affected by this rename (file itself or files inside renamed folder)
    const rootId = vscodeState.activeRoot;
    const oldPrefix = `${cleanRel}/`;
    const newPrefix = `${newRel}/`;
    for (const t of vscodeState.openTabs) {
      if (t.root !== rootId) continue;
      if (t.path === cleanRel) {
        const oldKey = t.key;
        t.path = newRel;
        t.name = res.name || newName;
        if (res.lang) t.lang = res.lang;
        t.key = `${rootId}::${newRel}`;
        if (vscodeState.activeTabKey === oldKey) vscodeState.activeTabKey = t.key;
      } else if (isDir && t.path.startsWith(oldPrefix)) {
        const oldKey = t.key;
        t.path = newPrefix + t.path.slice(oldPrefix.length);
        t.key = `${rootId}::${t.path}`;
        if (vscodeState.activeTabKey === oldKey) vscodeState.activeTabKey = t.key;
      }
    }

    // Refresh folder caches & expanded dirs
    if (isDir) {
      vscodeState.dirCache.delete(cleanRel);
      if (vscodeState.expandedDirs.has(cleanRel)) {
        vscodeState.expandedDirs.delete(cleanRel);
        vscodeState.expandedDirs.add(newRel);
      }
    }
    vscodeState.dirCache.delete(parentDir);
    await vscodeLoadDir(parentDir);
    vscodeActivateTabUI();
    toast("Đã đổi tên ✏️", `${oldName} → ${newName}`, "ok", 2600);
  } catch (err) {
    toast("Đổi tên thất bại", err.message, "err", 4500);
  }
}

async function vscodePromptDelete(relPath, isDir) {
  const cleanRel = String(relPath || "").replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
  if (!cleanRel) return;
  const parentDir = cleanRel.includes("/") ? cleanRel.slice(0, cleanRel.lastIndexOf("/")) : "";
  const kindLabel = isDir ? "thư mục (và toàn bộ file bên trong)" : "file";

  const ok = typeof confirmDialog === "function"
    ? await confirmDialog({
      title: isDir ? "🗑 Xóa thư mục" : "🗑 Xóa file",
      message: `Bạn có chắc muốn xóa ${kindLabel}:\n"${cleanRel}"?\nHành động này không thể hoàn tác.`,
      confirmText: "🗑 Xác nhận xóa",
      icon: "🗑",
    })
    : window.confirm(`Bạn có chắc muốn xóa ${kindLabel} "${cleanRel}"?`);
  if (!ok) return;

  try {
    await api("/api/code/delete", {
      method: "POST",
      body: JSON.stringify({
        root: vscodeState.activeRoot,
        path: cleanRel,
      }),
    });

    // Close any open tabs for the deleted file or inside the deleted folder
    const rootId = vscodeState.activeRoot;
    const prefix = `${cleanRel}/`;
    const beforeLen = vscodeState.openTabs.length;
    vscodeState.openTabs = vscodeState.openTabs.filter((t) => {
      if (t.root !== rootId) return true;
      if (t.path === cleanRel) return false;
      if (isDir && t.path.startsWith(prefix)) return false;
      return true;
    });
    if (vscodeState.openTabs.length !== beforeLen) {
      const stillActive = vscodeState.openTabs.some((t) => t.key === vscodeState.activeTabKey);
      if (!stillActive) {
        vscodeState.activeTabKey = vscodeState.openTabs.length
          ? vscodeState.openTabs[vscodeState.openTabs.length - 1].key
          : null;
      }
    }

    if (isDir) {
      vscodeState.dirCache.delete(cleanRel);
      vscodeState.expandedDirs.delete(cleanRel);
    }
    vscodeState.dirCache.delete(parentDir);
    await vscodeLoadDir(parentDir);
    vscodeActivateTabUI();
    toast("Đã xóa 🗑", cleanRel, "ok", 2600);
  } catch (err) {
    toast("Xóa thất bại", err.message, "err", 4500);
  }
}

function vscodeRenderColoredDiff(diffText) {
  return String(diffText || "")
    .split("\n")
    .map((line) => {
      let cls = "";
      if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("diff --git") || line.startsWith("index ")) {
        cls = "is-meta";
      } else if (line.startsWith("@@")) {
        cls = "is-hunk";
      } else if (line.startsWith("+")) {
        cls = "is-add";
      } else if (line.startsWith("-")) {
        cls = "is-del";
      }
      return `<span class="vscode-diff-line ${cls}">${vscodeEscapeHtml(line) || " "}</span>`;
    })
    .join("");
}

function vscodeOpenGitDiffModal(relPath, mode = "working") {
  vscodeState.diffTargetPath = String(relPath || "").replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
  vscodeState.diffMode = mode || "working";
  vscodeState.diffRawText = "";
  const pathEl = $("#vscode-diff-path");
  if (pathEl) pathEl.textContent = vscodeState.diffTargetPath || "/ (Root)";
  $("#modal-vscode-git-diff")?.classList.remove("hidden");
  vscodeLoadGitDiff(vscodeState.diffMode);
}

async function vscodeLoadGitDiff(mode = "working") {
  vscodeState.diffMode = mode;
  document.querySelectorAll("#vscode-diff-mode-bar .src-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.diffMode === mode);
  });

  const bodyEl = $("#vscode-diff-body");
  const statsEl = $("#vscode-diff-stats");
  const commitEl = $("#vscode-diff-commit");
  if (bodyEl) bodyEl.innerHTML = `<div class="vscode-diff-empty">⏳ Đang chạy git diff…</div>`;
  if (statsEl) statsEl.textContent = "+0 / -0";
  if (commitEl) commitEl.textContent = "";

  try {
    const qs = new URLSearchParams({
      root: vscodeState.activeRoot,
      path: vscodeState.diffTargetPath || "",
      mode,
    });
    const res = await api(`/api/code/git-diff?${qs.toString()}`);
    vscodeState.diffRawText = res.diff || "";
    if (statsEl) {
      statsEl.innerHTML = `<span style="color:#7ee787;">+${res.additions || 0}</span> / <span style="color:#ffa198;">-${res.deletions || 0}</span>`;
    }
    if (commitEl) {
      commitEl.textContent = res.commit_info ? `📦 ${res.commit_info}` : "";
      commitEl.title = res.commit_info || "";
    }
    if (!vscodeState.diffRawText.trim()) {
      const hintBtn = mode === "working"
        ? `<div style="margin-top:10px;"><button type="button" class="btn primary" id="btn-vscode-diff-try-head1" style="font-size:11.5px;">📦 Xem Last Commit (git diff HEAD~1)</button></div>`
        : "";
      if (bodyEl) {
        bodyEl.innerHTML = `<div class="vscode-diff-empty">✓ ${vscodeEscapeHtml(res.empty_reason || "Không có khác biệt.")}${hintBtn}</div>`;
        $("#btn-vscode-diff-try-head1")?.addEventListener("click", () => vscodeLoadGitDiff("head1"));
      }
      return;
    }
    if (bodyEl) {
      bodyEl.innerHTML = vscodeRenderColoredDiff(vscodeState.diffRawText);
    }
  } catch (err) {
    vscodeState.diffRawText = "";
    if (bodyEl) {
      bodyEl.innerHTML = `<div class="vscode-diff-empty" style="color:#f87171;">⚠️ ${vscodeEscapeHtml(err.message)}</div>`;
    }
  }
}

/* ---------------- Multi-Tab Editor, Highlight & Save ---------------- */
function vscodeGetActiveTab() {
  return vscodeState.openTabs.find((t) => t.key === vscodeState.activeTabKey) || null;
}

function vscodeGetActiveFullDir() {
  const rootObj = vscodeState.roots.find((r) => r.id === vscodeState.activeRoot);
  if (!rootObj || !rootObj.exists || !rootObj.path) return "";
  const base = String(rootObj.path).replace(/[\\/]+$/, "");
  const tab = vscodeGetActiveTab();
  let relDir = "";
  if (tab && tab.root === rootObj.id && tab.path) {
    relDir = tab.path.includes("/") ? tab.path.slice(0, tab.path.lastIndexOf("/")) : "";
  } else if (vscodeState.selectedDir) {
    relDir = String(vscodeState.selectedDir).replace(/^\/+|\/+$/g, "");
  }
  return relDir ? `${base}/${relDir}` : base;
}

async function vscodeOpenFile(rootId, relPath) {
  const rawNorm = String(relPath || "").replace(/\\/g, "/");
  const normPath = rootId === "indexed" ? rawNorm : rawNorm.replace(/^\/+/, "");
  const key = `${rootId}::${normPath}`;
  const existing = vscodeState.openTabs.find((t) => t.key === key);
  if (existing) {
    vscodeState.activeTabKey = key;
    vscodeActivateTabUI();
    return;
  }

  // Deduplicate rapid clicks while the file request is still in-flight
  if (vscodeState.openingFiles.has(key)) {
    return vscodeState.openingFiles.get(key);
  }

  const openPromise = (async () => {
    try {
      const qs = new URLSearchParams({ root: rootId, path: normPath });
      const data = await api(`/api/code/file?${qs.toString()}`);
      const rawCanon = String(data.path || normPath).replace(/\\/g, "/");
      const canonicalPath = rootId === "indexed" ? rawCanon : rawCanon.replace(/^\/+/, "");
      const canonicalKey = `${rootId}::${canonicalPath}`;

      // Re-check after await in case another path alias already opened this file
      const alreadyOpen = vscodeState.openTabs.find((t) => t.key === key || t.key === canonicalKey);
      if (alreadyOpen) {
        vscodeState.activeTabKey = alreadyOpen.key;
        vscodeActivateTabUI();
        return;
      }

      const tab = {
        key: canonicalKey,
        root: rootId,
        path: canonicalPath,
        name: data.name || canonicalPath.split("/").pop(),
        lang: data.language || "plaintext",
        content: data.content ?? "",
        savedContent: data.content ?? "",
        readonly: Boolean(data.readonly),
        nonUtf8: Boolean(data.non_utf8),
        mtime: data.mtime ?? null,
        size: data.size || 0,
      };
      vscodeState.openTabs.push(tab);
      vscodeState.activeTabKey = canonicalKey;
      vscodeActivateTabUI();
      if (tab.nonUtf8) {
        toast("File không phải UTF-8", `'${tab.name}' được mở ở chế độ chỉ đọc để tránh hỏng encoding.`, "warn", 4500);
      }
    } catch (err) {
      toast("Không thể mở file", err.message, "err", 4000);
    } finally {
      vscodeState.openingFiles.delete(key);
    }
  })();

  vscodeState.openingFiles.set(key, openPromise);
  return openPromise;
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
    vscodeScheduleDiagnostics(true);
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
  vscodePrefetchSymbols(tab);
  vscodeSyncAIContext(false, true);
  vscodeScheduleDiagnostics(true);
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
  _vscodeApplyFindHighlights(codeEl);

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
    el.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      e.stopPropagation();
      vscodeShowTabContextMenu(e.clientX, e.clientY, el.dataset.key);
    });
  });

  bar.querySelectorAll(".vscode-tab-close").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const key = btn.dataset.closeKey;
      if (key) await vscodeCloseTabsByKeys([key]);
    });
  });
}

function vscodeShowTabContextMenu(x, y, tabKey) {
  const menu = $("#vscode-tab-ctx-menu");
  if (!menu) return;
  const idx = vscodeState.openTabs.findIndex((t) => t.key === tabKey);
  if (idx === -1) return;
  const tab = vscodeState.openTabs[idx];
  vscodeState.ctxTabKey = tabKey;
  vscodeHideContextMenu();
  vscodeHideEditorContextMenu();

  const hdr = $("#vscode-tab-ctx-name");
  if (hdr) hdr.textContent = `📄 ${tab.name}`;

  const btnOthers = $("#btn-vscode-tab-close-others");
  if (btnOthers) btnOthers.disabled = vscodeState.openTabs.length <= 1;
  const btnRight = $("#btn-vscode-tab-close-right");
  if (btnRight) btnRight.disabled = idx >= vscodeState.openTabs.length - 1;

  menu.classList.remove("hidden");
  const mw = menu.offsetWidth || 210;
  const mh = menu.offsetHeight || 220;
  const left = Math.min(x, window.innerWidth - mw - 10);
  const top = Math.min(y, window.innerHeight - mh - 10);
  menu.style.left = `${Math.max(8, left)}px`;
  menu.style.top = `${Math.max(8, top)}px`;
}

function vscodeHideTabContextMenu() {
  $("#vscode-tab-ctx-menu")?.classList.add("hidden");
}

async function vscodeCloseTabsByKeys(keys, preferActiveKey = null) {
  const keySet = new Set(keys || []);
  if (!keySet.size) return;
  const toClose = vscodeState.openTabs.filter((t) => keySet.has(t.key));
  if (!toClose.length) return;

  const dirtyTabs = toClose.filter((t) => t.content !== t.savedContent);
  if (dirtyTabs.length === 1) {
    const ok = await confirmDialog({
      title: "Đóng file chưa lưu?",
      message: `File '${dirtyTabs[0].name}' có thay đổi chưa lưu. Bạn có chắc muốn đóng?`,
      confirmText: "Đóng & bỏ thay đổi",
      icon: "⚠️",
    });
    if (!ok) return;
  } else if (dirtyTabs.length > 1) {
    const names = dirtyTabs.slice(0, 4).map((t) => t.name).join(", ");
    const more = dirtyTabs.length > 4 ? ` và ${dirtyTabs.length - 4} file khác` : "";
    const ok = await confirmDialog({
      title: `Đóng ${dirtyTabs.length} file chưa lưu?`,
      message: `Các file sau có thay đổi chưa lưu: ${names}${more}. Bạn có chắc muốn đóng tất cả?`,
      confirmText: "Đóng & bỏ thay đổi",
      icon: "⚠️",
    });
    if (!ok) return;
  }

  const firstRemovedIdx = vscodeState.openTabs.findIndex((t) => keySet.has(t.key));
  vscodeState.openTabs = vscodeState.openTabs.filter((t) => !keySet.has(t.key));

  if (preferActiveKey && vscodeState.openTabs.some((t) => t.key === preferActiveKey)) {
    vscodeState.activeTabKey = preferActiveKey;
  } else if (keySet.has(vscodeState.activeTabKey)) {
    const nextIdx = Math.min(Math.max(0, firstRemovedIdx - 1), vscodeState.openTabs.length - 1);
    vscodeState.activeTabKey = vscodeState.openTabs[nextIdx]?.key || null;
  }
  vscodeActivateTabUI();
}

function vscodeUpdateButtonsAndStatus() {
  const tab = vscodeGetActiveTab();
  const btnSave = $("#btn-vscode-save");
  const btnReload = $("#btn-vscode-reload");
  const btnFind = $("#btn-vscode-find");
  const btnOutline = $("#btn-vscode-outline");
  const btnBack = $("#btn-vscode-back");
  const btnAskAi = $("#btn-vscode-ask-ai");
  const sbStatus = $("#vscode-sb-status");
  const sbDirty = $("#vscode-sb-dirty");
  const sbStats = $("#vscode-sb-stats");
  const sbLang = $("#vscode-sb-lang");

  const hasBack = vscodeState.navHistory.length > 0;
  if (btnBack) {
    btnBack.classList.toggle("hidden", !hasBack);
    btnBack.disabled = !hasBack;
  }

  if (!tab) {
    if (btnSave) btnSave.disabled = true;
    if (btnReload) btnReload.disabled = true;
    if (btnFind) btnFind.disabled = true;
    if (btnOutline) btnOutline.disabled = true;
    if (btnAskAi) btnAskAi.disabled = true;
    vscodeSyncDocPreviewUI(null);
    vscodeRenderStructurePanel();
    if (sbStatus) sbStatus.textContent = "Ready";
    sbDirty?.classList.add("hidden");
    if (sbStats) sbStats.textContent = "0 lines · 0 B";
    if (sbLang) sbLang.textContent = "Plain Text";
    vscodeSyncAIContext(false);
    return;
  }

  const isDirty = tab.content !== tab.savedContent;
  const lines = tab.content ? tab.content.split("\n").length : 0;
  const bytes = new Blob([tab.content]).size;
  const sizeStr = bytes >= 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${bytes} B`;

  if (btnSave) btnSave.disabled = tab.readonly || !isDirty;
  if (btnReload) btnReload.disabled = false;
  if (btnFind) btnFind.disabled = false;
  if (btnOutline) btnOutline.disabled = false;
  if (btnAskAi) btnAskAi.disabled = false;
  vscodeSyncDocPreviewUI(tab);
  vscodeRenderStructurePanel();
  vscodeRecordRecentFile(tab);
  vscodeSaveSession();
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
  vscodeSyncAIContext(false);
  vscodeScheduleAutoImport();
}

function vscodeHasDirtyTabs() {
  return (vscodeState.openTabs || []).some((t) => t.content !== t.savedContent);
}

async function vscodeSaveActiveFile(force = false) {
  const tab = vscodeGetActiveTab();
  if (!tab || tab.readonly) {
    if (tab?.nonUtf8) {
      toast("Chỉ đọc (Non-UTF-8)", `'${tab.name}' không phải UTF-8 nên không thể ghi đè từ trình duyệt.`, "warn", 3500);
    }
    return;
  }
  const formatted = vscodeFormatContent(tab.content, vscodeState.editorCfg, tab.lang, false);
  if (formatted !== tab.content) {
    tab.content = formatted;
    const ta = $("#vscode-textarea");
    if (ta) {
      const pos = Math.min(ta.selectionStart || 0, formatted.length);
      ta.value = formatted;
      ta.selectionStart = ta.selectionEnd = pos;
    }
    vscodeSyncEditorRender();
    vscodeScheduleDiagnostics(true);
  }
  if (!force && tab.content === tab.savedContent) {
    toast("Visual Code", `'${tab.name}' không có thay đổi mới.`, "info", 1800);
    return;
  }
  try {
    const resp = await fetch("/api/code/file", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        root: tab.root,
        path: tab.path,
        content: tab.content,
        expected_mtime: tab.mtime ?? null,
        force: Boolean(force),
      }),
    });
    const res = await resp.json().catch(() => ({}));
    if (resp.status === 409 && res.conflict) {
      const overwrite = window.confirm(
        `File '${tab.name}' đã thay đổi trên đĩa sau khi bạn mở (có thể do git / AI Agent / editor khác).\n\n` +
        `• Bấm OK để GHI ĐÈ (Force Save).\n• Bấm Cancel để hủy lưu (bạn có thể bấm Reload để lấy bản mới).`
      );
      if (overwrite) {
        return vscodeSaveActiveFile(true);
      }
      toast("Đã hủy lưu", `'${tab.name}' giữ nguyên thay đổi chưa lưu trong editor.`, "warn", 3200);
      return;
    }
    if (!resp.ok || res.ok === false) {
      throw new Error(res.error || `HTTP ${resp.status}`);
    }
    tab.savedContent = tab.content;
    tab.size = res.size || tab.size;
    if (res.mtime != null) tab.mtime = res.mtime;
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
  if (tab.content !== tab.savedContent) {
    const ok = window.confirm(
      `'${tab.name}' đang có thay đổi chưa lưu. Tải lại từ đĩa sẽ bỏ các chỉnh sửa hiện tại — tiếp tục?`
    );
    if (!ok) return;
  }
  try {
    const qs = new URLSearchParams({ root: tab.root, path: tab.path });
    const data = await api(`/api/code/file?${qs.toString()}`);
    tab.content = data.content ?? "";
    tab.savedContent = data.content ?? "";
    tab.mtime = data.mtime ?? null;
    tab.readonly = Boolean(data.readonly);
    tab.nonUtf8 = Boolean(data.non_utf8);
    tab.size = data.size || 0;
    vscodeActivateTabUI();
    toast("Đã tải lại ↺", tab.path, "info", 2000);
  } catch (err) {
    toast("Reload thất bại", err.message, "err", 3500);
  }
}

/* ==============================================================================
   Code Intelligence: Go to Definition (F12 / Right-Click) & IntelliSense
   ============================================================================== */
const VSCODE_BUILTIN_SUGGESTIONS = {
  java: [
    { label: "Log.d", kind: "method", detail: "android.util.Log.d(TAG, msg)", insertText: "Log.d(TAG, )" },
    { label: "Log.i", kind: "method", detail: "android.util.Log.i(TAG, msg)", insertText: "Log.i(TAG, )" },
    { label: "Log.w", kind: "method", detail: "android.util.Log.w(TAG, msg)", insertText: "Log.w(TAG, )" },
    { label: "Log.e", kind: "method", detail: "android.util.Log.e(TAG, msg, tr)", insertText: "Log.e(TAG, )" },
    { label: "Slog.d", kind: "method", detail: "android.util.Slog.d(TAG, msg)", insertText: "Slog.d(TAG, )" },
    { label: "Slog.e", kind: "method", detail: "android.util.Slog.e(TAG, msg)", insertText: "Slog.e(TAG, )" },
    { label: "@Override", kind: "snippet", detail: "Override superclass method", insertText: "@Override\n" },
    { label: "@Nullable", kind: "snippet", detail: "android.annotation.Nullable", insertText: "@Nullable " },
    { label: "@NonNull", kind: "snippet", detail: "android.annotation.NonNull", insertText: "@NonNull " },
    { label: "System.out.println", kind: "method", detail: "Print line to stdout", insertText: "System.out.println()" },
    { label: "StringBuilder", kind: "class", detail: "java.lang.StringBuilder", insertText: "StringBuilder" },
    { label: "ArrayList", kind: "class", detail: "java.util.ArrayList<T>", insertText: "ArrayList<>()" },
    { label: "HashMap", kind: "class", detail: "java.util.HashMap<K, V>", insertText: "HashMap<>()" },
    { label: "SparseArray", kind: "class", detail: "android.util.SparseArray<E>", insertText: "SparseArray<>()" },
    { label: "ServiceManager", kind: "class", detail: "android.os.ServiceManager", insertText: "ServiceManager" },
    { label: "ServiceManager.getService", kind: "method", detail: "android.os.ServiceManager", insertText: "ServiceManager.getService()" },
    { label: "synchronized", kind: "snippet", detail: "synchronized (mLock) { ... }", insertText: "synchronized (mLock) {\n    \n}" },
    { label: "try-catch", kind: "snippet", detail: "try { } catch (Exception e) { }", insertText: "try {\n    \n} catch (Exception e) {\n    Log.e(TAG, \"Error\", e);\n}" },
  ],
  cpp: [
    { label: "ALOGD", kind: "macro", detail: "Android debug log ALOGD(fmt, ...)", insertText: "ALOGD(\"\");" },
    { label: "ALOGI", kind: "macro", detail: "Android info log ALOGI(fmt, ...)", insertText: "ALOGI(\"\");" },
    { label: "ALOGW", kind: "macro", detail: "Android warn log ALOGW(fmt, ...)", insertText: "ALOGW(\"\");" },
    { label: "ALOGE", kind: "macro", detail: "Android error log ALOGE(fmt, ...)", insertText: "ALOGE(\"\");" },
    { label: "std::vector", kind: "class", detail: "std::vector<T>", insertText: "std::vector<>" },
    { label: "std::string", kind: "class", detail: "std::string", insertText: "std::string" },
    { label: "std::unique_ptr", kind: "class", detail: "std::unique_ptr<T>", insertText: "std::unique_ptr<>" },
    { label: "std::shared_ptr", kind: "class", detail: "std::shared_ptr<T>", insertText: "std::shared_ptr<>" },
    { label: "std::make_unique", kind: "function", detail: "std::make_unique<T>(args...)", insertText: "std::make_unique<>()" },
    { label: "std::make_shared", kind: "function", detail: "std::make_shared<T>(args...)", insertText: "std::make_shared<>()" },
    { label: "std::lock_guard", kind: "class", detail: "std::lock_guard<std::mutex> lock(mMutex);", insertText: "std::lock_guard<std::mutex> lock(mMutex);" },
    { label: "std::unordered_map", kind: "class", detail: "std::unordered_map<K, V>", insertText: "std::unordered_map<>" },
    { label: "status_t", kind: "class", detail: "android::status_t", insertText: "status_t" },
    { label: "NO_ERROR", kind: "macro", detail: "android::OK / NO_ERROR", insertText: "NO_ERROR" },
    { label: "nullptr", kind: "snippet", detail: "C++ null pointer literal", insertText: "nullptr" },
    { label: "#include", kind: "snippet", detail: "#include <header>", insertText: "#include <>" },
  ],
  python: [
    { label: "def", kind: "snippet", detail: "def func_name(args):", insertText: "def ():\n    pass" },
    { label: "class", kind: "snippet", detail: "class ClassName:", insertText: "class :\n    def __init__(self):\n        pass" },
    { label: "isinstance", kind: "function", detail: "isinstance(obj, classinfo)", insertText: "isinstance()" },
    { label: "enumerate", kind: "function", detail: "enumerate(iterable, start=0)", insertText: "enumerate()" },
    { label: "Path", kind: "class", detail: "pathlib.Path", insertText: "Path()" },
    { label: "json.loads", kind: "function", detail: "Parse JSON string", insertText: "json.loads()" },
    { label: "json.dumps", kind: "function", detail: "Serialize to JSON string", insertText: "json.dumps()" },
    { label: "subprocess.run", kind: "function", detail: "Run shell/process command", insertText: "subprocess.run([], capture_output=True, text=True)" },
  ],
  javascript: [
    { label: "console.log", kind: "method", detail: "Log to console", insertText: "console.log()" },
    { label: "document.querySelector", kind: "method", detail: "Find first matching element", insertText: "document.querySelector()" },
    { label: "addEventListener", kind: "method", detail: "Attach DOM event listener", insertText: "addEventListener(\"click\", () => {})" },
    { label: "JSON.stringify", kind: "method", detail: "Object to JSON string", insertText: "JSON.stringify()" },
    { label: "JSON.parse", kind: "method", detail: "JSON string to object", insertText: "JSON.parse()" },
    { label: "fetch", kind: "function", detail: "async fetch(url, opts)", insertText: "await fetch()" },
  ],
};

function vscodeWordAtCursor() {
  const ta = $("#vscode-textarea");
  if (!ta) return "";
  const val = ta.value || "";
  const pos = ta.selectionStart || 0;
  let s = pos;
  let e = pos;
  while (s > 0 && /[A-Za-z0-9_]/.test(val[s - 1])) s--;
  while (e < val.length && /[A-Za-z0-9_]/.test(val[e])) e++;
  return val.slice(s, e);
}

function _vscodeLineTextAtOffset(text, offset) {
  const s = String(text || "");
  const pos = Math.max(0, Math.min(offset || 0, s.length));
  const lStart = s.lastIndexOf("\n", Math.max(0, pos - 1)) + 1;
  const nNl = s.indexOf("\n", pos);
  return s.slice(lStart, nNl === -1 ? s.length : nNl);
}

function _vscodeIsSymbolDefinitionOnLine(lineText, symbol, lang = "") {
  const sym = String(symbol || "").trim();
  const line = String(lineText || "").trim();
  if (!sym || !line) return false;
  // Ignore comment-only lines
  if (/^(?:\/\/|#|\/\*|\*|--)/.test(line)) return false;

  const escSym = sym.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const l = String(lang || "").toLowerCase();

  // Python: def foo(...), async def foo(...), class Foo...
  if (new RegExp(`^(?:async\\s+)?(?:def|class)\\s+${escSym}\\b`).test(line)) return true;

  // JS / TS: function foo(, async function* foo(, class/interface/type/enum Foo, const foo = (...) =>
  if (new RegExp(`^(?:export\\s+)?(?:default\\s+)?(?:declare\\s+)?(?:async\\s+)?(?:function\\*?\\s+|class\\s+|interface\\s+|type\\s+|enum\\s+)${escSym}\\b`).test(line)) return true;
  if (new RegExp(`^(?:export\\s+)?(?:const|let|var)\\s+${escSym}\\s*=\\s*(?:async\\s+)?(?:function\\b|\\([^)]*\\)\\s*=>|[A-Za-z_]\\w*\\s*=>)`).test(line)) return true;

  // Kotlin: fun foo( / suspend fun Foo.bar(
  if (new RegExp(`^(?:(?:public|private|protected|internal|override|suspend|inline|open|abstract|final|infix|operator|tailrec|external|actual|expect)\\s+)*fun\\s+(?:<[^>]+>\\s+)?(?:[A-Za-z_][\\w.<>]*\\.)?${escSym}\\s*\\(`).test(line)) return true;

  // Go: func foo( / func (r *Recv) foo( / type Foo
  if (new RegExp(`^func\\s+(?:\\([^)]+\\)\\s+)?${escSym}\\s*\\(`).test(line)) return true;
  if (l === "go" && new RegExp(`^type\\s+${escSym}\\b`).test(line)) return true;

  // Rust: fn / struct / enum / trait / mod
  if (new RegExp(`^(?:pub(?:\\([^)]*\\))?\\s+)?(?:async\\s+)?(?:unsafe\\s+)?(?:const\\s+)?(?:fn|struct|enum|trait|mod)\\s+${escSym}\\b`).test(line)) return true;

  // Shell / Bash: foo() { or function foo
  if (new RegExp(`^(?:function\\s+${escSym}\\b|${escSym}\\s*\\(\\s*\\)\\s*\\{?)`).test(line)) return true;

  // Java / Kotlin / C# / C++ type declarations: class/interface/struct/enum/record Foo
  if (new RegExp(`^(?:(?:public|private|protected|internal|static|final|abstract|sealed|open|data|enum|template\\s*<[^>]+>)\\s+)*(?:class|interface|struct|union|enum|record|@interface)\\s+${escSym}\\b`).test(line)) return true;

  // Java / C / C++ / C# method or function definition:
  // Has return type (or class::) before `<sym>(` — NOT a call like `obj.sym(`, `return sym(`, `if (sym(`, `x = sym(`
  const mCall = new RegExp(`^(.*?)\\b${escSym}\\s*\\(`).exec(line);
  if (mCall) {
    const before = mCall[1].trim();
    if (before && !/[.=(\[,!&|?:+\-*/<>]$/.test(before) && !/->$/.test(before)) {
      const lastTok = before.split(/\s+/).pop() || "";
      const nonDefKw = new Set([
        "return", "new", "throw", "delete", "sizeof", "typeof", "await", "yield",
        "if", "else", "for", "while", "switch", "catch", "case", "elif", "assert",
        "import", "from", "raise", "print", "echo", "call",
      ]);
      if (!nonDefKw.has(lastTok)) {
        // Require either a C++ `Class::sym(` prefix or a return-type token before `sym(`
        if (/^[A-Za-z_~][\w:<>*&\s,\[\]]*$/.test(before)) {
          return true;
        }
      }
    }
  }
  return false;
}

function vscodeShowEditorContextMenu(x, y, symbol, isDefSite = false) {
  const menu = $("#vscode-editor-ctx-menu");
  if (!menu) return;
  const tab = vscodeGetActiveTab();
  const sel = vscodeState.edCtxSel || { start: 0, end: 0 };
  const hasSelection = sel.end > sel.start;
  const hdr = $("#vscode-ed-ctx-sym");
  if (hdr) {
    if (hasSelection) {
      const selLines = (tab?.content || "").slice(sel.start, sel.end).split("\n").length;
      hdr.textContent = symbol
        ? `🎯 ${symbol}${isDefSite ? " (definition)" : ""}`
        : `✂ Selected (${selLines} line${selLines > 1 ? "s" : ""})`;
    } else {
      hdr.textContent = symbol
        ? `🎯 ${symbol}${isDefSite ? " (definition)" : ""}`
        : "🧩 Editor Actions";
    }
  }
  const gotoBtn = $("#btn-vscode-ed-goto-def");
  if (gotoBtn) {
    gotoBtn.classList.toggle("hidden", Boolean(isDefSite));
    gotoBtn.disabled = !symbol || isDefSite;
    gotoBtn.title = isDefSite
      ? "Already at the definition of this symbol — use Find References instead"
      : (symbol ? `Go to Definition of ${symbol} (F12)` : "Place cursor or right-click on a symbol");
  }
  const refsBtn = $("#btn-vscode-ed-find-refs");
  if (refsBtn) refsBtn.disabled = !symbol;
  const fmtBtn = $("#btn-vscode-ed-format");
  if (fmtBtn) {
    fmtBtn.disabled = !tab || tab.readonly;
    fmtBtn.innerHTML = hasSelection
      ? `✨ Format Selection &amp; Save <span class="vscode-kbd">Shift+Alt+F</span>`
      : `✨ Format Document &amp; Save <span class="vscode-kbd">Shift+Alt+F</span>`;
  }
  const cmtBtn = $("#btn-vscode-ed-toggle-comment");
  if (cmtBtn) {
    cmtBtn.disabled = !tab || tab.readonly;
    const pfx = vscodeLineCommentPrefix(tab?.lang);
    const full = tab?.content || "";
    const lStart = full.lastIndexOf("\n", Math.max(0, sel.start) - 1) + 1;
    const effEnd = (hasSelection && sel.end > lStart && full[sel.end - 1] === "\n") ? sel.end - 1 : sel.end;
    const nNl = full.indexOf("\n", effEnd);
    const lEnd = nNl === -1 ? full.length : nNl;
    const nonEmpty = full.slice(lStart, lEnd).split(/\r?\n/).filter((ln) => ln.trim().length > 0);
    const escPfx = pfx.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const isCommented = nonEmpty.length > 0 && nonEmpty.every((ln) => new RegExp(`^[ \\t]*${escPfx}[ \\t]?`).test(ln));
    const scopeTxt = hasSelection ? "Selection" : "Line";
    cmtBtn.innerHTML = isCommented
      ? `💬 Uncomment ${scopeTxt} (${esc(pfx)}) <span class="vscode-kbd">Ctrl+/</span>`
      : `💬 Comment ${scopeTxt} (${esc(pfx)}) <span class="vscode-kbd">Ctrl+/</span>`;
  }
  const edPrevBtn = $("#btn-vscode-ed-preview");
  if (edPrevBtn) {
    const isDoc = vscodeIsPreviewableDoc(tab);
    edPrevBtn.classList.toggle("hidden", !isDoc);
    if (isDoc) {
      edPrevBtn.textContent = vscodeState.docPreviewOpen ? "✎ Back to Edit Code" : "👁 View Preview (MD / RST)";
    }
  }
  const renameSymBtn = $("#btn-vscode-ed-rename-sym");
  if (renameSymBtn) renameSymBtn.disabled = !symbol || !tab || tab.readonly;
  const optImpBtn = $("#btn-vscode-ed-opt-imports");
  if (optImpBtn) {
    const l = String(tab?.lang || "").toLowerCase();
    optImpBtn.classList.toggle("hidden", !(tab && !tab.readonly && (l === "java" || l === "kotlin" || l === "python")));
  }
  const swHdrBtn = $("#btn-vscode-ed-switch-hdr");
  if (swHdrBtn) {
    const isCpp = /\.(h|hpp|hh|hxx|cpp|cc|cxx|c)$/i.test(String(tab?.name || ""));
    swHdrBtn.classList.toggle("hidden", !isCpp);
  }
  const edAiInlineBtn = $("#btn-vscode-ed-ai-inline");
  if (edAiInlineBtn) {
    edAiInlineBtn.classList.toggle("hidden", !(_vscodeInlineState.aiAvailable && _vscodeInlineState.enabled));
  }
  const genGsBtn = $("#btn-vscode-ed-gen-getset");
  if (genGsBtn) {
    const lang = String(tab?.lang || "").toLowerCase();
    const isSupported = Boolean(tab && !tab.readonly && (lang === "java" || lang === "cpp" || lang === "c"));
    genGsBtn.classList.toggle("hidden", !isSupported);
    if (isSupported) {
      const fields = vscodeExtractSelectedFields(tab.content || "", sel.start, sel.end, symbol);
      const lbl = fields.length === 1
        ? `⚡ Generate… ('${esc(fields[0].varName)}' / Constructor / toString)`
        : `⚡ Generate… (Get/Set, Constructor, toString…)`;
      genGsBtn.innerHTML = `${lbl} <span class="vscode-kbd">Alt+Ins</span>`;
    }
  }
  const backBtn = $("#btn-vscode-ed-go-back");
  if (backBtn) backBtn.disabled = vscodeState.navHistory.length === 0;

  menu.classList.remove("hidden");
  const mw = menu.offsetWidth || 220;
  const mh = menu.offsetHeight || 130;
  menu.style.left = `${Math.max(8, Math.min(x, window.innerWidth - mw - 10))}px`;
  menu.style.top = `${Math.max(8, Math.min(y, window.innerHeight - mh - 10))}px`;
}

function vscodeHideEditorContextMenu() {
  $("#vscode-editor-ctx-menu")?.classList.add("hidden");
}

function vscodePushNavHistory() {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || !ta) return;
  const before = ta.value.slice(0, ta.selectionStart || 0);
  const lines = before.split("\n");
  vscodeState.navHistory.push({
    root: tab.root,
    path: tab.path,
    line: lines.length,
    col: lines[lines.length - 1].length + 1,
  });
  if (vscodeState.navHistory.length > 30) vscodeState.navHistory.shift();
  vscodeUpdateButtonsAndStatus();
}

async function vscodeGoBack() {
  const prev = vscodeState.navHistory.pop();
  vscodeUpdateButtonsAndStatus();
  if (!prev) return;
  await vscodeJumpToLocation(prev.root, prev.path, prev.line, prev.col, false);
}

async function vscodeJumpToLocation(rootId, relPath, lineNum, colNum = 1, pushHistory = true) {
  if (pushHistory) vscodePushNavHistory();
  await vscodeOpenFile(rootId, relPath);
  const ta = $("#vscode-textarea");
  if (!ta) return;
  const lines = (ta.value || "").split("\n");
  const targetLine = Math.max(1, Math.min(lineNum || 1, lines.length));
  let offset = 0;
  for (let i = 0; i < targetLine - 1; i++) offset += lines[i].length + 1;
  const colOff = Math.max(0, Math.min((colNum || 1) - 1, (lines[targetLine - 1] || "").length));
  const startPos = offset + colOff;
  let endPos = startPos;
  while (endPos < ta.value.length && /[A-Za-z0-9_]/.test(ta.value[endPos])) endPos++;

  ta.focus();
  ta.setSelectionRange(startPos, endPos > startPos ? endPos : startPos);

  const lineH = Math.round(vscodeState.fontSize * 1.54);
  const scrollTarget = Math.max(0, (targetLine - 6) * lineH);
  ta.scrollTop = scrollTarget;
  const hi = $("#vscode-highlight");
  const gutter = $("#vscode-gutter");
  if (hi) hi.scrollTop = scrollTarget;
  if (gutter) gutter.scrollTop = scrollTarget;
  vscodeUpdateCursorPos();
}

async function vscodeGoToDefinition(explicitSymbol = "") {
  const tab = vscodeGetActiveTab();
  if (!tab) return;
  const symbol = (explicitSymbol || vscodeWordAtCursor() || "").trim();
  if (!symbol) {
    toast("Go to Definition", "Đặt con trỏ lên tên hàm / class / struct cần tra cứu trước.", "info", 2500);
    return;
  }

  try {
    const qs = new URLSearchParams({
      root: tab.root,
      symbol,
      current_path: tab.path,
      lang: tab.lang || "",
    });
    const data = await api(`/api/code/definition?${qs.toString()}`);
    const matches = data.matches || [];
    if (!matches.length) {
      toast("Không tìm thấy định nghĩa", `Không tìm thấy nơi định nghĩa '${symbol}' trong workspace hiện tại.`, "warn", 3200);
      return;
    }
    if (matches.length === 1) {
      const m = matches[0];
      await vscodeJumpToLocation(m.root || tab.root, m.path, m.line, m.col, true);
      const srcTag = m.source === "bm25s" ? " · ⚡ BM25s" : "";
      toast("🎯 Go to Definition", `${m.name || m.path}:${m.line} (${m.kind}${srcTag})`, "ok", 2200);
      return;
    }
    // Multiple definitions -> show sleek Definition Picker
    const picker = $("#vscode-def-picker");
    const titleEl = $("#vscode-def-picker-title");
    const listEl = $("#vscode-def-picker-list");
    if (!picker || !listEl) return;
    if (titleEl) titleEl.textContent = `🎯 Definitions of '${symbol}' (${matches.length})`;
    listEl.innerHTML = matches.map((m, idx) => {
      const bm25Tag = m.source === "bm25s" ? `<span class="tag" style="font-size:9.5px;margin-left:4px;color:#3fb950;">⚡ BM25s</span>` : "";
      return `
      <div class="vscode-def-item" data-idx="${idx}">
        <div class="vscode-def-item-loc">${vscodeEscapeHtml(m.path)}:${m.line} <span class="tag" style="font-size:9.5px;margin-left:4px;">${m.kind}</span>${bm25Tag}</div>
        <div class="vscode-def-item-sig mono">${vscodeEscapeHtml(m.signature || m.preview || "")}</div>
      </div>
    `;
    }).join("");
    listEl.querySelectorAll(".vscode-def-item").forEach((el) => {
      el.addEventListener("click", async () => {
        const m = matches[Number(el.dataset.idx)];
        picker.classList.add("hidden");
        if (m) await vscodeJumpToLocation(m.root || tab.root, m.path, m.line, m.col, true);
      });
    });
    picker.classList.remove("hidden");
  } catch (err) {
    toast("Go to Definition lỗi", err.message, "err", 3500);
  }
}

async function vscodePrefetchSymbols(tab) {
  if (!tab) return;
  const cacheKey = `${tab.root}::${tab.lang}`;
  if (vscodeState.workspaceSymbols.has(cacheKey)) return;
  try {
    const qs = new URLSearchParams({
      root: tab.root,
      current_path: tab.path,
      lang: tab.lang || "",
    });
    const data = await api(`/api/code/symbols?${qs.toString()}`);
    vscodeState.workspaceSymbols.set(cacheKey, data.symbols || []);
  } catch { /* best effort */ }
}

const VSCODE_TYPE_MEMBERS = {
  // Common Java / Android standard types
  String: [
    { label: "length", kind: "method", detail: "int length()", insertText: "length()" },
    { label: "isEmpty", kind: "method", detail: "boolean isEmpty()", insertText: "isEmpty()" },
    { label: "equals", kind: "method", detail: "boolean equals(Object anObject)", insertText: "equals(" },
    { label: "equalsIgnoreCase", kind: "method", detail: "boolean equalsIgnoreCase(String another)", insertText: "equalsIgnoreCase(" },
    { label: "contains", kind: "method", detail: "boolean contains(CharSequence s)", insertText: "contains(" },
    { label: "startsWith", kind: "method", detail: "boolean startsWith(String prefix)", insertText: "startsWith(" },
    { label: "endsWith", kind: "method", detail: "boolean endsWith(String suffix)", insertText: "endsWith(" },
    { label: "substring", kind: "method", detail: "String substring(int beginIndex, int endIndex)", insertText: "substring(" },
    { label: "split", kind: "method", detail: "String[] split(String regex)", insertText: "split(" },
    { label: "trim", kind: "method", detail: "String trim()", insertText: "trim()" },
    { label: "replace", kind: "method", detail: "String replace(CharSequence target, CharSequence replacement)", insertText: "replace(" },
    { label: "indexOf", kind: "method", detail: "int indexOf(String str)", insertText: "indexOf(" },
    { label: "format", kind: "method", detail: "String format(String format, Object... args)", insertText: "format(" },
  ],
  List: [
    { label: "add", kind: "method", detail: "boolean add(E e)", insertText: "add(" },
    { label: "get", kind: "method", detail: "E get(int index)", insertText: "get(" },
    { label: "set", kind: "method", detail: "E set(int index, E element)", insertText: "set(" },
    { label: "remove", kind: "method", detail: "E remove(int index)", insertText: "remove(" },
    { label: "size", kind: "method", detail: "int size()", insertText: "size()" },
    { label: "isEmpty", kind: "method", detail: "boolean isEmpty()", insertText: "isEmpty()" },
    { label: "contains", kind: "method", detail: "boolean contains(Object o)", insertText: "contains(" },
    { label: "clear", kind: "method", detail: "void clear()", insertText: "clear()" },
    { label: "stream", kind: "method", detail: "Stream<E> stream()", insertText: "stream()" },
  ],
  Map: [
    { label: "put", kind: "method", detail: "V put(K key, V value)", insertText: "put(" },
    { label: "get", kind: "method", detail: "V get(Object key)", insertText: "get(" },
    { label: "getOrDefault", kind: "method", detail: "V getOrDefault(Object key, V defaultValue)", insertText: "getOrDefault(" },
    { label: "containsKey", kind: "method", detail: "boolean containsKey(Object key)", insertText: "containsKey(" },
    { label: "remove", kind: "method", detail: "V remove(Object key)", insertText: "remove(" },
    { label: "keySet", kind: "method", detail: "Set<K> keySet()", insertText: "keySet()" },
    { label: "values", kind: "method", detail: "Collection<V> values()", insertText: "values()" },
    { label: "entrySet", kind: "method", detail: "Set<Map.Entry<K,V>> entrySet()", insertText: "entrySet()" },
    { label: "size", kind: "method", detail: "int size()", insertText: "size()" },
    { label: "isEmpty", kind: "method", detail: "boolean isEmpty()", insertText: "isEmpty()" },
    { label: "clear", kind: "method", detail: "void clear()", insertText: "clear()" },
  ],
  StringBuilder: [
    { label: "append", kind: "method", detail: "StringBuilder append(Object obj)", insertText: "append(" },
    { label: "toString", kind: "method", detail: "String toString()", insertText: "toString()" },
    { label: "length", kind: "method", detail: "int length()", insertText: "length()" },
    { label: "setLength", kind: "method", detail: "void setLength(int newLength)", insertText: "setLength(" },
  ],
  Log: [
    { label: "d", kind: "method", detail: "int d(String tag, String msg)", insertText: "d(" },
    { label: "i", kind: "method", detail: "int i(String tag, String msg)", insertText: "i(" },
    { label: "w", kind: "method", detail: "int w(String tag, String msg)", insertText: "w(" },
    { label: "e", kind: "method", detail: "int e(String tag, String msg, Throwable tr)", insertText: "e(" },
    { label: "v", kind: "method", detail: "int v(String tag, String msg)", insertText: "v(" },
  ],
  Context: [
    { label: "getSystemService", kind: "method", detail: "Object getSystemService(String name)", insertText: "getSystemService(" },
    { label: "getPackageName", kind: "method", detail: "String getPackageName()", insertText: "getPackageName()" },
    { label: "getResources", kind: "method", detail: "Resources getResources()", insertText: "getResources()" },
    { label: "getContentResolver", kind: "method", detail: "ContentResolver getContentResolver()", insertText: "getContentResolver()" },
    { label: "checkCallingOrSelfPermission", kind: "method", detail: "int checkCallingOrSelfPermission(String permission)", insertText: "checkCallingOrSelfPermission(" },
    { label: "registerReceiver", kind: "method", detail: "Intent registerReceiver(BroadcastReceiver receiver, IntentFilter filter)", insertText: "registerReceiver(" },
  ],
  Handler: [
    { label: "post", kind: "method", detail: "boolean post(Runnable r)", insertText: "post(" },
    { label: "postDelayed", kind: "method", detail: "boolean postDelayed(Runnable r, long delayMillis)", insertText: "postDelayed(" },
    { label: "sendMessage", kind: "method", detail: "boolean sendMessage(Message msg)", insertText: "sendMessage(" },
    { label: "removeCallbacks", kind: "method", detail: "void removeCallbacks(Runnable r)", insertText: "removeCallbacks(" },
  ],
  // Common C++ STL types
  string: [
    { label: "size", kind: "method", detail: "size_t size() const", insertText: "size()" },
    { label: "length", kind: "method", detail: "size_t length() const", insertText: "length()" },
    { label: "empty", kind: "method", detail: "bool empty() const", insertText: "empty()" },
    { label: "c_str", kind: "method", detail: "const char* c_str() const", insertText: "c_str()" },
    { label: "substr", kind: "method", detail: "std::string substr(size_t pos, size_t len)", insertText: "substr(" },
    { label: "find", kind: "method", detail: "size_t find(const std::string& str, size_t pos = 0)", insertText: "find(" },
    { label: "append", kind: "method", detail: "std::string& append(const std::string& str)", insertText: "append(" },
    { label: "clear", kind: "method", detail: "void clear()", insertText: "clear()" },
  ],
  vector: [
    { label: "push_back", kind: "method", detail: "void push_back(const T& value)", insertText: "push_back(" },
    { label: "emplace_back", kind: "method", detail: "T& emplace_back(Args&&... args)", insertText: "emplace_back(" },
    { label: "size", kind: "method", detail: "size_t size() const", insertText: "size()" },
    { label: "empty", kind: "method", detail: "bool empty() const", insertText: "empty()" },
    { label: "clear", kind: "method", detail: "void clear()", insertText: "clear()" },
    { label: "reserve", kind: "method", detail: "void reserve(size_t new_cap)", insertText: "reserve(" },
    { label: "begin", kind: "method", detail: "iterator begin()", insertText: "begin()" },
    { label: "end", kind: "method", detail: "iterator end()", insertText: "end()" },
    { label: "at", kind: "method", detail: "T& at(size_t pos)", insertText: "at(" },
    { label: "erase", kind: "method", detail: "iterator erase(const_iterator pos)", insertText: "erase(" },
  ],
  map: [
    { label: "find", kind: "method", detail: "iterator find(const Key& key)", insertText: "find(" },
    { label: "emplace", kind: "method", detail: "pair<iterator,bool> emplace(Args&&... args)", insertText: "emplace(" },
    { label: "insert", kind: "method", detail: "pair<iterator,bool> insert(const value_type& val)", insertText: "insert(" },
    { label: "erase", kind: "method", detail: "size_t erase(const Key& key)", insertText: "erase(" },
    { label: "count", kind: "method", detail: "size_t count(const Key& key) const", insertText: "count(" },
    { label: "size", kind: "method", detail: "size_t size() const", insertText: "size()" },
    { label: "empty", kind: "method", detail: "bool empty() const", insertText: "empty()" },
    { label: "clear", kind: "method", detail: "void clear()", insertText: "clear()" },
  ],
};
VSCODE_TYPE_MEMBERS.ArrayList = VSCODE_TYPE_MEMBERS.List;
VSCODE_TYPE_MEMBERS.LinkedList = VSCODE_TYPE_MEMBERS.List;
VSCODE_TYPE_MEMBERS.Set = VSCODE_TYPE_MEMBERS.List;
VSCODE_TYPE_MEMBERS.HashSet = VSCODE_TYPE_MEMBERS.List;
VSCODE_TYPE_MEMBERS.HashMap = VSCODE_TYPE_MEMBERS.Map;
VSCODE_TYPE_MEMBERS.ConcurrentHashMap = VSCODE_TYPE_MEMBERS.Map;
VSCODE_TYPE_MEMBERS.SparseArray = VSCODE_TYPE_MEMBERS.Map;
VSCODE_TYPE_MEMBERS.unordered_map = VSCODE_TYPE_MEMBERS.map;

function vscodeStripTypeName(rawType) {
  let t = String(rawType || "").trim();
  if (!t) return "";
  // Unwrap C++ smart pointers: std::unique_ptr<Foo>, std::shared_ptr<Foo>, sp<Foo>, wp<Foo>, Optional<Foo>
  const smart = t.match(/^(?:(?:std|android)::)?(?:unique_ptr|shared_ptr|weak_ptr|sp|wp|Optional)\s*<\s*([^<>,]+?)\s*>/);
  if (smart) t = smart[1].trim();
  // Strip generics <...> and array brackets []
  t = t.replace(/<[^>]*>/g, "").replace(/\[\]/g, "");
  // Strip C++ qualifiers & pointers/refs
  t = t.replace(/\b(?:const|volatile|final|static|mutable|typename|struct|class)\b/g, "").replace(/[*&]/g, "").trim();
  // Keep last namespace/package segment (std::string -> string, android.content.Context -> Context)
  const parts = t.split(/::|\./);
  return (parts[parts.length - 1] || "").trim();
}

function vscodeFindEnclosingClass(text, pos, lang) {
  const before = text.slice(0, pos);
  if (lang === "java" || lang === "kotlin") {
    let cls = "";
    let superCls = "";
    for (const m of before.matchAll(/\b(?:class|interface|enum|record|object)\s+([A-Za-z_]\w*)(?:\s+extends\s+([A-Za-z_]\w*))?/g)) {
      cls = m[1];
      superCls = m[2] || "";
    }
    return { cls, superCls };
  }
  if (lang === "cpp") {
    // Check out-of-line C++ method definition like "void CoreService::setConfig(...) {"
    let cls = "";
    let superCls = "";
    let lastPos = -1;
    for (const m of before.matchAll(/\b(?:class|struct)\s+([A-Za-z_]\w*)(?:\s*:\s*(?:public|protected|private)?\s*([A-Za-z_]\w*))?\s*\{/g)) {
      if (m.index > lastPos) {
        lastPos = m.index;
        cls = m[1];
        superCls = m[2] || "";
      }
    }
    for (const m of before.matchAll(/\b([A-Za-z_]\w*)::~?[A-Za-z_]\w*\s*\([^)\n]{0,110}\)\s*(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?\{/g)) {
      if (m.index > lastPos) {
        lastPos = m.index;
        cls = m[1];
      }
    }
    return { cls, superCls };
  }
  return { cls: "", superCls: "" };
}

function vscodeExtractVarTypes(text, pos, lang) {
  const map = new Map();
  const skip = new Set([
    "if", "for", "while", "switch", "catch", "return", "new", "throw", "else", "case",
    "public", "private", "protected", "static", "final", "void", "class", "interface",
    "package", "import", "using", "namespace", "typedef", "typename", "virtual", "override",
    "const", "constexpr", "auto", "var", "val", "true", "false", "null", "nullptr",
  ]);
  const setVar = (name, rawType) => {
    if (!name || skip.has(name)) return;
    const clean = vscodeStripTypeName(rawType);
    if (!clean || skip.has(clean)) return;
    map.set(name, clean);
  };

  // Scan class fields across the whole file + local/param declarations up to cursor
  if (lang === "java" || lang === "kotlin") {
    // Java fields & local vars: Type<T> name [= ; , )]
    for (const m of text.matchAll(/(?:^|[({;,]\s*)(?:(?:public|private|protected|static|final|volatile|transient)\s+)*([A-Za-z_][\w$.]*(?:<[^>\n]{1,60}>)?(?:\[\])?)\s+([a-zA-Z_]\w*)\s*(?=[=;,):])/gm)) {
      setVar(m[2], m[1]);
    }
    // Java `var x = new Foo(...)`
    for (const m of text.slice(0, pos).matchAll(/\bvar\s+([a-zA-Z_]\w*)\s*=\s*new\s+([A-Za-z_][\w$.]*)/g)) {
      setVar(m[1], m[2]);
    }
    // Kotlin `val/var x: Type`
    if (lang === "kotlin") {
      for (const m of text.matchAll(/\b(?:val|var)\s+([a-zA-Z_]\w*)\s*:\s*([A-Za-z_][\w$.<>,? ]*)/g)) {
        setVar(m[1], m[2]);
      }
    }
  } else if (lang === "cpp") {
    // C++ declarations: [const] Type[*&] name [= ; , ) {]
    for (const m of text.matchAll(/(?:^|[({;,]\s*)(?:(?:static|const|constexpr|mutable|extern)\s+)*((?:[A-Za-z_]\w*::)*[A-Za-z_]\w*(?:<[^>\n]{1,60}>)?\s*[*&]*)\s+([a-zA-Z_]\w*)\s*(?=[=;,){}])/gm)) {
      setVar(m[2], m[1]);
    }
    // C++ `auto ptr = std::make_shared<Foo>(...)` / `make_unique<Foo>` / `new Foo`
    for (const m of text.slice(0, pos).matchAll(/\bauto\s*[*&]?\s+([a-zA-Z_]\w*)\s*=\s*(?:(?:std::)?make_(?:shared|unique)\s*<\s*([A-Za-z_][\w:]*)\s*>|new\s+([A-Za-z_][\w:]*))/g)) {
      setVar(m[1], m[2] || m[3]);
    }
  }
  return map;
}

function vscodeExtractLocalSymbols(text, lang) {
  const out = [];
  const seen = new Set();
  const add = (label, kind, detail, insertText, owner = "", symType = "") => {
    const key = `${owner}::${label}::${kind}`;
    if (!label || label.length < 2 || seen.has(key)) return;
    seen.add(key);
    out.push({ label, kind, detail, insertText: insertText || label, owner, type: symType, source: "current" });
  };

  if (lang === "java" || lang === "kotlin") {
    const classSpans = [];
    for (const m of text.matchAll(/\b(class|interface|enum|record|object)\s+([A-Za-z_]\w*)/g)) {
      classSpans.push({ pos: m.index, name: m[2] });
      add(m[2], "class", `${m[1]} ${m[2]}`, m[2]);
    }
    const ownerAt = (idx) => {
      let cur = "";
      for (const s of classSpans) {
        if (s.pos <= idx) cur = s.name;
        else break;
      }
      return cur;
    };
    const skipKw = new Set(["if", "for", "while", "switch", "catch", "return", "new", "throw", "else", "synchronized"]);
    for (const m of text.matchAll(/^[ \t]*(?:(?:public|private|protected|static|final|synchronized|abstract|override|suspend|open|internal|default|native)\s+)*(?:<[^>]+>\s+)?(?:(fun)\s+|([A-Za-z_][\w<>\[\],.?]*)\s+)([a-zA-Z_]\w*)\s*(\([^)\n]{0,110}\))\s*(?:throws\s+[\w.,\s]+)?(?:\{|;)/gm)) {
      const retType = (m[2] || "fun").trim();
      const name = m[3];
      const params = m[4].replace(/\s+/g, " ").trim();
      if (!skipKw.has(name) && !skipKw.has(retType)) {
        add(name, "method", `${retType} ${name}${params}`, params === "()" ? `${name}()` : `${name}(`, ownerAt(m.index), retType);
      }
    }
    for (const m of text.matchAll(/^[ \t]*(?:(?:public|private|protected|static|final|volatile|transient)\s+)+([A-Za-z_][\w<>\[\],.?]*)\s+([a-zA-Z_]\w*)\s*(?:=|;)/gm)) {
      if (!skipKw.has(m[2]) && !skipKw.has(m[1])) {
        add(m[2], "field", `${m[1]} ${m[2]}`, m[2], ownerAt(m.index), m[1]);
      }
    }
  } else if (lang === "cpp") {
    const classSpans = [];
    for (const m of text.matchAll(/\b(class|struct|enum(?:\s+class)?|namespace)\s+([A-Za-z_]\w*)/g)) {
      if (m[1] === "class" || m[1] === "struct") classSpans.push({ pos: m.index, name: m[2] });
      add(m[2], "class", `${m[1]} ${m[2]}`, m[2]);
    }
    const ownerAt = (idx) => {
      let cur = "";
      for (const s of classSpans) {
        if (s.pos <= idx) cur = s.name;
        else break;
      }
      return cur;
    };
    for (const m of text.matchAll(/^[ \t]*#\s*define\s+([A-Za-z_]\w*)/gm)) {
      add(m[1], "macro", `#define ${m[1]}`, m[1]);
    }
    const cppSkip = new Set(["if", "for", "while", "switch", "catch", "return", "sizeof", "alignof", "delete", "new"]);
    for (const m of text.matchAll(/^[ \t]*(?:(?:virtual|static|inline|explicit|constexpr|extern|const)\s+)*([A-Za-z_][\w:*&<>]*)\s+(?:([A-Za-z_]\w*)::)?([A-Za-z_~]\w*)\s*(\([^)\n]{0,110}\))\s*(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?(?:final\s*)?(?:=\s*0\s*)?(?:\{|;)/gm)) {
      const retType = m[1].trim();
      const qualCls = (m[2] || "").trim();
      const name = m[3];
      const params = m[4].replace(/\s+/g, " ").trim();
      if (!cppSkip.has(name) && !cppSkip.has(retType)) {
        const owner = qualCls || ownerAt(m.index);
        add(name, owner ? "method" : "function", `${retType} ${name}${params}`, params === "()" ? `${name}()` : `${name}(`, owner, retType);
      }
    }
    if (classSpans.length) {
      for (const m of text.matchAll(/^[ \t]+(?:(?:mutable|static|const|constexpr)\s+)*([A-Za-z_][\w:*&<>]*)\s+([a-zA-Z_]\w*)\s*(?:=|;|\[)/gm)) {
        const ftype = m[1].trim();
        const fname = m[2].trim();
        if (!cppSkip.has(fname) && !cppSkip.has(ftype) && !["return", "using", "typedef", "friend", "public", "private", "protected"].includes(ftype)) {
          const owner = ownerAt(m.index);
          if (owner) add(fname, "field", `${ftype} ${fname}`, fname, owner, ftype);
        }
      }
    }
  } else if (lang === "python") {
    for (const m of text.matchAll(/^[ \t]*class\s+([A-Za-z_]\w*)/gm)) add(m[1], "class", `class ${m[1]}`, m[1]);
    for (const m of text.matchAll(/^[ \t]*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*(\([^)\n]{0,90}\))/gm)) add(m[1], "function", `def ${m[1]}${m[2]}`, `${m[1]}(`);
  }

  // Also gather local identifiers (variables / constants) so user never has to retype long names
  for (const m of text.matchAll(/\b([A-Za-z_][A-Za-z0-9_]{3,})\b/g)) {
    add(m[1], "keyword", "local", m[1]);
    if (out.length >= 220) break;
  }
  return out;
}

function vscodeDetectMemberAccess(before, lang) {
  // Match `<receiver><op><memberPrefix>` at the end of `before`
  // Java/Kotlin: only `.` is a member operator (`->` is lambda, NOT member access)
  // C/C++: `->`, `.`, `::` are member/scope operators (`this.` is invalid in C++, only `this->`)
  if (lang === "cpp") {
    const m = before.match(/([A-Za-z_]\w*)\s*(->|\.|::)([A-Za-z0-9_]*)$/);
    if (!m) return null;
    const [, receiver, op, prefix] = m;
    if (receiver === "this" && op === ".") return null; // In C++, `this` is a pointer -> must use `this->`
    return { receiver, op, prefix };
  }
  if (lang === "java" || lang === "kotlin" || lang === "javascript" || lang === "python") {
    const m = before.match(/([A-Za-z_]\w*)\s*(\.)([A-Za-z0-9_]*)$/);
    if (!m) return null;
    return { receiver: m[1], op: m[2], prefix: m[3] };
  }
  return null;
}

function vscodeTriggerAutocomplete(forceShow = false) {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || !ta || tab.readonly) {
    vscodeHideAutocomplete();
    return;
  }

  const pos = ta.selectionStart || 0;
  const val = ta.value || "";
  const before = val.slice(0, pos);
  const memberCtx = vscodeDetectMemberAccess(before, tab.lang);

  let shortStart = pos;
  while (shortStart > 0 && /[A-Za-z0-9_]/.test(val[shortStart - 1])) shortStart--;
  const shortPrefix = val.slice(shortStart, pos);

  const triggeredByOp = Boolean(memberCtx && memberCtx.prefix.length === 0);
  if (!forceShow && !memberCtx && shortPrefix.length < 2) {
    vscodeHideAutocomplete();
    return;
  }

  const localSyms = vscodeExtractLocalSymbols(val, tab.lang);
  const wsSyms = vscodeState.workspaceSymbols.get(`${tab.root}::${tab.lang}`) || [];
  const builtins = VSCODE_BUILTIN_SUGGESTIONS[tab.lang] || [];

  let pool = [];
  let q = shortPrefix.toLowerCase();
  let replaceStart = shortStart;

  if (memberCtx) {
    const { receiver, op, prefix } = memberCtx;
    q = prefix.toLowerCase();
    replaceStart = pos - prefix.length;

    // Resolve receiver -> target class/type name
    let targetClass = "";
    if (receiver === "this" || receiver === "self") {
      targetClass = vscodeFindEnclosingClass(val, pos, tab.lang).cls;
    } else if (receiver === "super") {
      targetClass = vscodeFindEnclosingClass(val, pos, tab.lang).superCls;
    } else if (op === "::") {
      targetClass = receiver;
    } else {
      const varTypes = vscodeExtractVarTypes(val, pos, tab.lang);
      targetClass = varTypes.get(receiver) || "";
      // Also check if receiver itself is a known class name (static access like Log.d, Build.VERSION)
      if (!targetClass && /^[A-Z]/.test(receiver)) {
        targetClass = receiver;
      }
    }

    const seen = new Set();
    const pushMember = (arr) => {
      for (const it of (arr || [])) {
        const k = `${it.label}::${it.kind}`;
        if (seen.has(k)) continue;
        seen.add(k);
        pool.push(it);
      }
    };

    const allKnown = [...localSyms, ...wsSyms];
    if (targetClass) {
      const tLow = targetClass.toLowerCase();
      // 1. Exact owner match (methods with params + fields of that class)
      pushMember(allKnown.filter((s) => s.owner && s.owner.toLowerCase() === tLow && (s.kind === "method" || s.kind === "function" || s.kind === "field")));
      // 2. Built-in standard type methods (String, List, Map, Log, Context, std::string, std::vector...)
      if (VSCODE_TYPE_MEMBERS[targetClass]) {
        pushMember(VSCODE_TYPE_MEMBERS[targetClass]);
      }
      // 3. Builtins like "Log.d" or "std::vector" matching receiver + op
      const recvOp = `${receiver}${op}`.toLowerCase();
      pushMember(
        builtins
          .filter((b) => b.label.toLowerCase().startsWith(recvOp))
          .map((b) => ({
            ...b,
            label: b.label.slice(recvOp.length),
            insertText: (b.insertText || b.label).startsWith(receiver + op)
              ? (b.insertText || b.label).slice(recvOp.length)
              : (b.insertText || b.label),
          }))
      );
    }

    // Fallback: if no specific class members found (e.g. external framework class),
    // show methods & fields from current file + workspace so user still gets parameter hints
    if (!pool.length) {
      pushMember(allKnown.filter((s) => s.kind === "method" || s.kind === "function" || s.kind === "field"));
    }
  } else {
    let ws = pos;
    while (ws > 0 && /[A-Za-z0-9_#.:]/.test(val[ws - 1])) ws--;
    const fullPrefix = val.slice(ws, pos);
    q = (fullPrefix.startsWith("#") || fullPrefix.includes("::")) ? fullPrefix.toLowerCase() : shortPrefix.toLowerCase();
    replaceStart = (q === fullPrefix.toLowerCase() && fullPrefix.length > shortPrefix.length) ? ws : shortStart;

    const seen = new Set();
    const pushAll = (arr) => {
      for (const it of (arr || [])) {
        const k = `${it.label}::${it.kind}`;
        if (seen.has(k)) continue;
        seen.add(k);
        pool.push(it);
      }
    };
    pushAll(builtins);
    // Include lowercase language keywords (e.g. Java: private, public, protected, static, final, return...)
    const langKws = VSCODE_KEYWORDS[tab.lang];
    if (langKws) {
      pushAll(Array.from(langKws).map((kw) => ({
        label: kw,
        kind: "keyword",
        detail: `${tab.lang} keyword`,
        insertText: kw,
      })));
    }
    // Scope member fields & methods from workspace symbols to the enclosing class (or superclass)
    // so typing `m` inside VehicleAudioHal.cpp only suggests VehicleAudioHal's own fields, not VhalPropertyClient's.
    const enc = vscodeFindEnclosingClass(val, pos, tab.lang);
    const encClsLow = (enc.cls || "").toLowerCase();
    const encSuperLow = (enc.superCls || "").toLowerCase();
    const scopedWsSyms = wsSyms.filter((s) => {
      if (!s.owner || s.kind === "class") return true;
      const oLow = s.owner.toLowerCase();
      return Boolean(encClsLow && (oLow === encClsLow || (encSuperLow && oLow === encSuperLow)));
    });
    pushAll(scopedWsSyms);
    pushAll(localSyms);
  }

  const typedPrefix = memberCtx ? (memberCtx.prefix || "") : shortPrefix;
  const matches = pool.filter((it) => {
    const lbl = (it.label || "").toLowerCase();
    if (!lbl) return false;
    if (!q) return true;
    if (!triggeredByOp && lbl === q && it.label === typedPrefix) return false; // already typed exact match
    return lbl.startsWith(q) || lbl.includes(q);
  });

  matches.sort((a, b) => {
    const al = a.label.toLowerCase();
    const bl = b.label.toLowerCase();
    // Prioritize exact case-sensitive prefix (e.g. typing "pri" -> "private" before "PrivateKey")
    const aExactStart = typedPrefix && a.label.startsWith(typedPrefix) ? 0 : 1;
    const bExactStart = typedPrefix && b.label.startsWith(typedPrefix) ? 0 : 1;
    if (aExactStart !== bExactStart) return aExactStart - bExactStart;
    const aStarts = q && al.startsWith(q) ? 0 : 1;
    const bStarts = q && bl.startsWith(q) ? 0 : 1;
    if (aStarts !== bStarts) return aStarts - bStarts;
    const kindRank = (k) => (k === "keyword" ? 0 : k === "method" || k === "function" ? 1 : k === "field" ? 2 : k === "class" ? 3 : k === "macro" || k === "snippet" ? 4 : 5);
    return kindRank(a.kind) - kindRank(b.kind) || al.localeCompare(bl);
  });

  const top = matches.slice(0, 15);
  if (!top.length) {
    vscodeHideAutocomplete();
    return;
  }

  vscodeState.acItems = top;
  vscodeState.acIndex = 0;
  vscodeState.acWordStart = replaceStart;
  vscodeState.acVisible = true;
  vscodePositionAutocomplete(ta, pos);
  vscodeRenderAutocomplete();
}

function vscodePositionAutocomplete(ta, pos) {
  const popup = $("#vscode-ac-popup");
  if (!popup) return;
  const before = (ta.value || "").slice(0, pos);
  const lines = before.split("\n");
  const lineIdx = lines.length - 1;
  const colIdx = lines[lineIdx].length;
  const lineH = Math.round(vscodeState.fontSize * 1.54);
  const charW = vscodeState.fontSize * 0.62;

  let top = 10 + (lineIdx + 1) * lineH - ta.scrollTop + 4;
  let left = 14 + colIdx * charW - ta.scrollLeft;

  const surface = ta.parentElement;
  if (surface) {
    const maxTop = Math.max(10, surface.clientHeight - 235);
    const maxLeft = Math.max(10, surface.clientWidth - 310);
    if (top > maxTop) top = Math.max(8, top - 240);
    left = Math.max(10, Math.min(left, maxLeft));
  }
  popup.style.top = `${top}px`;
  popup.style.left = `${left}px`;
  popup.classList.remove("hidden");
}

function _vscodeExtractParamsFromItem(it) {
  if (!it || (it.kind !== "method" && it.kind !== "function")) return { params: "", retType: "" };
  const detail = String(it.detail || "");
  const m = detail.match(/(\([^)]*\))/);
  const params = m ? m[1].replace(/\s+/g, " ").trim() : "";
  let retType = String(it.type || "").trim();
  if (!retType && m) {
    const before = detail.slice(0, m.index).trim();
    const parts = before.split(/\s+/);
    if (parts.length >= 2) retType = parts.slice(0, -1).join(" ");
  }
  return { params, retType };
}

function _vscodeBuildParamPlaceholders(paramsStr) {
  const inner = String(paramsStr || "").replace(/^\(/, "").replace(/\)$/, "").trim();
  if (!inner) return "";
  // Split top-level comma-separated parameters (ignoring commas inside generics like Map<String, Object>)
  const parts = [];
  let depth = 0;
  let cur = "";
  for (const ch of inner) {
    if (ch === "<" || ch === "(" || ch === "[") depth++;
    else if (ch === ">" || ch === ")" || ch === "]") depth = Math.max(0, depth - 1);
    if (ch === "," && depth === 0) {
      parts.push(cur.trim());
      cur = "";
    } else {
      cur += ch;
    }
  }
  if (cur.trim()) parts.push(cur.trim());

  const names = parts.map((p) => {
    // Strip default value (= ...), annotations (@NonNull), and extract parameter name
    const noDef = p.split("=")[0].trim();
    const cleaned = noDef.replace(/@[A-Za-z_]\w*(?:\([^)]*\))?\s*/g, "").replace(/\.\.\./g, "").trim();
    // Python/Kotlin style: "name: Type" -> "name"
    if (cleaned.includes(":")) return cleaned.split(":")[0].trim();
    // Java/C++ style: "final int propertyId" or "const std::string& key" -> last identifier
    const tokens = cleaned.split(/\s+/).filter(Boolean);
    const last = tokens[tokens.length - 1] || cleaned;
    return last.replace(/^[*&]+/, "").replace(/\[\]$/, "").trim();
  }).filter((n) => n && n !== "self" && n !== "cls");
  return names.join(", ");
}

function vscodeRenderAutocomplete() {
  const popup = $("#vscode-ac-popup");
  if (!popup || !vscodeState.acVisible) return;
  const badgeChar = (k) => (k === "class" ? "C" : k === "method" || k === "function" ? "ƒ" : k === "field" ? "•" : k === "macro" ? "#" : k === "snippet" ? "⚡" : "v");
  popup.innerHTML = vscodeState.acItems.map((it, idx) => {
    const { params, retType } = _vscodeExtractParamsFromItem(it);
    const paramsHtml = params ? `<span class="vscode-ac-params">${vscodeEscapeHtml(params)}</span>` : "";
    const rightDetail = params
      ? [retType, it.owner || it.source || ""].filter(Boolean).join(" · ")
      : (it.detail || it.source || "");
    return `
    <div class="vscode-ac-item${idx === vscodeState.acIndex ? " active" : ""}" data-idx="${idx}" title="${vscodeEscapeHtml(it.detail || it.label)}">
      <span class="vscode-ac-badge kind-${it.kind}">${badgeChar(it.kind)}</span>
      <span class="vscode-ac-label">${vscodeEscapeHtml(it.label)}${paramsHtml}</span>
      <span class="vscode-ac-detail">${vscodeEscapeHtml(rightDetail)}</span>
    </div>
  `;
  }).join("");

  popup.querySelectorAll(".vscode-ac-item").forEach((el) => {
    el.addEventListener("mousedown", (e) => {
      e.preventDefault();
      vscodeAcceptAutocomplete(Number(el.dataset.idx));
    });
  });
  const activeEl = popup.querySelector(".vscode-ac-item.active");
  if (activeEl && typeof activeEl.scrollIntoView === "function") {
    activeEl.scrollIntoView({ block: "nearest" });
  }
}

function vscodeAcceptAutocomplete(idx) {
  const ta = $("#vscode-textarea");
  const item = vscodeState.acItems[idx];
  if (!ta || !item) return;
  const pos = ta.selectionStart || 0;
  const start = vscodeState.acWordStart;
  let insert = item.insertText || item.label;
  let selStart = null;
  let selEnd = null;

  // For methods/functions with parameters, insert `name(param1, param2)` and select `param1`
  if ((item.kind === "method" || item.kind === "function") && insert.endsWith("(")) {
    const { params } = _vscodeExtractParamsFromItem(item);
    const placeholders = _vscodeBuildParamPlaceholders(params);
    if (placeholders) {
      insert = `${insert}${placeholders})`;
      const firstParam = placeholders.split(",")[0].trim();
      selStart = start + (item.insertText || item.label).length;
      selEnd = selStart + firstParam.length;
    } else {
      insert = `${insert})`;
      selStart = selEnd = start + insert.length - 1;
    }
  }

  const val = ta.value;
  ta.value = val.slice(0, start) + insert + val.slice(pos);
  if (selStart !== null && selEnd !== null) {
    ta.selectionStart = selStart;
    ta.selectionEnd = selEnd;
  } else {
    const newPos = start + insert.length - (insert.endsWith("()") ? 1 : 0);
    ta.selectionStart = ta.selectionEnd = newPos;
  }
  vscodeHideAutocomplete();
  ta.focus();
  ta.dispatchEvent(new Event("input"));
}

function vscodeHideAutocomplete() {
  vscodeState.acVisible = false;
  $("#vscode-ac-popup")?.classList.add("hidden");
}

/* ---------------- Ctrl+Hover Symbol Info Card (Local + BM25s) ---------------- */
const _vscodeHoverState = {
  timer: null,
  lastKey: "",
  cache: new Map(),
};

function vscodeHideHoverCard() {
  if (_vscodeHoverState.timer) {
    clearTimeout(_vscodeHoverState.timer);
    _vscodeHoverState.timer = null;
  }
  _vscodeHoverState.lastKey = "";
  $("#vscode-hover-card")?.classList.add("hidden");
}

function _vscodeWordAndLineAtMouse(ta, e) {
  if (!ta) return { word: "", lineText: "" };
  const rect = ta.getBoundingClientRect();
  const cs = window.getComputedStyle ? window.getComputedStyle(ta) : null;
  const padL = cs ? (parseFloat(cs.paddingLeft) || 14) : 14;
  const padT = cs ? (parseFloat(cs.paddingTop) || 10) : 10;
  const fs = cs ? (parseFloat(cs.fontSize) || vscodeState.fontSize || 13) : (vscodeState.fontSize || 13);
  const parsedLH = cs ? parseFloat(cs.lineHeight) : NaN;
  const lineH = Number.isFinite(parsedLH) && parsedLH > 0 ? parsedLH : Math.round(fs * 1.54);
  let charW = fs * 0.602;
  try {
    const cv = _vscodeWordAndLineAtMouse._cv || (_vscodeWordAndLineAtMouse._cv = document.createElement("canvas"));
    const ctx = cv.getContext("2d");
    if (ctx && cs) {
      ctx.font = `${cs.fontWeight || "normal"} ${cs.fontSize || `${fs}px`} ${cs.fontFamily || "monospace"}`;
      const m = ctx.measureText("MMMMMMMMMM");
      if (m && m.width > 0) charW = m.width / 10;
    }
  } catch { /* fallback to ratio */ }

  const relX = (e.clientX - rect.left) + ta.scrollLeft - padL;
  const relY = (e.clientY - rect.top) + ta.scrollTop - padT;
  const lineIdx = Math.floor(relY / lineH);
  const colIdx = Math.floor(relX / charW);
  const lines = (ta.value || "").split("\n");
  if (lineIdx < 0 || lineIdx >= lines.length) return { word: "", lineText: "" };
  const ln = lines[lineIdx] || "";
  if (colIdx < 0 || colIdx > ln.length + 1) return { word: "", lineText: ln };

  let probe = Math.min(colIdx, ln.length);
  if (probe < ln.length && !/[A-Za-z0-9_]/.test(ln[probe])) {
    if (probe > 0 && /[A-Za-z0-9_]/.test(ln[probe - 1])) probe -= 1;
    else if (probe + 1 < ln.length && /[A-Za-z0-9_]/.test(ln[probe + 1])) probe += 1;
  } else if (probe === ln.length && probe > 0 && /[A-Za-z0-9_]/.test(ln[probe - 1])) {
    probe -= 1;
  }

  let s = probe;
  let end = probe;
  while (s > 0 && /[A-Za-z0-9_]/.test(ln[s - 1])) s--;
  while (end < ln.length && /[A-Za-z0-9_]/.test(ln[end])) end++;
  const word = ln.slice(s, end);
  if (!word || word.length < 2 || /^\d+$/.test(word)) return { word: "", lineText: ln };
  return { word, lineText: ln };
}

function _vscodeWordAtMouse(ta, e) {
  return _vscodeWordAndLineAtMouse(ta, e).word;
}

function _vscodeRenderHoverCard(ta, e, info) {
  const card = $("#vscode-hover-card");
  if (!card || !info) return;
  const srcBadge = info.source === "bm25s"
    ? `<span class="tag" style="font-size:9.5px;color:#3fb950;">⚡ BM25s</span>`
    : `<span class="tag" style="font-size:9.5px;">${vscodeEscapeHtml(info.kind || "symbol")}</span>`;
  const locText = info.path ? `${info.path}${info.line ? `:${info.line}` : ""}` : (info.source || "");
  card.innerHTML =
    `<div class="vscode-hover-sig">${srcBadge} ${vscodeEscapeHtml(info.signature || info.label)}</div>` +
    `<div class="vscode-hover-meta">` +
    (locText ? `<span class="vscode-hover-loc" id="vscode-hover-jump" title="Click để mở file">${vscodeEscapeHtml(locText)}</span>` : `<span></span>`) +
    `<span style="flex-shrink:0;opacity:0.75;">Ctrl+Click: F12</span>` +
    `</div>`;

  const jumpEl = card.querySelector("#vscode-hover-jump");
  if (jumpEl && info.path) {
    jumpEl.addEventListener("mousedown", async (ev) => {
      ev.preventDefault();
      vscodeHideHoverCard();
      const tab = vscodeGetActiveTab();
      await vscodeJumpToLocation(info.root || tab?.root || vscodeState.activeRoot, info.path, info.line || 1, info.col || 1, true);
    });
  }

  const surface = ta.parentElement;
  const sRect = surface ? surface.getBoundingClientRect() : ta.getBoundingClientRect();
  let left = e.clientX - sRect.left + 10;
  let top = e.clientY - sRect.top - 78;
  if (top < 8) top = e.clientY - sRect.top + 22;
  const maxLeft = Math.max(10, (surface ? surface.clientWidth : 600) - 380);
  card.style.left = `${Math.max(8, Math.min(left, maxLeft))}px`;
  card.style.top = `${Math.max(8, top)}px`;
  card.classList.remove("hidden");
}

function vscodeHandleEditorHoverMove(ta, e) {
  if (!(e.ctrlKey || e.metaKey)) {
    if (!$("#vscode-hover-card")?.classList.contains("hidden")) vscodeHideHoverCard();
    return;
  }
  const tab = vscodeGetActiveTab();
  if (!tab) return;
  const word = _vscodeWordAtMouse(ta, e);
  if (!word) {
    vscodeHideHoverCard();
    return;
  }
  const langKws = VSCODE_KEYWORDS[tab.lang];
  if (langKws && langKws.has(word)) {
    vscodeHideHoverCard();
    return;
  }
  const cacheKey = `${tab.root}::${tab.path}::${word}`;
  if (_vscodeHoverState.lastKey === cacheKey) return;
  _vscodeHoverState.lastKey = cacheKey;

  if (_vscodeHoverState.timer) clearTimeout(_vscodeHoverState.timer);
  const evSnap = { clientX: e.clientX, clientY: e.clientY };

  if (_vscodeHoverState.cache.has(cacheKey)) {
    const cached = _vscodeHoverState.cache.get(cacheKey);
    if (cached) _vscodeRenderHoverCard(ta, evSnap, cached);
    return;
  }

  _vscodeHoverState.timer = setTimeout(async () => {
    try {
      // 1. Fast 0ms local + prefetched workspace symbol match
      const localSyms = vscodeExtractLocalSymbols(tab.content || "", tab.lang);
      const wsSyms = vscodeState.workspaceSymbols.get(`${tab.root}::${tab.lang}`) || [];
      const foundLocal = [...localSyms, ...wsSyms].find(
        (s) => s.label === word && s.kind !== "keyword" && s.detail && s.detail !== "local"
      );
      if (foundLocal) {
        const localInfo = {
          label: word,
          kind: foundLocal.kind,
          signature: foundLocal.detail,
          path: foundLocal.source === "this file" ? tab.path : "",
          root: tab.root,
          line: 1,
          source: foundLocal.source || "local",
        };
        _vscodeRenderHoverCard(ta, evSnap, localInfo);
      }

      // 2. Backend exact definition (skip BM25 on hover to keep hover lightweight)
      const qs = new URLSearchParams({
        root: tab.root,
        symbol: word,
        current_path: tab.path,
        lang: tab.lang || "",
        no_bm25: "1",
      });
      const data = await api(`/api/code/definition?${qs.toString()}`);
      if (_vscodeHoverState.lastKey !== cacheKey) return;
      const best = (data?.matches || [])[0];
      if (best) {
        const info = {
          label: word,
          kind: best.kind || "symbol",
          signature: best.signature || best.preview || word,
          path: best.path || "",
          root: best.root || tab.root,
          line: best.line || 1,
          col: best.col || 1,
          source: best.source || (best.is_current ? "this file" : "workspace"),
        };
        _vscodeHoverState.cache.set(cacheKey, info);
        if (_vscodeHoverState.cache.size > 120) {
          const fk = _vscodeHoverState.cache.keys().next().value;
          if (fk) _vscodeHoverState.cache.delete(fk);
        }
        _vscodeRenderHoverCard(ta, evSnap, info);
      } else if (foundLocal) {
        _vscodeHoverState.cache.set(cacheKey, {
          label: word,
          kind: foundLocal.kind,
          signature: foundLocal.detail,
          source: foundLocal.source || "local",
        });
      } else {
        // Cache negative result so hovering the same unknown identifier doesn't rescan
        _vscodeHoverState.cache.set(cacheKey, null);
        if (_vscodeHoverState.cache.size > 120) {
          const fk = _vscodeHoverState.cache.keys().next().value;
          if (fk) _vscodeHoverState.cache.delete(fk);
        }
      }
    } catch { /* silent hover */ }
  }, 130);
}

/* ---------------- Auto-Import 1-Click (Java / Kotlin) ---------------- */
const _VSCODE_JVM_BUILTINS = new Set([
  "String", "Object", "Integer", "Boolean", "Long", "Double", "Float", "Byte", "Short",
  "Character", "Void", "Class", "System", "Math", "Thread", "Runnable", "Throwable",
  "Exception", "RuntimeException", "Error", "IllegalStateException", "IllegalArgumentException",
  "NullPointerException", "UnsupportedOperationException", "IndexOutOfBoundsException",
  "Number", "Enum", "StringBuilder", "StringBuffer", "CharSequence", "Comparable", "Iterable",
  "AutoCloseable", "Override", "Deprecated", "SuppressWarnings", "FunctionalInterface",
  "Unit", "Any", "Nothing", "Int", "Pair", "Triple", "Array", "IntArray", "LongArray",
  "BooleanArray", "ByteArray", "FloatArray", "DoubleArray", "MutableList", "MutableMap", "MutableSet",
]);

const _vscodeAutoImportState = {
  timer: null,
  lastKey: "",
  candidates: [],
  cache: new Map(),
};

function vscodeHideAutoImport() {
  if (_vscodeAutoImportState.timer) {
    clearTimeout(_vscodeAutoImportState.timer);
    _vscodeAutoImportState.timer = null;
  }
  _vscodeAutoImportState.lastKey = "";
  _vscodeAutoImportState.candidates = [];
  const bar = $("#vscode-auto-import-bar");
  if (bar) {
    bar.innerHTML = "";
    bar.classList.add("hidden");
  }
}

function _vscodeWordAtCursor(ta) {
  const val = ta.value || "";
  const pos = ta.selectionStart || 0;
  let s = pos;
  let end = pos;
  while (s > 0 && /[A-Za-z0-9_]/.test(val[s - 1])) s--;
  while (end < val.length && /[A-Za-z0-9_]/.test(val[end])) end++;
  return val.slice(s, end);
}

function _vscodeRenderAutoImportBar(candidates) {
  const bar = $("#vscode-auto-import-bar");
  if (!bar) return;
  _vscodeAutoImportState.candidates = candidates || [];
  if (!candidates || !candidates.length) {
    bar.innerHTML = "";
    bar.classList.add("hidden");
    return;
  }
  const top = candidates.slice(0, 2);
  bar.innerHTML = top.map((c, idx) => {
    const srcTag = c.source === "bm25s" ? `<span class="ai-imp-src">⚡BM25s</span>` : "";
    const hint = idx === 0 ? " (Alt+Enter)" : "";
    const title = `Chèn import ${c.fqn} [${c.source}${c.path ? ": " + c.path : ""}]${hint}`;
    return `<button type="button" class="vscode-auto-import-btn" data-fqn="${vscodeEscapeHtml(c.fqn)}" title="${vscodeEscapeHtml(title)}">💡 Import ${vscodeEscapeHtml(c.fqn)} ${srcTag}</button>`;
  }).join("");
  bar.querySelectorAll(".vscode-auto-import-btn").forEach((btn) => {
    btn.addEventListener("mousedown", (e) => {
      e.preventDefault();
      vscodeInsertAutoImport(btn.dataset.fqn);
    });
  });
  bar.classList.remove("hidden");
}

function vscodeScheduleAutoImport() {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || tab.readonly || !ta) {
    vscodeHideAutoImport();
    return;
  }
  const lang = String(tab.lang || "").toLowerCase();
  if (lang !== "java" && lang !== "kotlin") {
    vscodeHideAutoImport();
    return;
  }

  const word = _vscodeWordAtCursor(ta);
  if (!word || !/^[A-Z][A-Za-z0-9_]{1,}$/.test(word) || _VSCODE_JVM_BUILTINS.has(word)) {
    vscodeHideAutoImport();
    return;
  }

  const text = ta.value || "";
  const escaped = word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  // Skip if already imported or declared in this file
  if (new RegExp(`^\\s*import\\s+(?:static\\s+)?[\\w.]+\\.${escaped}\\s*;?\\s*$`, "m").test(text)) {
    vscodeHideAutoImport();
    return;
  }
  if (new RegExp(`\\b(?:class|interface|enum|record|object|@interface)\\s+${escaped}\\b`).test(text)) {
    vscodeHideAutoImport();
    return;
  }

  const curPkgMatch = text.match(/^\s*package\s+([A-Za-z_][\w.]*)\s*;?/m);
  const curPkg = curPkgMatch ? curPkgMatch[1] : "";
  const cacheKey = `${tab.root}::${lang}::${word}`;
  if (_vscodeAutoImportState.lastKey === cacheKey && _vscodeAutoImportState.candidates.length) {
    return;
  }
  _vscodeAutoImportState.lastKey = cacheKey;

  if (_vscodeAutoImportState.timer) clearTimeout(_vscodeAutoImportState.timer);

  const filterSamePkg = (list) => (list || []).filter((c) => {
    if (curPkg && c.package === curPkg) return false;
    // Also skip wildcard import of same package
    const escPkg = String(c.package || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    if (escPkg && new RegExp(`^\\s*import\\s+${escPkg}\\.\\*\\s*;?\\s*$`, "m").test(text)) return false;
    return true;
  });

  if (_vscodeAutoImportState.cache.has(cacheKey)) {
    const filtered = filterSamePkg(_vscodeAutoImportState.cache.get(cacheKey));
    _vscodeRenderAutoImportBar(filtered);
    return;
  }

  _vscodeAutoImportState.timer = setTimeout(async () => {
    try {
      const qs = new URLSearchParams({
        root: tab.root,
        symbol: word,
        current_path: tab.path,
        lang,
      });
      const data = await api(`/api/code/auto-import?${qs.toString()}`);
      if (_vscodeAutoImportState.lastKey !== cacheKey) return;
      const list = Array.isArray(data?.candidates) ? data.candidates : [];
      _vscodeAutoImportState.cache.set(cacheKey, list);
      if (_vscodeAutoImportState.cache.size > 200) {
        const fk = _vscodeAutoImportState.cache.keys().next().value;
        if (fk) _vscodeAutoImportState.cache.delete(fk);
      }
      _vscodeRenderAutoImportBar(filterSamePkg(list));
    } catch { /* silent auto-import */ }
  }, 240);
}

function vscodeInsertAutoImport(fqn) {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || tab.readonly || !ta || !fqn) return;
  const lang = String(tab.lang || "").toLowerCase();
  const isKotlin = lang === "kotlin";
  const importStmt = isKotlin ? `import ${fqn}` : `import ${fqn};`;

  const val = ta.value || "";
  const eol = val.includes("\r\n") ? "\r\n" : "\n";
  const escFqn = fqn.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  if (new RegExp(`^\\s*import\\s+${escFqn}\\s*;?\\s*$`, "m").test(val)) {
    vscodeHideAutoImport();
    return;
  }

  const lines = val.split(/\r?\n/);
  const normalImportIdxs = [];
  let lastImportIdx = -1;
  let pkgIdx = -1;
  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i];
    if (pkgIdx === -1 && /^\s*package\s+[A-Za-z_][\w.]*\s*;?/.test(ln)) {
      pkgIdx = i;
    }
    const m = ln.match(/^\s*import\s+(static\s+)?([\w.]+(?:\.\*)?)\s*;?\s*$/);
    if (m) {
      lastImportIdx = i;
      if (!m[1]) normalImportIdxs.push({ idx: i, target: m[2] });
    }
  }

  let insertLines = [importStmt];
  let insertAt = 0;
  if (normalImportIdxs.length > 0) {
    const bigger = normalImportIdxs.find((x) => x.target.localeCompare(fqn) > 0);
    insertAt = bigger ? bigger.idx : (normalImportIdxs[normalImportIdxs.length - 1].idx + 1);
  } else if (lastImportIdx >= 0) {
    insertAt = lastImportIdx + 1;
    insertLines = ["", importStmt];
  } else if (pkgIdx >= 0) {
    insertAt = pkgIdx + 1;
    const hasBlankAfter = pkgIdx + 1 < lines.length && lines[pkgIdx + 1].trim() === "";
    insertLines = hasBlankAfter ? ["", importStmt] : ["", importStmt, ""];
  } else {
    insertAt = 0;
    insertLines = [importStmt, ""];
  }

  const oldSelStart = ta.selectionStart || 0;
  const oldSelEnd = ta.selectionEnd || 0;
  const oldScrollTop = ta.scrollTop;

  // Calculate exact character offset of insertion line so cursor stays on the exact same word
  const prefixBeforeInsert = lines.slice(0, insertAt).join(eol);
  const insertCharOffset = insertAt > 0 ? prefixBeforeInsert.length + eol.length : 0;
  const addedLen = insertLines.join(eol).length + eol.length;

  lines.splice(insertAt, 0, ...insertLines);
  const nextVal = lines.join(eol);

  ta.value = nextVal;
  const shift = oldSelStart >= insertCharOffset ? addedLen : 0;
  ta.selectionStart = Math.min(nextVal.length, oldSelStart + shift);
  ta.selectionEnd = Math.min(nextVal.length, oldSelEnd + shift);
  ta.scrollTop = oldScrollTop;
  ta.focus();
  ta.dispatchEvent(new Event("input"));
  vscodeHideAutoImport();
  toast("Auto-Import 💡", `Đã thêm ${importStmt}`, "ok", 2200);
}

/* ==============================================================================
   Visual Code <-> AI Agent Live Sync
   ============================================================================== */
let _vscodeAiSyncTimer = null;
let _vscodeLastAutoTarget = "";
const _VSCODE_AI_TARGET_KEY = "telua_web_ai_target_path";

function vscodeSyncTargetPathToAI(newPath, force = false) {
  const clean = String(newPath || "").trim();
  if (!clean) return;
  const targetInput = $("#ai-target-file");
  if (!targetInput) return;
  const curVal = (targetInput.value || "").trim();
  if (force || !curVal || curVal === _vscodeLastAutoTarget) {
    targetInput.value = clean;
    _vscodeLastAutoTarget = clean;
    try {
      localStorage.setItem(_VSCODE_AI_TARGET_KEY, clean);
    } catch { /* ignore storage errors */ }
  }
}

function vscodeSyncActiveRootToAI(force = true) {
  const activeRootObj = (vscodeState.roots || []).find((r) => r.id === vscodeState.activeRoot);
  const rootPath = String(activeRootObj?.path || "").replace(/[\\/]+$/, "");
  if (rootPath) {
    vscodeSyncTargetPathToAI(rootPath, force);
  }
  vscodeSyncAIContext(true, false);
}

function vscodeSyncAIContext(immediate = false, forceTargetSync = false) {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  const chip = $("#ai-vscode-link-chip");

  let line = 1;
  let col = 1;
  let selectedText = "";
  if (tab && ta) {
    const start = ta.selectionStart || 0;
    const end = ta.selectionEnd || 0;
    const before = (ta.value || "").slice(0, start);
    const parts = before.split("\n");
    line = parts.length;
    col = parts[parts.length - 1].length + 1;
    if (end > start) {
      selectedText = (ta.value || "").slice(start, end).slice(0, 4000);
    }
  }

  const activeRootObj = (vscodeState.roots || []).find((r) => r.id === vscodeState.activeRoot);
  const activeRootPath = String(activeRootObj?.path || "").replace(/[\\/]+$/, "");
  const rootObj = tab ? vscodeState.roots.find((r) => r.id === tab.root) : activeRootObj;
  const rootBase = String(rootObj?.path || "").replace(/[\\/]+$/, "");
  const cleanRel = String(tab?.path || "").replace(/^\/+/, "");
  const fullPath = tab
    ? (rootBase && !String(tab.path || "").startsWith("/") && !/^[A-Za-z]:[\\/]/.test(String(tab.path || ""))
      ? (cleanRel ? `${rootBase}/${cleanRel}` : rootBase)
      : (tab.path || ""))
    : "";

  if (chip) {
    if (tab) {
      const langLbl = VSCODE_LANG_LABELS[tab.lang] || tab.lang;
      chip.textContent = `🧩 ${tab.name} : L${line} (${langLbl})`;
      chip.title = `File đang mở trong Visual Code: ${fullPath} (AI Agent tự nhận ngữ cảnh file này). Click để quay lại Visual Code`;
      chip.classList.remove("hidden");
    } else {
      chip.classList.add("hidden");
    }
  }

  const tabMatchesActiveRoot = Boolean(tab && (!vscodeState.activeRoot || tab.root === vscodeState.activeRoot));
  if (tabMatchesActiveRoot && fullPath) {
    vscodeSyncTargetPathToAI(fullPath, forceTargetSync);
  } else if (activeRootPath) {
    vscodeSyncTargetPathToAI(activeRootPath, forceTargetSync);
  }

  const send = () => {
    const payload = tab
      ? {
        active_root: vscodeState.activeRoot || tab.root,
        active_root_path: activeRootPath || rootBase,
        active_file: {
          root: tab.root,
          root_path: rootBase,
          path: fullPath,
          rel_path: tab.path,
          name: tab.name,
          language: tab.lang,
          line,
          col,
          total_lines: (tab.content || "").split("\n").length,
          dirty: tab.content !== tab.savedContent,
          selected_text: selectedText,
          content_snippet: (tab.content || "").slice(0, 12000),
        },
        open_files: vscodeState.openTabs.map((t) => {
          const ro = vscodeState.roots.find((r) => r.id === t.root);
          const rb = String(ro?.path || "").replace(/[\\/]+$/, "");
          const rel = String(t.path || "").replace(/^\/+/, "");
          return rb && !String(t.path || "").startsWith("/") && !/^[A-Za-z]:[\\/]/.test(String(t.path || ""))
            ? (rel ? `${rb}/${rel}` : rb)
            : t.path;
        }),
      }
      : {
        active_root: vscodeState.activeRoot || "",
        active_root_path: activeRootPath,
        active_file: null,
        open_files: [],
      };

    fetch("/api/code/ai-context", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }).catch(() => { });
  };

  if (_vscodeAiSyncTimer) clearTimeout(_vscodeAiSyncTimer);
  if (immediate) send();
  else _vscodeAiSyncTimer = setTimeout(send, 350);
}

function vscodeAskAI() {
  const tab = vscodeGetActiveTab();
  if (!tab) return;
  vscodeSyncAIContext(true);
  switchTab("ai");
  const inp = $("#ai-input");
  if (inp) {
    if (!inp.value.trim()) {
      inp.placeholder = `Hỏi AI về ${tab.name} (vd: giải thích hàm này, tìm bug, viết unit test)…`;
    }
    setTimeout(() => inp.focus(), 60);
  }
  toast("🤖 Đã liên kết Visual Code → AI Agent", `AI đã nhận ngữ cảnh file '${tab.name}'.`, "ok", 2800);
}


/* ==============================================================================
   Line Editing Shortcuts (Move Lines Up/Down, Duplicate Lines)
   ============================================================================== */
function vscodeMoveSelectedLines(dir) {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || tab.readonly || !ta) return;
  const val = ta.value || "";
  const eol = val.includes("\r\n") ? "\r\n" : "\n";
  const lines = val.split(/\r?\n/);
  const start = ta.selectionStart || 0;
  const end = ta.selectionEnd || 0;
  const startLine = val.slice(0, start).split(/\r?\n/).length - 1;
  const effEnd = (end > start && val[end - 1] === "\n") ? end - 1 : end;
  const endLine = val.slice(0, effEnd).split(/\r?\n/).length - 1;

  if (dir < 0 && startLine <= 0) return;
  if (dir > 0 && endLine >= lines.length - 1) return;

  const block = lines.slice(startLine, endLine + 1);
  if (dir < 0) {
    const swap = lines[startLine - 1];
    lines.splice(startLine - 1, block.length + 1, ...block, swap);
  } else {
    const swap = lines[endLine + 1];
    lines.splice(startLine, block.length + 1, swap, ...block);
  }
  const nextVal = lines.join(eol);
  const newStartLine = startLine + dir;
  const newEndLine = endLine + dir;
  let newStart = 0;
  for (let i = 0; i < newStartLine; i++) newStart += lines[i].length + eol.length;
  let newEnd = newStart;
  for (let i = newStartLine; i <= newEndLine; i++) newEnd += lines[i].length + (i < newEndLine ? eol.length : 0);

  ta.value = nextVal;
  ta.selectionStart = newStart;
  ta.selectionEnd = end > start ? newEnd : newStart;
  ta.dispatchEvent(new Event("input"));
}

function vscodeDuplicateSelectedLines() {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || tab.readonly || !ta) return;
  const val = ta.value || "";
  const eol = val.includes("\r\n") ? "\r\n" : "\n";
  const start = ta.selectionStart || 0;
  const end = ta.selectionEnd || 0;
  const lineStart = val.lastIndexOf("\n", start - 1) + 1;
  const effEnd = (end > lineStart && val[end - 1] === "\n") ? end - 1 : end;
  const nextNl = val.indexOf("\n", effEnd);
  const lineEnd = nextNl === -1 ? val.length : nextNl;
  const block = val.slice(lineStart, lineEnd);
  const insertPos = lineEnd;
  ta.value = val.slice(0, insertPos) + eol + block + val.slice(insertPos);
  ta.selectionStart = insertPos + eol.length;
  ta.selectionEnd = insertPos + eol.length + block.length;
  ta.dispatchEvent(new Event("input"));
}

/* ==============================================================================
   Find All References (Shift+F12 / Right-Click)
   ============================================================================== */
async function vscodeFindAllReferences(explicitSymbol = "") {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || !ta) return;
  let symbol = (explicitSymbol || "").trim();
  if (!symbol) {
    const sel = ta.value.slice(ta.selectionStart || 0, ta.selectionEnd || 0).trim();
    if (/^[A-Za-z_]\w*$/.test(sel)) {
      symbol = sel;
    } else {
      symbol = typeof vscodeGetWordAtOffset === "function"
        ? vscodeGetWordAtOffset(ta.value, ta.selectionStart || 0)
        : "";
    }
  }
  if (!symbol) {
    toast("Find References", "Đặt con trỏ hoặc bôi đen tên hàm/biến để tìm tất cả nơi tham chiếu.", "info", 2800);
    return;
  }
  try {
    const qs = new URLSearchParams({
      root: tab.root,
      symbol,
      current_path: tab.path,
      lang: tab.lang || "",
      limit: "100",
    });
    const data = await api(`/api/code/references?${qs.toString()}`);
    const matches = data.matches || [];
    if (!matches.length) {
      toast("Find References", `Không tìm thấy tham chiếu nào cho '${symbol}'.`, "warn", 2800);
      return;
    }
    const picker = $("#vscode-def-picker");
    const titleEl = $("#vscode-def-picker-title");
    const listEl = $("#vscode-def-picker-list");
    if (!picker || !listEl) return;
    if (titleEl) {
      titleEl.textContent = `🔎 References of '${symbol}' (${matches.length}${data.truncated ? "+" : ""})`;
    }
    const truncBanner = data.truncated
      ? `<div class="meta" style="padding:6px 12px;color:#d29922;border-bottom:1px solid var(--border);font-size:11px;">⚠️ Kết quả bị giới hạn (đã quét ${data.scanned_files || 0} file) — có thể còn tham chiếu khác.</div>`
      : "";
    listEl.innerHTML = truncBanner + matches.map((m, idx) => `
      <div class="vscode-def-item" data-idx="${idx}">
        <div class="vscode-def-item-loc">${vscodeEscapeHtml(m.path)}:${m.line}${m.cross_module ? ' <span class="badge">cross-module</span>' : ""}</div>
        <div class="vscode-def-item-sig mono">${vscodeEscapeHtml(m.preview || "")}</div>
      </div>
    `).join("");
    listEl.querySelectorAll(".vscode-def-item").forEach((el) => {
      el.addEventListener("click", async () => {
        const m = matches[Number(el.dataset.idx)];
        picker.classList.add("hidden");
        if (m) await vscodeJumpToLocation(m.root || tab.root, m.path, m.line, m.col || 1, true);
      });
    });
    picker.classList.remove("hidden");
  } catch (err) {
    toast("Find References lỗi", err.message, "err", 3500);
  }
}

/* ==============================================================================
   Find & Replace in Active File (Ctrl+F / Ctrl+H)
   ============================================================================== */
const _vscodeFindState = {
  matches: [],
  idx: -1,
  caseSensitive: false,
};

function vscodeOpenFindBar(showReplace = false) {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  const bar = $("#vscode-find-bar");
  const inp = $("#vscode-find-input");
  const repRow = $("#vscode-replace-row");
  const togBtn = $("#btn-vscode-find-toggle-rep");
  if (!tab || !ta || !bar || !inp) return;

  // Exit preview if currently previewing so find works in editor
  if (vscodeState.docPreviewOpen) vscodeToggleDocPreview(false);

  bar.classList.remove("hidden");
  if (repRow) repRow.classList.toggle("hidden", !showReplace);
  if (togBtn) togBtn.textContent = showReplace ? "▾" : "▸";

  const sel = ta.value.slice(ta.selectionStart || 0, ta.selectionEnd || 0);
  if (sel && !sel.includes("\n") && sel.length <= 120) {
    inp.value = sel;
  }
  vscodeFindComputeMatches(true);
  inp.focus();
  inp.select();
}

function _vscodeApplyFindHighlights(codeEl) {
  const bar = $("#vscode-find-bar");
  if (!codeEl || !bar || bar.classList.contains("hidden")) return;
  const matches = _vscodeFindState.matches || [];
  if (!matches.length) return;
  const curIdx = _vscodeFindState.idx;

  // Walk text nodes in exact character order so syntax-highlight <span>s stay intact
  const walker = document.createTreeWalker(codeEl, NodeFilter.SHOW_TEXT);
  const nodes = [];
  let node;
  while ((node = walker.nextNode())) nodes.push(node);

  let offset = 0;
  let mIdx = 0;
  for (let i = 0; i < nodes.length && mIdx < matches.length; i++) {
    const tn = nodes[i];
    const txt = tn.nodeValue || "";
    const nStart = offset;
    const nEnd = offset + txt.length;
    offset = nEnd;

    while (mIdx < matches.length && matches[mIdx].end <= nStart) mIdx++;
    if (mIdx >= matches.length || matches[mIdx].start >= nEnd) continue;

    const frag = document.createDocumentFragment();
    let localPos = 0;
    let scanIdx = mIdx;
    while (scanIdx < matches.length && matches[scanIdx].start < nEnd) {
      const m = matches[scanIdx];
      const segStart = Math.max(0, m.start - nStart);
      const segEnd = Math.min(txt.length, m.end - nStart);
      if (segStart > localPos) {
        frag.appendChild(document.createTextNode(txt.slice(localPos, segStart)));
      }
      if (segEnd > segStart) {
        const mark = document.createElement("mark");
        mark.className = scanIdx === curIdx ? "vscode-find-hl current" : "vscode-find-hl";
        mark.textContent = txt.slice(segStart, segEnd);
        frag.appendChild(mark);
        localPos = segEnd;
      }
      if (m.end <= nEnd) {
        scanIdx++;
      } else {
        break;
      }
    }
    if (localPos < txt.length) {
      frag.appendChild(document.createTextNode(txt.slice(localPos)));
    }
    tn.parentNode?.replaceChild(frag, tn);
    mIdx = scanIdx;
  }
}

function vscodeCloseFindBar() {
  $("#vscode-find-bar")?.classList.add("hidden");
  _vscodeFindState.matches = [];
  _vscodeFindState.idx = -1;
  vscodeSyncEditorRender();
  $("#vscode-textarea")?.focus();
}

function vscodeFindComputeMatches(jumpNearest = false) {
  const ta = $("#vscode-textarea");
  const inp = $("#vscode-find-input");
  const cntEl = $("#vscode-find-count");
  if (!ta || !inp) return;
  const q = inp.value || "";
  _vscodeFindState.matches = [];
  _vscodeFindState.idx = -1;
  if (!q) {
    if (cntEl) cntEl.textContent = "0/0";
    vscodeSyncEditorRender();
    return;
  }
  const text = ta.value || "";
  const hay = _vscodeFindState.caseSensitive ? text : text.toLowerCase();
  const needle = _vscodeFindState.caseSensitive ? q : q.toLowerCase();
  let pos = 0;
  while (pos <= hay.length) {
    const hit = hay.indexOf(needle, pos);
    if (hit === -1) break;
    _vscodeFindState.matches.push({ start: hit, end: hit + q.length });
    pos = hit + Math.max(1, needle.length);
    if (_vscodeFindState.matches.length >= 2000) break;
  }
  if (!_vscodeFindState.matches.length) {
    if (cntEl) cntEl.textContent = "0/0";
    vscodeSyncEditorRender();
    return;
  }
  if (jumpNearest) {
    const cur = ta.selectionStart || 0;
    const foundIdx = _vscodeFindState.matches.findIndex((m) => m.start >= cur);
    _vscodeFindState.idx = foundIdx >= 0 ? foundIdx : 0;
    vscodeFindSelectCurrent(false);
  } else {
    if (cntEl) cntEl.textContent = `${Math.max(1, _vscodeFindState.idx + 1)}/${_vscodeFindState.matches.length}`;
    vscodeSyncEditorRender();
  }
}

function vscodeFindSelectCurrent(focusEditor = false) {
  const ta = $("#vscode-textarea");
  const cntEl = $("#vscode-find-count");
  const total = _vscodeFindState.matches.length;
  if (!ta || !total) {
    if (cntEl) cntEl.textContent = "0/0";
    vscodeSyncEditorRender();
    return;
  }
  const idx = ((_vscodeFindState.idx % total) + total) % total;
  _vscodeFindState.idx = idx;
  const m = _vscodeFindState.matches[idx];
  if (cntEl) cntEl.textContent = `${idx + 1}/${total}`;
  ta.setSelectionRange(m.start, m.end);
  // Scroll editor to match line
  const lineIdx = (ta.value.slice(0, m.start).match(/\n/g) || []).length;
  const lh = Math.round((vscodeState.fontSize || 13) * 1.55);
  ta.scrollTop = Math.max(0, lineIdx * lh - Math.floor(ta.clientHeight * 0.35));
  vscodeSyncEditorRender();
  if (typeof vscodeSyncScroll === "function") vscodeSyncScroll();
  if (focusEditor) ta.focus();
}

function vscodeFindStep(delta) {
  if (!_vscodeFindState.matches.length) {
    vscodeFindComputeMatches(true);
    return;
  }
  _vscodeFindState.idx += delta;
  vscodeFindSelectCurrent(false);
}

function vscodeReplaceOne() {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  const rep = $("#vscode-replace-input")?.value ?? "";
  if (!tab || tab.readonly || !ta) return;
  if (!_vscodeFindState.matches.length || _vscodeFindState.idx < 0) {
    vscodeFindComputeMatches(true);
    return;
  }
  const m = _vscodeFindState.matches[_vscodeFindState.idx];
  const val = ta.value || "";
  ta.value = val.slice(0, m.start) + rep + val.slice(m.end);
  ta.selectionStart = ta.selectionEnd = m.start + rep.length;
  ta.dispatchEvent(new Event("input"));
  vscodeFindComputeMatches(true);
}

function vscodeReplaceAll() {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  const q = $("#vscode-find-input")?.value || "";
  const rep = $("#vscode-replace-input")?.value ?? "";
  if (!tab || tab.readonly || !ta || !q) return;
  vscodeFindComputeMatches(false);
  const count = _vscodeFindState.matches.length;
  if (!count) return;
  const escRe = q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const re = new RegExp(escRe, _vscodeFindState.caseSensitive ? "g" : "gi");
  ta.value = (ta.value || "").replace(re, () => rep);
  ta.dispatchEvent(new Event("input"));
  vscodeFindComputeMatches(false);
  toast("Replace All ✓", `Đã thay thế ${count} vị trí trong '${tab.name}'.`, "ok", 2500);
}

/* ==============================================================================
   Quick Palette: Outline (Ctrl+Shift+O) | Go to Line (Ctrl+G) | Global Grep (Ctrl+Shift+F)
   ============================================================================== */
const _vscodeQpState = {
  mode: "outline", // "outline" | "line" | "grep"
  items: [],
  activeIdx: 0,
  grepTimer: null,
};

function vscodeExtractFileOutline(text, lang) {
  const lines = String(text || "").split(/\r?\n/);
  const items = [];
  const l = String(lang || "").toLowerCase();

  if (l === "markdown" || l === "md") {
    lines.forEach((ln, i) => {
      const m = ln.match(/^(#{1,4})\s+(.+?)\s*$/);
      if (m) items.push({ kind: `H${m[1].length}`, label: m[2], line: i + 1, col: 1 });
    });
    return items;
  }
  if (l === "rst") {
    for (let i = 0; i < lines.length - 1; i++) {
      const cur = lines[i].trim();
      const nxt = lines[i + 1].trim();
      if (cur && /^[=\-~^#*+]{3,}$/.test(nxt) && nxt.length >= Math.min(3, cur.length)) {
        items.push({ kind: "sec", label: cur, line: i + 1, col: 1 });
      }
    }
    return items;
  }
  if (l === "python") {
    lines.forEach((ln, i) => {
      const m = ln.match(/^(\s*)(async\s+def|def|class)\s+([A-Za-z_]\w*)/);
      if (m) items.push({ kind: m[2] === "class" ? "class" : "def", label: m[3], line: i + 1, col: m[1].length + 1 });
    });
    return items;
  }

  // Java / Kotlin / C++ / JS / TS / Go / Rust
  const clsRe = /\b(?:class|interface|enum|struct|namespace|object)\s+([A-Za-z_]\w*)/;
  const fnJsRe = /^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$]\w*)\s*\(/;
  const fnKtRe = /^\s*(?:override\s+|private\s+|public\s+|internal\s+|protected\s+|suspend\s+)*fun\s+([A-Za-z_]\w*)\s*\(/;
  const fnJavaCppRe = /^\s*(?:(?:public|private|protected|static|final|synchronized|abstract|native|virtual|inline|override|const|constexpr|explicit|friend|extern)\s+)*[\w:<>,\[\]\*&?]+\s+([A-Za-z_~]\w*(?:::[A-Za-z_~]\w*)?)\s*\([^;]*$/;
  const skipKw = new Set(["if", "for", "while", "switch", "catch", "return", "new", "throw", "else", "sizeof"]);

  lines.forEach((ln, i) => {
    const trimmed = ln.trim();
    if (!trimmed || trimmed.startsWith("//") || trimmed.startsWith("*") || trimmed.startsWith("/*")) return;
    let m = trimmed.match(clsRe);
    if (m) {
      items.push({ kind: "class", label: m[1], line: i + 1, col: ln.indexOf(m[1]) + 1 });
      return;
    }
    m = ln.match(fnJsRe) || ln.match(fnKtRe);
    if (m) {
      items.push({ kind: "fn", label: m[1], line: i + 1, col: ln.indexOf(m[1]) + 1 });
      return;
    }
    m = ln.match(fnJavaCppRe);
    if (m && !skipKw.has(m[1]) && (trimmed.includes("{") || trimmed.endsWith(")"))) {
      items.push({ kind: "method", label: m[1], line: i + 1, col: ln.indexOf(m[1]) + 1 });
    }
  });
  return items;
}

function vscodeOpenQuickPalette(mode = "outline") {
  const pal = $("#vscode-quick-palette");
  const inp = $("#vscode-qp-input");
  const titleEl = $("#vscode-qp-title");
  if (!pal || !inp) return;
  _vscodeQpState.mode = mode;
  _vscodeQpState.activeIdx = 0;
  pal.classList.remove("hidden");

  document.querySelectorAll(".vscode-qp-mode").forEach((b) => {
    b.classList.toggle("active", b.dataset.qpMode === mode);
  });

  if (mode === "outline") {
    if (titleEl) titleEl.textContent = "📑 Outline — Hàm & Class trong file";
    inp.placeholder = "Gõ tên hàm / class để nhảy nhanh…";
    inp.value = "";
    vscodeRenderQuickPalette();
  } else if (mode === "line") {
    const tab = vscodeGetActiveTab();
    const total = tab ? (tab.content || "").split("\n").length : 0;
    if (titleEl) titleEl.textContent = `# Go to Line (1 – ${total})`;
    inp.placeholder = `Nhập số dòng (1..${total}) rồi nhấn Enter…`;
    inp.value = "";
    vscodeRenderQuickPalette();
  } else if (mode === "recent") {
    if (titleEl) titleEl.textContent = "🕒 Recent Files (Ctrl+E)";
    inp.placeholder = "Lọc các file vừa mở gần đây…";
    inp.value = "";
    vscodeRenderQuickPalette();
  } else if (mode === "bookmarks") {
    if (titleEl) titleEl.textContent = "🔖 Bookmarks (F11 để ghim/bỏ ghim dòng)";
    inp.placeholder = "Lọc các dòng đã đánh dấu…";
    inp.value = "";
    vscodeRenderQuickPalette();
  } else {
    if (titleEl) titleEl.textContent = "🌐 Search in Files (Global Grep)";
    inp.placeholder = "Gõ tên hàm / chuỗi code cần tìm toàn project (≥ 2 ký tự)…";
    const ta = $("#vscode-textarea");
    const sel = ta ? ta.value.slice(ta.selectionStart || 0, ta.selectionEnd || 0).trim() : "";
    inp.value = (sel && !sel.includes("\n") && sel.length >= 2 && sel.length <= 80) ? sel : "";
    vscodeRenderQuickPalette();
    if (inp.value.length >= 2) vscodeRunGlobalGrep(inp.value);
  }
  inp.focus();
  inp.select();
}

function vscodeCloseQuickPalette() {
  $("#vscode-quick-palette")?.classList.add("hidden");
  $("#vscode-textarea")?.focus();
}

let _vscodeGrepReqSeq = 0;

async function vscodeRunGlobalGrep(query) {
  const listEl = $("#vscode-qp-list");
  if (!listEl) return;
  const q = String(query || "").trim();
  if (q.length < 2) {
    _vscodeGrepReqSeq += 1;
    _vscodeQpState.items = [];
    listEl.innerHTML = `<div class="meta" style="padding:12px;">Nhập ít nhất 2 ký tự để tìm nội dung toàn project…</div>`;
    return;
  }
  const reqSeq = ++_vscodeGrepReqSeq;
  listEl.innerHTML = `<div class="meta" style="padding:12px;">⏳ Đang tìm '${vscodeEscapeHtml(q)}'…</div>`;
  try {
    const tab = vscodeGetActiveTab();
    const rootId = tab?.root || vscodeState.rootId || "";
    const qs = new URLSearchParams({
      root: rootId,
      q,
      current_path: tab?.path || "",
      limit: "100",
    });
    const data = await api(`/api/code/grep?${qs.toString()}`);
    if (reqSeq !== _vscodeGrepReqSeq || _vscodeQpState.mode !== "grep") return;
    _vscodeQpState.items = (data.matches || []).map((m) => ({
      kind: m.source === "bm25s" ? "bm25" : "grep",
      label: m.preview || "",
      path: m.path,
      line: m.line,
      col: m.col || 1,
      root: m.root || rootId,
    }));
    _vscodeQpState.activeIdx = 0;
    vscodeRenderQuickPaletteList();
    if (data.truncated && listEl) {
      const warn = document.createElement("div");
      warn.className = "meta";
      warn.style.cssText = "padding:6px 12px;color:#d29922;border-bottom:1px solid var(--border);font-size:11px;";
      warn.textContent = `⚠️ Kết quả có thể chưa đầy đủ (đã quét ${data.scanned_files || 0} file theo giới hạn) — dùng #symbol để tra BM25s toàn repo.`;
      listEl.prepend(warn);
    }
  } catch (err) {
    if (reqSeq !== _vscodeGrepReqSeq) return;
    listEl.innerHTML = `<div class="meta" style="padding:12px;color:#f85149;">✕ ${vscodeEscapeHtml(err.message)}</div>`;
  }
}

async function vscodeRunBm25QuickSearch(rawSym) {
  const sym = String(rawSym || "").replace(/^#/, "").trim();
  const listEl = $("#vscode-qp-list");
  if (!listEl) return;
  if (sym.length < 2) {
    _vscodeQpState.items = [];
    listEl.innerHTML = `<div class="meta" style="padding:12px;">Gõ <code>#tên_hàm</code> (≥ 2 ký tự) để tìm siêu tốc qua ⚡ BM25s…</div>`;
    return;
  }
  listEl.innerHTML = `<div class="meta" style="padding:12px;">⚡ Đang tra BM25s cho <code>${vscodeEscapeHtml(sym)}</code>…</div>`;
  try {
    const qs = new URLSearchParams({
      q: sym,
      root: vscodeState.activeRoot || "",
      limit: "25",
    });
    const data = await api(`/api/code/bm25-search?${qs.toString()}`);
    const matches = data?.matches || [];
    _vscodeQpState.items = matches.map((m) => ({
      kind: "bm25",
      label: `${m.preview || m.name}`,
      path: m.path,
      root: m.root || vscodeState.activeRoot,
      line: m.line || 1,
      col: m.col || 1,
      metaLabel: `${m.rel_display || m.path}:${m.line || 1}${m.cross_module ? " · cross-module" : ""}`,
    }));
    _vscodeQpState.activeIdx = 0;
    vscodeRenderQuickPaletteList();
  } catch (err) {
    _vscodeQpState.items = [];
    listEl.innerHTML = `<div class="meta" style="padding:12px;color:#f85149;">BM25s search lỗi: ${vscodeEscapeHtml(err.message)}</div>`;
  }
}

function vscodeRenderQuickPalette() {
  const inp = $("#vscode-qp-input");
  const listEl = $("#vscode-qp-list");
  if (!inp || !listEl) return;
  const q = (inp.value || "").trim();

  // Instant Workspace Symbol Search (#symbol -> BM25s on dedicated vscode thread pool)
  if (q.startsWith("#")) {
    if (_vscodeQpState.grepTimer) clearTimeout(_vscodeQpState.grepTimer);
    _vscodeQpState.grepTimer = setTimeout(() => vscodeRunBm25QuickSearch(q), 150);
    return;
  }

  if (_vscodeQpState.mode === "line") {
    const tab = vscodeGetActiveTab();
    const total = tab ? (tab.content || "").split("\n").length : 0;
    const n = parseInt(q.replace(/^:/, ""), 10);
    if (Number.isFinite(n) && n >= 1 && n <= Math.max(1, total)) {
      _vscodeQpState.items = [{ kind: "line", label: `Nhảy tới dòng ${n} / ${total}`, line: n, col: 1 }];
    } else {
      _vscodeQpState.items = [];
    }
    _vscodeQpState.activeIdx = 0;
    vscodeRenderQuickPaletteList();
    return;
  }

  if (_vscodeQpState.mode === "recent") {
    const ql = q.toLowerCase();
    const all = vscodeLoadRecentFiles();
    _vscodeQpState.items = (ql ? all.filter((r) => `${r.name} ${r.path}`.toLowerCase().includes(ql)) : all)
      .map((r) => ({ kind: "recent", label: r.name, path: r.path, root: r.root, line: 1, col: 1 }));
    _vscodeQpState.activeIdx = 0;
    vscodeRenderQuickPaletteList();
    return;
  }

  if (_vscodeQpState.mode === "bookmarks") {
    const ql = q.toLowerCase();
    const all = vscodeLoadBookmarks();
    _vscodeQpState.items = (ql ? all.filter((b) => `${b.path} ${b.preview}`.toLowerCase().includes(ql)) : all)
      .map((b) => ({ kind: "bookmark", label: b.preview || b.name, path: b.path, root: b.root, line: b.line, col: 1 }));
    _vscodeQpState.activeIdx = 0;
    vscodeRenderQuickPaletteList();
    return;
  }

  if (_vscodeQpState.mode === "outline") {
    const tab = vscodeGetActiveTab();
    if (!tab) {
      _vscodeQpState.items = [];
      listEl.innerHTML = `<div class="meta" style="padding:12px;">Chưa mở file nào.</div>`;
      return;
    }
    const all = vscodeExtractFileOutline(tab.content || "", tab.lang);
    const ql = q.toLowerCase();
    _vscodeQpState.items = ql ? all.filter((it) => it.label.toLowerCase().includes(ql)) : all;
    _vscodeQpState.activeIdx = 0;
    vscodeRenderQuickPaletteList();
    return;
  }

  // grep mode debounced
  if (_vscodeQpState.grepTimer) clearTimeout(_vscodeQpState.grepTimer);
  _vscodeQpState.grepTimer = setTimeout(() => vscodeRunGlobalGrep(q), 220);
}

function vscodeRenderQuickPaletteList() {
  const listEl = $("#vscode-qp-list");
  if (!listEl) return;
  const items = _vscodeQpState.items;
  if (!items.length) {
    listEl.innerHTML = `<div class="meta" style="padding:12px;">Không có kết quả phù hợp.</div>`;
    return;
  }
  listEl.innerHTML = items.map((it, idx) => {
    const activeCls = idx === _vscodeQpState.activeIdx ? " active" : "";
    const meta = it.metaLabel || (it.path ? `${it.path}:${it.line}` : `Ln ${it.line}`);
    const badge = it.kind === "bm25" ? "⚡" : (it.kind === "grep" ? "🔍" : (it.kind === "class" ? "🔷" : (it.kind === "line" ? "↳" : "ƒ")));
    return `
      <div class="vscode-qp-item${activeCls}" data-idx="${idx}">
        <div class="vscode-qp-item-main mono">${badge} ${vscodeEscapeHtml(it.label)}</div>
        <div class="vscode-qp-item-meta mono">${vscodeEscapeHtml(meta)}</div>
      </div>`;
  }).join("");
  listEl.querySelectorAll(".vscode-qp-item").forEach((el) => {
    el.addEventListener("click", () => vscodeAcceptQuickPaletteItem(Number(el.dataset.idx)));
  });
  const activeEl = listEl.querySelector(".vscode-qp-item.active");
  if (activeEl && typeof activeEl.scrollIntoView === "function") {
    activeEl.scrollIntoView({ block: "nearest" });
  }
}

async function vscodeAcceptQuickPaletteItem(idx) {
  const it = _vscodeQpState.items[idx];
  if (!it) return;
  vscodeCloseQuickPalette();
  const tab = vscodeGetActiveTab();
  if (it.path) {
    await vscodeJumpToLocation(it.root || tab?.root || vscodeState.rootId, it.path, it.line, it.col || 1, true);
  } else if (tab) {
    if (vscodeState.docPreviewOpen) vscodeToggleDocPreview(false);
    await vscodeJumpToLocation(tab.root, tab.path, it.line, it.col || 1, true);
  }
}

function vscodeWireFindAndPaletteEvents() {
  const findInp = $("#vscode-find-input");
  findInp?.addEventListener("input", () => vscodeFindComputeMatches(true));
  findInp?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); vscodeFindStep(e.shiftKey ? -1 : 1); }
    else if (e.key === "ArrowDown") { e.preventDefault(); vscodeFindStep(1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); vscodeFindStep(-1); }
    else if (e.key === "Escape") { e.preventDefault(); vscodeCloseFindBar(); }
  });
  $("#vscode-replace-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); vscodeReplaceOne(); }
    else if (e.key === "Escape") { e.preventDefault(); vscodeCloseFindBar(); }
  });
  $("#btn-vscode-find-next")?.addEventListener("click", () => vscodeFindStep(1));
  $("#btn-vscode-find-prev")?.addEventListener("click", () => vscodeFindStep(-1));
  $("#btn-vscode-find-close")?.addEventListener("click", vscodeCloseFindBar);
  $("#btn-vscode-find-toggle-rep")?.addEventListener("click", () => {
    const row = $("#vscode-replace-row");
    const btn = $("#btn-vscode-find-toggle-rep");
    if (!row) return;
    const willShow = row.classList.contains("hidden");
    row.classList.toggle("hidden", !willShow);
    if (btn) btn.textContent = willShow ? "▾" : "▸";
    if (willShow) $("#vscode-replace-input")?.focus();
  });
  $("#btn-vscode-find-case")?.addEventListener("click", (e) => {
    _vscodeFindState.caseSensitive = !_vscodeFindState.caseSensitive;
    e.currentTarget.classList.toggle("active", _vscodeFindState.caseSensitive);
    vscodeFindComputeMatches(true);
  });
  $("#btn-vscode-replace-one")?.addEventListener("click", vscodeReplaceOne);
  $("#btn-vscode-replace-all")?.addEventListener("click", vscodeReplaceAll);

  // Quick Palette events
  $("#btn-vscode-qp-close")?.addEventListener("click", vscodeCloseQuickPalette);
  document.querySelectorAll(".vscode-qp-mode").forEach((btn) => {
    btn.addEventListener("click", () => vscodeOpenQuickPalette(btn.dataset.qpMode || "outline"));
  });
  const qpInp = $("#vscode-qp-input");
  qpInp?.addEventListener("input", () => vscodeRenderQuickPalette());
  qpInp?.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); vscodeCloseQuickPalette(); return; }
    if (e.key === "ArrowDown" && _vscodeQpState.items.length) {
      e.preventDefault();
      _vscodeQpState.activeIdx = (_vscodeQpState.activeIdx + 1) % _vscodeQpState.items.length;
      vscodeRenderQuickPaletteList();
      return;
    }
    if (e.key === "ArrowUp" && _vscodeQpState.items.length) {
      e.preventDefault();
      _vscodeQpState.activeIdx = (_vscodeQpState.activeIdx - 1 + _vscodeQpState.items.length) % _vscodeQpState.items.length;
      vscodeRenderQuickPaletteList();
      return;
    }
    if (e.key === "Enter" && _vscodeQpState.items.length) {
      e.preventDefault();
      vscodeAcceptQuickPaletteItem(_vscodeQpState.activeIdx);
    }
  });

  // Right-side Class Structure panel events (apply default/saved open state immediately)
  vscodeToggleStructurePanel(_vscodeStructState.open, false);
  $("#btn-vscode-structure-close")?.addEventListener("click", () => vscodeToggleStructurePanel(false));
  const chkStructSort = $("#chk-vscode-struct-sort");
  if (chkStructSort) {
    chkStructSort.checked = Boolean(_vscodeStructState.sortByVis);
    chkStructSort.addEventListener("change", () => {
      _vscodeStructState.sortByVis = Boolean(chkStructSort.checked);
      try { localStorage.setItem("telua_vscode_struct_sort", _vscodeStructState.sortByVis ? "1" : "0"); } catch { /* ignore */ }
      vscodeRenderStructurePanel();
    });
  }
  // AI Inline Suggest events
  const chkAiInline = $("#chk-vscode-ai-inline");
  if (chkAiInline) {
    chkAiInline.checked = Boolean(_vscodeInlineState.enabled);
    chkAiInline.addEventListener("change", () => {
      _vscodeInlineState.enabled = Boolean(chkAiInline.checked);
      try { localStorage.setItem("telua_vscode_ai_inline", _vscodeInlineState.enabled ? "1" : "0"); } catch { /* ignore */ }
      if (!_vscodeInlineState.enabled) vscodeDismissAIInlineSuggest();
      toast(
        _vscodeInlineState.enabled ? "✨ AI Inline Suggest: ON" : "AI Inline Suggest: OFF",
        _vscodeInlineState.enabled
          ? "Đặt con trỏ rồi nhấn Alt+\\ để gọi AI gợi ý code (Tab = nhận, Esc = hủy)."
          : "Đã tắt AI Inline Suggest.",
        "info",
        2600
      );
    });
  }
  vscodeRefreshAIAvailability();
  $("#btn-vscode-ed-ai-inline")?.addEventListener("click", () => {
    vscodeHideEditorContextMenu();
    vscodeTriggerAIInlineSuggest();
  });
  $("#btn-vscode-inline-accept")?.addEventListener("click", () => vscodeAcceptAIInlineSuggest());
  $("#btn-vscode-inline-dismiss")?.addEventListener("click", () => vscodeDismissAIInlineSuggest());
  // IntelliJ-style Generate Modal events
  $("#btn-vscode-gen-cancel")?.addEventListener("click", () => $("#modal-vscode-generate")?.classList.add("hidden"));
  // Visual Code Quick Guide modal
  $("#btn-vscode-guide")?.addEventListener("click", () => $("#modal-vscode-guide")?.classList.remove("hidden"));
  $("#btn-vscode-guide-close")?.addEventListener("click", () => $("#modal-vscode-guide")?.classList.add("hidden"));
  $("#btn-vscode-guide-ok")?.addEventListener("click", () => $("#modal-vscode-guide")?.classList.add("hidden"));
  $("#modal-vscode-guide")?.addEventListener("click", (e) => {
    if (e.target === e.currentTarget) e.currentTarget.classList.add("hidden");
  });
  document.querySelectorAll("#vscode-cfg-tabs .vscode-cfg-tab").forEach((btn) => {
    btn.addEventListener("click", () => vscodeSwitchConfigTab(btn.dataset.vscodeCfgTab || "format"));
  });
  // Rename Symbol Modal events
  $("#btn-vscode-rename-cancel")?.addEventListener("click", () => $("#modal-vscode-rename")?.classList.add("hidden"));
  $("#btn-vscode-rename-apply")?.addEventListener("click", vscodeApplyRenameSymbol);
  $("#btn-vscode-rename-ai-refresh")?.addEventListener("click", () => vscodeFetchAIRenameSuggestions());
  $("#vscode-rename-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); vscodeApplyRenameSymbol(); }
    else if (e.key === "Escape") { e.preventDefault(); $("#modal-vscode-rename")?.classList.add("hidden"); }
  });
  // IntelliJ extra context menu actions
  $("#btn-vscode-ed-rename-sym")?.addEventListener("click", () => {
    const sym = vscodeState.edCtxSymbol || "";
    vscodeHideEditorContextMenu();
    vscodeRenameSymbolInFile(sym);
  });
  $("#btn-vscode-ed-surround")?.addEventListener("click", () => {
    const sel = vscodeState.edCtxSel || { start: 0, end: 0 };
    vscodeHideEditorContextMenu();
    vscodeSurroundSelectionWith(sel.start, sel.end);
  });
  $("#btn-vscode-ed-opt-imports")?.addEventListener("click", () => {
    vscodeHideEditorContextMenu();
    vscodeOptimizeImports();
  });
  $("#btn-vscode-ed-switch-hdr")?.addEventListener("click", () => {
    vscodeHideEditorContextMenu();
    vscodeSwitchHeaderSource();
  });
  $("#btn-vscode-ed-git-blame")?.addEventListener("click", () => {
    vscodeHideEditorContextMenu();
    vscodeShowGitBlame();
  });
  $("#btn-vscode-ed-bookmark")?.addEventListener("click", () => {
    vscodeHideEditorContextMenu();
    vscodeToggleBookmarkAtCursor();
  });
  $("#btn-vscode-gen-apply")?.addEventListener("click", vscodeApplyGenerateModal);
  $("#btn-vscode-gen-sel-all")?.addEventListener("click", () => {
    document.querySelectorAll("#vscode-gen-fields-list input[type=checkbox]").forEach((cb) => { cb.checked = true; });
  });
  $("#btn-vscode-gen-sel-none")?.addEventListener("click", () => {
    document.querySelectorAll("#vscode-gen-fields-list input[type=checkbox]").forEach((cb) => { cb.checked = false; });
  });
  document.querySelectorAll(".vscode-gen-kind").forEach((btn) => {
    btn.addEventListener("click", () => {
      _vscodeGenState.kind = btn.dataset.genKind || "getset";
      document.querySelectorAll(".vscode-gen-kind").forEach((b) => {
        const active = b.dataset.genKind === _vscodeGenState.kind;
        b.classList.toggle("active", active);
        b.classList.toggle("primary", active);
      });
    });
  });
  $("#btn-vscode-graph-query")?.addEventListener("click", () => {
    const sym = ($("#vscode-graph-symbol")?.value || "").trim();
    if (sym) vscodeQueryCodeGraph(sym);
  });
  $("#vscode-graph-symbol")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const sym = ($("#vscode-graph-symbol")?.value || "").trim();
      if (sym) vscodeQueryCodeGraph(sym);
    }
  });
  $("#btn-vscode-graph-modal")?.addEventListener("click", () => {
    const sym = ($("#vscode-graph-symbol")?.value || "").trim() || vscodeGetActiveTab()?.path?.split("/").pop()?.replace(/\.[^.]+$/, "") || "";
    openVscodeCodeGraphModal(sym);
  });
  $("#btn-vsc-cg-close")?.addEventListener("click", () => $("#modal-vscode-code-graph")?.classList.add("hidden"));
  $("#btn-vsc-cg-back")?.addEventListener("click", () => backVscodeCodeGraphModal());
  $("#btn-vsc-cg-query")?.addEventListener("click", () => queryVscodeCodeGraphModal(true));
  $("#btn-vsc-cg-mermaid")?.addEventListener("click", () => toggleVscodeCodeGraphMermaid());
  $("#vsc-cg-mmd-kind")?.addEventListener("change", (e) => {
    if (_vscCgMmdRendering) return;
    const v = e.target.value;
    _vscCgMmdKind = (v === "sequence" || v === "class") ? v : "flowchart";
    _vscCgShowMermaid = true;
    if (_vscCgLastRes) _renderVscodeCodeGraphTree(_vscCgLastRes);
  });
  $("#vsc-cg-modal-symbol")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); queryVscodeCodeGraphModal(); }
  });
  $("#vscode-structure-filter")?.addEventListener("input", () => vscodeRenderStructurePanel());
  document.querySelectorAll(".vscode-struct-vis").forEach((btn) => {
    btn.addEventListener("click", () => {
      const v = btn.dataset.vis;
      _vscodeStructState.vis = (v === "all" || v === "graph") ? v : "public";
      try { localStorage.setItem("telua_vscode_struct_vis", _vscodeStructState.vis); } catch { /* ignore */ }
      document.querySelectorAll(".vscode-struct-vis").forEach((b) =>
        b.classList.toggle("active", b.dataset.vis === _vscodeStructState.vis)
      );
      vscodeRenderStructurePanel();
      if (_vscodeStructState.vis === "graph") {
        setTimeout(() => $("#vscode-graph-symbol")?.focus(), 30);
      }
    });
  });
}

/* ==============================================================================
   Live Rendered Preview for Markdown (.md) & reStructuredText (.rst)
   ============================================================================== */
function vscodeIsPreviewableDoc(tab) {
  if (!tab) return false;
  const n = String(tab.name || "").toLowerCase();
  const l = String(tab.lang || "").toLowerCase();
  return n.endsWith(".md") || n.endsWith(".markdown") || n.endsWith(".rst") || l === "markdown" || l === "rst";
}

function vscodeSyncDocPreviewUI(tab) {
  const btn = $("#btn-vscode-preview");
  const pane = $("#vscode-doc-preview");
  const isDoc = vscodeIsPreviewableDoc(tab);
  if (btn) btn.classList.toggle("hidden", !isDoc);
  if (!isDoc) {
    vscodeState.docPreviewOpen = false;
    pane?.classList.add("hidden");
    if (btn) btn.textContent = "👁 Preview";
    return;
  }
  if (vscodeState.docPreviewOpen) {
    if (btn) btn.textContent = "✎ Edit Code";
    vscodeRenderDocPreview(tab);
    pane?.classList.remove("hidden");
  } else {
    if (btn) btn.textContent = "👁 Preview";
    pane?.classList.add("hidden");
  }
}

function vscodeToggleDocPreview(forceState = null) {
  const tab = vscodeGetActiveTab();
  if (!vscodeIsPreviewableDoc(tab)) return;
  vscodeState.docPreviewOpen = forceState === null ? !vscodeState.docPreviewOpen : Boolean(forceState);
  vscodeSyncDocPreviewUI(tab);
}

function _vscodeInlineMd(text) {
  let s = vscodeEscapeHtml(text);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  s = s.replace(/\*([^*]+)\*/g, "<i>$1</i>");
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener" style="color:var(--accent);">$1</a>');
  return s;
}

function vscodeRenderMarkdownHtml(src) {
  const lines = String(src || "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let inCode = false;
  let codeLang = "";
  let codeBuf = [];
  let inList = false;
  let inTable = false;

  const closeList = () => { if (inList) { out.push("</ul>"); inList = false; } };
  const closeTable = () => { if (inTable) { out.push("</tbody></table>"); inTable = false; } };

  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i];
    const fence = ln.match(/^```(\w*)\s*$/);
    if (fence) {
      closeList(); closeTable();
      if (!inCode) {
        inCode = true;
        codeLang = fence[1] || "";
        codeBuf = [];
      } else {
        const body = codeBuf.join("\n");
        if (codeLang.toLowerCase() === "mermaid") {
          out.push(`<div class="mermaid-block" style="margin:10px 0;padding:12px 14px;background:#ffffff;color:#111827;border:1px solid #d0d7de;border-radius:8px;overflow-x:auto;"><div class="mermaid">${vscodeEscapeHtml(body)}</div></div>`);
        } else {
          out.push(`<pre><code>${vscodeHighlightCode(body, codeLang || "plaintext")}</code></pre>`);
        }
        inCode = false;
      }
      continue;
    }
    if (inCode) { codeBuf.push(ln); continue; }

    if (!ln.trim()) { closeList(); closeTable(); continue; }

    // Markdown table
    if (ln.trim().startsWith("|") && ln.trim().endsWith("|")) {
      closeList();
      const cells = ln.trim().slice(1, -1).split("|").map((c) => c.trim());
      if (cells.every((c) => /^:?-{2,}:?$/.test(c))) continue;
      if (!inTable) {
        inTable = true;
        out.push(`<table><thead><tr>${cells.map((c) => `<th>${_vscodeInlineMd(c)}</th>`).join("")}</tr></thead><tbody>`);
      } else {
        out.push(`<tr>${cells.map((c) => `<td>${_vscodeInlineMd(c)}</td>`).join("")}</tr>`);
      }
      continue;
    } else {
      closeTable();
    }

    const h = ln.match(/^(#{1,4})\s+(.+)$/);
    if (h) { closeList(); out.push(`<h${h[1].length}>${_vscodeInlineMd(h[2])}</h${h[1].length}>`); continue; }
    if (/^---+$/.test(ln.trim())) { closeList(); out.push("<hr>"); continue; }
    if (ln.startsWith("> ")) { closeList(); out.push(`<blockquote>${_vscodeInlineMd(ln.slice(2))}</blockquote>`); continue; }

    const li = ln.match(/^\s*[-*+]\s+(.+)$/);
    if (li) {
      if (!inList) { out.push("<ul>"); inList = true; }
      const itemTxt = li[1].replace(/^\[x\]\s*/i, "✅ ").replace(/^\[ \]\s*/, "☐ ");
      out.push(`<li>${_vscodeInlineMd(itemTxt)}</li>`);
      continue;
    }
    closeList();
    out.push(`<p>${_vscodeInlineMd(ln)}</p>`);
  }
  closeList(); closeTable();
  if (inCode) out.push(`<pre><code>${vscodeEscapeHtml(codeBuf.join("\n"))}</code></pre>`);
  return out.join("\n");
}

function _vscodeInlineRst(text) {
  let s = vscodeEscapeHtml(text);
  s = s.replace(/``([^`]+)``/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  s = s.replace(/\*([^*]+)\*/g, "<i>$1</i>");
  s = s.replace(/`([^`<]+?)\s*&lt;(https?:\/\/[^&]+)&gt;`_/g, '<a href="$2" target="_blank" rel="noopener" style="color:var(--accent);">$1</a>');
  return s;
}

function vscodeRenderRstHtml(src) {
  const lines = String(src || "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  const headingChars = [];
  let i = 0;

  const collectIndentedBlock = (startIdx) => {
    const buf = [];
    let j = startIdx;
    while (j < lines.length) {
      const ln = lines[j];
      if (!ln.trim()) { buf.push(""); j++; continue; }
      if (/^[ \t]+/.test(ln)) { buf.push(ln); j++; continue; }
      break;
    }
    // Strip common indent
    const nonEmpty = buf.filter((b) => b.trim());
    const minInd = nonEmpty.reduce((m, b) => Math.min(m, (b.match(/^[ \t]*/) || [""])[0].length), Infinity);
    const cleaned = buf.map((b) => (Number.isFinite(minInd) ? b.slice(minInd) : b)).join("\n").trim();
    return { text: cleaned, nextIdx: j };
  };

  while (i < lines.length) {
    const ln = lines[i];
    const trimmed = ln.trim();
    if (!trimmed) { i++; continue; }

    // RST overline+underline or underline heading
    if (i + 1 < lines.length) {
      const nxt = lines[i + 1].trim();
      if (/^[=\-~^#*+]{3,}$/.test(nxt) && nxt.length >= Math.min(3, trimmed.length) && !trimmed.startsWith(".. ")) {
        const ch = nxt[0];
        if (!headingChars.includes(ch)) headingChars.push(ch);
        const lvl = Math.min(4, headingChars.indexOf(ch) + 1);
        out.push(`<h${lvl}>${_vscodeInlineRst(trimmed)}</h${lvl}>`);
        i += 2;
        continue;
      }
    }

    // Directives: .. code-block:: / .. mermaid:: / .. note:: / .. warning:: / .. toctree::
    const dirM = trimmed.match(/^\.\.\s+([a-zA-Z0-9_-]+)::\s*(.*)$/);
    if (dirM) {
      const dType = dirM[1].toLowerCase();
      const dArg = (dirM[2] || "").trim();
      const blk = collectIndentedBlock(i + 1);
      i = blk.nextIdx;
      const bodyLines = blk.text.split("\n").filter((x) => !/^:[a-zA-Z0-9_-]+:/.test(x.trim()));
      const body = bodyLines.join("\n").trim();

      if (dType === "code-block" || dType === "sourcecode") {
        out.push(`<pre><code>${vscodeHighlightCode(body, dArg || "plaintext")}</code></pre>`);
      } else if (dType === "mermaid") {
        out.push(`<div class="mermaid-block" style="margin:10px 0;padding:12px 14px;background:#ffffff;color:#111827;border:1px solid #d0d7de;border-radius:8px;overflow-x:auto;"><div class="mermaid">${vscodeEscapeHtml(body)}</div></div>`);
      } else if (["note", "tip", "important", "warning", "caution", "danger", "error"].includes(dType)) {
        out.push(`<div class="rst-admonition ${dType}"><div class="rst-admonition-title">${dType}</div><div>${_vscodeInlineRst(body).replace(/\n/g, "<br>")}</div></div>`);
      } else if (dType === "toctree") {
        const entries = bodyLines.map((x) => x.trim()).filter(Boolean);
        out.push(`<div class="rst-admonition"><div class="rst-admonition-title">📑 Toctree</div><ul>${entries.map((e) => `<li class="mono">${vscodeEscapeHtml(e)}</li>`).join("")}</ul></div>`);
      } else if (body) {
        out.push(`<pre><code>${vscodeEscapeHtml(body)}</code></pre>`);
      }
      continue;
    }

    // Bullet list
    if (/^\s*[-*]\s+/.test(ln)) {
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(`<li>${_vscodeInlineRst(lines[i].replace(/^\s*[-*]\s+/, ""))}</li>`);
        i++;
      }
      out.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    out.push(`<p>${_vscodeInlineRst(trimmed)}</p>`);
    i++;
  }
  return out.join("\n");
}

function vscodeRenderDocPreview(tab) {
  const pane = $("#vscode-doc-preview");
  if (!pane || !tab) return;
  const isRst = String(tab.name || "").toLowerCase().endsWith(".rst") || String(tab.lang || "").toLowerCase() === "rst";
  const html = isRst ? vscodeRenderRstHtml(tab.content || "") : vscodeRenderMarkdownHtml(tab.content || "");
  pane.innerHTML = html || `<div class="meta">(Empty document)</div>`;
  if (typeof mermaid !== "undefined" && typeof mermaid.render === "function") {
    try {
      mermaid.initialize({
        startOnLoad: false,
        theme: "default",
        securityLevel: "loose",
        flowchart: { useMaxWidth: false, htmlLabels: true, nodeSpacing: 40, rankSpacing: 55, padding: 16 },
        sequence: { useMaxWidth: false, actorMargin: 50, boxMargin: 12, messageMargin: 35 },
      });
      const nodes = Array.from(pane.querySelectorAll(".mermaid"));
      const renderSeq = Date.now();
      (async () => {
        for (let i = 0; i < nodes.length; i++) {
          const el = nodes[i];
          const src = (el.textContent || "").trim();
          if (!src) continue;
          const uid = `vsc_mmd_${renderSeq}_${i}`;
          try {
            const out = await mermaid.render(uid, src);
            el.innerHTML = out?.svg || "";
            const svg = el.querySelector("svg");
            if (svg) {
              const vb = (svg.getAttribute("viewBox") || "").trim().split(/[\s,]+/).map(Number);
              if (vb.length === 4 && vb[2] > 0 && vb[3] > 0) {
                svg.removeAttribute("width");
                svg.removeAttribute("height");
                svg.style.width = `${Math.ceil(vb[2])}px`;
                svg.style.minWidth = `${Math.ceil(vb[2])}px`;
                svg.style.height = `${Math.ceil(vb[3])}px`;
                svg.style.maxWidth = "none";
                svg.style.display = "block";
              }
            }
          } catch (err) {
            el.innerHTML =
              `<div style="font-size:11px;color:#cf222e;margin-bottom:6px;">⚠️ Mermaid syntax error: ${vscodeEscapeHtml(err?.message || String(err))}</div>` +
              `<pre class="mono" style="margin:0;white-space:pre-wrap;color:#111827;background:#f6f8fa;padding:8px;border-radius:6px;">${vscodeEscapeHtml(src)}</pre>`;
          }
        }
      })();
    } catch { /* ignore */ }
  }
}

/* ==============================================================================
   Right-Side Class Structure Panel (Public / All Methods)
   ============================================================================== */
const VSCODE_STRUCT_OPEN_KEY = "telua_vscode_structure_open";
const _vscodeStructState = {
  open: (() => {
    try {
      const v = localStorage.getItem(VSCODE_STRUCT_OPEN_KEY);
      return v === null ? true : v === "1"; // Default: ENABLED
    } catch {
      return true;
    }
  })(),
  collapsedClasses: new Set(),
  vis: (() => {
    try { return localStorage.getItem("telua_vscode_struct_vis") === "all" ? "all" : "public"; } catch { return "public"; }
  })(),
  sortByVis: (() => {
    try { return localStorage.getItem("telua_vscode_struct_sort") === "1"; } catch { return false; } // Default: OFF (keep file order)
  })(),
};

function vscodeToggleStructurePanel(forceState = null, persist = true) {
  const panel = $("#vscode-structure-panel");
  const chk = $("#chk-vscode-structure");
  const wb = document.querySelector("#view-vscode .vscode-workbench");
  if (!panel) return;
  _vscodeStructState.open = forceState === null ? !_vscodeStructState.open : Boolean(forceState);
  if (persist) {
    try { localStorage.setItem(VSCODE_STRUCT_OPEN_KEY, _vscodeStructState.open ? "1" : "0"); } catch { /* ignore */ }
  }
  panel.classList.toggle("hidden", !_vscodeStructState.open);
  wb?.classList.toggle("has-structure", _vscodeStructState.open);
  if (chk) chk.checked = _vscodeStructState.open;
  document.querySelectorAll(".vscode-struct-vis").forEach((b) =>
    b.classList.toggle("active", b.dataset.vis === _vscodeStructState.vis)
  );
  if (_vscodeStructState.open) vscodeRenderStructurePanel();
}

function vscodeExtractClassStructure(text, lang) {
  const lines = String(text || "").split(/\r?\n/);
  const l = String(lang || "").toLowerCase();
  const items = [];

  if (l === "markdown" || l === "md" || l === "rst") {
    return vscodeExtractFileOutline(text, lang).map((x) => ({
      ...x,
      vis: "public",
      isClass: x.kind === "H1" || x.kind === "sec",
      depth: 0,
      ownerKey: "",
    }));
  }

  if (l === "python") {
    const classStack = []; // [{ key, indent }]
    lines.forEach((ln, i) => {
      const m = ln.match(/^(\s*)(async\s+def|def|class)\s+([A-Za-z_]\w*)\s*(\([^)]*\))?/);
      if (!m) return;
      const indent = m[1].length;
      while (classStack.length && indent <= classStack[classStack.length - 1].indent) {
        classStack.pop();
      }
      const isCls = m[2] === "class";
      const name = m[3];
      const vis = isCls || !name.startsWith("_") ? "public" : "private";
      const ownerKey = classStack.length ? classStack[classStack.length - 1].key : "";
      const key = isCls ? `${name}@${i + 1}` : "";
      items.push({
        kind: isCls ? "class" : "method",
        isClass: isCls,
        vis,
        label: isCls ? name : `${name}${m[4] || "()"}`,
        line: i + 1,
        col: indent + 1,
        depth: classStack.length,
        classKey: key,
        ownerKey,
      });
      if (isCls) classStack.push({ key, indent });
    });
    return items;
  }

  // Java / Kotlin / C++ / JS / TS — track brace depth so multiple & nested classes stay grouped accurately
  const clsRe = /\b(public|private|protected|internal)?\s*(?:abstract\s+|final\s+|static\s+|data\s+|sealed\s+|open\s+)*(?:class|interface|enum|struct|object)\s+([A-Za-z_]\w*)/;
  const fnKtRe = /^\s*(public|private|protected|internal)?\s*(?:override\s+|suspend\s+|inline\s+|open\s+|final\s+)*fun\s+([A-Za-z_]\w*\s*\([^)]*\))/;
  const fnJsRe = /^\s*(?:export\s+)?(public|private|protected)?\s*(?:static\s+)?(?:async\s+)?(?:function\s+)?([#A-Za-z_$]\w*\s*\([^)]*\))\s*\{/;
  const fnJavaCppRe = /^\s*((?:public|private|protected)\s+)?(?:(?:static|final|synchronized|abstract|native|virtual|inline|override|const|constexpr|explicit|friend|extern)\s+)*([\w:<>,\[\]\*&?]+\s+)?([A-Za-z_~]\w*(?:::[A-Za-z_~]\w*)?)\s*(\([^;]*\))/;
  const fieldJavaCppRe = /^\s*(?:(public|private|protected)\s+)?(?:(?:static|final|volatile|transient|mutable|const|constexpr|inline|extern|unsigned|signed|long|short)\s+)*([A-Za-z_][\w:<>.,\[\]\*&?]*)\s+([A-Za-z_]\w*)\s*(?:\[[^\]]*\])?\s*(?:=[^;]*)?;\s*$/;
  const skipKw = new Set(["if", "for", "while", "switch", "catch", "return", "new", "throw", "else", "sizeof", "synchronized", "package", "import", "using", "typedef", "friend", "namespace", "break", "continue", "case", "default", "delete", "goto"]);

  const classStack = []; // [{ key, braceDepth, inInterface, cppAccess }]
  const nsStack = [];    // [braceDepth] for C++ namespaces so function bodies are never misread as declarations
  let braceDepth = 0;

  lines.forEach((ln, i) => {
    const trimmed = ln.trim();
    const stripped = trimmed.replace(/\/\/.*$/, "").replace(/"(?:\\.|[^"\\])*"/g, '""').replace(/'(?:\\.|[^'\\])*'/g, "''");
    const openBraces = (stripped.match(/\{/g) || []).length;
    const closeBraces = (stripped.match(/\}/g) || []).length;

    if (trimmed && !trimmed.startsWith("//") && !trimmed.startsWith("*") && !trimmed.startsWith("/*") && !trimmed.startsWith("@")) {
      // Track C++ namespace blocks so top-level out-of-line method definitions stay at member depth
      if ((l === "cpp" || l === "c") && /^\s*namespace\b/.test(stripped) && openBraces > 0) {
        nsStack.push(braceDepth + openBraces);
        braceDepth = Math.max(0, braceDepth + openBraces - closeBraces);
        while (nsStack.length && braceDepth < nsStack[nsStack.length - 1] && closeBraces > 0) {
          nsStack.pop();
        }
        return;
      }

      const topCls = classStack.length ? classStack[classStack.length - 1] : null;
      if ((l === "cpp" || l === "c") && topCls) {
        const acc = trimmed.match(/^(public|protected|private)\s*:/);
        if (acc) {
          topCls.cppAccess = acc[1];
          braceDepth = Math.max(0, braceDepth + openBraces - closeBraces);
          return;
        }
      }

      const cm = trimmed.match(clsRe);
      if (cm) {
        const key = `${cm[2]}@${i + 1}`;
        const ownerKey = topCls ? topCls.key : "";
        const isIface = /\binterface\b/.test(trimmed);
        const defCppAcc = /\bstruct\b/.test(trimmed) ? "public" : "private";
        items.push({
          kind: "class",
          isClass: true,
          vis: (cm[1] || "public").trim(),
          label: cm[2],
          line: i + 1,
          col: ln.indexOf(cm[2]) + 1,
          depth: classStack.length,
          classKey: key,
          ownerKey,
        });
        classStack.push({
          key,
          braceDepth: braceDepth + (openBraces > 0 ? 1 : 0),
          inInterface: isIface,
          cppAccess: defCppAcc,
        });
        braceDepth = Math.max(0, braceDepth + openBraces - closeBraces);
        while (classStack.length && braceDepth < classStack[classStack.length - 1].braceDepth && closeBraces > 0) {
          classStack.pop();
        }
        return;
      }

      const ownerKey = topCls ? topCls.key : "";
      const memberDepth = classStack.length;
      const nsBraceDepth = nsStack.length ? nsStack[nsStack.length - 1] : 0;
      const atMemberLevel = topCls ? (braceDepth === topCls.braceDepth) : (braceDepth === nsBraceDepth);

      if (l === "kotlin") {
        const km = atMemberLevel ? ln.match(fnKtRe) : null;
        if (km) {
          const vis = (km[1] || "public").trim();
          items.push({ kind: "method", isClass: false, vis, label: km[2].trim(), line: i + 1, col: ln.indexOf(km[2]) + 1, depth: memberDepth, ownerKey });
        }
      } else if (l === "javascript" || l === "typescript") {
        const jm = atMemberLevel ? ln.match(fnJsRe) : null;
        if (jm) {
          const sig = jm[2].trim();
          const fnName = sig.split("(")[0].trim();
          if (!skipKw.has(fnName)) {
            const vis = jm[1] ? jm[1].trim() : (fnName.startsWith("#") || fnName.startsWith("_") ? "private" : "public");
            items.push({ kind: "method", isClass: false, vis, label: sig, line: i + 1, col: ln.indexOf(fnName) + 1, depth: memberDepth, ownerKey });
          }
        }
      } else if (atMemberLevel) {
        const jm = !trimmed.startsWith(":") ? ln.match(fnJavaCppRe) : null;
        const retTok = (jm && jm[2] ? jm[2].trim() : "");
        const isCppTopLevel = (l === "cpp" || l === "c") && !topCls;
        const hasValidHeader = Boolean(
          jm && (
            jm[1] ||
            (retTok && !skipKw.has(retTok)) ||
            (isCppTopLevel && jm[3].includes("::")) ||
            (!isCppTopLevel && trimmed.includes("{"))
          )
        );
        if (jm && !skipKw.has(jm[3]) && !skipKw.has(retTok) && hasValidHeader && (trimmed.includes("{") || trimmed.endsWith(")") || trimmed.endsWith(";"))) {
          let vis = (jm[1] || "").trim();
          if (!vis) {
            if (l === "cpp" || l === "c") vis = topCls ? topCls.cppAccess : "public";
            else if (topCls && topCls.inInterface) vis = "public";
            else vis = "package";
          }
          const shortParams = jm[4].length > 28 ? "(…)" : jm[4];
          items.push({
            kind: "method",
            isClass: false,
            vis,
            label: `${jm[3]}${shortParams}`,
            line: i + 1,
            col: ln.indexOf(jm[3]) + 1,
            depth: memberDepth,
            ownerKey,
          });
        } else if (topCls && braceDepth === topCls.braceDepth && stripped.endsWith(";") && !stripped.startsWith("#")) {
          // Class member field / variable (Java & C++): e.g. `private final int mNumber = 0;` or `std::mutex mLock;`
          const beforeEq = stripped.split("=")[0];
          if (!beforeEq.includes("(") && !beforeEq.includes("{")) {
            const fm = stripped.match(fieldJavaCppRe);
            if (fm && !skipKw.has(fm[2]) && !skipKw.has(fm[3])) {
              let vis = (fm[1] || "").trim();
              if (!vis) {
                if (l === "cpp" || l === "c") vis = topCls.cppAccess || "private";
                else if (topCls.inInterface) vis = "public";
                else vis = "package";
              }
              const fType = fm[2].trim();
              const fName = fm[3].trim();
              const shortType = fType.length > 22 ? `${fType.slice(0, 20)}…` : fType;
              items.push({
                kind: "field",
                isClass: false,
                vis,
                label: `${fName}: ${shortType}`,
                line: i + 1,
                col: ln.indexOf(fName) + 1,
                depth: memberDepth,
                ownerKey,
              });
            }
          }
        }
      }
    }

    braceDepth = Math.max(0, braceDepth + openBraces - closeBraces);
    while (classStack.length && braceDepth < classStack[classStack.length - 1].braceDepth && closeBraces > 0) {
      classStack.pop();
    }
    while (nsStack.length && braceDepth < nsStack[nsStack.length - 1] && closeBraces > 0) {
      nsStack.pop();
    }
  });
  return items;
}

const _vscodeHeaderFieldsCache = new Map(); // "${root}::${path}" -> { headerPath, headerName, fields } | null
const _vscodeHeaderFieldsPending = new Set();

function _vscodeIsCppSourcePath(path) {
  return /\.(?:cpp|cc|cxx|c)$/i.test(String(path || ""));
}

async function _vscodeFetchPairedHeaderFields(tab) {
  if (!tab || !_vscodeIsCppSourcePath(tab.path)) return;
  const cacheKey = `${tab.root}::${tab.path}`;
  if (_vscodeHeaderFieldsCache.has(cacheKey) || _vscodeHeaderFieldsPending.has(cacheKey)) return;
  _vscodeHeaderFieldsPending.add(cacheKey);
  try {
    const qsHdr = new URLSearchParams({ root: tab.root, path: tab.path });
    const hdrRes = await api(`/api/code/switch-header?${qsHdr.toString()}`);
    const headerPath = hdrRes?.path;
    if (!headerPath) {
      _vscodeHeaderFieldsCache.set(cacheKey, null);
      return;
    }
    const qsFile = new URLSearchParams({ root: tab.root, path: headerPath });
    const fileRes = await api(`/api/code/file?${qsFile.toString()}`);
    const content = fileRes?.content || "";
    const parsed = vscodeExtractClassStructure(content, "cpp");
    const fields = parsed.filter((x) => x.kind === "field");
    _vscodeHeaderFieldsCache.set(cacheKey, {
      headerPath,
      headerName: headerPath.split("/").pop() || headerPath,
      fields,
    });
    const cur = vscodeGetActiveTab();
    if (cur && `${cur.root}::${cur.path}` === cacheKey && _vscodeStructState.open && _vscodeStructState.vis === "all") {
      vscodeRenderStructurePanel();
    }
  } catch {
    _vscodeHeaderFieldsCache.set(cacheKey, null);
  } finally {
    _vscodeHeaderFieldsPending.delete(cacheKey);
  }
}

function vscodeRenderStructurePanel() {
  if (!_vscodeStructState.open) return;
  const listEl = $("#vscode-structure-list");
  const graphPane = $("#vscode-graph-pane");
  const filterInp = $("#vscode-structure-filter");
  const isGraphMode = _vscodeStructState.vis === "graph";
  if (listEl) listEl.classList.toggle("hidden", isGraphMode);
  if (filterInp) filterInp.classList.toggle("hidden", isGraphMode);
  if (graphPane) {
    graphPane.classList.toggle("hidden", !isGraphMode);
    graphPane.style.display = isGraphMode ? "flex" : "none";
  }
  if (isGraphMode) return;
  if (!listEl) return;
  const tab = vscodeGetActiveTab();
  if (!tab) {
    listEl.innerHTML = `<div class="meta" style="padding:10px;font-size:11.5px;">Mở file code để xem cấu trúc class.</div>`;
    return;
  }
  const all = vscodeExtractClassStructure(tab.content || "", tab.lang);
  const q = ($("#vscode-structure-filter")?.value || "").trim().toLowerCase();

  // Count visible methods per class
  const methodCountByClass = new Map();
  for (const it of all) {
    if (it.isClass) continue;
    if (_vscodeStructState.vis === "public" && it.vis !== "public") continue;
    if (q && !it.label.toLowerCase().includes(q)) continue;
    if (it.ownerKey) methodCountByClass.set(it.ownerKey, (methodCountByClass.get(it.ownerKey) || 0) + 1);
  }

  const filtered = all.filter((it) => {
    if (it.isClass) {
      if (!q) return true;
      return it.label.toLowerCase().includes(q) || (methodCountByClass.get(it.classKey) || 0) > 0;
    }
    if (_vscodeStructState.vis === "public" && it.vis !== "public") return false;
    if (q && !it.label.toLowerCase().includes(q)) return false;
    if (it.ownerKey && _vscodeStructState.collapsedClasses.has(it.ownerKey) && !q) return false;
    return true;
  });

  if (_vscodeStructState.sortByVis) {
    const _visRank = (v) => (v === "public" ? 0 : (v === "protected" ? 1 : 2));
    // Sort contiguous runs of member items (keeping class headers in their original positions)
    let i = 0;
    while (i < filtered.length) {
      if (filtered[i].isClass) { i++; continue; }
      let j = i;
      while (j < filtered.length && !filtered[j].isClass && filtered[j].ownerKey === filtered[i].ownerKey) j++;
      if (j - i > 1) {
        const slice = filtered.slice(i, j).sort((a, b) => {
          const d = _visRank(a.vis) - _visRank(b.vis);
          return d !== 0 ? d : (a.line - b.line);
        });
        filtered.splice(i, j - i, ...slice);
      }
      i = j;
    }
  }

  if (!filtered.length && !(_vscodeStructState.vis === "all" && _vscodeIsCppSourcePath(tab.path))) {
    listEl.innerHTML = `<div class="meta" style="padding:10px;font-size:11.5px;">${_vscodeStructState.vis === "public"
      ? "Không có method public nào khớp bộ lọc (thử chuyển sang 📋 All)."
      : "Không tìm thấy class/hàm nào trong file."
      }</div>`;
    return;
  }

  // For C++ source files (.cpp/.cc/.cxx/.c) in "All" mode, also show member fields declared in the paired .h header
  if (_vscodeStructState.vis === "all" && _vscodeIsCppSourcePath(tab.path)) {
    const hKey = `${tab.root}::${tab.path}`;
    if (!_vscodeHeaderFieldsCache.has(hKey)) {
      _vscodeFetchPairedHeaderFields(tab);
    } else {
      const hInfo = _vscodeHeaderFieldsCache.get(hKey);
      if (hInfo && Array.isArray(hInfo.fields) && hInfo.fields.length) {
        const matchedFields = hInfo.fields.filter((f) => !q || f.label.toLowerCase().includes(q));
        if (matchedFields.length) {
          const hClsKey = `hdr::${hInfo.headerPath}`;
          const hCollapsed = _vscodeStructState.collapsedClasses.has(hClsKey);
          methodCountByClass.set(hClsKey, matchedFields.length);
          filtered.push({
            kind: "class",
            isClass: true,
            vis: "public",
            label: `${hInfo.headerName} (fields)`,
            line: 1,
            col: 1,
            depth: 0,
            classKey: hClsKey,
            ownerKey: "",
            headerPath: hInfo.headerPath,
          });
          if (!hCollapsed || q) {
            for (const f of matchedFields) {
              filtered.push({
                ...f,
                depth: 1,
                ownerKey: hClsKey,
                headerPath: hInfo.headerPath,
              });
            }
          }
        }
      }
    }
  }

  if (!filtered.length) {
    listEl.innerHTML = `<div class="meta" style="padding:10px;font-size:11.5px;">${_vscodeStructState.vis === "public"
      ? "Không có method public nào khớp bộ lọc (thử chuyển sang 📋 All)."
      : "Không tìm thấy class/hàm nào trong file."
      }</div>`;
    return;
  }

  listEl.innerHTML = filtered.map((it, idx) => {
    const padLeft = 10 + (it.depth || 0) * 12;
    if (it.isClass) {
      const collapsed = _vscodeStructState.collapsedClasses.has(it.classKey);
      const cnt = methodCountByClass.get(it.classKey) || 0;
      const arrow = collapsed ? "▸" : "▾";
      return `
        <div class="vscode-struct-item is-class" data-idx="${idx}" style="padding-left:${padLeft}px;" title="Class ${vscodeEscapeHtml(it.label)} · ${cnt} method(s) · Line ${it.line}">
          <span class="vscode-struct-name mono">
            <span class="vscode-struct-toggle" data-ckey="${vscodeEscapeHtml(it.classKey)}" style="display:inline-block;width:13px;cursor:pointer;" title="Thu gọn/mở rộng class">${arrow}</span>🔷 ${vscodeEscapeHtml(it.label)} <span class="meta" style="font-weight:400;font-size:10px;">(${cnt})</span>
          </span>
          <button type="button" class="btn btn-xs ghost vscode-struct-graph-btn" data-sym="${vscodeEscapeHtml(it.label)}" style="padding:0 4px;font-size:10px;" title="Tra Code Graph (Callers / Callees)">🕸️</button>
          <span class="vscode-struct-ln mono">:${it.line}</span>
        </div>`;
    }
    const isField = it.kind === "field";
    const icon = isField
      ? (it.vis === "public" ? "🔹" : (it.vis === "protected" ? "🔸" : "▫️"))
      : (it.vis === "public" ? "🟢" : (it.vis === "protected" ? "🟡" : "🔒"));
    const shortName = String(it.label || "").split(/[(:]/)[0].trim();
    const kindLbl = isField ? `Field (${it.vis})` : it.vis;
    return `
      <div class="vscode-struct-item is-member${isField ? " is-field" : ""}" data-idx="${idx}" style="padding-left:${padLeft + 10}px;" title="${vscodeEscapeHtml(kindLbl)} · Line ${it.line}: ${vscodeEscapeHtml(it.label)}">
        <span class="vscode-struct-name mono">${icon} ${vscodeEscapeHtml(it.label)}</span>
        <button type="button" class="btn btn-xs ghost vscode-struct-graph-btn" data-sym="${vscodeEscapeHtml(shortName)}" style="padding:0 4px;font-size:10px;" title="Tra Code Graph (Callers / Callees)">🕸️</button>
        <span class="vscode-struct-ln mono">:${it.line}</span>
      </div>`;
  }).join("");

  listEl.querySelectorAll(".vscode-struct-toggle").forEach((tog) => {
    tog.addEventListener("click", (e) => {
      e.stopPropagation();
      const key = tog.dataset.ckey || "";
      if (!key) return;
      if (_vscodeStructState.collapsedClasses.has(key)) {
        _vscodeStructState.collapsedClasses.delete(key);
      } else {
        _vscodeStructState.collapsedClasses.add(key);
      }
      vscodeRenderStructurePanel();
    });
  });

  listEl.querySelectorAll(".vscode-struct-graph-btn").forEach((gbtn) => {
    gbtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const sym = gbtn.dataset.sym || "";
      if (sym) vscodeQueryCodeGraph(sym);
    });
  });

  listEl.querySelectorAll(".vscode-struct-item").forEach((el) => {
    el.addEventListener("click", async () => {
      const it = filtered[Number(el.dataset.idx)];
      if (!it) return;
      if (it.headerPath) {
        await vscodeJumpToLocation(tab.root, it.headerPath, it.line, it.col || 1, true);
        return;
      }
      if (vscodeState.docPreviewOpen) vscodeToggleDocPreview(false);
      await vscodeJumpToLocation(tab.root, tab.path, it.line, it.col || 1, true);
    });
    el.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const it = filtered[Number(el.dataset.idx)];
      if (!it) return;
      const sym = String(it.label || "").split("(")[0].trim();
      _showVscodeStructCtxMenu(e.clientX, e.clientY, sym, tab, it);
    });
  });
}

function _hideVscodeStructCtxMenu() {
  document.getElementById("vscode-struct-ctx-menu")?.remove();
}

function _showVscodeStructCtxMenu(x, y, sym, tab, item) {
  _hideVscodeStructCtxMenu();
  const menu = document.createElement("div");
  menu.id = "vscode-struct-ctx-menu";
  menu.className = "vscode-ctx-menu";
  menu.style.cssText = `position:fixed;left:${Math.min(x, window.innerWidth - 230)}px;top:${Math.min(y, window.innerHeight - 130)}px;z-index:1200;min-width:210px;background:var(--bg-soft,#161b22);border:1px solid var(--border);border-radius:7px;padding:4px;box-shadow:0 8px 24px rgba(0,0,0,0.45);display:flex;flex-direction:column;gap:2px;`;
  menu.innerHTML = `
    <button type="button" class="btn btn-xs ghost" data-act="tree" style="justify-content:flex-start;text-align:left;padding:6px 10px;font-size:11.5px;">🕸️ Code Graph Tree (${vscodeEscapeHtml(sym)})</button>
    <button type="button" class="btn btn-xs ghost" data-act="sidebar" style="justify-content:flex-start;text-align:left;padding:6px 10px;font-size:11.5px;">🔎 Graph in Sidebar</button>
    <button type="button" class="btn btn-xs ghost" data-act="jump" style="justify-content:flex-start;text-align:left;padding:6px 10px;font-size:11.5px;">📍 Jump to :${item.line}</button>
  `;
  document.body.appendChild(menu);

  menu.querySelector('[data-act="tree"]')?.addEventListener("click", () => {
    _hideVscodeStructCtxMenu();
    openVscodeCodeGraphModal(sym);
  });
  menu.querySelector('[data-act="sidebar"]')?.addEventListener("click", () => {
    _hideVscodeStructCtxMenu();
    vscodeQueryCodeGraph(sym);
  });
  menu.querySelector('[data-act="jump"]')?.addEventListener("click", async () => {
    _hideVscodeStructCtxMenu();
    if (vscodeState.docPreviewOpen) vscodeToggleDocPreview(false);
    await vscodeJumpToLocation(tab.root, tab.path, item.line, item.col || 1, true);
  });

  const onOutside = (ev) => {
    if (!menu.contains(ev.target)) {
      _hideVscodeStructCtxMenu();
      document.removeEventListener("mousedown", onOutside);
    }
  };
  setTimeout(() => document.addEventListener("mousedown", onOutside), 0);
}

async function vscodeQueryCodeGraph(symbol) {
  const sym = String(symbol || "").trim();
  if (!sym) return;
  _vscodeStructState.vis = "graph";
  document.querySelectorAll(".vscode-struct-vis").forEach((b) => {
    b.classList.toggle("active", b.dataset.vis === "graph");
  });
  vscodeRenderStructurePanel();
  const inp = $("#vscode-graph-symbol");
  if (inp) inp.value = sym;
  const box = $("#vscode-graph-results");
  if (!box) return;
  box.innerHTML = `<div class="meta" style="padding:8px;font-size:11.5px;">⏳ Đang tra Code Graph cho <code>${vscodeEscapeHtml(sym)}</code>…</div>`;
  try {
    const tab = vscodeGetActiveTab();
    const qs = new URLSearchParams({
      symbol: sym,
      direction: "both",
      depth: "2",
      file_hint: tab?.path || "",
    });
    const res = await api(`/api/ai/code-graph/query?${qs.toString()}`, { cache: "no-store" });
    const defs = Array.isArray(res?.definitions) ? res.definitions : [];
    const callers = Array.isArray(res?.callers) ? res.callers : [];
    const callees = Array.isArray(res?.callees) ? res.callees : [];
    const impls = Array.isArray(res?.impls) ? res.impls : [];
    const typeUsages = Array.isArray(res?.type_usages) ? res.type_usages : [];
    if (!defs.length && !callers.length && !callees.length && !impls.length && !typeUsages.length) {
      box.innerHTML = `<div class="meta" style="padding:8px;font-size:11.5px;">Không tìm thấy <code>${vscodeEscapeHtml(sym)}</code> trong <code>code_graph.db</code> (chạy Sync DB trong tab AI Agent để cập nhật).</div>`;
      return;
    }
    const renderGroup = (title, items, fmt) => {
      if (!items.length) return "";
      return `<div class="meta" style="font-size:10.5px;font-weight:700;padding:6px 8px 2px;">${title} (${items.length})</div>` +
        items.slice(0, 20).map(it => {
          const { label, sub, sym } = fmt(it);
          return `<div class="vscode-struct-item vscode-graph-hit" data-sym="${vscodeEscapeHtml(sym || "")}" data-file="${vscodeEscapeHtml(it.file)}" data-line="${it.line}" style="padding:4px 8px;cursor:pointer;" title="Click để mở Code Graph Tree cho ${vscodeEscapeHtml(sym || label)}">
            <span class="vscode-struct-name mono" style="font-size:11px;">${vscodeEscapeHtml(label)}</span>
            <button type="button" class="btn btn-xs ghost vscode-graph-jump-btn mono" data-file="${vscodeEscapeHtml(it.file)}" data-abs="${vscodeEscapeHtml(it.abs_path || "")}" data-line="${it.line}" style="font-size:10px;padding:0 4px;color:#79c0ff;" title="Nhảy tới ${vscodeEscapeHtml(it.abs_path || it.file)}:${it.line}">${vscodeEscapeHtml(sub)}:${it.line}</button>
          </div>`;
        }).join("");
    };
    box.innerHTML =
      renderGroup("📍 Definitions", defs, d => ({ label: `${d.kind} ${d.qname}`, sub: d.file.split("/").pop(), sym: d.name || d.qname })) +
      renderGroup("⬅️ Callers", callers, c => ({ label: `[h${c.hop}] ${c.caller}`, sub: c.file.split("/").pop(), sym: String(c.caller || "").split(".").pop() })) +
      renderGroup("➡️ Callees", callees, c => ({ label: `[h${c.hop}] ${c.callee}`, sub: c.file.split("/").pop(), sym: String(c.callee || "").split(".").pop() })) +
      renderGroup("🔷 Inheritance / AIDL", impls, m => ({ label: `${m.sub} (${m.kind}) ${m.base}`, sub: m.file.split("/").pop(), sym: m.sub })) +
      renderGroup("🧩 Type Usage", typeUsages, t => ({ label: `${t.sub} uses ${t.base}`, sub: t.file.split("/").pop(), sym: t.sub }));

    const activeRoot = tab?.root || vscodeState.root || "toolkit";
    box.querySelectorAll(".vscode-graph-hit").forEach((el) => {
      el.addEventListener("click", () => {
        const hitSym = el.dataset.sym || "";
        if (hitSym) openVscodeCodeGraphModal(hitSym);
      });
    });
    box.querySelectorAll(".vscode-graph-jump-btn").forEach((jbtn) => {
      jbtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const fp = jbtn.dataset.file || "";
        const abs = jbtn.dataset.abs || "";
        const ln = parseInt(jbtn.dataset.line || "1", 10) || 1;
        if (abs) {
          await vscodeJumpToLocation("indexed", abs, ln, 1, true);
        } else if (fp && activeRoot) {
          await vscodeJumpToLocation(activeRoot, fp, ln, 1, true);
        }
      });
    });
  } catch (err) {
    box.innerHTML = `<div class="meta" style="padding:8px;color:#f85149;">❌ ${vscodeEscapeHtml(err.message)}</div>`;
  }
}

async function vscodeSyncCodeGraph() {
  const btn = $("#btn-vscode-graph-sync");
  const rootDir = vscodeGetActiveTab()?.root || vscodeState.root || "";
  if (btn) { btn.disabled = true; btn.textContent = "⏳"; }
  try {
    const res = await api("/api/ai/code-graph/sync", {
      method: "POST",
      body: JSON.stringify(rootDir ? { root_dir: rootDir } : {}),
    });
    toast("Code Graph Indexed 🕸️", `Indexed ${res.indexed ?? 0} file(s) · ${res.nodes ?? 0} nodes · ${res.edges ?? 0} edges.`, "ok", 3500);
    const sym = ($("#vscode-graph-symbol")?.value || "").trim();
    if (sym) await vscodeQueryCodeGraph(sym);
  } catch (err) {
    toast("Code Graph Sync Failed ❌", err.message, "err", 4000);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "⚡"; }
  }
}

/* ==============================================================================
   Code Graph Tree Dialog (Interactive Collapsible Tree + Mermaid Flow)
   ============================================================================== */
let _vscCgLastRes = null;
let _vscCgShowMermaid = false;
let _vscCgMmdKind = "flowchart";
let _vscCgMmdZoom = 1.0;
let _vscCgHistory = [];
let _vscCgCurrentSym = "";
let _vscCgMmdRendering = false;
let _vscCgMmdRenderSeq = 0;

function _setVscCgMmdBusy(busy, label = "Rendering Mermaid…") {
  _vscCgMmdRendering = Boolean(busy);
  const ctrlIds = [
    "#btn-vsc-cg-mermaid",
    "#vsc-cg-mmd-kind",
    "#btn-vsc-cg-kind-seq",
    "#btn-vsc-cg-kind-cls",
    "#btn-vsc-cg-kind-flow",
    "#btn-vsc-cg-dl-svg",
    "#btn-vsc-cg-dl-mmd",
    "#btn-vsc-cg-query",
    "#btn-vsc-cg-back",
  ];
  ctrlIds.forEach((sel) => {
    const el = $(sel);
    if (!el) return;
    if (sel === "#btn-vsc-cg-back") {
      el.disabled = busy || _vscCgHistory.length === 0;
    } else {
      el.disabled = Boolean(busy);
    }
  });
  const mBtn = $("#btn-vsc-cg-mermaid");
  if (mBtn) mBtn.textContent = busy ? "⏳ Rendering…" : "📊 Mermaid";
  const ov = $("#vsc-cg-mermaid-loading");
  if (ov) {
    ov.style.display = busy ? "flex" : "none";
    const txt = ov.querySelector(".vsc-cg-mmd-load-txt");
    if (txt && label) txt.textContent = label;
  }
}

function _updateVscCgBackBtn() {
  const b = $("#btn-vsc-cg-back");
  if (b) b.disabled = _vscCgMmdRendering || _vscCgHistory.length === 0;
}

function openVscodeCodeGraphModal(symbol = "") {
  const modal = $("#modal-vscode-code-graph");
  if (!modal) return;
  modal.classList.remove("hidden");
  _vscCgHistory = [];
  _vscCgCurrentSym = "";
  _updateVscCgBackBtn();
  const inp = $("#vsc-cg-modal-symbol");
  if (inp && symbol) inp.value = symbol;
  _vscCgShowMermaid = false;
  if (inp?.value?.trim()) {
    queryVscodeCodeGraphModal(false);
  } else {
    setTimeout(() => inp?.focus(), 40);
  }
}

function backVscodeCodeGraphModal() {
  if (!_vscCgHistory.length) return;
  const prev = _vscCgHistory.pop();
  _vscCgCurrentSym = prev || "";
  if ($("#vsc-cg-modal-symbol")) $("#vsc-cg-modal-symbol").value = _vscCgCurrentSym;
  _updateVscCgBackBtn();
  queryVscodeCodeGraphModal(false);
}

function toggleVscodeCodeGraphMermaid() {
  if (_vscCgMmdRendering) return;
  _vscCgShowMermaid = !_vscCgShowMermaid;
  if (_vscCgShowMermaid) {
    const v = $("#vsc-cg-mmd-kind")?.value;
    if (v === "sequence" || v === "class" || v === "flowchart") _vscCgMmdKind = v;
  }
  if (_vscCgLastRes) _renderVscodeCodeGraphTree(_vscCgLastRes);
}

async function queryVscodeCodeGraphModal(pushHistory = true) {
  if (_vscCgMmdRendering) return;
  const sym = ($("#vsc-cg-modal-symbol")?.value || "").trim();
  const dir = $("#vsc-cg-modal-dir")?.value || "both";
  const depth = $("#vsc-cg-modal-depth")?.value || "2";
  const body = $("#vsc-cg-modal-body");
  if (!sym) {
    toast("Symbol Required", "Enter a class or method name to query Code Graph.", "warn", 2500);
    return;
  }
  if (pushHistory && _vscCgCurrentSym && _vscCgCurrentSym !== sym) {
    _vscCgHistory.push(_vscCgCurrentSym);
  }
  _vscCgCurrentSym = sym;
  _updateVscCgBackBtn();
  if (body) body.innerHTML = `<div class="meta">⏳ Building Code Graph for <code>${vscodeEscapeHtml(sym)}</code>…</div>`;
  try {
    const tab = vscodeGetActiveTab();
    const qs = new URLSearchParams({ symbol: sym, direction: dir, depth, file_hint: tab?.path || "" });
    const res = await api(`/api/ai/code-graph/query?${qs.toString()}`, { cache: "no-store" });
    _vscCgLastRes = res;
    _renderVscodeCodeGraphTree(res);
  } catch (err) {
    if (body) body.innerHTML = `<div style="color:#f85149;">❌ ${vscodeEscapeHtml(err.message)}</div>`;
  }
}

function _renderVscodeCodeGraphTree(res) {
  const body = $("#vsc-cg-modal-body");
  const badge = $("#vsc-cg-modal-badge");
  if (!body || !res) return;

  const defs = Array.isArray(res.definitions) ? res.definitions : [];
  const callers = Array.isArray(res.callers) ? res.callers : [];
  const callees = Array.isArray(res.callees) ? res.callees : [];
  const impls = Array.isArray(res.impls) ? res.impls : [];
  const typeUsages = Array.isArray(res.type_usages) ? res.type_usages : [];
  if (badge) {
    badge.textContent = `${defs.length} def · ${callers.length} caller · ${callees.length} callee · ${impls.length} impl · ${typeUsages.length} type`;
  }

  if (_vscCgShowMermaid) {
    const cleanId = (s) => String(s || "Node").replace(/[^A-Za-z0-9_]/g, "_").slice(0, 96) || "N";
    const escLbl = (s) => String(s || "").replace(/"/g, "'").replace(/;/g, ",");
    const escSeqMsg = (s) => String(s || "").replace(/[:;#]/g, " ");

    // Collect source locations keyed by normalized symbol / node ID for right-click Go-to-Source
    const locsByKey = new Map();
    const regLoc = (symName, file, absPath, line, role) => {
      if (!symName || !file) return;
      const k = cleanId(symName).toLowerCase();
      const shortK = cleanId(String(symName).split(".").pop()).toLowerCase();
      const entry = { sym: symName, file, abs_path: absPath || "", line: line || 1, role: role || "" };
      [k, shortK].forEach((key) => {
        if (!key) return;
        if (!locsByKey.has(key)) locsByKey.set(key, []);
        const arr = locsByKey.get(key);
        if (!arr.some(x => (x.abs_path || x.file) === (entry.abs_path || entry.file) && x.line === entry.line)) {
          arr.push(entry);
        }
      });
    };
    defs.forEach(d => regLoc(d.qname || d.name, d.file, d.abs_path, d.line, d.kind));
    callers.forEach(c => {
      regLoc(c.caller, c.file, c.abs_path, c.line, "caller");
      if (String(c.caller || "").includes(".")) regLoc(String(c.caller).split(".")[0], c.file, c.abs_path, c.line, "call-site");
      regLoc(c.callee, c.file, c.abs_path, c.line, "call-site");
    });
    callees.forEach(c => {
      regLoc(c.caller, c.file, c.abs_path, c.line, "caller");
      if (String(c.caller || "").includes(".")) regLoc(String(c.caller).split(".")[0], c.file, c.abs_path, c.line, "call-site");
      regLoc(c.callee, c.file, c.abs_path, c.line, "call-site");
    });
    impls.forEach(m => regLoc(m.sub, m.file, m.abs_path, m.line, m.kind));
    typeUsages.forEach(t => regLoc(t.sub, t.file, t.abs_path, t.line, "uses"));

    const _STD_NOISE_METHODS = /^(?:isEmpty|empty|startsWith|endsWith|length|size|equals|equalsIgnoreCase|toString|trim|strip|contains|indexOf|substring|charAt|split|replace|append|format|valueOf|hashCode|compareTo|get|put|add|remove|clear|containsKey|keySet|values|entrySet|push_back|emplace_back|c_str|data|begin|end|find|erase|insert|load|store|exchange|max|min|move|forward|swap|lock|unlock|notify_one|notify_all)$/;
    const _isMermaidNoiseCall = (dstSym) => {
      const raw = String(dstSym || "").trim();
      if (!raw) return true;
      const noFile = raw.includes("::") ? raw.split("::").pop() : raw;
      const shortName = noFile.includes(".") ? noFile.split(".").pop() : noFile;
      if (/(?:Exception|Error|Throwable)$/.test(shortName)) return true;
      if (noFile.includes(".")) {
        const parts = noFile.split(".");
        const recv = parts[0] || "";
        const meth = parts[parts.length - 1] || "";
        if (/(?:Exception|Error|Throwable)$/.test(recv)) return true;
        if ((/^[a-z_]/.test(recv) || recv === "std" || recv === "String" || recv === "Objects" || recv === "Math") && _STD_NOISE_METHODS.test(meth)) {
          return true;
        }
      }
      return false;
    };

    let mmdSrc = "";
    if (_vscCgMmdKind === "sequence") {
      // Sequence Diagram with autonumber ordered by (hop, line) to show A -> B -> D -> C -> A flow
      const seqLines = ["sequenceDiagram", "    autonumber"];
      const pMap = new Map();
      const pOrder = [];
      const getPid = (lbl) => {
        const clean = String(lbl || "Unknown").trim();
        if (!pMap.has(clean)) {
          const pid = `P${pMap.size}`;
          pMap.set(clean, pid);
          pOrder.push([pid, clean]);
        }
        return pMap.get(clean);
      };
      const wrapSeqParticipant = (s) => {
        const clean = escLbl(s).replace(/["`;#]/g, "");
        if (clean.includes("::")) {
          const i = clean.lastIndexOf("::");
          const left = clean.slice(0, i).split("/").pop().replace(/\.[^.]+$/, "");
          const right = clean.slice(i + 2);
          return `${left}<br/>::${right}`;
        }
        if (clean.includes(".")) {
          const i = clean.indexOf(".");
          return `${clean.slice(0, i)}<br/>.${clean.slice(i + 1)}`;
        }
        return clean;
      };

      const _seqParticipant = (sym, fallbackOwner = "") => {
        const raw = String(sym || "").trim();
        if (!raw) return fallbackOwner || "Unknown";
        const noFile = raw.includes("::") ? raw.split("::").pop() : raw;
        if (noFile.includes(".")) {
          const parts = noFile.split(".").filter(Boolean);
          if (parts.length >= 2) {
            const owners = parts.slice(0, -1);
            const pascal = [...owners].reverse().find((p) => /^[A-Z]/.test(p));
            return pascal || owners[owners.length - 1];
          }
        }
        // Unqualified lowercase call (e.g. clampGain, applyGain) is a same-class self-call, not a separate class
        if (/^[a-z_]/.test(noFile) && fallbackOwner) {
          return fallbackOwner;
        }
        return noFile;
      };

      const _buildSeqBlock = (edges, emptyNote) => {
        const seqLines = ["sequenceDiagram", "    autonumber"];
        const pMap = new Map();
        const pOrder = [];
        const getPid = (lbl) => {
          const clean = String(lbl || "Unknown").trim();
          if (!pMap.has(clean)) {
            const pid = `P${pMap.size}`;
            pMap.set(clean, pid);
            pOrder.push([pid, clean]);
          }
          return pMap.get(clean);
        };
        const rootOwner = _seqParticipant(res.symbol, res.symbol);
        const sorted = [...edges]
          .sort((a, b) => (a.hop - b.hop) || (a.line - b.line))
          .map((e) => {
            const srcP = _seqParticipant(e.src, rootOwner);
            const dstP = _seqParticipant(e.dst, srcP);
            return { ...e, srcP, dstP };
          });
        sorted.forEach((e) => { getPid(e.srcP); getPid(e.dstP); });
        pOrder.forEach(([pid, lbl]) => {
          seqLines.push(`    participant ${pid} as ${wrapSeqParticipant(lbl)}`);
        });
        const seenSeq = new Set();
        sorted.forEach((e) => {
          const sPid = getPid(e.srcP);
          const dPid = getPid(e.dstP);
          const k = `${sPid}->${dPid}:${e.msg}`;
          if (seenSeq.has(k)) return;
          seenSeq.add(k);
          seqLines.push(`    ${sPid}->>${dPid}: ${escSeqMsg(e.msg)}`);
        });
        if (sorted.length === 0) {
          const rPid = getPid(rootOwner);
          seqLines.push(`    Note over ${rPid}: ${emptyNote}`);
        }
        return seqLines.join("\n");
      };

      const callerSeqEdges = callers
        .filter((c) => !_isMermaidNoiseCall(c.callee))
        .slice(0, 20)
        .map(c => ({ src: c.caller, dst: c.callee, msg: `${String(c.callee).split(".").pop()}() [L${c.line}]`, hop: c.hop || 1, line: c.line || 0 }));
      const calleeSeqEdges = callees
        .filter((c) => !_isMermaidNoiseCall(c.callee))
        .slice(0, 40)
        .map(c => ({ src: c.caller, dst: c.callee, msg: `${String(c.callee).split(".").pop()}() [L${c.line}]`, hop: c.hop || 1, line: c.line || 0 }));

      // Group Callees into per-entry-method flows when there are multiple hop-1 methods (e.g. init, publishNewTrack, stopPlayback, release)
      const hop1Callers = [];
      const hop1Set = new Set();
      calleeSeqEdges.filter(e => e.hop === 1).forEach((e) => {
        if (!hop1Set.has(e.src)) {
          hop1Set.add(e.src);
          hop1Callers.push(e.src);
        }
      });

      const blocks = [];
      if (callerSeqEdges.length) {
        blocks.push({ title: `⬅️ Sequence — Callers (${callerSeqEdges.length})`, src: _buildSeqBlock(callerSeqEdges, "No callers") });
      }
      if (hop1Callers.length > 1) {
        // Build one compact Sequence Diagram per entry method (including its hop>=2 downstream calls)
        hop1Callers.slice(0, 6).forEach((entryCaller, idx) => {
          const flowEdges = calleeSeqEdges.filter(e => e.hop === 1 && e.src === entryCaller);
          const frontier = new Set(flowEdges.map(e => String(e.dst).split(".").pop()));
          calleeSeqEdges.filter(e => e.hop >= 2).forEach((e) => {
            const srcShort = String(e.src).split(".").pop();
            if (frontier.has(srcShort) || frontier.has(e.src)) {
              flowEdges.push(e);
              frontier.add(String(e.dst).split(".").pop());
            }
          });
          if (flowEdges.length) {
            const shortEntry = String(entryCaller).split("::").pop();
            blocks.push({
              title: `➡️ Sequence ${idx + 1} — ${shortEntry} (${flowEdges.length})`,
              src: _buildSeqBlock(flowEdges, "No callees"),
            });
          }
        });
      } else if (calleeSeqEdges.length) {
        blocks.push({ title: `➡️ Sequence — Callees (${calleeSeqEdges.length})`, src: _buildSeqBlock(calleeSeqEdges, "No callees") });
      }
      mmdSrc = blocks.length ? blocks : [{ title: "Sequence", src: _buildSeqBlock([], "No CALLS edges found") }];
    } else if (_vscCgMmdKind === "class") {
      // Class Diagram: classes, methods, EXTENDS / IMPLEMENTS / AIDL_IMPL, USES_TYPE, and class-level CALLS
      const lines = ["classDiagram"];
      const clsId = (s) => {
        const raw = String(s || "").trim();
        const afterColon = raw.includes("::") ? raw.split("::").pop() : raw;
        const base = afterColon.includes(".") ? afterColon.split(".")[0] : afterColon;
        return cleanId(base || raw);
      };
      const methodsByClass = new Map();
      const addMethod = (cls, mName) => {
        const cid = clsId(cls);
        if (!cid || !mName) return;
        if (!methodsByClass.has(cid)) methodsByClass.set(cid, new Set());
        methodsByClass.get(cid).add(String(mName).replace(/[<>"{};]/g, "").slice(0, 48));
      };
      defs.forEach((d) => {
        if (d.kind === "method" || d.kind === "function") {
          const owner = (d.qname && d.qname.includes(".")) ? d.qname.split(".")[0] : res.symbol;
          addMethod(owner, `${d.name}()`);
        } else if (d.kind === "class" || d.kind === "interface" || d.kind === "aidl") {
          const cid = clsId(d.name);
          if (cid && !methodsByClass.has(cid)) methodsByClass.set(cid, new Set());
        }
      });
      const members = Array.isArray(res.members) ? res.members : [];
      members.forEach((m) => {
        const owner = (m.qname && m.qname.includes(".")) ? m.qname.split(".")[0] : res.symbol;
        if (m.name) addMethod(owner, `${m.name}()`);
      });
      // Also populate methods from qualified callers/callees (e.g. VehicleAudioHal.initialize)
      const harvestQualified = (sym) => {
        const raw = String(sym || "").trim();
        if (raw.includes(".") && !raw.includes("::")) {
          const [cls, meth] = raw.split(".", 2);
          if (cls && meth && /^[A-Z]/.test(cls)) addMethod(cls, `${meth}()`);
        }
      };
      callers.slice(0, 20).forEach((c) => { harvestQualified(c.caller); harvestQualified(c.callee); });
      callees.slice(0, 30).forEach((c) => { harvestQualified(c.caller); harvestQualified(c.callee); });
      const rootCid = clsId(res.symbol);
      if (rootCid && !methodsByClass.has(rootCid)) methodsByClass.set(rootCid, new Set());
      methodsByClass.forEach((mSet, cid) => {
        if (mSet.size > 0) {
          lines.push(`    class ${cid} {`);
          Array.from(mSet).slice(0, 14).forEach((m) => lines.push(`        +${m}`));
          lines.push("    }");
        } else {
          lines.push(`    class ${cid}`);
        }
      });
      const seenRel = new Set();
      const strongPairs = new Set();
      const _isNoiseClass = (cid) => {
        if (!cid) return true;
        if (/(?:Exception|Error|Throwable)$/.test(cid)) return true;
        return /^(?:String|Object|System|Math|Arrays|Collections|Objects|Optional|List|Map|Set|HashMap|ArrayList|Log|ALOG[DEIWV])$/.test(cid);
      };
      const addRel = (a, arrow, b, label = "", isStrong = true) => {
        const ca = clsId(a);
        const cb = clsId(b);
        if (!ca || !cb || ca === cb) return;
        if (!isStrong && (_isNoiseClass(ca) || _isNoiseClass(cb) || strongPairs.has(`${ca}->${cb}`) || strongPairs.has(`${cb}->${ca}`))) {
          return;
        }
        const k = `${ca}|${arrow}|${cb}|${label}`;
        if (seenRel.has(k)) return;
        seenRel.add(k);
        if (isStrong) strongPairs.add(`${ca}->${cb}`);
        lines.push(`    ${ca} ${arrow} ${cb}${label ? ` : ${label}` : ""}`);
      };
      impls.slice(0, 16).forEach((m) => {
        const baseClean = String(m.base || "").replace(/\.Stub$/, "");
        if (m.kind === "EXTENDS") addRel(baseClean, "<|--", m.sub, "", true);
        else if (m.kind === "AIDL_IMPL") addRel(baseClean, "<|..", m.sub, "AIDL", true);
        else addRel(baseClean, "<|..", m.sub, "implements", true);
      });
      typeUsages.slice(0, 16).forEach((t) => {
        addRel(t.sub || t.owner || res.symbol, "-->", t.base || t.type || t.dst, "uses", true);
      });
      const isClassLike = (sym) => {
        const s = String(sym || "").trim();
        if (s.includes("::")) return true;
        if (s.includes(".")) return /^[A-Z]/.test(s.split(".")[0]);
        return /^[A-Z]/.test(s);
      };
      callers.slice(0, 15).forEach((c) => {
        if (isClassLike(c.caller) && isClassLike(c.callee)) addRel(c.caller, "..>", c.callee, "calls", false);
      });
      callees.slice(0, 15).forEach((c) => {
        if (isClassLike(c.caller) && isClassLike(c.callee)) addRel(c.caller, "..>", c.callee, "calls", false);
      });
      mmdSrc = [{ title: `🏛️ Class Diagram — ${res.symbol}`, src: lines.join("\n") }];
    } else {
      const lines = ["flowchart LR"];
      const seenEdge = new Set();
      const definedNodes = new Set();
      const connectedNodes = new Set();
      const nodeDecl = (id, label) => {
        if (definedNodes.has(id)) return id;
        definedNodes.add(id);
        return `${id}["${escLbl(label)}"]`;
      };
      // Resolve unqualified local calls (e.g. clampGain -> VehicleAudioHal.clampGain) so hop-1 connects to hop-2
      const qualifyLocal = (srcLabel, dstLabel) => {
        const dst = String(dstLabel || "").trim();
        if (!dst || dst.includes(".") || dst.includes("::") || !/^[a-z_]/.test(dst)) return dst;
        const src = String(srcLabel || "").trim();
        const srcClean = src.includes("::") ? src.split("::").pop() : src;
        const owner = srcClean.includes(".") ? srcClean.split(".")[0] : "";
        return (owner && /^[A-Z]/.test(owner)) ? `${owner}.${dst}` : dst;
      };
      const addEdge = (srcLabel, arrow, dstLabel) => {
        const dstResolved = qualifyLocal(srcLabel, dstLabel);
        const sId = cleanId(srcLabel);
        const dId = cleanId(dstResolved);
        if (sId === dId) return;
        const eKey = `${sId}|${arrow}|${dId}`;
        if (seenEdge.has(eKey)) return;
        seenEdge.add(eKey);
        connectedNodes.add(sId);
        connectedNodes.add(dId);
        lines.push(`    ${nodeDecl(sId, srcLabel)} ${arrow} ${nodeDecl(dId, dstResolved)}`);
      };
      const rootId = cleanId(res.symbol);
      lines.push(`    ${nodeDecl(rootId, `🔷 ${res.symbol}`)}`);
      callers.filter((c) => !_isMermaidNoiseCall(c.callee)).slice(0, 15).forEach((c) => addEdge(c.caller, "-->|CALLS|", c.callee));
      callees.filter((c) => !_isMermaidNoiseCall(c.callee)).slice(0, 15).forEach((c) => addEdge(c.caller, "-->|CALLS|", c.callee));
      impls.slice(0, 10).forEach((m) => addEdge(m.sub, `-.->|${m.kind}|`, m.base));
      typeUsages.slice(0, 10).forEach((t) => addEdge(t.sub || t.owner || res.symbol, "-.->|USES_TYPE|", t.base || t.type || t.dst));
      // Link root class box to its member methods in the graph so it doesn't float disconnected
      if (!connectedNodes.has(rootId)) {
        const rootPrefix = `${res.symbol}.`;
        const seenEntry = new Set();
        [...callers.slice(0, 15), ...callees.slice(0, 15)].forEach((c) => {
          [c.caller, c.callee].forEach((sym) => {
            const s = String(sym || "");
            if (s.startsWith(rootPrefix) && !seenEntry.has(s)) {
              seenEntry.add(s);
              addEdge(res.symbol, "-.->|member|", s);
            }
          });
        });
      }
      mmdSrc = [{ title: "", src: lines.join("\n") }];
    }

    const mmdBlocks = Array.isArray(mmdSrc) ? mmdSrc : [{ title: "", src: String(mmdSrc || "") }];
    const mmdCombinedText = mmdBlocks.map(b => (b.title ? `%% ${b.title}\n${b.src}` : b.src)).join("\n\n");
    const initHeader = `%%{init: {'theme': 'default', 'securityLevel': 'loose', 'sequence': {'wrap': false, 'actorMargin': 32, 'useMaxWidth': false}, 'themeVariables': {'primaryTextColor': '#111111', 'lineColor': '#222222', 'textColor': '#111111'}}}%%\n`;
    const kindTitle = _vscCgMmdKind === "sequence" ? "Sequence" : (_vscCgMmdKind === "class" ? "Class Diagram" : "Flowchart");
    body.innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:8px;">
        <span class="meta">📊 Mermaid (${kindTitle}) · <b>Right-click a node</b> to <i>Go to source</i> (Ctrl+Scroll to zoom):</span>
        <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">
          <button type="button" class="btn btn-xs${_vscCgMmdKind === "sequence" ? " primary" : ""}" id="btn-vsc-cg-kind-seq" title="Sequence Diagram">🔀 Sequence</button>
          <button type="button" class="btn btn-xs${_vscCgMmdKind === "class" ? " primary" : ""}" id="btn-vsc-cg-kind-cls" title="Class Diagram">🏛️ Class</button>
          <button type="button" class="btn btn-xs${_vscCgMmdKind === "flowchart" ? " primary" : ""}" id="btn-vsc-cg-kind-flow" title="Flowchart">📊 Flow</button>
          <span style="width:1px;height:14px;background:var(--border);margin:0 2px;"></span>
          <button type="button" class="btn btn-xs" id="btn-vsc-cg-zoom-out" title="Zoom Out">➖</button>
          <span id="vsc-cg-zoom-lbl" class="mono meta" style="min-width:44px;text-align:center;font-size:11px;">${Math.round(_vscCgMmdZoom * 100)}%</span>
          <button type="button" class="btn btn-xs" id="btn-vsc-cg-zoom-in" title="Zoom In">➕</button>
          <button type="button" class="btn btn-xs ghost" id="btn-vsc-cg-zoom-reset" title="Reset Zoom (100%)">100%</button>
          <span style="width:1px;height:14px;background:var(--border);margin:0 2px;"></span>
          <button type="button" class="btn btn-xs" id="btn-vsc-cg-dl-svg" title="Download diagram as SVG">⬇️ SVG</button>
          <button type="button" class="btn btn-xs ghost" id="btn-vsc-cg-dl-mmd" title="Download Mermaid source (.mmd)">⬇️ .mmd</button>
        </div>
      </div>
      <div id="vsc-cg-mermaid-wrap" style="position:relative;overflow:auto;min-height:64vh;max-height:78vh;background:#ffffff;color:#111111;border:1px solid var(--border);border-radius:8px;padding:14px;">
        <div id="vsc-cg-mermaid-loading" style="position:absolute;inset:0;z-index:5;display:none;align-items:center;justify-content:center;background:rgba(255,255,255,0.88);color:#111111;font-size:13px;font-weight:600;gap:8px;backdrop-filter:blur(1px);">
          <span class="vsc-cg-mmd-load-txt">⏳ Rendering Mermaid (${kindTitle})…</span>
        </div>
        <div id="vsc-cg-mermaid-render" style="transform-origin:top left;display:inline-block;min-width:100%;"></div>
      </div>
      <details style="margin-top:8px;">
        <summary class="meta" style="cursor:pointer;font-size:11px;">📝 Mermaid Source (click to view/copy)</summary>
        <pre class="mono" style="margin-top:6px;padding:10px 12px;background:#ffffff;color:#111111;border:1px solid var(--border);border-radius:6px;font-size:11px;white-space:pre-wrap;">${vscodeEscapeHtml(mmdCombinedText)}</pre>
      </details>`;

    const applyZoom = (nextZ) => {
      _vscCgMmdZoom = Math.max(0.3, Math.min(3.0, Math.round(nextZ * 10) / 10));
      const rEl = $("#vsc-cg-mermaid-render");
      const lbl = $("#vsc-cg-zoom-lbl");
      if (rEl) rEl.style.transform = `scale(${_vscCgMmdZoom})`;
      if (lbl) lbl.textContent = `${Math.round(_vscCgMmdZoom * 100)}%`;
    };
    const _setKind = (k) => {
      if (_vscCgMmdRendering) return;
      _vscCgMmdKind = k;
      const sel = $("#vsc-cg-mmd-kind");
      if (sel) sel.value = k;
      _renderVscodeCodeGraphTree(res);
    };
    $("#btn-vsc-cg-kind-seq")?.addEventListener("click", () => _setKind("sequence"));
    $("#btn-vsc-cg-kind-cls")?.addEventListener("click", () => _setKind("class"));
    $("#btn-vsc-cg-kind-flow")?.addEventListener("click", () => _setKind("flowchart"));
    $("#btn-vsc-cg-zoom-out")?.addEventListener("click", () => applyZoom(_vscCgMmdZoom - 0.2));
    $("#btn-vsc-cg-zoom-in")?.addEventListener("click", () => applyZoom(_vscCgMmdZoom + 0.2));
    $("#btn-vsc-cg-zoom-reset")?.addEventListener("click", () => applyZoom(1.0));
    const _triggerDownload = (filename, content, mime) => {
      const blob = new Blob([content], { type: mime });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    };
    const _safeFileStem = `${String(res.symbol || "code_graph").replace(/[^A-Za-z0-9_.-]+/g, "_")}_${_vscCgMmdKind}`;
    $("#btn-vsc-cg-dl-mmd")?.addEventListener("click", () => {
      if (_vscCgMmdRendering) return;
      _triggerDownload(`${_safeFileStem}.mmd`, mmdCombinedText + "\n", "text/plain;charset=utf-8");
    });
    $("#btn-vsc-cg-dl-svg")?.addEventListener("click", () => {
      if (_vscCgMmdRendering) return;
      const svgs = Array.from($("#vsc-cg-mermaid-render")?.querySelectorAll("svg") || []);
      if (!svgs.length) {
        toast("Download SVG", "No rendered SVG diagram available yet.", "warn", 2200);
        return;
      }
      const ser = new XMLSerializer();
      if (svgs.length === 1) {
        const clone = svgs[0].cloneNode(true);
        if (!clone.getAttribute("xmlns")) clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
        clone.style.background = "#ffffff";
        _triggerDownload(`${_safeFileStem}.svg`, ser.serializeToString(clone), "image/svg+xml;charset=utf-8");
        return;
      }
      // Stack multiple SVG blocks vertically into one self-contained SVG
      let maxW = 600;
      let totalH = 16;
      const parts = [];
      svgs.forEach((svg) => {
        const vb = (svg.getAttribute("viewBox") || "").trim().split(/\s+/).map(Number);
        const w = (vb.length === 4 && vb[2] > 0) ? vb[2] : (svg.getBoundingClientRect().width || 800);
        const h = (vb.length === 4 && vb[3] > 0) ? vb[3] : (svg.getBoundingClientRect().height || 300);
        maxW = Math.max(maxW, Math.ceil(w + 32));
        const clone = svg.cloneNode(true);
        clone.setAttribute("x", "16");
        clone.setAttribute("y", String(totalH));
        clone.setAttribute("width", String(Math.ceil(w)));
        clone.setAttribute("height", String(Math.ceil(h)));
        parts.push(ser.serializeToString(clone));
        totalH += Math.ceil(h) + 28;
      });
      const combined = `<svg xmlns="http://www.w3.org/2000/svg" width="${maxW}" height="${totalH}" viewBox="0 0 ${maxW} ${totalH}" style="background:#ffffff;">\n<rect width="100%" height="100%" fill="#ffffff"/>\n${parts.join("\n")}\n</svg>`;
      _triggerDownload(`${_safeFileStem}.svg`, combined, "image/svg+xml;charset=utf-8");
    });
    $("#vsc-cg-mermaid-wrap")?.addEventListener("wheel", (ev) => {
      if (!ev.ctrlKey) return;
      ev.preventDefault();
      applyZoom(_vscCgMmdZoom + (ev.deltaY < 0 ? 0.15 : -0.15));
    }, { passive: false });

    if (window.mermaid?.render) {
      const mySeq = ++_vscCgMmdRenderSeq;
      _setVscCgMmdBusy(true, `⏳ Rendering Mermaid (${kindTitle})…`);
      (async () => {
        try {
          // Yield 1 frame so the browser paints the loading overlay & disabled buttons before heavy SVG layout
          await new Promise((r) => requestAnimationFrame(r));
          const el = $("#vsc-cg-mermaid-render");
          if (!el || mySeq !== _vscCgMmdRenderSeq) return;
          el.innerHTML = "";
          const baseTs = Date.now();
          for (let bi = 0; bi < mmdBlocks.length; bi++) {
            if (mySeq !== _vscCgMmdRenderSeq) return;
            const blk = mmdBlocks[bi];
            const secDiv = document.createElement("div");
            secDiv.style.cssText = bi > 0 ? "margin-top:16px;padding-top:14px;border-top:1px dashed #d0d7de;" : "";
            if (blk.title) {
              const h = document.createElement("div");
              h.style.cssText = "font-weight:700;font-size:12.5px;color:#111111;margin-bottom:6px;";
              h.textContent = blk.title;
              secDiv.appendChild(h);
            }
            const svgWrap = document.createElement("div");
            secDiv.appendChild(svgWrap);
            el.appendChild(secDiv);
            try {
              const { svg } = await window.mermaid.render(`cg_mmd_${baseTs}_${bi}`, initHeader + blk.src);
              if (mySeq !== _vscCgMmdRenderSeq) return;
              svgWrap.innerHTML = svg;
            } catch (err) {
              svgWrap.innerHTML = `<div style="color:#b42318;font-size:12px;">⚠️ Mermaid render error: ${vscodeEscapeHtml(err?.message || String(err))}</div>`;
            }
          }
          if (mySeq !== _vscCgMmdRenderSeq) return;
          applyZoom(_vscCgMmdZoom);
          const _extractMermaidNodeLabel = (nd) => {
            if (_vscCgMmdKind === "class") {
              const idMatch = String(nd.id || "").match(/^classId-([A-Za-z0-9_]+)-\d+$/);
              if (idMatch) return idMatch[1];
              const titleEl = nd.querySelector(".classTitle, .label-group .nodeLabel, .label-group text");
              const t = (titleEl?.textContent || nd.textContent || "").trim();
              return t.split(/[+\-#(\r\n]/)[0].trim();
            }
            return (nd.textContent || "").replace(/^🔷\s*/, "").trim();
          };
          el.querySelectorAll(".node, .actor, g[id^='flowchart-']").forEach((nd) => {
            nd.style.cursor = "context-menu";
            nd.addEventListener("contextmenu", (ev) => {
              ev.preventDefault();
              ev.stopPropagation();
              const rawTxt = _extractMermaidNodeLabel(nd);
              if (!rawTxt) return;
              const k = cleanId(rawTxt).toLowerCase();
              const shortK = cleanId(rawTxt.split(".").pop()).toLowerCase();
              const matches = locsByKey.get(k) || locsByKey.get(shortK) || [];
              _showMermaidNodeCtxMenu(ev.clientX, ev.clientY, rawTxt, matches);
            });
          });
        } finally {
          if (mySeq === _vscCgMmdRenderSeq) {
            _setVscCgMmdBusy(false);
          }
        }
      })();
    }
    return;
  }

  if (!defs.length && !callers.length && !callees.length && !impls.length && !typeUsages.length) {
    body.innerHTML = `<div class="meta">Symbol <code>${vscodeEscapeHtml(res.symbol)}</code> not found in <code>code_graph.db</code>.</div>`;
    return;
  }

  const _nodeRow = (icon, mainTxt, subTxt, file, line, focusSym = "", absPath = "") => `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 8px;border-radius:5px;border-left:2px solid var(--border);margin:3px 0 3px 12px;background:rgba(255,255,255,0.02);">
      <div style="display:flex;align-items:center;gap:6px;min-width:0;flex:1;">
        <span>${icon}</span>
        <span class="mono" style="font-size:12px;font-weight:600;color:var(--text);word-break:break-word;">${vscodeEscapeHtml(mainTxt)}</span>
        ${subTxt ? `<span class="meta mono" style="font-size:11px;">${vscodeEscapeHtml(subTxt)}</span>` : ""}
      </div>
      <div style="display:flex;align-items:center;gap:5px;flex-shrink:0;">
        ${focusSym ? `<button type="button" class="btn btn-xs ghost vsc-cg-focus" data-sym="${vscodeEscapeHtml(focusSym)}" title="Focus tree on this symbol">🔍</button>` : ""}
        <button type="button" class="btn btn-xs ghost vsc-cg-jump mono" data-file="${vscodeEscapeHtml(file)}" data-abs="${vscodeEscapeHtml(absPath || "")}" data-line="${line}" style="color:#79c0ff;" title="Open file and jump to line ${line}">${vscodeEscapeHtml(file.split("/").pop())}:${line}</button>
      </div>
    </div>`;

  const _branchByHop = (title, color, items, icon, fmtFn) => {
    if (!items.length) return "";
    const byHop = new Map();
    items.forEach((it) => {
      const h = it.hop || 1;
      if (!byHop.has(h)) byHop.set(h, []);
      byHop.get(h).push(it);
    });
    let inner = "";
    for (const [hop, list] of [...byHop.entries()].sort((a, b) => a[0] - b[0])) {
      inner += `<details open style="margin:4px 0 4px 10px;">
        <summary class="meta mono" style="cursor:pointer;font-size:11px;font-weight:600;">Hop ${hop} (${list.length})</summary>
        ${list.map(it => fmtFn(it, icon)).join("")}
      </details>`;
    }
    return `<details open style="margin-bottom:10px;border:1px solid var(--border);border-radius:6px;padding:6px 10px;">
      <summary style="cursor:pointer;font-size:12.5px;font-weight:700;color:${color};">${title} (${items.length})</summary>
      ${inner}
    </details>`;
  };

  let html = `<div style="padding:8px 12px;border:1px solid rgba(88,166,255,0.45);border-radius:8px;background:rgba(56,139,253,0.08);margin-bottom:12px;">
    <div class="mono" style="font-size:13.5px;font-weight:700;color:#79c0ff;">🔷 ${vscodeEscapeHtml(res.symbol)}</div>
    ${defs.map(d => _nodeRow("📍", `${d.kind} ${d.qname}`, d.sig || "", d.file, d.line, d.name, d.abs_path)).join("")}
  </div>`;

  html += _branchByHop("⬅️ Callers", "#3fb950", callers, "↳", (c, ic) =>
    _nodeRow(ic, c.caller, `calls ${c.callee}`, c.file, c.line, String(c.caller || "").split(".").pop(), c.abs_path)
  );
  html += _branchByHop("➡️ Callees", "#d29922", callees, "→", (c, ic) =>
    _nodeRow(ic, c.callee, `from ${c.caller}`, c.file, c.line, String(c.callee || "").split(".").pop(), c.abs_path)
  );
  if (impls.length) {
    html += `<details open style="margin-bottom:10px;border:1px solid var(--border);border-radius:6px;padding:6px 10px;">
      <summary style="cursor:pointer;font-size:12.5px;font-weight:700;color:#a371f7;">🔷 Inheritance / AIDL (${impls.length})</summary>
      ${impls.map(m => _nodeRow("🔗", `${m.sub} --(${m.kind})--> ${m.base}`, "", m.file, m.line, m.sub, m.abs_path)).join("")}
    </details>`;
  }
  if (typeUsages.length) {
    html += `<details open style="margin-bottom:10px;border:1px solid var(--border);border-radius:6px;padding:6px 10px;">
      <summary style="cursor:pointer;font-size:12.5px;font-weight:700;color:#79c0ff;">🧩 Type Usage (${typeUsages.length})</summary>
      ${typeUsages.map(t => _nodeRow("🧩", `${t.sub} uses ${t.base}`, "", t.file, t.line, t.sub, t.abs_path)).join("")}
    </details>`;
  }

  body.innerHTML = html;

  const activeRoot = vscodeGetActiveTab()?.root || vscodeState.root || "";
  body.querySelectorAll(".vsc-cg-jump").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const fp = btn.dataset.file || "";
      const abs = btn.dataset.abs || "";
      const ln = parseInt(btn.dataset.line || "1", 10) || 1;
      $("#modal-vscode-code-graph")?.classList.add("hidden");
      if (abs) {
        await vscodeJumpToLocation("indexed", abs, ln, 1, true);
      } else if (fp && activeRoot) {
        await vscodeJumpToLocation(activeRoot, fp, ln, 1, true);
      }
    });
  });
  body.querySelectorAll(".vsc-cg-focus").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sym = btn.dataset.sym || "";
      if (!sym) return;
      if ($("#vsc-cg-modal-symbol")) $("#vsc-cg-modal-symbol").value = sym;
      queryVscodeCodeGraphModal(true);
    });
  });
}

function _showMermaidNodeCtxMenu(x, y, rawLabel, matches) {
  _hideVscodeStructCtxMenu();
  const menu = document.createElement("div");
  menu.id = "vscode-struct-ctx-menu";
  menu.className = "vscode-ctx-menu";
  menu.style.cssText = `position:fixed;left:${Math.min(x, window.innerWidth - 300)}px;top:${Math.min(y, window.innerHeight - 220)}px;z-index:1250;min-width:250px;max-width:360px;background:var(--bg-soft,#161b22);border:1px solid var(--border);border-radius:7px;padding:4px;box-shadow:0 8px 24px rgba(0,0,0,0.5);display:flex;flex-direction:column;gap:2px;`;

  const focusSym = String(rawLabel || "").split(".").pop().trim();
  const activeRoot = vscodeGetActiveTab()?.root || vscodeState.root || "toolkit";
  const _roleRank = (r) => {
    if (r === "class" || r === "interface" || r === "aidl") return 0;
    if (r === "method" || r === "function") return 1;
    if (r === "EXTENDS" || r === "IMPLEMENTS" || r === "AIDL_IMPL") return 2;
    if (r === "uses") return 3;
    return 4;
  };
  // Sort definitions first and deduplicate repeated call-sites/uses in the same file
  const sortedMatches = [];
  const seenFileRole = new Set();
  for (const m of [...(matches || [])].sort((a, b) => (_roleRank(a.role) - _roleRank(b.role)) || ((a.line || 0) - (b.line || 0)))) {
    const fKey = `${m.abs_path || m.file}::${_roleRank(m.role) >= 3 ? m.role : m.line}`;
    if (seenFileRole.has(fKey)) continue;
    seenFileRole.add(fKey);
    sortedMatches.push(m);
  }
  let html = "";
  if (sortedMatches.length) {
    html += `<div class="meta" style="font-size:10px;padding:3px 8px;">📍 Go to source (${sortedMatches.length})</div>`;
    sortedMatches.slice(0, 6).forEach((m, idx) => {
      const fn = (m.file || "").split("/").pop();
      html += `<button type="button" class="btn btn-xs ghost vsc-mmd-goto" data-idx="${idx}" style="justify-content:flex-start;text-align:left;padding:5px 8px;font-size:11px;">📄 ${vscodeEscapeHtml(fn)}:${m.line} <span class="meta" style="margin-left:4px;">(${vscodeEscapeHtml(m.role)})</span></button>`;
    });
  } else {
    html += `<div class="meta" style="font-size:10.5px;padding:5px 8px;">(No local file location for <code>${vscodeEscapeHtml(rawLabel)}</code>)</div>`;
  }
  if (focusSym && focusSym !== _vscCgCurrentSym) {
    html += `<button type="button" class="btn btn-xs ghost vsc-mmd-focus" style="justify-content:flex-start;text-align:left;padding:5px 8px;font-size:11px;border-top:1px solid var(--border);margin-top:2px;">🔍 Focus Graph on ${vscodeEscapeHtml(focusSym)}</button>`;
  }
  menu.innerHTML = html;
  document.body.appendChild(menu);

  menu.querySelectorAll(".vsc-mmd-goto").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const m = sortedMatches[Number(btn.dataset.idx)];
      _hideVscodeStructCtxMenu();
      if (!m) return;
      $("#modal-vscode-code-graph")?.classList.add("hidden");
      if (m.abs_path) {
        await vscodeJumpToLocation("indexed", m.abs_path, m.line, 1, true);
      } else if (m.file && activeRoot) {
        await vscodeJumpToLocation(activeRoot, m.file, m.line, 1, true);
      }
    });
  });
  menu.querySelector(".vsc-mmd-focus")?.addEventListener("click", () => {
    _hideVscodeStructCtxMenu();
    if ($("#vsc-cg-modal-symbol")) $("#vsc-cg-modal-symbol").value = focusSym;
    queryVscodeCodeGraphModal(true);
  });

  const onOutside = (ev) => {
    if (!menu.contains(ev.target)) {
      _hideVscodeStructCtxMenu();
      document.removeEventListener("mousedown", onOutside);
    }
  };
  setTimeout(() => document.addEventListener("mousedown", onOutside), 0);
}

/* ==============================================================================
   Code Snippets (Zero-Token Instant Expansion on Tab)
   ============================================================================== */
const VSCODE_SNIPPETS = {
  java: {
    logd: 'Log.d(TAG, "$0");',
    loge: 'Log.e(TAG, "$0", e);',
    logw: 'Log.w(TAG, "$0");',
    logi: 'Log.i(TAG, "$0");',
    fori: 'for (int i = 0; i < $0; i++) {\n    \n}',
    fore: 'for (var item : $0) {\n    \n}',
    tryc: 'try {\n    $0\n} catch (Exception e) {\n    Log.e(TAG, "Error", e);\n}',
    testm: '@Test\npublic void test$0() {\n    \n}',
    sync: 'synchronized (mLock) {\n    $0\n}',
    ifn: 'if ($0 == null) {\n    return;\n}',
    ifnn: 'if ($0 != null) {\n    \n}',
    sout: 'System.out.println("$0");',
  },
  kotlin: {
    logd: 'Log.d(TAG, "$0")',
    loge: 'Log.e(TAG, "$0", e)',
    logw: 'Log.w(TAG, "$0")',
    fori: 'for (i in 0 until $0) {\n    \n}',
    tryc: 'try {\n    $0\n} catch (e: Exception) {\n    Log.e(TAG, "Error", e)\n}',
    testm: '@Test\nfun test$0() {\n    \n}',
    ifn: 'if ($0 == null) return',
  },
  cpp: {
    logd: 'ALOGD("$0");',
    loge: 'ALOGE("$0");',
    logw: 'ALOGW("$0");',
    logi: 'ALOGI("$0");',
    fori: 'for (size_t i = 0; i < $0; ++i) {\n    \n}',
    lockg: 'std::lock_guard<std::mutex> lock(mMutex);\n$0',
    testf: 'TEST_F($0, TestCase) {\n    \n}',
    ifn: 'if ($0 == nullptr) {\n    return;\n}',
    tryc: 'try {\n    $0\n} catch (const std::exception& e) {\n    ALOGE("Exception: %s", e.what());\n}',
  },
  python: {
    defm: 'def $0(self):\n    pass',
    testm: 'def test_$0(self):\n    assert True',
    tryc: 'try:\n    $0\nexcept Exception as exc:\n    pass',
    ifmain: 'if __name__ == "__main__":\n    $0',
    logd: 'logger.debug("$0")',
  },
  javascript: {
    clg: 'console.log("$0");',
    tryc: 'try {\n    $0\n} catch (err) {\n    console.error(err);\n}',
    afn: 'async function $0() {\n    \n}',
    fori: 'for (let i = 0; i < $0; i++) {\n    \n}',
  },
};
VSCODE_SNIPPETS.c = VSCODE_SNIPPETS.cpp;
VSCODE_SNIPPETS.typescript = VSCODE_SNIPPETS.javascript;

function vscodeTryExpandSnippet(ta, tab) {
  const pos = ta.selectionStart || 0;
  const val = ta.value || "";
  const lineStart = val.lastIndexOf("\n", pos - 1) + 1;
  const beforeCursor = val.slice(lineStart, pos);
  const m = beforeCursor.match(/^([ \t]*)([A-Za-z_]\w*)$/);
  if (!m) return false;
  const indent = m[1];
  const trigger = m[2];
  const lang = String(tab.lang || "").toLowerCase();
  const table = VSCODE_SNIPPETS[lang];
  if (!table || !table[trigger]) return false;

  const tpl = table[trigger];
  const eol = val.includes("\r\n") ? "\r\n" : "\n";
  const indented = tpl
    .split("\n")
    .map((ln, idx) => (idx === 0 ? ln : (ln.length ? indent + ln : "")))
    .join(eol);
  const cursorIdx = indented.indexOf("$0");
  const finalChunk = cursorIdx >= 0 ? indented.replace("$0", "") : indented;
  const wordStart = pos - trigger.length;

  ta.value = val.slice(0, wordStart) + finalChunk + val.slice(pos);
  const nextCursor = cursorIdx >= 0 ? (wordStart + cursorIdx) : (wordStart + finalChunk.length);
  ta.selectionStart = ta.selectionEnd = nextCursor;
  ta.dispatchEvent(new Event("input"));
  return true;
}

/* ==============================================================================
   AI Inline Suggest (Alt+\ -> Tab to Accept, Esc to Dismiss)
   ============================================================================== */
const _vscodeInlineState = {
  active: false,
  text: "",
  anchorPos: 0,
  ctrl: null,
  aiAvailable: false,
  enabled: (() => {
    try { return localStorage.getItem("telua_vscode_ai_inline") === "1"; } catch { return false; }
  })(),
};

function vscodeApplyAIInlineFlagUI() {
  const cfgCard = $("#vscode-cfg-ai-inline-card");
  const cfgChk = $("#vscode-cfg-ai-inline");
  if (cfgCard) cfgCard.classList.toggle("hidden", !_vscodeInlineState.aiAvailable);
  if (cfgChk) cfgChk.checked = Boolean(_vscodeInlineState.enabled);
  if (!_vscodeInlineState.aiAvailable || !_vscodeInlineState.enabled) {
    vscodeDismissAIInlineSuggest();
  }
}

async function vscodeRefreshAIAvailability() {
  try {
    const st = await api("/api/ai/status");
    const activeProv = String(st?.active_provider || st?.provider || "");
    const provObj = (st?.providers || []).find((p) => p.name === activeProv);
    const activeModelId = String(st?.active_model || st?.model || "");
    const modelObj = (provObj?.models || []).find((m) => m.id === activeModelId) || (provObj?.models || [])[0];
    const url = String(modelObj?.url || st?.base_url || "");
    const isLocalNoKey = /ollama/i.test(activeProv) || /localhost|127\.0\.0\.1/i.test(url);
    _vscodeInlineState.aiAvailable = Boolean(st?.ok && (st?.has_api_key || isLocalNoKey));
  } catch {
    _vscodeInlineState.aiAvailable = false;
  }
  vscodeApplyAIInlineFlagUI();
}

function vscodeDismissAIInlineSuggest() {
  if (_vscodeInlineState.ctrl) {
    try { _vscodeInlineState.ctrl.abort(); } catch { /* ignore */ }
    _vscodeInlineState.ctrl = null;
  }
  _vscodeInlineState.active = false;
  _vscodeInlineState.text = "";
  $("#vscode-inline-suggest")?.classList.add("hidden");
}

function vscodeAcceptAIInlineSuggest() {
  const ta = $("#vscode-textarea");
  const tab = vscodeGetActiveTab();
  const suggestion = _vscodeInlineState.text;
  if (!ta || !tab || tab.readonly || !suggestion) {
    vscodeDismissAIInlineSuggest();
    return;
  }
  const pos = ta.selectionStart ?? _vscodeInlineState.anchorPos ?? 0;
  const end = ta.selectionEnd ?? pos;
  const val = ta.value || "";
  ta.value = val.slice(0, pos) + suggestion + val.slice(end);
  ta.selectionStart = ta.selectionEnd = pos + suggestion.length;
  vscodeDismissAIInlineSuggest();
  ta.dispatchEvent(new Event("input"));
  ta.focus();
}

async function vscodeTriggerAIInlineSuggest() {
  if (!_vscodeInlineState.aiAvailable) {
    toast("AI chưa kết nối", "Hãy cấu hình AI Provider (API Key hoặc Ollama) trước khi dùng AI Inline Suggest.", "warn", 3200);
    return;
  }
  if (!_vscodeInlineState.enabled) {
    toast("AI Inline Suggest đang tắt", "Tích cờ '✨ AI Suggest' trên thanh công cụ Visual Code để bật.", "info", 2800);
    return;
  }
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  const box = $("#vscode-inline-suggest");
  const titleEl = $("#vscode-inline-title");
  const codeEl = $("#vscode-inline-code");
  if (!tab || !ta || !box || !codeEl) return;
  if (tab.readonly) {
    toast("Read-only File", `'${tab.name}' đang ở chế độ chỉ đọc.`, "warn", 2400);
    return;
  }
  if (vscodeState.docPreviewOpen) vscodeToggleDocPreview(false);

  // Cancel any in-flight inline request
  vscodeDismissAIInlineSuggest();

  const pos = ta.selectionStart || 0;
  const val = ta.value || "";
  const prefix = val.slice(Math.max(0, pos - 2600), pos);
  const suffix = val.slice(pos, Math.min(val.length, pos + 800));

  _vscodeInlineState.active = true;
  _vscodeInlineState.anchorPos = pos;
  _vscodeInlineState.text = "";
  const ctrl = new AbortController();
  _vscodeInlineState.ctrl = ctrl;
  const timer = setTimeout(() => ctrl.abort(), 22000);

  if (titleEl) titleEl.textContent = "✨ AI Inline Suggest — đang gợi ý…";
  codeEl.textContent = "⏳ Calling active AI model…";
  box.classList.remove("hidden");

  try {
    const res = await api("/api/ai/inline-complete", {
      method: "POST",
      body: JSON.stringify({
        path: tab.path || tab.name,
        lang: tab.lang || "plaintext",
        prefix,
        suffix,
      }),
      signal: ctrl.signal,
    });
    if (!_vscodeInlineState.active) return;
    const comp = String(res?.completion || "");
    if (!comp.trim()) {
      vscodeDismissAIInlineSuggest();
      toast("AI Inline Suggest", "Model không có gợi ý mới tại vị trí này.", "info", 2200);
      return;
    }
    _vscodeInlineState.text = comp;
    if (titleEl) titleEl.textContent = `✨ AI Inline Suggest (${res?.model || "AI"}) · Tab = Accept`;
    codeEl.innerHTML = vscodeHighlightCode(comp, tab.lang || "plaintext");
  } catch (err) {
    if (err?.name === "AbortError" && !_vscodeInlineState.active) return;
    vscodeDismissAIInlineSuggest();
    const msg = err?.name === "AbortError" ? "Timeout sau 20s." : (err?.message || "Inline suggest failed");
    toast("AI Inline Suggest lỗi", msg, "err", 3500);
  } finally {
    clearTimeout(timer);
    if (_vscodeInlineState.ctrl === ctrl) _vscodeInlineState.ctrl = null;
  }
}

/* ==============================================================================
   Auto-Generate Public Getter & Setter for Java / C++ Fields (Alt+Insert / Right-Click)
   ============================================================================== */
function _vscodeFieldToPropName(varName) {
  let clean = String(varName || "").trim();
  // Strip AOSP 'm' prefix (mVolume -> volume) or Google C++ trailing '_' (volume_ -> volume)
  if (/^m[A-Z]/.test(clean)) {
    clean = clean[1].toLowerCase() + clean.slice(2);
  } else if (clean.endsWith("_") && clean.length > 1) {
    clean = clean.slice(0, -1);
  } else if (clean.startsWith("_") && clean.length > 1) {
    clean = clean.slice(1);
  }
  const pascal = clean ? (clean[0].toUpperCase() + clean.slice(1)) : clean;
  return { paramName: clean || varName, pascalName: pascal || varName };
}

function vscodeExtractSelectedFields(fullText, selStart, selEnd, fallbackSymbol = "") {
  const val = String(fullText || "");
  const start = Math.max(0, Math.min(selStart || 0, val.length));
  const end = Math.max(start, Math.min(selEnd || start, val.length));
  const lineStart = val.lastIndexOf("\n", start - 1) + 1;
  const effEnd = (end > lineStart && val[end - 1] === "\n") ? end - 1 : end;
  const nextNl = val.indexOf("\n", effEnd);
  const lineEnd = nextNl === -1 ? val.length : nextNl;
  const lines = val.slice(lineStart, lineEnd).split(/\r?\n/);

  const fieldRe = /^([ \t]*)(?:(?:private|protected|public|static|final|volatile|transient|mutable|constexpr|const)\s+)*([\w:<>,\[\]\s\*&]+?)\s+([A-Za-z_]\w*)\s*(?:=[^;]+)?;\s*(?:\/\/.*)?$/;
  const badTypes = new Set(["return", "throw", "delete", "break", "continue", "package", "import", "using", "typedef", "goto"]);

  const parseLine = (ln, declLineEndOffset) => {
    const trimmed = ln.trim();
    if (!trimmed || trimmed.startsWith("//") || trimmed.startsWith("*") || trimmed.includes("(")) return null;
    const m = ln.match(fieldRe);
    if (!m) return null;
    const indent = m[1];
    const typeName = m[2].trim().replace(/\s+/g, " ");
    const varName = m[3].trim();
    const firstWord = typeName.split(/\s+/)[0];
    if (!typeName || badTypes.has(firstWord)) return null;
    const isFinal = /\b(?:final|const|constexpr)\b/.test(trimmed.split("=")[0]);
    return { indent, typeName, varName, isFinal, declLineEndOffset };
  };

  const fields = [];
  for (const ln of lines) {
    const parsed = parseLine(ln, lineEnd);
    if (parsed) fields.push(parsed);
  }
  if (fields.length > 0) return fields;

  // Fallback: user right-clicked on a field name anywhere in the file -> find its declaration in this file
  const sym = String(fallbackSymbol || "").trim();
  if (sym && /^[A-Za-z_]\w*$/.test(sym)) {
    let offset = 0;
    const allLines = val.split(/\r?\n/);
    const eolLen = val.includes("\r\n") ? 2 : 1;
    for (const ln of allLines) {
      const lnEnd = offset + ln.length;
      if (ln.includes(sym)) {
        const parsed = parseLine(ln, lnEnd);
        if (parsed && parsed.varName === sym) {
          return [parsed];
        }
      }
      offset = lnEnd + eolLen;
    }
  }
  return [];
}

function vscodeGenerateGetterSetter(selStart, selEnd, fallbackSymbol = "") {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || tab.readonly || !ta) return;
  const lang = String(tab.lang || "").toLowerCase();
  if (lang !== "java" && lang !== "cpp" && lang !== "c") {
    toast("Getter / Setter", "Tính năng này hỗ trợ cho file Java và C/C++.", "info", 2400);
    return;
  }
  const fullText = ta.value || "";
  const start = Math.max(0, Math.min(selStart ?? ta.selectionStart ?? 0, fullText.length));
  const end = Math.max(start, Math.min(selEnd ?? ta.selectionEnd ?? start, fullText.length));
  const sym = fallbackSymbol || (typeof vscodeGetWordAtOffset === "function" ? vscodeGetWordAtOffset(fullText, start) : "");
  const fields = vscodeExtractSelectedFields(fullText, start, end, sym);
  if (!fields.length) {
    toast("Getter / Setter", "Đặt con trỏ lên tên biến thành viên (vd: mName, mVolume) hoặc bôi đen dòng khai báo biến.", "info", 3200);
    return;
  }

  const eol = fullText.includes("\r\n") ? "\r\n" : "\n";
  const tabUnit = " ".repeat(vscodeState.editorCfg.tabSize || 4);
  const cppPrims = new Set(["int", "bool", "float", "double", "char", "short", "long", "size_t", "ssize_t", "int8_t", "int16_t", "int32_t", "int64_t", "uint8_t", "uint16_t", "uint32_t", "uint64_t"]);
  const blocks = [];

  for (const f of fields) {
    const ind = f.indent || tabUnit;
    const { paramName, pascalName } = _vscodeFieldToPropName(f.varName);
    const isBool = f.typeName === "boolean" || f.typeName === "bool";
    const getterName = `${isBool ? "is" : "get"}${pascalName}`;
    const setterName = `set${pascalName}`;

    if (lang === "java") {
      blocks.push(
        `${ind}public ${f.typeName} ${getterName}() {${eol}` +
        `${ind}${tabUnit}return ${f.varName};${eol}` +
        `${ind}}`
      );
      if (!f.isFinal) {
        const assignLhs = paramName === f.varName ? `this.${f.varName}` : f.varName;
        blocks.push(
          `${ind}public void ${setterName}(${f.typeName} ${paramName}) {${eol}` +
          `${ind}${tabUnit}${assignLhs} = ${paramName};${eol}` +
          `${ind}}`
        );
      }
    } else {
      // C++: const T& for objects (std::string, vector...), by-value for primitives/pointers
      const isByVal = cppPrims.has(f.typeName) || f.typeName.endsWith("*");
      const retType = isByVal ? f.typeName : `const ${f.typeName}&`;
      const argType = isByVal ? f.typeName : `const ${f.typeName}&`;
      blocks.push(
        `${ind}${retType} ${getterName}() const {${eol}` +
        `${ind}${tabUnit}return ${f.varName};${eol}` +
        `${ind}}`
      );
      if (!f.isFinal) {
        const assignLhs = paramName === f.varName ? `this->${f.varName}` : f.varName;
        blocks.push(
          `${ind}void ${setterName}(${argType} ${paramName}) {${eol}` +
          `${ind}${tabUnit}${assignLhs} = ${paramName};${eol}` +
          `${ind}}`
        );
      }
    }
  }

  // Insert right below the field's declaration line (even if user right-clicked the variable elsewhere in the file)
  const insertAt = fields[fields.length - 1].declLineEndOffset ?? fullText.length;
  const generated = `${eol}${eol}${blocks.join(`${eol}${eol}`)}`;

  ta.value = fullText.slice(0, insertAt) + generated + fullText.slice(insertAt);
  ta.selectionStart = insertAt + eol.length * 2;
  ta.selectionEnd = insertAt + generated.length;
  ta.dispatchEvent(new Event("input"));
  ta.focus();
  toast(
    "Đã tạo Getter & Setter ⚡",
    `Đã sinh ${blocks.length} hàm cho ${fields.map((x) => x.varName).join(", ")}.`,
    "ok",
    2800
  );
}

/* ==============================================================================
   IntelliJ-Style Generate Dialog (Getter/Setter, Constructor, toString, equals/hashCode)
   ============================================================================== */
const _vscodeGenState = {
  kind: "getset", // "getset" | "getter" | "setter" | "constructor" | "tostring" | "equals"
  className: "",
  lang: "java",
  fields: [],
  insertAt: 0,
};

function vscodeScanClassFields(fullText, cursorOffset) {
  const val = String(fullText || "");
  const eolLen = val.includes("\r\n") ? 2 : 1;
  const lines = val.split(/\r?\n/);
  const fieldRe = /^([ \t]*)(?:(?:private|protected|public|static|final|volatile|transient|mutable|constexpr|const)\s+)*([\w:<>,\[\]\s\*&]+?)\s+([A-Za-z_]\w*)\s*(?:=[^;]+)?;\s*(?:\/\/.*)?$/;
  const badTypes = new Set(["return", "throw", "delete", "break", "continue", "package", "import", "using", "typedef", "goto"]);
  const fields = [];
  let offset = 0;
  let depth = 0;
  let classDepth = -1;
  let className = "";

  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i];
    const lnEnd = offset + ln.length;
    const trimmed = ln.trim();
    const cm = trimmed.match(/\b(?:class|struct)\s+([A-Za-z_]\w*)/);
    const stripped = trimmed.replace(/\/\/.*$/, "").replace(/"(?:\\.|[^"\\])*"/g, '""');
    const opens = (stripped.match(/\{/g) || []).length;
    const closes = (stripped.match(/\}/g) || []).length;

    if (cm && (!className || offset <= cursorOffset)) {
      className = cm[1];
      classDepth = depth + (opens > 0 ? 1 : 0);
    }

    // Only collect member fields at class body level (not local vars inside methods)
    if (classDepth > 0 && depth === classDepth && trimmed && !trimmed.startsWith("//") && !trimmed.startsWith("*") && !trimmed.includes("(")) {
      const m = ln.match(fieldRe);
      if (m) {
        const typeName = m[2].trim().replace(/\s+/g, " ");
        const varName = m[3].trim();
        const firstWord = typeName.split(/\s+/)[0];
        const isStatic = /\bstatic\b/.test(trimmed.split("=")[0]);
        if (typeName && !badTypes.has(firstWord) && !isStatic) {
          const isFinal = /\b(?:final|const|constexpr)\b/.test(trimmed.split("=")[0]);
          fields.push({ indent: m[1], typeName, varName, isFinal, line: i + 1, declLineEndOffset: lnEnd });
        }
      }
    }
    depth = Math.max(0, depth + opens - closes);
    offset = lnEnd + eolLen;
  }
  return { className, fields };
}

function vscodeOpenGenerateModal(selStart, selEnd, fallbackSymbol = "") {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  const modal = $("#modal-vscode-generate");
  const listEl = $("#vscode-gen-fields-list");
  if (!tab || tab.readonly || !ta || !modal || !listEl) return;

  const lang = String(tab.lang || "").toLowerCase();
  if (lang !== "java" && lang !== "cpp" && lang !== "c") {
    toast("Generate Code", "Tính năng Generate (Alt+Insert) hỗ trợ cho file Java và C/C++.", "info", 2600);
    return;
  }

  const fullText = ta.value || "";
  const start = Math.max(0, Math.min(selStart ?? ta.selectionStart ?? 0, fullText.length));
  const end = Math.max(start, Math.min(selEnd ?? ta.selectionEnd ?? start, fullText.length));
  const sym = fallbackSymbol || (typeof vscodeGetWordAtOffset === "function" ? vscodeGetWordAtOffset(fullText, start) : "");

  const { className, fields } = vscodeScanClassFields(fullText, start);
  const preSelected = new Set(
    vscodeExtractSelectedFields(fullText, start, end, sym).map((f) => f.varName)
  );
  const effectiveClass = className || String(tab.name || "MyClass").replace(/\.[^.]+$/, "");

  _vscodeGenState.className = effectiveClass;
  _vscodeGenState.lang = lang;
  _vscodeGenState.fields = fields;
  const lineStart = fullText.lastIndexOf("\n", start - 1) + 1;
  const effEnd = (end > lineStart && fullText[end - 1] === "\n") ? end - 1 : end;
  const nextNl = fullText.indexOf("\n", effEnd);
  _vscodeGenState.insertAt = nextNl === -1 ? fullText.length : nextNl;

  const sub = $("#vscode-gen-subtitle");
  if (sub) sub.textContent = `${lang.toUpperCase()} · class ${effectiveClass} (${fields.length} field${fields.length !== 1 ? "s" : ""})`;

  if (!fields.length) {
    listEl.innerHTML = `<div class="meta" style="padding:8px;font-size:11.5px;">Không tìm thấy biến thành viên (non-static field) nào trong class — bạn vẫn có thể tạo Constructor rỗng / toString().</div>`;
  } else {
    listEl.innerHTML = fields.map((f, idx) => {
      const checked = preSelected.size > 0 ? preSelected.has(f.varName) : true;
      return `
        <label style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 6px;border-radius:4px;cursor:pointer;font-size:11.5px;" class="mono">
          <span style="display:inline-flex;align-items:center;gap:6px;min-width:0;">
            <input type="checkbox" data-fidx="${idx}" ${checked ? "checked" : ""}>
            <span style="color:#79c0ff;">${vscodeEscapeHtml(f.typeName)}</span>
            <b>${vscodeEscapeHtml(f.varName)}</b>
            ${f.isFinal ? '<span class="chip" style="font-size:9px;padding:0 4px;">final</span>' : ""}
          </span>
          <span class="meta" style="font-size:10px;">:${f.line}</span>
        </label>`;
    }).join("");
  }

  modal.classList.remove("hidden");
}

function vscodeBuildGeneratedCode(kind, lang, className, fields, eol, tabUnit) {
  const ind = (fields[0]?.indent) || tabUnit;
  const cppPrims = new Set(["int", "bool", "float", "double", "char", "short", "long", "size_t", "ssize_t", "int8_t", "int16_t", "int32_t", "int64_t", "uint8_t", "uint16_t", "uint32_t", "uint64_t"]);
  const blocks = [];

  if (kind === "getset" || kind === "getter" || kind === "setter") {
    for (const f of fields) {
      const { paramName, pascalName } = _vscodeFieldToPropName(f.varName);
      const isBool = f.typeName === "boolean" || f.typeName === "bool";
      const getterName = `${isBool ? "is" : "get"}${pascalName}`;
      const setterName = `set${pascalName}`;
      if (lang === "java") {
        if (kind === "getset" || kind === "getter") {
          blocks.push(`${ind}public ${f.typeName} ${getterName}() {${eol}${ind}${tabUnit}return ${f.varName};${eol}${ind}}`);
        }
        if ((kind === "getset" || kind === "setter") && !f.isFinal) {
          const lhs = paramName === f.varName ? `this.${f.varName}` : f.varName;
          blocks.push(`${ind}public void ${setterName}(${f.typeName} ${paramName}) {${eol}${ind}${tabUnit}${lhs} = ${paramName};${eol}${ind}}`);
        }
      } else {
        const isByVal = cppPrims.has(f.typeName) || f.typeName.endsWith("*");
        const retType = isByVal ? f.typeName : `const ${f.typeName}&`;
        const argType = isByVal ? f.typeName : `const ${f.typeName}&`;
        if (kind === "getset" || kind === "getter") {
          blocks.push(`${ind}${retType} ${getterName}() const {${eol}${ind}${tabUnit}return ${f.varName};${eol}${ind}}`);
        }
        if ((kind === "getset" || kind === "setter") && !f.isFinal) {
          const lhs = paramName === f.varName ? `this->${f.varName}` : f.varName;
          blocks.push(`${ind}void ${setterName}(${argType} ${paramName}) {${eol}${ind}${tabUnit}${lhs} = ${paramName};${eol}${ind}}`);
        }
      }
    }
  } else if (kind === "constructor") {
    if (lang === "java") {
      const params = fields.map((f) => `${f.typeName} ${_vscodeFieldToPropName(f.varName).paramName}`).join(", ");
      const assigns = fields.map((f) => {
        const p = _vscodeFieldToPropName(f.varName).paramName;
        const lhs = p === f.varName ? `this.${f.varName}` : f.varName;
        return `${ind}${tabUnit}${lhs} = ${p};`;
      }).join(eol);
      blocks.push(`${ind}public ${className}(${params}) {${assigns ? eol + assigns : ""}${eol}${ind}}`);
    } else {
      const params = fields.map((f) => {
        const isByVal = cppPrims.has(f.typeName) || f.typeName.endsWith("*");
        const argType = isByVal ? f.typeName : `const ${f.typeName}&`;
        return `${argType} ${_vscodeFieldToPropName(f.varName).paramName}`;
      }).join(", ");
      const inits = fields.map((f) => `${f.varName}(${_vscodeFieldToPropName(f.varName).paramName})`).join(", ");
      const initClause = inits ? `${eol}${ind}${tabUnit}: ${inits}` : "";
      blocks.push(`${ind}${className}(${params})${initClause} {}`);
    }
  } else if (kind === "tostring") {
    if (lang === "java") {
      const parts = fields.map((f, idx) => {
        const prefix = idx === 0 ? `${f.varName}=` : `, ${f.varName}=`;
        return f.typeName === "String"
          ? `"${prefix}'" + ${f.varName} + '\\''`
          : `"${prefix}" + ${f.varName}`;
      });
      const expr = parts.length
        ? `"${className}{" +${eol}${ind}${tabUnit}${tabUnit}${parts.join(` +${eol}${ind}${tabUnit}${tabUnit}`)} +${eol}${ind}${tabUnit}${tabUnit}"}"`
        : `"${className}{}"`;
      blocks.push(
        `${ind}@Override${eol}` +
        `${ind}public String toString() {${eol}` +
        `${ind}${tabUnit}return ${expr};${eol}` +
        `${ind}}`
      );
    } else {
      const streamParts = fields.map((f, idx) =>
        `${ind}${tabUnit}oss << "${idx === 0 ? "" : ", "}${f.varName}=" << ${f.varName};`
      ).join(eol);
      blocks.push(
        `${ind}std::string toString() const {${eol}` +
        `${ind}${tabUnit}std::ostringstream oss;${eol}` +
        `${ind}${tabUnit}oss << "${className}{";${eol}` +
        (streamParts ? streamParts + eol : "") +
        `${ind}${tabUnit}oss << "}";${eol}` +
        `${ind}${tabUnit}return oss.str();${eol}` +
        `${ind}}`
      );
    }
  } else if (kind === "equals") {
    if (lang === "java") {
      const cmp = fields.length
        ? fields.map((f) => `java.util.Objects.equals(${f.varName}, that.${f.varName})`).join(` &&${eol}${ind}${tabUnit}${tabUnit}`)
        : "true";
      const hashArgs = fields.map((f) => f.varName).join(", ");
      blocks.push(
        `${ind}@Override${eol}` +
        `${ind}public boolean equals(Object o) {${eol}` +
        `${ind}${tabUnit}if (this == o) return true;${eol}` +
        `${ind}${tabUnit}if (!(o instanceof ${className})) return false;${eol}` +
        `${ind}${tabUnit}${className} that = (${className}) o;${eol}` +
        `${ind}${tabUnit}return ${cmp};${eol}` +
        `${ind}}`
      );
      blocks.push(
        `${ind}@Override${eol}` +
        `${ind}public int hashCode() {${eol}` +
        `${ind}${tabUnit}return java.util.Objects.hash(${hashArgs});${eol}` +
        `${ind}}`
      );
    } else {
      const cmp = fields.length
        ? fields.map((f) => `${f.varName} == other.${f.varName}`).join(" && ")
        : "true";
      blocks.push(
        `${ind}bool operator==(const ${className}& other) const {${eol}` +
        `${ind}${tabUnit}return ${cmp};${eol}` +
        `${ind}}`
      );
      blocks.push(
        `${ind}bool operator!=(const ${className}& other) const {${eol}` +
        `${ind}${tabUnit}return !(*this == other);${eol}` +
        `${ind}}`
      );
    }
  }
  return blocks.join(`${eol}${eol}`);
}

function vscodeApplyGenerateModal() {
  const ta = $("#vscode-textarea");
  const tab = vscodeGetActiveTab();
  if (!ta || !tab || tab.readonly) return;

  const picked = [];
  document.querySelectorAll("#vscode-gen-fields-list input[type=checkbox]:checked").forEach((cb) => {
    const f = _vscodeGenState.fields[Number(cb.dataset.fidx)];
    if (f) picked.push(f);
  });

  if (!picked.length && (_vscodeGenState.kind === "getset" || _vscodeGenState.kind === "getter" || _vscodeGenState.kind === "setter")) {
    toast("Generate Code", "Hãy tích chọn ít nhất 1 biến để sinh Getter/Setter.", "warn", 2500);
    return;
  }

  const fullText = ta.value || "";
  const eol = fullText.includes("\r\n") ? "\r\n" : "\n";
  const tabUnit = " ".repeat(vscodeState.editorCfg.tabSize || 4);
  const code = vscodeBuildGeneratedCode(_vscodeGenState.kind, _vscodeGenState.lang, _vscodeGenState.className, picked, eol, tabUnit);
  if (!code) {
    toast("Generate Code", "Không có hàm nào được sinh (các biến đã chọn đều là final/const?).", "info", 2600);
    return;
  }

  const insertAt = picked.length
    ? Math.max(_vscodeGenState.insertAt, picked[picked.length - 1].declLineEndOffset || 0)
    : _vscodeGenState.insertAt;
  const clampedAt = Math.max(0, Math.min(insertAt, fullText.length));
  const generated = `${eol}${eol}${code}`;

  ta.value = fullText.slice(0, clampedAt) + generated + fullText.slice(clampedAt);
  ta.selectionStart = clampedAt + eol.length * 2;
  ta.selectionEnd = clampedAt + generated.length;
  $("#modal-vscode-generate")?.classList.add("hidden");
  ta.dispatchEvent(new Event("input"));
  ta.focus();
  toast("Đã Generate Code ⚡", `Đã chèn ${_vscodeGenState.kind} cho class ${_vscodeGenState.className}.`, "ok", 2600);
}

/* ==============================================================================
   IntelliJ Power Tools:
   1. Rename Symbol (Shift+F6)
   2. Surround With (Ctrl+Alt+T)
   3. Optimize Imports (Ctrl+Alt+O)
   4. Switch Header / Source (Alt+O)
   5. Recent Files (Ctrl+E), Bookmarks (F11 / Shift+F11), Git Blame
   ============================================================================== */
const _vscodeRenameState = {
  oldName: "",
  snippet: "",
};

function vscodeRenameSymbolInFile(explicitSym = "") {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  const modal = $("#modal-vscode-rename");
  const inp = $("#vscode-rename-input");
  if (!tab || tab.readonly || !ta || !modal || !inp) return;
  const val = ta.value || "";
  let oldName = String(explicitSym || "").trim();
  if (!oldName) {
    const sel = val.slice(ta.selectionStart || 0, ta.selectionEnd || 0).trim();
    oldName = /^[A-Za-z_]\w*$/.test(sel)
      ? sel
      : (typeof vscodeGetWordAtOffset === "function" ? vscodeGetWordAtOffset(val, ta.selectionStart || 0) : "");
  }
  if (!oldName || !/^[A-Za-z_]\w*$/.test(oldName)) {
    toast("Rename Symbol", "Đặt con trỏ lên tên class / method / biến cần đổi tên rồi nhấn Shift+F6.", "info", 2600);
    return;
  }

  const pos = ta.selectionStart || 0;
  _vscodeRenameState.oldName = oldName;
  _vscodeRenameState.snippet = val.slice(Math.max(0, pos - 1100), Math.min(val.length, pos + 1100));

  const sub = $("#vscode-rename-subtitle");
  if (sub) sub.textContent = `Đổi tên '${oldName}' trong '${tab.name}' (tự bỏ qua chuỗi & comment)`;
  inp.value = oldName;
  modal.classList.remove("hidden");
  setTimeout(() => { inp.focus(); inp.select(); }, 30);

  // If AI Suggest is enabled & AI provider is connectable, fetch smart rename candidates automatically
  const aiBox = $("#vscode-rename-ai-box");
  if (_vscodeInlineState.aiAvailable && _vscodeInlineState.enabled) {
    aiBox?.classList.remove("hidden");
    vscodeFetchAIRenameSuggestions();
  } else {
    aiBox?.classList.add("hidden");
  }
}

async function vscodeFetchAIRenameSuggestions() {
  const tab = vscodeGetActiveTab();
  const statusEl = $("#vscode-rename-ai-status");
  const chipsEl = $("#vscode-rename-ai-chips");
  if (!tab || !chipsEl || !_vscodeRenameState.oldName) return;
  if (statusEl) statusEl.textContent = "✨ AI đang phân tích ngữ cảnh & gợi ý tên…";
  chipsEl.innerHTML = `<span class="meta" style="font-size:11px;">⏳ Calling active AI model…</span>`;
  try {
    const res = await api("/api/ai/rename-suggest", {
      method: "POST",
      body: JSON.stringify({
        path: tab.path || tab.name,
        lang: tab.lang || "java",
        symbol: _vscodeRenameState.oldName,
        snippet: _vscodeRenameState.snippet,
      }),
    });
    const list = res?.suggestions || [];
    if (!list.length) {
      if (statusEl) statusEl.textContent = "✨ AI không có gợi ý tên mới.";
      chipsEl.innerHTML = "";
      return;
    }
    if (statusEl) statusEl.textContent = `✨ AI gợi ý tên (${res?.model || "AI"}) — click để chọn:`;
    chipsEl.innerHTML = list.map((s) =>
      `<button type="button" class="btn btn-xs btn-3d-subtle vscode-rename-chip mono" data-name="${vscodeEscapeHtml(s.name)}" title="${vscodeEscapeHtml(s.reason || "Click để điền tên này")}">` +
      `✨ ${vscodeEscapeHtml(s.name)}${s.reason ? ` <span class="meta" style="font-family:var(--sans);font-size:10px;">(${vscodeEscapeHtml(s.reason)})</span>` : ""}` +
      `</button>`
    ).join("");
    chipsEl.querySelectorAll(".vscode-rename-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const inp = $("#vscode-rename-input");
        if (inp) {
          inp.value = btn.dataset.name || "";
          inp.focus();
          inp.select();
        }
      });
    });
  } catch (err) {
    if (statusEl) statusEl.textContent = "✨ AI gợi ý tên thất bại";
    chipsEl.innerHTML = `<span class="meta" style="font-size:11px;color:#f85149;">✕ ${vscodeEscapeHtml(err.message)}</span>`;
  }
}

function vscodeApplyRenameSymbol() {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  const inp = $("#vscode-rename-input");
  if (!tab || tab.readonly || !ta || !inp) return;
  const oldName = _vscodeRenameState.oldName;
  const newName = (inp.value || "").trim();
  if (!newName || newName === oldName) {
    $("#modal-vscode-rename")?.classList.add("hidden");
    return;
  }
  if (!/^[A-Za-z_]\w*$/.test(newName)) {
    toast("Rename Symbol", `Tên '${newName}' không hợp lệ.`, "err", 2800);
    return;
  }
  const val = ta.value || "";
  const { masked, tokens } = vscodeMaskProtectedTokens(val, tab.lang || "java");
  const re = new RegExp(`\\b${oldName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`, "g");
  let count = 0;
  const replacedMasked = masked.replace(re, () => { count++; return newName; });
  $("#modal-vscode-rename")?.classList.add("hidden");
  if (!count) {
    toast("Rename Symbol", `Không tìm thấy '${oldName}' ngoài chuỗi/comment.`, "info", 2400);
    return;
  }
  const nextVal = vscodeRestoreProtectedTokens(replacedMasked, tokens);
  const pos = ta.selectionStart || 0;
  ta.value = nextVal;
  ta.selectionStart = ta.selectionEnd = Math.min(pos, nextVal.length);
  ta.dispatchEvent(new Event("input"));
  ta.focus();
  toast("Renamed Symbol 🏷️", `'${oldName}' → '${newName}' (${count} vị trí trong '${tab.name}').`, "ok", 3000);
}

function vscodeSurroundSelectionWith(selStart, selEnd) {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || tab.readonly || !ta) return;
  const val = ta.value || "";
  const start = Math.max(0, Math.min(selStart ?? ta.selectionStart ?? 0, val.length));
  const end = Math.max(start, Math.min(selEnd ?? ta.selectionEnd ?? start, val.length));
  const lineStart = val.lastIndexOf("\n", start - 1) + 1;
  const effEnd = (end > lineStart && val[end - 1] === "\n") ? end - 1 : end;
  const nextNl = val.indexOf("\n", effEnd);
  const lineEnd = nextNl === -1 ? val.length : nextNl;
  const block = val.slice(lineStart, lineEnd);
  const eol = val.includes("\r\n") ? "\r\n" : "\n";
  const tabUnit = " ".repeat(vscodeState.editorCfg.tabSize || 4);
  const firstLine = block.split(/\r?\n/).find((ln) => ln.trim()) || "";
  const baseInd = (firstLine.match(/^[ \t]*/) || [""])[0];
  const lang = String(tab.lang || "").toLowerCase();

  const choice = window.prompt(
    "📦 Surround With (nhập số 1–5):\n" +
    "  1. try / catch\n" +
    "  2. if (condition)\n" +
    "  3. synchronized (mLock) / std::lock_guard\n" +
    "  4. for (...)\n" +
    "  5. /* block comment */",
    "1"
  );
  if (!choice) return;
  const c = choice.trim();
  const indentedBody = block.split(/\r?\n/).map((ln) => (ln.length ? tabUnit + ln : ln)).join(eol);
  let wrapped = "";

  if (c === "1") {
    if (lang === "python") {
      wrapped = `${baseInd}try:${eol}${indentedBody}${eol}${baseInd}except Exception as exc:${eol}${baseInd}${tabUnit}raise`;
    } else if (lang === "cpp" || lang === "c") {
      wrapped = `${baseInd}try {${eol}${indentedBody}${eol}${baseInd}} catch (const std::exception& e) {${eol}${baseInd}${tabUnit}ALOGE("Exception: %s", e.what());${eol}${baseInd}}`;
    } else {
      wrapped = `${baseInd}try {${eol}${indentedBody}${eol}${baseInd}} catch (Exception e) {${eol}${baseInd}${tabUnit}Log.e(TAG, "Error", e);${eol}${baseInd}}`;
    }
  } else if (c === "2") {
    wrapped = lang === "python"
      ? `${baseInd}if condition:${eol}${indentedBody}`
      : `${baseInd}if (condition) {${eol}${indentedBody}${eol}${baseInd}}`;
  } else if (c === "3") {
    if (lang === "cpp" || lang === "c") {
      wrapped = `${baseInd}{${eol}${baseInd}${tabUnit}std::lock_guard<std::mutex> lock(mMutex);${eol}${indentedBody}${eol}${baseInd}}`;
    } else if (lang === "python") {
      wrapped = `${baseInd}with self._lock:${eol}${indentedBody}`;
    } else {
      wrapped = `${baseInd}synchronized (mLock) {${eol}${indentedBody}${eol}${baseInd}}`;
    }
  } else if (c === "4") {
    wrapped = lang === "python"
      ? `${baseInd}for item in items:${eol}${indentedBody}`
      : `${baseInd}for (int i = 0; i < count; i++) {${eol}${indentedBody}${eol}${baseInd}}`;
  } else if (c === "5") {
    wrapped = lang === "python"
      ? `${baseInd}"""${eol}${block}${eol}${baseInd}"""`
      : `${baseInd}/*${eol}${block}${eol}${baseInd}*/`;
  } else {
    return;
  }

  ta.value = val.slice(0, lineStart) + wrapped + val.slice(lineEnd);
  ta.selectionStart = lineStart;
  ta.selectionEnd = lineStart + wrapped.length;
  ta.dispatchEvent(new Event("input"));
  ta.focus();
}

function vscodeOptimizeImports() {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || tab.readonly || !ta) return;
  const lang = String(tab.lang || "").toLowerCase();
  if (lang !== "java" && lang !== "kotlin" && lang !== "python") {
    toast("Optimize Imports", "Hỗ trợ cho file Java, Kotlin và Python.", "info", 2400);
    return;
  }

  const val = ta.value || "";
  const eol = val.includes("\r\n") ? "\r\n" : "\n";
  const lines = val.split(/\r?\n/);

  if (lang === "java" || lang === "kotlin") {
    const impIndices = [];
    const imports = [];
    for (let i = 0; i < lines.length; i++) {
      const m = lines[i].match(/^\s*import\s+(static\s+)?([\w.]+(?:\.\*)?)\s*;?\s*$/);
      if (m) {
        impIndices.push(i);
        imports.push({ raw: lines[i].trim(), isStatic: Boolean(m[1]), target: m[2] });
      }
    }
    if (!imports.length) {
      toast("Optimize Imports", "Không có dòng import nào trong file.", "info", 2200);
      return;
    }
    const impSet = new Set(impIndices);
    const bodyText = lines.filter((_, i) => !impSet.has(i)).join("\n");
    const keptMap = new Map();
    let removed = 0;
    for (const imp of imports) {
      if (keptMap.has(imp.raw)) { removed++; continue; }
      if (imp.target.endsWith(".*")) {
        keptMap.set(imp.raw, imp);
        continue;
      }
      const sym = imp.target.split(".").pop() || "";
      const used = sym && new RegExp(`\\b${sym.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`).test(bodyText);
      if (used) keptMap.set(imp.raw, imp);
      else removed++;
    }
    const kept = Array.from(keptMap.values());
    const statics = kept.filter((x) => x.isStatic).sort((a, b) => a.target.localeCompare(b.target));
    const normals = kept.filter((x) => !x.isStatic).sort((a, b) => a.target.localeCompare(b.target));
    const sortedLines = [
      ...statics.map((x) => x.raw),
      ...(statics.length && normals.length ? [""] : []),
      ...normals.map((x) => x.raw),
    ];

    const firstIdx = impIndices[0];
    const lastIdx = impIndices[impIndices.length - 1];
    const nextLines = [...lines.slice(0, firstIdx), ...sortedLines, ...lines.slice(lastIdx + 1)];
    const nextVal = nextLines.join(eol);
    if (nextVal === val) {
      toast("Optimize Imports ✓", "Các dòng import đã gọn và sạch sẵn.", "info", 2200);
      return;
    }
    ta.value = nextVal;
    ta.dispatchEvent(new Event("input"));
    toast("Optimize Imports 🧹", `Đã xóa ${removed} import thừa & sắp xếp ${kept.length} import.`, "ok", 3000);
    return;
  }

  // Python: remove unused single-symbol `import X` / `from A import B` and sort top-level import block
  const impIndices = [];
  for (let i = 0; i < lines.length; i++) {
    if (/^(?:import|from)\s+/.test(lines[i])) impIndices.push(i);
    else if (impIndices.length && lines[i].trim() && !lines[i].trim().startsWith("#")) break;
  }
  if (!impIndices.length) {
    toast("Optimize Imports", "Không tìm thấy khối import ở đầu file Python.", "info", 2200);
    return;
  }
  const impSet = new Set(impIndices);
  const bodyText = lines.filter((_, i) => !impSet.has(i)).join("\n");
  const seen = new Set();
  const kept = [];
  let removed = 0;
  for (const idx of impIndices) {
    const raw = lines[idx].trim();
    if (seen.has(raw)) { removed++; continue; }
    const mImp = raw.match(/^import\s+([\w.]+)(?:\s+as\s+(\w+))?$/);
    const mFrom = raw.match(/^from\s+[\w.]+\s+import\s+(\w+)(?:\s+as\s+(\w+))?$/);
    let checkSym = "";
    if (mImp) checkSym = mImp[2] || mImp[1].split(".")[0];
    else if (mFrom) checkSym = mFrom[2] || mFrom[1];
    if (checkSym && !new RegExp(`\\b${checkSym}\\b`).test(bodyText)) {
      removed++;
      continue;
    }
    seen.add(raw);
    kept.push(raw);
  }
  kept.sort((a, b) => a.localeCompare(b));
  const nextLines = [...lines.slice(0, impIndices[0]), ...kept, ...lines.slice(impIndices[impIndices.length - 1] + 1)];
  const nextVal = nextLines.join(eol);
  if (nextVal === val) {
    toast("Optimize Imports ✓", "Các dòng import đã gọn và sạch sẵn.", "info", 2200);
    return;
  }
  ta.value = nextVal;
  ta.dispatchEvent(new Event("input"));
  toast("Optimize Imports 🧹", `Đã xóa ${removed} import thừa & sắp xếp ${kept.length} import.`, "ok", 3000);
}

async function vscodeSwitchHeaderSource() {
  const tab = vscodeGetActiveTab();
  if (!tab) return;
  try {
    const qs = new URLSearchParams({ root: tab.root, path: tab.path });
    const res = await api(`/api/code/switch-header?${qs.toString()}`);
    if (res?.ok && res.path) {
      await vscodeOpenFile(tab.root, res.path);
      toast("🔄 Switch Header/Source", res.path, "ok", 2000);
    }
  } catch (err) {
    toast("Switch Header/Source", err.message, "warn", 3000);
  }
}

async function vscodeShowGitBlame() {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || !ta) return;
  const pos = ta.selectionStart || 0;
  const line = (ta.value.slice(0, pos).match(/\n/g) || []).length + 1;
  try {
    const qs = new URLSearchParams({ root: tab.root, path: tab.path, line: String(line), radius: "8" });
    const data = await api(`/api/code/git-blame?${qs.toString()}`);
    const entries = data.entries || [];
    if (!entries.length) {
      toast("Git Blame", "Không có thông tin git blame cho file này.", "info", 2600);
      return;
    }
    const picker = $("#vscode-def-picker");
    const titleEl = $("#vscode-def-picker-title");
    const listEl = $("#vscode-def-picker-list");
    if (!picker || !listEl) return;
    if (titleEl) titleEl.textContent = `📌 Git Blame — ${tab.name}:${line}`;
    listEl.innerHTML = entries.map((e) => `
      <div class="vscode-def-item" data-line="${e.line}" style="${e.is_focus ? "background:rgba(88,166,255,0.18);border-left:3px solid var(--accent);" : ""}">
        <div class="vscode-def-item-loc">
          <b>Ln ${e.line}</b> · <span style="color:#79c0ff;">${vscodeEscapeHtml(e.author)}</span>
          <span class="meta">(${vscodeEscapeHtml(e.date)} · ${vscodeEscapeHtml(e.sha)})</span>
          — <span>${vscodeEscapeHtml(e.summary)}</span>
        </div>
        <div class="vscode-def-item-sig mono">${vscodeEscapeHtml(e.code)}</div>
      </div>
    `).join("");
    listEl.querySelectorAll(".vscode-def-item").forEach((el) => {
      el.addEventListener("click", async () => {
        const ln = Number(el.dataset.line) || 1;
        picker.classList.add("hidden");
        await vscodeJumpToLocation(tab.root, tab.path, ln, 1, true);
      });
    });
    picker.classList.remove("hidden");
  } catch (err) {
    toast("Git Blame lỗi", err.message, "err", 3500);
  }
}

const VSCODE_RECENT_KEY = "telua_vscode_recent_files";
const VSCODE_BOOKMARKS_KEY = "telua_vscode_bookmarks";

function vscodeLoadRecentFiles() {
  try {
    const arr = JSON.parse(localStorage.getItem(VSCODE_RECENT_KEY) || "[]");
    return Array.isArray(arr) ? arr : [];
  } catch { return []; }
}

function vscodeRecordRecentFile(tab) {
  if (!tab || !tab.path) return;
  try {
    const list = vscodeLoadRecentFiles().filter((r) => !(r.root === tab.root && r.path === tab.path));
    list.unshift({ root: tab.root, path: tab.path, name: tab.name });
    localStorage.setItem(VSCODE_RECENT_KEY, JSON.stringify(list.slice(0, 25)));
  } catch { /* ignore */ }
}

function vscodeLoadBookmarks() {
  try {
    const arr = JSON.parse(localStorage.getItem(VSCODE_BOOKMARKS_KEY) || "[]");
    return Array.isArray(arr) ? arr : [];
  } catch { return []; }
}

function vscodeToggleBookmarkAtCursor() {
  const tab = vscodeGetActiveTab();
  const ta = $("#vscode-textarea");
  if (!tab || !ta) return;
  const val = ta.value || "";
  const pos = ta.selectionStart || 0;
  const line = (val.slice(0, pos).match(/\n/g) || []).length + 1;
  const lines = val.split(/\r?\n/);
  const preview = (lines[line - 1] || "").trim().slice(0, 100) || `Line ${line}`;
  const list = vscodeLoadBookmarks();
  const idx = list.findIndex((b) => b.root === tab.root && b.path === tab.path && b.line === line);
  if (idx >= 0) {
    list.splice(idx, 1);
    toast("Bookmark Removed 🔖", `Đã bỏ ghim ${tab.name}:${line}`, "info", 2000);
  } else {
    list.unshift({ root: tab.root, path: tab.path, name: tab.name, line, preview });
    toast("Bookmark Added 🔖", `Đã ghim ${tab.name}:${line} (Shift+F11 để xem danh sách)`, "ok", 2400);
  }
  try { localStorage.setItem(VSCODE_BOOKMARKS_KEY, JSON.stringify(list.slice(0, 50))); } catch { /* ignore */ }
}
