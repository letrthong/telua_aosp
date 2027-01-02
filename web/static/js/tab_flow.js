/* ==============================================================================
 * Copyright (C) 2026 Thong Le <letrthong@gmail.com>
 * Author & Maintainer: Thong Le <letrthong@gmail.com>
 *
 * Contribution History:
 *   - 2026-12: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
 *   - 2026-12: Antigravity AI - Google DeepMind (Spec-Kit++ Engine Implementation)
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 * ============================================================================== */
/* ==============================================================================
   Telua Web - Flow · Spec-Kit (Real Spec-Driven Development Engine)
   7-Stage SDD Pipeline integrated with:
     - IBM RTC / Gerrit / Tasks / Custom requirements
     - AI Agent (speckit_read_context / speckit_write_artifact / speckit_check_task)
     - Visual Code (1-click jump to referenced source files)
     - Telua Docs (zero-token deterministic Markdown -> Sphinx .rst export)
     - Real AOSP Build / Deploy / Unit Test runner (tel b / tel b -n / tel t)
   ============================================================================== */
"use strict";

const FLOW_ACTIVE_SLUG_KEY = "telua_flow_active_slug";
const FLOW_MAX_RETRIES = 3;

const FLOW_STAGES = [
  { id: "constitution", step: 1, icon: "📜", title: "Constitution", subtitle: "constitution.md", artifact: "constitution" },
  { id: "specify",      step: 2, icon: "📋", title: "Specify",      subtitle: "spec.md + Clarify", artifact: "spec" },
  { id: "plan",         step: 3, icon: "📐", title: "Plan",         subtitle: "plan.md + Mermaid", artifact: "plan" },
  { id: "tasks",        step: 4, icon: "☑️", title: "Tasks",        subtitle: "tasks.md Checklist", artifact: "tasks" },
  { id: "implement",    step: 5, icon: "💻", title: "Implement",    subtitle: "AI + Visual Code",  artifact: "tasks" },
  { id: "verify",       step: 6, icon: "🔨", title: "Build & Verify", subtitle: "tel b / tel t",   artifact: "verify" },
  { id: "report",       step: 7, icon: "📝", title: "Review & Docs", subtitle: "Sphinx .rst / RTC", artifact: "verify" },
];

let _flowInitialized = false;
let _flowFeatures = [];
let _flowCurrent = null; // { meta, artifacts }
let _flowConstitution = "";
let _flowSelectedStage = "specify";
let _flowViewMode = "edit"; // "edit" | "preview"
let _flowNewSource = "rtc";
let _flowRunningCmd = false;
let _flowLastVerifyError = "";
let _flowRetryBySlug = {};
let _flowDirty = false;
let _flowPreviewRenderSeq = 0;

function flowHasUnsavedChanges() {
  return Boolean(_flowDirty);
}

function _confirmDiscardFlowDirty(actionLabel = "switch") {
  if (!_flowDirty) return true;
  const ok = window.confirm(`You have unsaved changes in Flow editor. Discard them and ${actionLabel}?`);
  if (ok) _flowDirty = false;
  return ok;
}
let _flowBrowserStatus = "active";
let _flowBrowserProject = "";
let _flowBrowserQuery = "";
let _flowBrowserSearchTimer = null;
let _flowCounts = { total: 0, active: 0, pinned: 0, outdated: 0, failed: 0, done: 0, archived: 0 };
let _flowProjects = [];

function initFlowTab() {
  if (_flowInitialized) {
    loadFlowFeatures(true);
    return;
  }
  _flowInitialized = true;

  $("#flow-feature-select")?.addEventListener("change", (e) => {
    const slug = e.target.value;
    if (!slug) return;
    if (!_confirmDiscardFlowDirty("switch feature")) {
      e.target.value = _flowCurrent?.meta?.slug || "";
      return;
    }
    loadFlowFeatureDetail(slug);
  });
  $("#btn-flow-new-feature")?.addEventListener("click", openFlowNewFeatureModal);
  $("#btn-flow-browse")?.addEventListener("click", openFlowBrowserModal);
  $("#btn-flow-browser-close")?.addEventListener("click", () => $("#modal-flow-browser")?.classList.add("hidden"));
  $("#btn-flow-browser-new")?.addEventListener("click", () => {
    $("#modal-flow-browser")?.classList.add("hidden");
    openFlowNewFeatureModal();
  });
  $("#flow-browser-search")?.addEventListener("input", (e) => {
    _flowBrowserQuery = e.target.value || "";
    if (_flowBrowserSearchTimer) clearTimeout(_flowBrowserSearchTimer);
    _flowBrowserSearchTimer = setTimeout(loadFlowBrowserList, 180);
  });
  $("#flow-browser-project")?.addEventListener("change", (e) => {
    _flowBrowserProject = e.target.value || "";
    loadFlowBrowserList();
  });
  $("#flow-browser-status-bar")?.addEventListener("click", (e) => {
    const btn = e.target.closest(".src-btn");
    if (!btn) return;
    _flowBrowserStatus = btn.dataset.st ?? "";
    document.querySelectorAll("#flow-browser-status-bar .src-btn").forEach(b => {
      b.classList.toggle("active", (b.dataset.st ?? "") === _flowBrowserStatus);
    });
    loadFlowBrowserList();
  });
  $("#btn-flow-constitution")?.addEventListener("click", openFlowConstitutionModal);
  $("#btn-flow-templates")?.addEventListener("click", () => openFlowTemplatesModal("plan"));
  $("#btn-flow-export-rst")?.addEventListener("click", exportFlowFeatureToDocs);
  $("#btn-flow-config")?.addEventListener("click", openFlowConfigModal);
  $("#btn-flow-guide")?.addEventListener("click", () => $("#modal-flow-guide")?.classList.remove("hidden"));
  $("#btn-flow-guide-close")?.addEventListener("click", () => $("#modal-flow-guide")?.classList.add("hidden"));
  $("#btn-flow-delete-feature")?.addEventListener("click", deleteCurrentFlowFeature);
  $("#btn-flow-refresh")?.addEventListener("click", () => {
    if (!_confirmDiscardFlowDirty("refresh")) return;
    loadFlowFeatures(true);
  });

  $("#btn-flow-view-edit")?.addEventListener("click", () => setFlowViewMode("edit"));
  $("#btn-flow-view-preview")?.addEventListener("click", () => setFlowViewMode("preview"));
  $("#btn-flow-full-view")?.addEventListener("click", openFlowFullViewWindow);
  $("#btn-flow-save-artifact")?.addEventListener("click", () => saveCurrentFlowArtifact(false));
  $("#btn-flow-reopen")?.addEventListener("click", reopenFlowFinalStage);
  $("#btn-flow-reject-prev")?.addEventListener("click", rejectAndReturnPrevFlowStage);
  $("#btn-flow-approve-next")?.addEventListener("click", approveAndAdvanceFlowStage);
  $("#btn-flow-replan-ai")?.addEventListener("click", () => sendFlowStagePromptToAI("replan"));

  $("#flow-artifact-editor")?.addEventListener("input", () => {
    if (!_flowDirty) _flowDirty = true;
  });
  $("#flow-artifact-editor")?.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      saveCurrentFlowArtifact(false);
    }
  });

  // Real Build / Deploy / Test buttons (Stage 06)
  $("#btn-flow-run-build")?.addEventListener("click", () => runFlowVerifyCmd("build"));
  $("#btn-flow-run-deploy")?.addEventListener("click", () => runFlowVerifyCmd("deploy"));
  $("#btn-flow-run-test")?.addEventListener("click", () => runFlowVerifyCmd("test"));
  $("#btn-flow-run-stop")?.addEventListener("click", stopFlowVerifyCmd);
  $("#btn-flow-autofix-ai")?.addEventListener("click", sendFlowVerifyErrorToAI);

  // Quick custom AI instruction
  $("#btn-flow-send-ai-note")?.addEventListener("click", sendFlowCustomNoteToAI);
  $("#flow-ai-note")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      sendFlowCustomNoteToAI();
    }
  });

  // New Feature modal
  $("#btn-flow-new-close")?.addEventListener("click", () => $("#modal-flow-new-feature")?.classList.add("hidden"));
  $("#btn-flow-new-cancel")?.addEventListener("click", () => $("#modal-flow-new-feature")?.classList.add("hidden"));
  $("#btn-flow-new-create")?.addEventListener("click", submitFlowNewFeature);
  $("#flow-new-source-tabs")?.addEventListener("click", (e) => {
    const btn = e.target.closest(".src-btn");
    if (!btn) return;
    _setFlowNewSourceTab(btn.dataset.src || "rtc");
  });

  // Constitution modal
  $("#btn-flow-const-close")?.addEventListener("click", () => $("#modal-flow-constitution")?.classList.add("hidden"));
  $("#btn-flow-const-save")?.addEventListener("click", saveFlowConstitutionFromModal);

  // Templates modal
  $("#btn-flow-tpl-close")?.addEventListener("click", () => $("#modal-flow-templates")?.classList.add("hidden"));
  $("#btn-flow-tpl-save")?.addEventListener("click", saveFlowTemplateFromModal);
  $("#btn-flow-tpl-reset")?.addEventListener("click", resetFlowTemplateFromModal);
  $("#flow-tpl-tabs")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-tpl-stage]");
    if (!btn) return;
    _selectFlowTemplateStage(btn.dataset.tplStage || "plan");
  });

  // Config modal
  $("#btn-flow-cfg-close")?.addEventListener("click", () => $("#modal-flow-config")?.classList.add("hidden"));
  $("#btn-flow-cfg-save")?.addEventListener("click", saveFlowConfigFromModal);
  $("#btn-flow-sync-upstream")?.addEventListener("click", syncFlowUpstreamSpecKit);

  loadFlowFeatures(true);
}

function _setFlowBadge(text, cls = "") {
  const b = $("#flow-status-badge");
  if (!b) return;
  b.textContent = text;
  b.className = cls ? `run-badge ${cls}` : "run-badge";
}

function _setFlowNewSourceTab(src) {
  _flowNewSource = src;
  document.querySelectorAll("#flow-new-source-tabs .src-btn").forEach(b => {
    b.classList.toggle("active", b.dataset.src === src);
  });
  $("#flow-new-pane-rtc")?.classList.toggle("hidden", src !== "rtc");
  $("#flow-new-pane-task")?.classList.toggle("hidden", src !== "task");
  $("#flow-new-pane-gerrit")?.classList.toggle("hidden", src !== "gerrit");
}

async function loadFlowFeatures(keepSelection = true) {
  try {
    const [res, constRes] = await Promise.all([
      api("/api/flow/features"),
      api("/api/flow/constitution"),
    ]);
    _flowFeatures = Array.isArray(res.features) ? res.features : [];
    _flowCounts = res.counts || { total: _flowFeatures.length, active: _flowFeatures.length };
    _flowProjects = Array.isArray(res.projects) ? res.projects : [];
    if ($("#flow-total-count")) $("#flow-total-count").textContent = String(_flowCounts.total ?? _flowFeatures.length);
    _flowConstitution = String(constRes?.content || "");
    renderFlowFeatureSelect();

    let targetSlug = "";
    if (keepSelection && _flowCurrent?.meta?.slug && _flowFeatures.some(f => f.slug === _flowCurrent.meta.slug)) {
      targetSlug = _flowCurrent.meta.slug;
    } else {
      let cached = "";
      try { cached = localStorage.getItem(FLOW_ACTIVE_SLUG_KEY) || ""; } catch { /* ignore */ }
      if (cached && _flowFeatures.some(f => f.slug === cached)) targetSlug = cached;
      else if (res.active_slug && _flowFeatures.some(f => f.slug === res.active_slug)) targetSlug = res.active_slug;
      else if (_flowFeatures.length) targetSlug = _flowFeatures[0].slug;
    }

    if (targetSlug) {
      await loadFlowFeatureDetail(targetSlug);
    } else {
      _flowCurrent = null;
      renderFlowWorkspace();
    }
  } catch (err) {
    toast("Flow Load Error", err.message, "err", 3500);
  }
}

function renderFlowFeatureSelect() {
  const sel = $("#flow-feature-select");
  if (!sel) return;
  const curSlug = _flowCurrent?.meta?.slug || "";
  // Keep dropdown focused on Active features (plus currently selected even if archived)
  const shown = _flowFeatures.filter(f => !f.archived || f.slug === curSlug);
  if (!shown.length) {
    sel.innerHTML = `<option value="">— No active feature (click 📂 All or ➕ New Feature) —</option>`;
    return;
  }
  sel.innerHTML = shown.map(f => {
    const pin = f.pinned ? "⭐ " : "";
    const arch = f.archived ? "[Archived] " : "";
    const prog = f.tasks_total ? ` [${f.tasks_done}/${f.tasks_total}]` : "";
    const out = (f.outdated?.plan || f.outdated?.tasks) ? " ⚠" : "";
    return `<option value="${esc(f.slug)}" ${f.slug === curSlug ? "selected" : ""}>${pin}${arch}${esc(f.title || f.slug)}${prog}${out}</option>`;
  }).join("");
}

async function loadFlowFeatureDetail(slug) {
  if (!slug) return;
  try {
    const res = await api(`/api/flow/features/${encodeURIComponent(slug)}`);
    _flowCurrent = res.feature || null;
    _flowDirty = false;
    try { localStorage.setItem(FLOW_ACTIVE_SLUG_KEY, slug); } catch { /* ignore */ }
    renderFlowFeatureSelect();
    renderFlowWorkspace();
  } catch (err) {
    toast("Feature Load Failed", err.message, "err", 3500);
  }
}

function _getStageState(stageId) {
  if (stageId === "constitution") {
    const featState = _flowCurrent?.meta?.stage_states?.constitution;
    if (featState) return featState;
    return _flowConstitution.trim() ? "approved" : "idle";
  }
  if (!_flowCurrent?.meta) return "idle";
  const states = _flowCurrent.meta.stage_states || {};
  const outdated = _flowCurrent.meta.outdated || {};
  if ((stageId === "plan" && outdated.plan) || (stageId === "tasks" && outdated.tasks)) {
    return "outdated";
  }
  return states[stageId] || "idle";
}

function _isStageApprovedOrDone(stageId) {
  const st = _getStageState(stageId);
  return st === "approved" || st === "done";
}

function _getBlockingStageBefore(stageId) {
  const idx = FLOW_STAGES.findIndex(s => s.id === stageId);
  if (idx <= 0) return null;
  for (let i = 0; i < idx; i++) {
    if (!_isStageApprovedOrDone(FLOW_STAGES[i].id)) {
      return FLOW_STAGES[i];
    }
  }
  return null;
}

function _ensureUnlockedSelectedStage() {
  const blocker = _getBlockingStageBefore(_flowSelectedStage);
  if (blocker) {
    _flowSelectedStage = blocker.id;
  }
}

function renderFlowStepper() {
  const canvas = $("#flow-canvas");
  if (!canvas) return;
  const pillMap = {
    idle: `<span class="flow-pill idle">Idle</span>`,
    draft: `<span class="flow-pill draft">Draft</span>`,
    approved: `<span class="flow-pill approved">✓ Approved</span>`,
    outdated: `<span class="flow-pill outdated">⚠ Outdated</span>`,
    running: `<span class="flow-pill running">⏳ Running</span>`,
    done: `<span class="flow-pill done">✓ Done</span>`,
    failed: `<span class="flow-pill error">✗ Failed</span>`,
  };

  _ensureUnlockedSelectedStage();
  const verifyFailed = _getStageState("verify") === "failed";
  canvas.innerHTML = FLOW_STAGES.map((st, idx) => {
    const state = _getStageState(st.id);
    const blocker = _getBlockingStageBefore(st.id);
    const isLocked = Boolean(blocker);
    const visualClass = state === "failed" ? "error" : (state === "approved" || state === "done" ? "done" : state);
    const selected = st.id === _flowSelectedStage;
    const arrow = idx < FLOW_STAGES.length - 1
      ? `<div class="flow-arrow ${state === "done" || state === "approved" ? "done" : ""}" aria-hidden="true">→</div>`
      : "";
    const artFile = st.artifact ? `${st.artifact}.md` : "";
    const statusIndicator = isLocked
      ? `<span style="font-size:10px;line-height:1;" aria-hidden="true">🔒</span>`
      : `<span class="flow-status-dot state-${visualClass}" aria-hidden="true"></span>`;
    const lockNote = isLocked
      ? `<div style="margin-top:4px;color:#e3b341;font-size:10px;font-weight:600;">🔒 Locked — Approve Step 0${blocker.step} (${esc(blocker.title)}) first</div>`
      : "";
    return `
      <div class="flow-node state-${visualClass} ${selected ? "selected" : ""} ${isLocked ? "locked" : ""}" data-stage-id="${st.id}" tabindex="0" role="button" aria-disabled="${isLocked ? "true" : "false"}">
        <span class="flow-step-num">0${st.step}</span>
        <span style="font-size:13px;line-height:1;">${st.icon}</span>
        <span class="flow-node-title" style="font-size:11.5px;margin:0;">${esc(st.title)}</span>
        ${statusIndicator}
        <div class="flow-node-tip" role="tooltip">
          <div class="flow-node-tip-head">
            <span>Step 0${st.step} · ${esc(st.title)}</span>
            ${pillMap[state] || pillMap.idle}
          </div>
          <div class="flow-node-tip-sub">${esc(st.subtitle)}${artFile ? ` · <code>${esc(artFile)}</code>` : ""}</div>
          ${lockNote}
        </div>
      </div>
      ${arrow}
    `;
  }).join("");

  $("#flow-retry-loop")?.classList.toggle("active", verifyFailed);

  // Update slim progress bar underneath the stage buttons
  const totalStages = FLOW_STAGES.length;
  let doneStages = 0;
  let hasOutdated = false;
  for (const st of FLOW_STAGES) {
    const s = _getStageState(st.id);
    if (s === "approved" || s === "done") doneStages += 1;
    if (s === "outdated") hasOutdated = true;
  }
  const pct = totalStages ? Math.round((doneStages / totalStages) * 100) : 0;
  const pFill = $("#flow-progress-fill");
  const pLbl = $("#flow-progress-label");
  if (pFill) {
    pFill.style.width = `${pct}%`;
    pFill.classList.toggle("has-error", verifyFailed);
    pFill.classList.toggle("has-outdated", !verifyFailed && hasOutdated);
  }
  if (pLbl) pLbl.textContent = `${doneStages}/${totalStages} · ${pct}%`;

  canvas.querySelectorAll(".flow-node").forEach(node => {
    node.addEventListener("click", () => {
      const targetId = node.dataset.stageId || "specify";
      const blocker = _getBlockingStageBefore(targetId);
      if (blocker) {
        const targetStage = FLOW_STAGES.find(s => s.id === targetId);
        toast(
          "Stage Locked 🔒",
          `Cannot jump to Step 0${targetStage?.step || "?"} (${targetStage?.title || targetId}). Please approve Step 0${blocker.step} (${blocker.title}) first.`,
          "warn",
          3500
        );
        return;
      }
      if (targetId !== _flowSelectedStage && !_confirmDiscardFlowDirty("switch stage")) {
        return;
      }
      _flowSelectedStage = targetId;
      _flowDirty = false;
      if (_flowCurrent?.meta?.slug) {
        api("/api/flow/active-context", {
          method: "POST",
          body: JSON.stringify({ slug: _flowCurrent.meta.slug, stage: _flowSelectedStage }),
        }).catch(() => {});
      }
      renderFlowWorkspace();
    });
  });
}

function setFlowViewMode(mode) {
  _flowViewMode = mode === "preview" ? "preview" : "edit";
  $("#btn-flow-view-edit")?.classList.toggle("active", _flowViewMode === "edit");
  $("#btn-flow-view-preview")?.classList.toggle("active", _flowViewMode === "preview");
  $("#flow-artifact-editor")?.classList.toggle("hidden", _flowViewMode === "preview");
  $("#flow-artifact-preview")?.classList.toggle("hidden", _flowViewMode !== "preview");
  if (_flowViewMode === "preview") renderFlowArtifactPreview();
}

function _getActiveArtifactKey() {
  const st = FLOW_STAGES.find(s => s.id === _flowSelectedStage) || FLOW_STAGES[1];
  return st.artifact;
}

function _getActiveArtifactContent() {
  const key = _getActiveArtifactKey();
  if (key === "constitution") return _flowConstitution || "";
  if (!_flowCurrent?.artifacts) return "";
  return String(_flowCurrent.artifacts[key] || "");
}

function _extractReferencedFilePaths(text) {
  const found = [];
  const seen = new Set();
  const re = /`([a-zA-Z0-9_./-]+\.(?:java|kt|cpp|cc|c|h|hpp|py|js|ts|xml|aidl|bp|mk|rst|md|json|sh))`/g;
  let m;
  while ((m = re.exec(String(text || ""))) !== null) {
    const p = m[1].replace(/^\/+/, "");
    if (!seen.has(p) && p.includes("/")) {
      seen.add(p);
      found.push(p);
    }
  }
  return found.slice(0, 16);
}

function _openFileInVisualCode(relPath) {
  if (!relPath) return;
  if (typeof switchTab === "function") switchTab("vscode");
  setTimeout(() => {
    if (typeof vscodeOpenFile === "function") {
      vscodeOpenFile("project", relPath);
    } else {
      toast("Visual Code", `Switch to Visual Code and open: ${relPath}`, "info", 3000);
    }
  }, 120);
}

function _flowMarkdownToHtml(raw, opts = {}) {
  const interactiveTasks = Boolean(opts.interactiveTasks);
  const clickableFiles = Boolean(opts.clickableFiles);
  const fullViewMermaid = Boolean(opts.fullViewMermaid);
  const lines = String(raw || "").split(/\r?\n/);
  let html = "";
  let inCode = false;
  let codeLang = "";
  let codeBuf = [];
  let taskIdx = 0;
  let nextBadgeShown = false;
  const mermaidJobs = [];

  const fmtInline = (s) => {
    let out = esc(s);
    out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, `<a href="$2" target="_blank" rel="noopener">$1 ↗</a>`);
    out = out.replace(/`([^`]+)`/g, (_, code) => {
      if (clickableFiles && /\.(java|kt|cpp|cc|c|h|hpp|py|js|ts|xml|aidl|bp|mk|rst|md|json|sh)$/.test(code) && code.includes("/")) {
        return `<code class="mono flow-jump-file" data-file="${code}" style="cursor:pointer;color:var(--accent);text-decoration:underline;" title="Open in Visual Code">${code}</code>`;
      }
      return `<code class="mono">${code}</code>`;
    });
    out = out.replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
    out = out.replace(/(?<!\*)\*([^*\n]+)\*(?!\*)/g, "<i>$1</i>");
    return out;
  };

  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i];
    const tr = ln.trim();
    if (tr.startsWith("```")) {
      if (!inCode) {
        inCode = true;
        codeLang = tr.slice(3).trim();
        codeBuf = [];
      } else {
        inCode = false;
        if (codeLang.toLowerCase() === "mermaid") {
          const mmdSrc = codeBuf.join("\n").trim();
          const idx = mermaidJobs.length;
          mermaidJobs.push(mmdSrc);
          if (fullViewMermaid) {
            html += `<div class="mermaid-block flow-mmd-white" data-mmd-slot="${idx}" style="margin:12px 0;padding:14px 16px;background:#ffffff;color:#111827;border:1px solid #d0d7de;border-radius:8px;overflow-x:auto;"><div class="mermaid-diagram-wrap"></div></div>`;
          } else {
            html += `<div class="mermaid-block flow-mmd-white" style="margin:10px 0;padding:12px 14px;background:#ffffff;color:#111827;border:1px solid #d0d7de;border-radius:8px;overflow-x:auto;"><div class="mermaid">${esc(mmdSrc)}</div></div>`;
          }
        } else {
          html += `<pre class="mono"><code class="lang-${esc(codeLang)}">${esc(codeBuf.join("\n"))}</code></pre>`;
        }
      }
      continue;
    }
    if (inCode) {
      codeBuf.push(ln);
      continue;
    }
    if (/^-{3,}$/.test(tr)) {
      html += `<hr style="border:none;border-top:1px solid var(--border);margin:10px 0;">`;
      continue;
    }
    // Markdown tables (| a | b |)
    if (tr.startsWith("|") && tr.includes("|", 1) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      const headers = tr.replace(/^\|/, "").replace(/\|$/, "").split("|").map(c => c.trim());
      i += 1; // skip separator
      const rows = [];
      while (i + 1 < lines.length && lines[i + 1].trim().startsWith("|")) {
        i += 1;
        const cols = lines[i].trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(c => c.trim());
        while (cols.length < headers.length) cols.push("");
        rows.push(cols.slice(0, headers.length));
      }
      html += `<div style="overflow-x:auto;margin:8px 0;"><table style="width:100%;border-collapse:collapse;font-size:12px;"><thead><tr>` +
        headers.map(h => `<th style="text-align:left;padding:6px 8px;border:1px solid var(--border);background:rgba(128,128,128,0.12);">${fmtInline(h)}</th>`).join("") +
        `</tr></thead><tbody>` +
        rows.map(r => `<tr>` + r.map(c => `<td style="padding:5px 8px;border:1px solid var(--border);vertical-align:top;">${fmtInline(c)}</td>`).join("") + `</tr>`).join("") +
        `</tbody></table></div>`;
      continue;
    }
    const mChk = ln.match(/^\s*[-*]\s+\[([ xX])\]\s+(.*)$/);
    if (mChk) {
      const checked = mChk[1].toLowerCase() === "x";
      if (interactiveTasks) {
        const idx = taskIdx++;
        const isNextActive = !checked && !nextBadgeShown;
        if (isNextActive) nextBadgeShown = true;
        const nextBadge = isNextActive
          ? `<span class="chip flow-next-task-badge" style="font-size:10px;padding:1px 6px;background:rgba(88,166,255,0.2);color:#58a6ff;border-color:rgba(88,166,255,0.5);font-weight:600;margin-left:4px;">▶ Doing / Next</span>`
          : "";
        const rowStyle = isNextActive
          ? `background:rgba(88,166,255,0.08);border-left:3px solid #58a6ff;padding-left:8px;`
          : "";
        html += `<label class="flow-task-check-row" style="${rowStyle}"><input type="checkbox" class="flow-task-cb" data-idx="${idx}" ${checked ? "checked" : ""}><span style="${checked ? "text-decoration:line-through;opacity:0.7;" : ""}">${fmtInline(mChk[2])}${nextBadge}</span></label>`;
      } else if (fullViewMermaid) {
        html += `<div style="padding:3px 0;">${checked ? "✅" : "☐"} <span style="${checked ? "text-decoration:line-through;opacity:0.75;" : ""}">${fmtInline(mChk[2])}</span></div>`;
      } else {
        html += `<div style="padding-left:14px;">• ${fmtInline(mChk[2])}</div>`;
      }
      continue;
    }
    const mH = tr.match(/^(#{1,4})\s+(.+)$/);
    if (mH) {
      const lvl = mH[1].length;
      html += `<h${lvl}>${fmtInline(mH[2])}</h${lvl}>`;
    } else if (!tr) {
      html += `<div style="height:6px;"></div>`;
    } else if (tr.startsWith(">")) {
      html += `<blockquote style="margin:6px 0;padding:4px 10px;border-left:3px solid var(--border);opacity:0.88;">${fmtInline(tr.replace(/^>\s?/, ""))}</blockquote>`;
    } else if (tr.startsWith("- ") || tr.startsWith("* ")) {
      html += `<div style="padding-left:14px;">• ${fmtInline(tr.slice(2))}</div>`;
    } else {
      html += `<div>${fmtInline(ln)}</div>`;
    }
  }
  return { html, mermaidJobs };
}

function renderFlowArtifactPreview() {
  const box = $("#flow-artifact-preview");
  if (!box) return;
  const raw = ($("#flow-artifact-editor")?.value ?? _getActiveArtifactContent()) || "";
  if (!raw.trim()) {
    box.innerHTML = `<div class="meta">(Empty artifact — click <b>🤖 Generate with AI</b> on the right panel or switch to <b>✏️ Edit</b>.)</div>`;
    return;
  }

  const artKey = _getActiveArtifactKey();
  const interactiveTasks = Boolean(artKey === "tasks" && _flowCurrent?.meta?.slug && _flowSelectedStage === "implement");
  const { html } = _flowMarkdownToHtml(raw, { interactiveTasks, clickableFiles: true, fullViewMermaid: false });
  box.innerHTML = html;

  // Render each Mermaid diagram independently with stale-render guard and per-diagram init directive
  if (window.mermaid?.render && box.querySelector(".mermaid")) {
    const mySeq = ++_flowPreviewRenderSeq;
    const initPrefix = `%%{init: {'theme': 'default', 'securityLevel': 'loose', 'flowchart': {'useMaxWidth': false, 'htmlLabels': true, 'nodeSpacing': 40, 'rankSpacing': 55, 'padding': 16}, 'sequence': {'useMaxWidth': false, 'actorMargin': 50, 'boxMargin': 12, 'messageMargin': 35}}}%%\n`;
    const nodes = Array.from(box.querySelectorAll(".mermaid"));
    const renderSeq = Date.now();
    (async () => {
      for (let i = 0; i < nodes.length; i++) {
        if (mySeq !== _flowPreviewRenderSeq) return;
        const el = nodes[i];
        const src = (el.textContent || "").trim();
        if (!src) continue;
        const uid = `flow_mmd_${renderSeq}_${i}`;
        try {
          const out = await window.mermaid.render(uid, initPrefix + src);
          if (mySeq !== _flowPreviewRenderSeq) return;
          el.innerHTML = out?.svg || "";
          const svg = el.querySelector("svg");
          if (svg) {
            const vb = (svg.getAttribute("viewBox") || "").trim().split(/[\s,]+/).map(Number);
            if (vb.length === 4 && vb[2] > 0 && vb[3] > 0) {
              const natW = Math.ceil(vb[2]);
              const natH = Math.ceil(vb[3]);
              svg.removeAttribute("width");
              svg.removeAttribute("height");
              svg.style.width = "100%";
              svg.style.maxWidth = `${natW}px`;
              svg.style.height = "auto";
              svg.style.maxHeight = "440px";
              svg.style.display = "block";
              svg.style.margin = "0 auto";
              if (natW > 760 || natH > 440) {
                const block = el.closest(".mermaid-block");
                if (block && !block.querySelector(".flow-mmd-fit-hint")) {
                  const hint = document.createElement("div");
                  hint.className = "flow-mmd-fit-hint";
                  hint.style.cssText = "font-size:10px;color:#57606a;text-align:right;margin-top:6px;";
                  hint.textContent = "🔍 Diagram auto-fitted — click Full View ↗ to zoom in/out";
                  block.appendChild(hint);
                }
              }
            }
          }
        } catch (err) {
          if (mySeq !== _flowPreviewRenderSeq) return;
          el.innerHTML =
            `<div style="font-size:11px;color:#cf222e;margin-bottom:6px;">⚠️ Mermaid syntax error: ${esc(err?.message || String(err))}</div>` +
            `<pre class="mono" style="margin:0;white-space:pre-wrap;color:#111827;background:#f6f8fa;padding:8px;border-radius:6px;">${esc(src)}</pre>`;
        }
      }
    })();
  }

  box.querySelectorAll(".flow-jump-file").forEach(el => {
    el.addEventListener("click", () => _openFileInVisualCode(el.dataset.file || ""));
  });
  box.querySelectorAll(".flow-task-cb").forEach(cb => {
    cb.addEventListener("change", async () => {
      const idx = parseInt(cb.dataset.idx, 10);
      if (Number.isNaN(idx) || !_flowCurrent?.meta?.slug) return;
      try {
        const res = await api(`/api/flow/features/${encodeURIComponent(_flowCurrent.meta.slug)}/tasks/toggle`, {
          method: "POST",
          body: JSON.stringify({ index: idx, done: Boolean(cb.checked) }),
        });
        if (res.feature) {
          _flowCurrent = res.feature;
          renderFlowWorkspace();
        }
      } catch (err) {
        toast("Toggle Task Failed", err.message, "err");
      }
    });
  });
}

function renderFlowWorkspace() {
  renderFlowStepper();

  const meta = _flowCurrent?.meta || null;
  const st = FLOW_STAGES.find(s => s.id === _flowSelectedStage) || FLOW_STAGES[1];
  const state = _getStageState(st.id);

  // Outdated spec banner
  const isOutdated = Boolean(meta?.outdated?.plan || meta?.outdated?.tasks);
  $("#flow-outdated-banner")?.classList.toggle("hidden", !isOutdated);

  // Export button label indicates Re-Sync if .md changed after export
  const expBtn = $("#btn-flow-export-rst");
  if (expBtn) {
    expBtn.textContent = meta?.rst_out_of_sync ? "🔄 Re-Sync to Docs (.rst)" : "📚 Sync to Docs (.rst)";
    expBtn.disabled = !meta;
  }
  const isStageReadOnly = Boolean(meta && (state === "approved" || state === "done"));

  // Reject reason banner (visible when viewing the stage that was rejected back)
  const rejBanner = $("#flow-reject-banner");
  const rejText = $("#flow-reject-banner-text");
  const lastRej = meta?.last_reject || null;
  if (rejBanner && rejText) {
    const showRej = Boolean(lastRej && lastRej.to_stage === st.id && !isStageReadOnly);
    rejBanner.classList.toggle("hidden", !showRej);
    if (showRej) {
      const fromSt = FLOW_STAGES.find(s => s.id === lastRej.from_stage);
      const fromLbl = fromSt ? `Step 0${fromSt.step} (${fromSt.title})` : lastRej.from_stage;
      const reasonPart = lastRej.reason ? ` — <b>Reason:</b> ${esc(lastRej.reason)}` : " — Please revise and re-approve.";
      rejText.innerHTML = `↩ <b>Rejected from ${esc(fromLbl)}</b>${reasonPart}`;
    }
  }

  const reopenBtn = $("#btn-flow-reopen");
  if (reopenBtn) {
    const canReopen = Boolean(meta && st.id === "report" && isStageReadOnly);
    reopenBtn.classList.toggle("hidden", !canReopen);
  }

  if ($("#btn-flow-delete-feature")) $("#btn-flow-delete-feature").disabled = !meta;
  const rejBtn = $("#btn-flow-reject-prev");
  if (rejBtn) {
    const canReject = Boolean(meta && st.step > 1 && !isStageReadOnly);
    rejBtn.classList.toggle("hidden", !canReject);
    if (canReject) {
      const prevSt = FLOW_STAGES[st.step - 2];
      rejBtn.title = `Reject Step 0${st.step} (${st.title}) and return to Step 0${prevSt.step} (${prevSt.title}) for revision`;
    }
  }
  const editViewBtn = $("#btn-flow-view-edit");
  if (editViewBtn) {
    editViewBtn.classList.toggle("hidden", isStageReadOnly);
  }
  const saveBtn = $("#btn-flow-save-artifact");
  if (saveBtn) {
    saveBtn.classList.toggle("hidden", isStageReadOnly);
    saveBtn.disabled = isStageReadOnly || (!meta && st.artifact !== "constitution");
    saveBtn.title = "Save current artifact to disk (Ctrl+S)";
  }
  const appBtn = $("#btn-flow-approve-next");
  if (appBtn) {
    appBtn.classList.toggle("hidden", isStageReadOnly);
    appBtn.disabled = isStageReadOnly || (!meta && st.artifact !== "constitution");
    appBtn.title = "Mark this stage Approved and advance to next stage";
  }

  // Stage header chips
  if ($("#flow-stage-title")) $("#flow-stage-title").textContent = `${st.icon} Step 0${st.step}: ${st.title}`;
  if ($("#flow-stage-file-chip")) $("#flow-stage-file-chip").textContent = `${st.artifact}.md`;
  if ($("#flow-stage-state-chip")) {
    $("#flow-stage-state-chip").textContent = isStageReadOnly ? `🔒 ${state.toUpperCase()} (READ-ONLY)` : state.toUpperCase();
  }

  // Editor value (lock editing & force rendered Preview on already-Approved stages)
  const editor = $("#flow-artifact-editor");
  if (editor) {
    editor.value = _getActiveArtifactContent();
    editor.disabled = !meta && st.artifact !== "constitution";
    editor.readOnly = isStageReadOnly;
    editor.style.opacity = isStageReadOnly ? "0.82" : "1";
    editor.title = isStageReadOnly
      ? "This stage is Approved (Read-Only). To edit it, go to the next stage and click ↩ Reject ← Prev."
      : "";
  }
  if (isStageReadOnly && _flowViewMode !== "preview") {
    setFlowViewMode("preview");
  } else if (_flowViewMode === "preview") {
    renderFlowArtifactPreview();
  }
  const aiNoteInp = $("#flow-ai-note");
  const aiNoteBtn = $("#btn-flow-send-ai-note");
  if (aiNoteInp) {
    aiNoteInp.disabled = isStageReadOnly;
    aiNoteInp.placeholder = isStageReadOnly
      ? "🔒 Stage is Approved (Read-Only) — switch to the active stage to edit or reject…"
      : "e.g. Clarify concurrency edge cases or implement Task #2…";
  }
  if (aiNoteBtn) aiNoteBtn.disabled = isStageReadOnly;

  // Status badge: clearly shows which stage & task progress is currently active
  if (meta) {
    const pct = meta.tasks_total ? ` · ☑ ${meta.tasks_done}/${meta.tasks_total}` : "";
    _setFlowBadge(`▶ Step 0${st.step} ${st.title}${pct}`, state === "failed" ? "error" : (state === "done" || state === "approved" ? "ok" : "running"));
  } else {
    _setFlowBadge("No Feature", "");
  }

  // Right pane metadata summary
  const sumEl = $("#flow-meta-summary");
  if (sumEl) {
    if (!meta) {
      sumEl.innerHTML = `Click <b>➕ New Feature</b> above to start a Spec-Kit feature from <b>IBM RTC</b>, <b>Task</b>, <b>Gerrit CL</b>, or a <b>Custom</b> requirement.`;
    } else {
      const parts = [
        `<b>Feature:</b> ${esc(meta.title)}`,
        `<b>Project / Target:</b> <code>${esc(meta.project || "default")}</code> / <code>${esc(meta.aosp_version || "default")}</code>`,
      ];
      if (meta.rtc_id) parts.push(`<b>IBM RTC:</b> <code>RTC ${esc(meta.rtc_id)}</code>`);
      if (meta.gerrit_cl) parts.push(`<b>Gerrit CL:</b> <code>#${esc(meta.gerrit_cl)}</code>`);
      if (meta.exported_rst_rel) parts.push(`<b>Docs RST:</b> <code>${esc(meta.exported_rst_rel)}</code>`);
      sumEl.innerHTML = parts.join("<br>");
    }
  }

  // Dynamic Stage Action Buttons
  const actEl = $("#flow-stage-actions");
  if (actEl) {
    if (!meta && st.id !== "constitution") {
      actEl.innerHTML = `<button type="button" class="btn btn-xs primary" id="btn-flow-empty-new">➕ New Feature</button>`;
      $("#btn-flow-empty-new")?.addEventListener("click", openFlowNewFeatureModal);
    } else {
      const btns = [];
      if (st.id === "constitution") {
        btns.push(`<button type="button" class="btn btn-xs primary" data-flow-ai="constitution">🤖 Refine Constitution with AI</button>`);
      } else if (st.id === "specify") {
        btns.push(`<button type="button" class="btn btn-xs primary" data-flow-ai="specify">🤖 Generate Spec with AI</button>`);
        btns.push(`<button type="button" class="btn btn-xs" data-flow-ai="clarify">❓ Clarify Ambiguities</button>`);
        if (meta?.rtc_id) {
          btns.push(`<button type="button" class="btn btn-xs" id="btn-flow-resync-rtc">🔄 Re-sync from RTC #${esc(meta.rtc_id)}</button>`);
        }
      } else if (st.id === "plan") {
        btns.push(`<button type="button" class="btn btn-xs primary" data-flow-ai="plan">🤖 Generate Plan + Mermaid with AI</button>`);
        btns.push(`<button type="button" class="btn btn-xs" id="btn-flow-stage-export">📚 Sync to Docs (.rst)</button>`);
      } else if (st.id === "tasks") {
        btns.push(`<button type="button" class="btn btn-xs primary" data-flow-ai="tasks">🤖 Generate Tasks Checklist with AI</button>`);
      } else if (st.id === "implement") {
        btns.push(`<button type="button" class="btn btn-xs primary" data-flow-ai="implement">🤖 Implement Next Task with AI</button>`);
        btns.push(`<button type="button" class="btn btn-xs" id="btn-flow-open-vscode">🧩 Open Visual Code</button>`);
      } else if (st.id === "verify") {
        btns.push(`<button type="button" class="btn btn-xs" data-flow-ai="verify_review">🤖 AI Analyze Verification Output</button>`);
      } else if (st.id === "report") {
        btns.push(`<button type="button" class="btn btn-xs primary" id="btn-flow-stage-export">📚 Sync &amp; Open in Docs (.rst)</button>`);
        if (meta?.rtc_id) {
          btns.push(`<button type="button" class="btn btn-xs" data-flow-ai="rtc_comment">🎫 Draft / Post RTC Comment</button>`);
        }
      }
      actEl.innerHTML = btns.join("");
      actEl.querySelectorAll("[data-flow-ai]").forEach(b => {
        if (isStageReadOnly) {
          b.disabled = true;
          b.title = "Stage is Approved (Read-Only) — use ↩ Reject ← Prev from the next stage to revise";
        } else {
          b.addEventListener("click", () => sendFlowStagePromptToAI(b.dataset.flowAi));
        }
      });
      const resyncBtn = $("#btn-flow-resync-rtc");
      if (resyncBtn) {
        if (isStageReadOnly) {
          resyncBtn.disabled = true;
          resyncBtn.title = "Stage is Approved (Read-Only)";
        } else {
          resyncBtn.addEventListener("click", resyncFlowFromRtc);
        }
      }
      $("#btn-flow-stage-export")?.addEventListener("click", exportFlowFeatureToDocs);
      $("#btn-flow-open-vscode")?.addEventListener("click", () => {
        if (typeof switchTab === "function") switchTab("vscode");
      });
    }
  }

  // Referenced source files (jump to Visual Code)
  const combinedText = `${_flowCurrent?.artifacts?.plan || ""}\n${_flowCurrent?.artifacts?.tasks || ""}`;
  const files = _extractReferencedFilePaths(combinedText);
  const fWrap = $("#flow-linked-files-wrap");
  const fList = $("#flow-linked-files");
  if (fWrap && fList) {
    fWrap.classList.toggle("hidden", !files.length);
    fList.innerHTML = files.map(p =>
      `<button type="button" class="term-chip mono flow-file-chip" data-file="${esc(p)}" style="font-size:10.5px;" title="Open ${esc(p)} in Visual Code">📄 ${esc(p.split("/").pop())}</button>`
    ).join("");
    fList.querySelectorAll(".flow-file-chip").forEach(b => {
      b.addEventListener("click", () => _openFileInVisualCode(b.dataset.file || ""));
    });
  }

  // Show Real AOSP Verification Runner on Stage 06 (verify) or Stage 05 (implement)
  $("#flow-verify-runner")?.classList.toggle("hidden", !meta || (_flowSelectedStage !== "verify" && _flowSelectedStage !== "implement"));

  // Live-sync if Flow Full View pop-out window is open
  if (_flowPopoutIsOpen()) {
    broadcastFlowFullView();
  }
}

/* ---------------- Flow Full View (Pop-out Window + Live Sync + Print/PDF) ---------------- */
let _flowPopoutWin = null;
let _flowPopoutWatchdog = null;

function _flowPopoutIsOpen() {
  try {
    return Boolean(_flowPopoutWin && !_flowPopoutWin.closed);
  } catch {
    return false;
  }
}

async function _buildFlowFullViewHtml() {
  const raw = ($("#flow-artifact-editor")?.value ?? _getActiveArtifactContent()) || "";
  if (!raw.trim()) return '<div class="dv-empty">(Empty Spec-Kit artifact)</div>';
  const { html, mermaidJobs } = _flowMarkdownToHtml(raw, { interactiveTasks: false, clickableFiles: false, fullViewMermaid: true });
  const temp = document.createElement("div");
  temp.innerHTML = html;
  if (window.mermaid?.render && mermaidJobs.length) {
    const initPrefix = `%%{init: {'theme': 'default', 'securityLevel': 'loose', 'flowchart': {'useMaxWidth': false, 'htmlLabels': true, 'nodeSpacing': 40, 'rankSpacing': 55, 'padding': 16}, 'sequence': {'useMaxWidth': false}}}%%\n`;
    for (let i = 0; i < mermaidJobs.length; i++) {
      const slot = temp.querySelector(`[data-mmd-slot="${i}"] .mermaid-diagram-wrap`);
      if (!slot) continue;
      const src = mermaidJobs[i];
      try {
        const uid = `flow_fv_mmd_${Date.now()}_${i}`;
        const res = await window.mermaid.render(uid, initPrefix + src);
        slot.innerHTML = res?.svg || `<pre class="mono">${esc(src)}</pre>`;
      } catch {
        slot.innerHTML = `<pre class="mono" style="color:#111827;background:#f6f8fa;padding:8px;border-radius:4px;">${esc(src)}</pre>`;
      }
    }
  }
  return temp.innerHTML;
}

async function broadcastFlowFullView() {
  const key = _getActiveArtifactKey();
  const slug = _flowCurrent?.meta?.slug || "speckit";
  const filename = key === "constitution" ? "constitution.md" : `${slug}/${key}.md`;
  const html = await _buildFlowFullViewHtml();
  const payload = {
    type: "render",
    filename,
    html,
    theme: document.documentElement.getAttribute("data-theme") || "",
    updatedAt: new Date().toTimeString().slice(0, 8),
  };
  try { localStorage.setItem("telua_docs_preview_snapshot", JSON.stringify(payload)); } catch { /* ignore */ }
  try {
    const bc = new BroadcastChannel("telua_docs_preview");
    bc.postMessage(payload);
    bc.close();
  } catch { /* ignore */ }
}

async function openFlowFullViewWindow() {
  await broadcastFlowFullView();
  if (_flowPopoutIsOpen()) {
    _flowPopoutWin.focus();
    return;
  }
  _flowPopoutWin = window.open(
    "/static/docs_preview.html",
    "telua_flow_full_view",
    "width=1180,height=820,left=120,top=60"
  );
  if (!_flowPopoutWin) {
    toast("Popup Blocked", "Please allow popups for this site to open Flow Full View.", "warn", 4000);
    return;
  }
  $("#btn-flow-full-view")?.classList.add("active");
  setTimeout(() => broadcastFlowFullView(), 500);
  if (_flowPopoutWatchdog) clearInterval(_flowPopoutWatchdog);
  _flowPopoutWatchdog = setInterval(() => {
    if (!_flowPopoutIsOpen()) {
      clearInterval(_flowPopoutWatchdog);
      _flowPopoutWatchdog = null;
      $("#btn-flow-full-view")?.classList.remove("active");
    }
  }, 600);
}

async function saveCurrentFlowArtifact(silent = false, extraState = null, forceSave = false, stateOnly = false) {
  const key = _getActiveArtifactKey();
  const curState = _getStageState(_flowSelectedStage);
  if (_flowCurrent?.meta?.slug && (curState === "approved" || curState === "done") && !extraState) {
    if (!silent) {
      toast("Read-Only Stage 🔒", "This stage is already Approved. Go to the next stage and click ↩ Reject ← Prev to revise it.", "warn", 3500);
    }
    return false;
  }
  const content = $("#flow-artifact-editor")?.value ?? "";
  try {
    if (key === "constitution") {
      if (!stateOnly) {
        await api("/api/flow/constitution", { method: "POST", body: JSON.stringify({ content }) });
        _flowConstitution = content;
      }
      if (_flowCurrent?.meta?.slug && extraState) {
        const res = await api(`/api/flow/features/${encodeURIComponent(_flowCurrent.meta.slug)}/artifact`, {
          method: "POST",
          body: JSON.stringify({
            artifact: "",
            stage_state: extraState,
            stage_name: "constitution",
          }),
        });
        if (res.feature) _flowCurrent = res.feature;
      }
      _flowDirty = false;
      if (!silent) toast("Constitution Saved 📜", "Saved to config/overlay/speckit/constitution.md", "ok", 2200);
      renderFlowWorkspace();
      return true;
    }
    if (!_flowCurrent?.meta?.slug) return false;
    const expectedMtime = (!forceSave && !stateOnly) ? (_flowCurrent?.meta?.artifact_mtimes?.[key] ?? null) : null;
    const bodyObj = {
      artifact: stateOnly ? "" : key,
      stage_state: extraState || undefined,
      stage_name: _flowSelectedStage,
    };
    if (!stateOnly) {
      bodyObj.content = content;
      if (expectedMtime) bodyObj.expected_mtime = expectedMtime;
    }
    const res = await api(`/api/flow/features/${encodeURIComponent(_flowCurrent.meta.slug)}/artifact`, {
      method: "POST",
      body: JSON.stringify(bodyObj),
    });
    if (res.feature) _flowCurrent = res.feature;
    _flowDirty = false;
    if (!silent) toast("Saved 💾", `${_flowCurrent.meta.slug}/${key}.md updated.`, "ok", 2200);
    await loadFlowFeatures(true);
    return true;
  } catch (err) {
    if (!forceSave && String(err?.message || "").includes("CONFLICT:")) {
      const doForce = window.confirm(
        `${err.message}\n\nClick OK to Force Save (overwrite disk), or Cancel to Reload the latest version from disk.`
      );
      if (doForce) return saveCurrentFlowArtifact(silent, extraState, true, stateOnly);
      if (_flowCurrent?.meta?.slug) await loadFlowFeatureDetail(_flowCurrent.meta.slug);
      return false;
    }
    toast("Save Failed", err.message, "err", 4000);
    return false;
  }
}

async function approveAndAdvanceFlowStage() {
  // On Stage 05 (implement) and Stage 07 (report), approve stage state ONLY so we never overwrite
  // tasks.md checkboxes ticked by AI Agent or verify.md logs written by Stage 06.
  const stateOnly = (_flowSelectedStage === "implement" || _flowSelectedStage === "report") && !_flowDirty;
  const saved = await saveCurrentFlowArtifact(true, "approved", false, stateOnly);
  if (!saved) return;
  const idx = FLOW_STAGES.findIndex(s => s.id === _flowSelectedStage);
  if (idx >= 0 && idx < FLOW_STAGES.length - 1) {
    _flowSelectedStage = FLOW_STAGES[idx + 1].id;
    toast("Stage Approved ✅", `Moved to Step 0${(FLOW_STAGES.find(s => s.id === _flowSelectedStage)?.step || 1)}.`, "ok", 2200);
  } else {
    toast("Feature Completed ✅", "Step 07 (Review & Docs) approved.", "ok", 2500);
  }
  renderFlowWorkspace();
}

async function reopenFlowFinalStage() {
  if (!_flowCurrent?.meta?.slug) return;
  try {
    const res = await api(`/api/flow/features/${encodeURIComponent(_flowCurrent.meta.slug)}/reopen`, {
      method: "POST",
    });
    if (res.feature) _flowCurrent = res.feature;
    _flowSelectedStage = "report";
    await loadFlowFeatures(true);
    toast("Feature Re-opened 🔓", "Step 07 (Review & Docs) is now editable — you can revise or reject backward.", "ok", 3200);
  } catch (err) {
    toast("Re-open Failed", err.message, "err", 4000);
  }
}

async function rejectAndReturnPrevFlowStage() {
  if (!_flowCurrent?.meta?.slug) return;
  const idx = FLOW_STAGES.findIndex(s => s.id === _flowSelectedStage);
  if (idx <= 0) {
    toast("First Stage", "Step 01 Constitution has no previous stage.", "warn", 2500);
    return;
  }
  const curStage = FLOW_STAGES[idx];
  const prevStage = FLOW_STAGES[idx - 1];
  const reason = window.prompt(
    `Reject Step 0${curStage.step} (${curStage.title}) and return to Step 0${prevStage.step} (${prevStage.title})?\n\nOptional reason (leave blank to skip, Cancel to abort):`,
    ""
  );
  if (reason === null) return; // user clicked Cancel
  await saveCurrentFlowArtifact(true);
  try {
    const res = await api(`/api/flow/features/${encodeURIComponent(_flowCurrent.meta.slug)}/reject-stage`, {
      method: "POST",
      body: JSON.stringify({ stage_name: _flowSelectedStage, reason: String(reason || "").trim() }),
    });
    if (res.feature) _flowCurrent = res.feature;
    _flowSelectedStage = res.prev_stage || prevStage.id;
    await loadFlowFeatures(true);
    toast(
      "Stage Rejected ↩",
      `Returned to Step 0${prevStage.step} (${prevStage.title}) for revision${reason.trim() ? `: ${reason.trim()}` : "."}`,
      "warn",
      3500
    );
  } catch (err) {
    toast("Reject Failed", err.message, "err", 4000);
  }
}

function _dispatchToAIAgent(prompt) {
  if (typeof askAIAboutTasks === "function") {
    askAIAboutTasks(prompt);
    return;
  }
  if (typeof switchTab === "function") switchTab("ai");
  const inp = $("#ai-input");
  if (inp) {
    inp.value = prompt;
    inp.focus();
  }
}

async function sendFlowStagePromptToAI(mode) {
  if (_flowCurrent?.meta?.slug) {
    await saveCurrentFlowArtifact(true);
  }
  const meta = _flowCurrent?.meta;
  const slug = meta?.slug || "";
  const activeDocsDir = typeof aiGetActiveDocsDir === "function" ? aiGetActiveDocsDir() : "";
  let prompt = "";

  const oneByOneClarifyRule =
    `Ask **EXACTLY ONE** concise question at a time (e.g. \`Question 1/3:\`) with 2–4 options on separate lines labeled \`(A)\` *(Recommended)*, \`(B)\`, \`(C) Other — please specify\`, wait for my choice, then ask the next question until clear. **NEVER call \`run_tel\` (\`tel b\`, \`tel t\`, \`tel deploy\`) during this stage.**`;

  if (mode === "constitution") {
    prompt =
      `/speckit.constitution — Review and refine our Spec-Kit Engineering Constitution (\`constitution.md\`)${slug ? ` (active feature: \`${slug}\`, project: \`${meta?.project || "default"}\`)` : ""}:\n` +
      `1. Call \`speckit_read_context(${slug ? `slug="${slug}"` : ""})\` and check VectorDB/MCP coding skills (\`search_knowledge\`, \`get_telua_skill\`) to understand the current \`constitution.md\` and existing project rules.\n` +
      `2. **CLARIFY FIRST — ONE QUESTION AT A TIME (MANDATORY):** If the user's specific requirements, target platform/language, architecture boundaries, thread-safety/error-handling standards, test/build policy, or documentation rules are unclear or not yet specified, **DO NOT guess, invent rules, or overwrite \`constitution.md\` yet**. Briefly summarize what is currently in \`constitution.md\`. ${oneByOneClarifyRule}\n` +
      `3. Only after all questions are answered and requirements are clear, save the refined \`constitution.md\` via \`speckit_write_artifact(stage="constitution", content=...)\`.`;
  } else if (mode === "specify") {
    prompt =
      `/speckit.specify for active feature \`${slug}\` ("${meta?.title || ""}"):\n` +
      `1. Call \`speckit_read_context(slug="${slug}", stage="spec")\`${meta?.rtc_id ? ` and \`rtc_get_work_item(work_item_id="${meta.rtc_id}")\` + \`rtc_get_comments\`` : ""}${meta?.gerrit_cl ? ` and \`gerrit_get_change_detail(change_id="${meta.gerrit_cl}")\`` : ""}.\n` +
      `2. Consult VectorDB (\`search_knowledge\`) and Confluence (\`search_confluence\`) for existing constraints.\n` +
      `3. **CLARIFY FIRST — ONE QUESTION AT A TIME (MANDATORY):** Check whether the gathered requirement/brief is clear and complete enough (problem statement, scope, expected behavior, inputs/outputs, acceptance criteria, edge cases). If the requirement is empty, too brief/vague, ambiguous, or missing critical details, **DO NOT fabricate requirements or overwrite \`spec.md\` yet** — briefly state what is missing. ${oneByOneClarifyRule}\n` +
      `4. Only when the requirement is sufficiently clear (either already well-defined or after I finish answering), follow the **Active Spec Template** returned by \`speckit_read_context\` to write a complete, unambiguous \`spec.md\` and save it via \`speckit_write_artifact(slug="${slug}", stage="spec", content=...)\`.`;
  } else if (mode === "clarify") {
    prompt =
      `/speckit.clarify for feature \`${slug}\`:\n` +
      `Call \`speckit_read_context(slug="${slug}", stage="spec")\`, identify unclear requirements, missing edge cases, or hidden dependencies. ${oneByOneClarifyRule}`;
  } else if (mode === "plan" || mode === "replan") {
    prompt =
      `/speckit.plan for feature \`${slug}\` (${mode === "replan" ? "SPEC CHANGED — update impacted sections only" : "initial technical blueprint"}):\n` +
      `1. Call \`speckit_read_context(slug="${slug}", stage="plan")\` to read \`constitution.md\`, \`spec.md\`, and the **Active Design/Plan Template**.\n` +
      `2. **MANDATORY TELUA RULES, SKILLS & CODE GRAPH CHECK:** Call \`list_telua_skills()\` / \`search_knowledge(query="<language> rule clean code <topic>")\` and \`get_telua_skill(name=...)\` to fetch the exact Telua **rules & templates** for this language/feature (e.g. \`method_length_and_file_structure_rule.md\`, \`naming_rule.md\`, \`singleton_thread_safety_rule.md\`, \`thread_safety_concurrency_rule.md\`, \`unit_testability_rule.md\`, or matching \`C++\` skill). Then call \`query_code_graph(symbol="<TargetClass>", depth=2, mermaid_kind="all")\` on the key impacted classes/methods to obtain exact **AS-IS ground-truth callers, callees, inheritance, and Mermaid diagrams (Class / Sequence / Flowchart)** before inspecting target source files with \`grep_search\` and \`read_file\`${activeDocsDir ? ` (plus architecture docs in \`${activeDocsDir}\`)` : ""}.\n` +
      `3. **CLARIFY & HLD OPTION SELECTION FIRST (MANDATORY):**\n` +
      `   - (a) If \`spec.md\` is empty/too vague, target repository/source files cannot be located, or key constraints are missing: **DO NOT fabricate file paths, symbols, or design assumptions and DO NOT overwrite \`plan.md\` yet**. Briefly state what is missing. ${oneByOneClarifyRule}\n` +
      `   - (b) **HLD Options Gate (before writing LLD):** If the user has NOT yet chosen a specific architectural approach and there are 2–3 meaningful High-Level Design (HLD) alternatives (e.g., sync vs async IPC, polling vs callback/event, push vs pull, in-process vs separate service/module), first **save Part A (HLD — Candidate Design Options table with Pros/Cons/Risks & Recommended option, marking Chosen Approach as Pending)** into \`plan.md\` via \`speckit_write_artifact(slug="${slug}", stage="plan", content=...)\` so all options are persisted for review, then present the 2–3 options in chat and ask the user to **pick/confirm the chosen approach** before writing Part B (LLD).\n` +
      `4. Once requirements are clear AND the chosen HLD approach is confirmed (or if the user already specified the approach / only one obvious design exists), strictly follow the **Active Design/Plan Template** (Part A: HLD + Part B: LLD) and Telua Clean Code rules to write the complete \`plan.md\` — **ALWAYS keep ALL evaluated Candidate Design Options (including rejected alternatives and why they were not chosen) in Section 1.1** for future reference — and MUST include: (a) **Part A (HLD)**: Candidate Design Options comparison table, Chosen Approach & Rationale, **Requirement & End-to-End Flowchart** (\`flowchart TD\`), and **Detailed Component Diagram** (\`flowchart LR\` with \`subgraph\` layers, exact class/interface names & arrows); (b) **Part B (LLD)**: **Class Diagram** (\`classDiagram\`), **multiple Sequence Diagrams** (\`sequenceDiagram\` covering Happy Path + Error/Edge/Concurrency/Lifecycle, quoting Mermaid labels containing \`()\` or \`&\`), **Transport Mechanism, APIs & Payload Contracts** (exact send/receive mechanism, payload schema, sync/async, timeout/retry), exact backticked file paths & symbols, Threading/Locking, and a **Verification & Test Strategy** (Automated Tests with receiver payload assertions + Manual E2E Delivery Proof with correlated TX/RX \`logcat\` and \`dumpsys\`/ACK/state checks) — then save it via \`speckit_write_artifact(slug="${slug}", stage="plan", content=...)\`.` +
      (mode === "replan" ? `\n5. Also update \`tasks.md\` via \`speckit_write_artifact(slug="${slug}", stage="tasks", content=...)\` while preserving unaffected completed \`[x]\` items.` : "");
  } else if (mode === "tasks") {
    prompt =
      `/speckit.tasks for feature \`${slug}\`:\n` +
      `1. Call \`speckit_read_context(slug="${slug}", stage="tasks")\` to read \`constitution.md\`, \`spec.md\`, \`plan.md\`, and the **Active Tasks Template**.\n` +
      `2. **CLARIFY FIRST — ONE QUESTION AT A TIME (HARD STOP IF UNSURE):** If \`plan.md\` (or \`spec.md\`) is empty/incomplete, lacks verified target file paths/symbols, OR if you are unsure about ANY task boundary, dependency order, rollout scope, edge case, or unit-test expectation, **STOP immediately — DO NOT call \`speckit_write_artifact\` and DO NOT auto-generate \`tasks.md\` yet**. Briefly state what is missing. ${oneByOneClarifyRule}\n` +
      `3. Only when everything in \`plan.md\` is concrete and unambiguous (or after I finish answering), follow the **Active Tasks Template** to break it into an ordered, bite-sized Markdown checklist (\`- [ ] T1: ...\`, \`- [ ] T2: ...\`) with exact file paths in backticks and dependencies ordered first (unit tests at the end), then save via \`speckit_write_artifact(slug="${slug}", stage="tasks", content=...)\`.`;
  } else if (mode === "implement") {
    prompt =
      `/speckit.implement for feature \`${slug}\`:\n` +
      `1. Call \`speckit_read_context(slug="${slug}")\` and \`get_aosp_project_info()\` to load \`constitution.md\`, \`spec.md\`, \`plan.md\`, \`tasks.md\`, and the exact absolute \`AOSP_ROOT_DIR\` / \`Active Source Dir\`.\n` +
      `2. **MANDATORY TELUA RULES & SKILLS CHECK (BEFORE CODING):** Call \`search_knowledge(query="<language> rule clean code <topic>")\` (VectorDB containing indexed \`telua_skill\`) AND \`list_telua_skills()\` / \`get_telua_skill(name=...)\` to load the exact Telua **rules & templates** for this task (e.g. \`method_length_and_file_structure_rule.md\`, \`naming_rule.md\`, \`singleton_thread_safety_rule.md\`, \`thread_safety_concurrency_rule.md\`, \`unit_testability_rule.md\`, \`SingletonTemplate.java\`, etc.). Strictly enforce every retrieved rule.\n` +
      `3. Pick the next unchecked \`- [ ]\` task in \`tasks.md\` (or if \`tasks.md\` is empty, implement the target files listed in \`plan.md\`).\n` +
      `4. Inspect existing target files with \`read_file\` (if modifying), then **MUST call \`write_file\` (for new files) or \`edit_file\` (for existing files) using the full resolved file path** to actually write/update the code on disk — **DO NOT just print code snippets in chat without calling \`write_file\`/\`edit_file\`**. (If Auto-Apply Edits is OFF, \`write_file\`/\`edit_file\` will stage an approval card for me to click **Approve & Write** — still call the tool normally.)\n` +
      `5. **STRICT CHECK-AFTER-DONE RULE:** ONLY call \`speckit_check_task(slug="${slug}", task_index=<idx>, done=true)\` **AFTER** that specific task is 100% finished and its \`write_file\`/\`edit_file\` returned \`[SUCCESS]\` on disk — **NEVER** mark a task done if the file write returned \`[PENDING USER APPROVAL]\` or \`[ERROR]\`, and **NEVER** pre-check tasks you have not finished yet.\n` +
      `6. Strictly respect all rules in \`constitution.md\` (never edit production code when writing unit tests) and briefly list which **Telua Skill / VectorDB rules** you applied in your final summary.`;
  } else if (mode === "verify_review") {
    prompt =
      `Call \`speckit_read_context(slug="${slug}")\` and inspect the latest build/test output in \`verify.md\`. Summarize pass/fail status and any remaining action items.`;
  } else if (mode === "rtc_comment") {
    prompt =
      `Call \`speckit_read_context(slug="${slug}")\`, draft a concise technical update for IBM RTC #${meta?.rtc_id || ""}, and post it via \`rtc_add_comment\` only if Allow Comment on RTC is enabled (otherwise show the drafted comment for me to copy).`;
  }

  if (prompt) _dispatchToAIAgent(prompt);
}

function sendFlowCustomNoteToAI() {
  const inp = $("#flow-ai-note");
  const note = (inp?.value || "").trim();
  if (!note) return;
  const slug = _flowCurrent?.meta?.slug || "";
  const prompt = slug
    ? `[Spec-Kit Feature: \`${slug}\`, Stage: \`${_flowSelectedStage}\`]\nFirst call \`speckit_read_context(slug="${slug}")\` for context, then fulfill:\n${note}`
    : note;
  if (inp) inp.value = "";
  _dispatchToAIAgent(prompt);
}

async function resyncFlowFromRtc() {
  if (!_flowCurrent?.meta?.slug) return;
  const btn = $("#btn-flow-resync-rtc");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Syncing RTC…"; }
  try {
    const res = await api(`/api/flow/features/${encodeURIComponent(_flowCurrent.meta.slug)}/resync-rtc`, { method: "POST" });
    if (res.feature) _flowCurrent = res.feature;
    renderFlowWorkspace();
    toast("IBM RTC Re-Synced 🔄", "Updated spec.md with latest RTC description & comments.", "ok", 3200);
  } catch (err) {
    toast("RTC Re-Sync Failed", err.message, "err", 4000);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function exportFlowFeatureToDocs() {
  if (!_flowCurrent?.meta?.slug) return;
  if (_flowDirty) await saveCurrentFlowArtifact(true);
  const activeDocsDir = typeof aiGetActiveDocsDir === "function" ? aiGetActiveDocsDir() : "";
  try {
    const res = await api(`/api/flow/features/${encodeURIComponent(_flowCurrent.meta.slug)}/export-rst`, {
      method: "POST",
      body: JSON.stringify({
        docs_dir: activeDocsDir,
        mark_report_done: _flowSelectedStage === "report",
      }),
    });
    if (res.feature) _flowCurrent = res.feature;
    renderFlowWorkspace();
    toast("Exported to Sphinx Docs 📚", `Saved ${res.rst_rel} (0 AI tokens). Opening in Docs…`, "ok", 3200);
    if (typeof switchTab === "function") switchTab("docs");
    setTimeout(() => {
      if (typeof refreshDocsFiles === "function") refreshDocsFiles(res.rst_rel);
      if (typeof loadDocsTree === "function") loadDocsTree();
    }, 150);
  } catch (err) {
    toast("Export to Docs Failed", err.message, "err", 4500);
  }
}

async function runFlowVerifyCmd(action) {
  if (_flowRunningCmd || !_flowCurrent?.meta?.slug) return;
  _flowRunningCmd = true;
  _flowLastVerifyError = "";
  const con = $("#flow-verify-console");
  const stopBtn = $("#btn-flow-run-stop");
  const fixBtn = $("#btn-flow-autofix-ai");
  if (stopBtn) stopBtn.classList.remove("hidden");
  if (fixBtn) fixBtn.classList.add("hidden");
  ["#btn-flow-run-build", "#btn-flow-run-deploy", "#btn-flow-run-test"].forEach(s => {
    const b = $(s); if (b) b.disabled = true;
  });
  _setFlowBadge(`Running ${action}…`, "running");
  if (con) con.textContent = `⏳ Executing ${action} for ${_flowCurrent.meta.slug}…\n`;

  try {
    const res = await api(`/api/flow/features/${encodeURIComponent(_flowCurrent.meta.slug)}/run`, {
      method: "POST",
      body: JSON.stringify({ action }),
    });
    if (res.feature) _flowCurrent = res.feature;
    if (con) {
      const cwdPrefix = res.cwd ? `(cd ${res.cwd} && ${res.cmd})` : res.cmd;
      con.textContent = `$ ${cwdPrefix}\n(exit code: ${res.exit_code})\n\n${res.output || "(no output)"}`;
    }
    if (res.passed) {
      _flowRetryBySlug[_flowCurrent.meta.slug] = 0;
      toast("Verification Passed ✅", `${res.cmd} succeeded (exit 0).`, "ok", 3200);
    } else {
      _flowLastVerifyError = `${res.cmd} failed (exit ${res.exit_code}):\n${(res.output || "").slice(-2000)}`;
      if (fixBtn) fixBtn.classList.remove("hidden");
      toast("Verification Failed ❌", `${res.cmd} exited with ${res.exit_code}. Click 'Send Error to AI' to auto-fix.`, "err", 4500);
    }
    renderFlowWorkspace();
  } catch (err) {
    if (con) con.textContent = `✕ Error: ${err.message}`;
    toast("Run Failed", err.message, "err", 4000);
  } finally {
    _flowRunningCmd = false;
    if (stopBtn) stopBtn.classList.add("hidden");
    ["#btn-flow-run-build", "#btn-flow-run-deploy", "#btn-flow-run-test"].forEach(s => {
      const b = $(s); if (b) b.disabled = false;
    });
  }
}

async function stopFlowVerifyCmd() {
  try {
    await api("/api/flow/run/stop", { method: "POST" });
    toast("Stop Signal Sent ⏹", "Stopping active verification command…", "info", 2500);
  } catch { /* ignore */ }
}

function sendFlowVerifyErrorToAI() {
  if (!_flowCurrent?.meta?.slug) return;
  const slug = _flowCurrent.meta.slug;
  const curRetries = _flowRetryBySlug[slug] || 0;
  if (curRetries >= FLOW_MAX_RETRIES) {
    toast("Retry Limit Reached", `Reached max ${FLOW_MAX_RETRIES} auto-fix retries for ${slug}. Please inspect the error manually to avoid token loops.`, "err", 4500);
    return;
  }
  _flowRetryBySlug[slug] = curRetries + 1;
  const errSnippet = _flowLastVerifyError || (_flowCurrent.artifacts?.verify || "").slice(-2000);
  const prompt =
    `[Spec-Kit Auto-Fix Retry ${_flowRetryBySlug[slug]}/${FLOW_MAX_RETRIES} for \`${slug}\`]\n` +
    `1. Call \`speckit_read_context(slug="${slug}")\` to review \`constitution.md\`, \`spec.md\`, and \`plan.md\`.\n` +
    `2. Diagnose and fix the following build/test failure with a surgical code patch:\n\n\`\`\`text\n${errSnippet}\n\`\`\``;
  _dispatchToAIAgent(prompt);
}

/* ---------------- Modals: New Feature / Constitution / Config ---------------- */

function _renderFlowNewProjectOptions(sources, projects) {
  const pSel = $("#flow-new-project");
  const vInp = $("#flow-new-version");
  const vBadge = $("#flow-new-version-badge");
  if (!pSel) return;

  const safeSources = Array.isArray(sources) ? sources : [];
  const safeProjects = Array.isArray(projects) ? projects : [];

  let defaultProj = "";
  try { defaultProj = (localStorage.getItem("telua_ai_chat_project") || "").trim().toLowerCase(); } catch { /* ignore */ }

  const prevProj = (pSel.value || "").trim();
  const sortedSources = [...safeSources].sort((a, b) => Number(b?.enabled !== false) - Number(a?.enabled !== false));
  const usedProjects = new Set();
  const srcOpts = [];
  for (const s of sortedSources) {
    const pid = String(s.project || s.id || "").trim();
    if (!pid) continue;
    usedProjects.add(pid.toLowerCase());
    const ver = String(s.aosp_version || "").trim();
    const verTag = ver && ver !== "auto" && ver !== "shared" ? ` · ${ver}` : "";
    const disTag = s.enabled === false ? " (disabled)" : "";
    const label = `${s.name || s.id || pid} [${pid}${verTag}]${disTag}`;
    srcOpts.push(
      `<option value="${esc(pid)}" data-aosp-version="${esc(ver)}" title="${esc(s.local_path || s.url || pid)}">${esc(label)}</option>`
    );
  }

  const extraProjOpts = [];
  for (const p of safeProjects) {
    const pid = String(p?.id || "").trim();
    if (!pid || p.enabled === false || usedProjects.has(pid.toLowerCase())) continue;
    extraProjOpts.push(
      `<option value="${esc(pid)}" data-aosp-version="">${esc(p.name || pid)} [${esc(pid)}]</option>`
    );
  }

  let html = `<option value="">— Select Knowledge Source / Project —</option>`;
  if (srcOpts.length) {
    html += `<optgroup label="Configured Knowledge Sources (${srcOpts.length})">${srcOpts.join("")}</optgroup>`;
  }
  if (extraProjOpts.length) {
    html += `<optgroup label="Other Configured Projects">${extraProjOpts.join("")}</optgroup>`;
  }
  pSel.innerHTML = html;

  const wantProj = (prevProj || defaultProj).toLowerCase();
  if (wantProj) {
    const match = Array.from(pSel.options).find(o => o.value.toLowerCase() === wantProj);
    if (match) pSel.value = match.value;
  }

  // Auto-derive Target Version from selected Knowledge Source
  const syncVerFromOpt = () => {
    const opt = pSel.options[pSel.selectedIndex];
    const v = (opt?.dataset?.aospVersion || "").trim();
    const effective = v && v !== "shared" ? v : "";
    if (vInp) vInp.value = effective;
    if (vBadge) {
      if (effective) {
        vBadge.textContent = `Version: ${effective}`;
        vBadge.classList.remove("hidden");
      } else {
        vBadge.textContent = "";
        vBadge.classList.add("hidden");
      }
    }
  };
  pSel.onchange = syncVerFromOpt;
  syncVerFromOpt();
}

async function _populateFlowNewProjectSelect() {
  // 1. Render immediately from already-loaded MCP globals (instant, never stuck on Loading...)
  const initSources = (typeof _aiMcpSources !== "undefined" && Array.isArray(_aiMcpSources)) ? _aiMcpSources : [];
  const initProjects = (typeof _aiProjects !== "undefined" && Array.isArray(_aiProjects)) ? _aiProjects : [];
  _renderFlowNewProjectOptions(initSources, initProjects);

  // 2. Refresh live from /api/ai/mcp/config
  try {
    const cfgRes = await api("/api/ai/mcp/config", { cache: "no-store" });
    const sources = Array.isArray(cfgRes?.sources) ? cfgRes.sources : initSources;
    const projects = Array.isArray(cfgRes?.projects)
      ? cfgRes.projects
      : (Array.isArray(cfgRes?.config?.projects) ? cfgRes.config.projects : initProjects);
    _renderFlowNewProjectOptions(sources, projects);
  } catch { /* already rendered fallback above */ }
}

async function openFlowNewFeatureModal() {
  _setFlowNewSourceTab("rtc");
  ["#flow-new-rtc-id", "#flow-new-gerrit-cl", "#flow-new-title", "#flow-new-brief"].forEach(s => {
    const el = $(s); if (el) el.value = "";
  });
  $("#modal-flow-new-feature")?.classList.remove("hidden");

  // Load Configured Knowledge Sources (MCP Skills) & Current Tasks in parallel
  const tasksPromise = (async () => {
    const tSel = $("#flow-new-task-id");
    if (!tSel) return;
    tSel.innerHTML = `<option value="">Loading tasks…</option>`;
    try {
      const res = await api("/api/tasks?category=current&horizon=all&include_done=0");
      const tasks = res.tasks || [];
      tSel.innerHTML = tasks.length
        ? tasks.map(t => `<option value="${esc(t.id)}">${esc(t.title)}</option>`).join("")
        : `<option value="">(No active current tasks)</option>`;
    } catch {
      tSel.innerHTML = `<option value="">(Failed to load tasks)</option>`;
    }
  })();

  await Promise.all([_populateFlowNewProjectSelect(), tasksPromise]);
}

async function submitFlowNewFeature() {
  const btn = $("#btn-flow-new-create");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Creating…"; }
  try {
    const payload = {
      source_type: _flowNewSource,
      rtc_id: ($("#flow-new-rtc-id")?.value || "").trim(),
      task_id: ($("#flow-new-task-id")?.value || "").trim(),
      gerrit_cl: ($("#flow-new-gerrit-cl")?.value || "").trim(),
      title: ($("#flow-new-title")?.value || "").trim(),
      project: ($("#flow-new-project")?.value || "").trim(),
      aosp_version: ($("#flow-new-version")?.value || "").trim(),
      brief: ($("#flow-new-brief")?.value || "").trim(),
    };
    const res = await api("/api/flow/features", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    $("#modal-flow-new-feature")?.classList.add("hidden");
    _flowCurrent = res.feature || null;
    _flowSelectedStage = "specify";
    if (_flowCurrent?.meta?.slug) {
      try { localStorage.setItem(FLOW_ACTIVE_SLUG_KEY, _flowCurrent.meta.slug); } catch { /* ignore */ }
    }
    await loadFlowFeatures(true);
    toast("Spec-Kit Feature Created 🌊", _flowCurrent?.meta?.title || "Ready to specify!", "ok", 3000);
  } catch (err) {
    toast("Create Feature Failed", err.message, "err", 4000);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "➕ Create Feature"; }
  }
}

async function deleteCurrentFlowFeature() {
  const slug = _flowCurrent?.meta?.slug;
  if (!slug) return;
  if (!confirm(`Delete Spec-Kit feature "${slug}" and all its Markdown artifacts?`)) return;
  try {
    await api(`/api/flow/features/${encodeURIComponent(slug)}`, { method: "DELETE" });
    _flowCurrent = null;
    try { localStorage.removeItem(FLOW_ACTIVE_SLUG_KEY); } catch { /* ignore */ }
    await loadFlowFeatures(false);
    toast("Feature Deleted 🗑", slug, "ok", 2500);
  } catch (err) {
    toast("Delete Failed", err.message, "err", 3500);
  }
}

async function openFlowConstitutionModal() {
  try {
    const res = await api("/api/flow/constitution");
    _flowConstitution = String(res?.content || "");
    if ($("#flow-const-editor")) $("#flow-const-editor").value = _flowConstitution;
    $("#modal-flow-constitution")?.classList.remove("hidden");
  } catch (err) {
    toast("Load Constitution Failed", err.message, "err");
  }
}

async function saveFlowConstitutionFromModal() {
  const txt = $("#flow-const-editor")?.value ?? "";
  try {
    await api("/api/flow/constitution", { method: "POST", body: JSON.stringify({ content: txt }) });
    _flowConstitution = txt;
    $("#modal-flow-constitution")?.classList.add("hidden");
    renderFlowWorkspace();
    toast("Constitution Saved 📜", "Saved to config/overlay/speckit/constitution.md", "ok", 2500);
  } catch (err) {
    toast("Save Failed", err.message, "err");
  }
}

let _flowTemplatesCache = {};
let _flowTplActiveStage = "plan";

function _selectFlowTemplateStage(stage) {
  const st = ["spec", "plan", "tasks"].includes(stage) ? stage : "plan";
  _flowTplActiveStage = st;
  document.querySelectorAll("#flow-tpl-tabs [data-tpl-stage]").forEach(b => {
    b.classList.toggle("active", b.dataset.tplStage === st);
  });
  const info = _flowTemplatesCache[st] || {};
  const ed = $("#flow-tpl-editor");
  if (ed) ed.value = String(info.content || "");
  const badge = $("#flow-tpl-source-badge");
  if (badge) {
    badge.textContent = info.source || "Built-in Default";
    badge.className = info.is_custom ? "chip ok mono" : "chip mono";
  }
}

async function openFlowTemplatesModal(initialStage = "plan") {
  try {
    const res = await api("/api/flow/templates", { cache: "no-store" });
    _flowTemplatesCache = res?.templates || {};
    _selectFlowTemplateStage(initialStage);
    $("#modal-flow-templates")?.classList.remove("hidden");
  } catch (err) {
    toast("Load Templates Failed", err.message, "err");
  }
}

async function saveFlowTemplateFromModal() {
  const txt = ($("#flow-tpl-editor")?.value || "");
  if (!txt.trim()) {
    toast("Empty Template", "Template content cannot be empty.", "err", 2500);
    return;
  }
  try {
    const res = await api("/api/flow/templates", {
      method: "POST",
      body: JSON.stringify({ stage: _flowTplActiveStage, content: txt }),
    });
    _flowTemplatesCache = res?.templates || _flowTemplatesCache;
    _selectFlowTemplateStage(_flowTplActiveStage);
    toast("Template Saved 📐", `Saved custom ${_flowTplActiveStage}_template.md`, "ok", 2500);
  } catch (err) {
    toast("Save Template Failed", err.message, "err");
  }
}

async function resetFlowTemplateFromModal() {
  try {
    const res = await api("/api/flow/templates/reset", {
      method: "POST",
      body: JSON.stringify({ stage: _flowTplActiveStage }),
    });
    _flowTemplatesCache = res?.templates || _flowTemplatesCache;
    _selectFlowTemplateStage(_flowTplActiveStage);
    toast("Template Reset ↺", `Restored default template for ${_flowTplActiveStage}.md`, "ok", 2500);
  } catch (err) {
    toast("Reset Template Failed", err.message, "err");
  }
}

async function openFlowConfigModal() {
  try {
    const res = await api("/api/flow/config");
    const c = res?.config || {};
    if ($("#flow-cfg-upstream-url")) $("#flow-cfg-upstream-url").value = c.upstream_url || "https://github.com/github/spec-kit.git";
    if ($("#flow-cfg-sync-days")) $("#flow-cfg-sync-days").value = String(c.auto_sync_days ?? 7);
    if ($("#flow-cfg-docs-subdir")) $("#flow-cfg-docs-subdir").value = c.docs_export_subdir || "specs";
    if ($("#flow-cfg-auto-inject")) $("#flow-cfg-auto-inject").checked = c.auto_inject_to_ai !== false;
    const stEl = $("#flow-cfg-sync-status");
    if (stEl) {
      stEl.textContent = c.last_synced_at
        ? `Upstream synced at ${c.last_synced_at} (${c.upstream_cloned ? "cloned locally" : "fallback active"}).`
        : "Upstream templates: not synced yet (offline built-in templates active).";
    }
    $("#modal-flow-config")?.classList.remove("hidden");
  } catch (err) {
    toast("Load Config Failed", err.message, "err");
  }
}

async function saveFlowConfigFromModal() {
  try {
    await api("/api/flow/config", {
      method: "POST",
      body: JSON.stringify({
        upstream_url: ($("#flow-cfg-upstream-url")?.value || "").trim(),
        auto_sync_days: parseInt($("#flow-cfg-sync-days")?.value || "7", 10),
        docs_export_subdir: ($("#flow-cfg-docs-subdir")?.value || "specs").trim(),
        auto_inject_to_ai: Boolean($("#flow-cfg-auto-inject")?.checked),
      }),
    });
    $("#modal-flow-config")?.classList.add("hidden");
    toast("Spec-Kit Config Saved ⚙", "Saved to config/overlay/speckit/config.json", "ok", 2500);
  } catch (err) {
    toast("Save Config Failed", err.message, "err");
  }
}

async function syncFlowUpstreamSpecKit() {
  const btn = $("#btn-flow-sync-upstream");
  const stEl = $("#flow-cfg-sync-status");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Syncing…"; }
  if (stEl) stEl.textContent = "Shallow-cloning / pulling github/spec-kit (--depth 1)…";
  try {
    const res = await api("/api/flow/sync-upstream", { method: "POST" });
    if (stEl) stEl.textContent = `✓ Synced (${res.action}) at ${res.synced_at} · ${res.templates_count || 0} template(s).`;
    toast("Spec-Kit Synced ⟳", `Synced upstream templates (${res.templates_count || 0} files).`, "ok", 3500);
  } catch (err) {
    if (stEl) stEl.textContent = `✕ ${err.message}`;
    toast("Upstream Sync Failed", err.message, "err", 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "⟳ Sync Spec-Kit"; }
  }
}

/* ---------------- Spec-Kit Features Browser, Search, Pin & Archive ---------------- */

function _updateFlowBrowserCounts(counts, projects) {
  const c = counts || _flowCounts || {};
  const map = {
    "#flow-total-count": c.total ?? 0,
    "#flow-cnt-total": c.total ?? 0,
    "#flow-cnt-active": c.active ?? 0,
    "#flow-cnt-pinned": c.pinned ?? 0,
    "#flow-cnt-outdated": c.outdated ?? 0,
    "#flow-cnt-failed": c.failed ?? 0,
    "#flow-cnt-done": c.done ?? 0,
    "#flow-cnt-archived": c.archived ?? 0,
  };
  for (const [sel, val] of Object.entries(map)) {
    const el = $(sel);
    if (el) el.textContent = String(val);
  }
  const pSel = $("#flow-browser-project");
  if (pSel && Array.isArray(projects)) {
    const prev = _flowBrowserProject;
    pSel.innerHTML = `<option value="">All Projects (${projects.length})</option>` +
      projects.map(p => `<option value="${esc(p)}" ${p === prev ? "selected" : ""}>${esc(p)}</option>`).join("");
  }
}

async function openFlowBrowserModal() {
  $("#modal-flow-browser")?.classList.remove("hidden");
  const inp = $("#flow-browser-search");
  if (inp) {
    inp.value = _flowBrowserQuery;
    setTimeout(() => inp.focus(), 20);
  }
  await loadFlowBrowserList();
}

async function loadFlowBrowserList() {
  const listEl = $("#flow-browser-list");
  if (!listEl) return;
  try {
    const params = new URLSearchParams();
    if (_flowBrowserQuery.trim()) params.set("q", _flowBrowserQuery.trim());
    if (_flowBrowserStatus) params.set("status", _flowBrowserStatus);
    if (_flowBrowserProject) params.set("project", _flowBrowserProject);
    const res = await api(`/api/flow/features?${params.toString()}`);
    const items = Array.isArray(res.features) ? res.features : [];
    _flowCounts = res.counts || _flowCounts;
    _flowProjects = Array.isArray(res.projects) ? res.projects : _flowProjects;
    _updateFlowBrowserCounts(_flowCounts, _flowProjects);

    if (!items.length) {
      listEl.innerHTML = `<div class="meta" style="padding:24px;text-align:center;">No matching Spec-Kit features found.</div>`;
      return;
    }

    const curSlug = _flowCurrent?.meta?.slug || "";
    listEl.innerHTML = items.map(f => {
      const states = f.stage_states || {};
      const isOut = Boolean(f.outdated?.plan || f.outdated?.tasks);
      const isFail = states.verify === "failed";
      const isDone = states.report === "done" || states.verify === "done";
      const badges = [];
      if (f.slug === curSlug) badges.push(`<span class="chip" style="font-size:10px;background:rgba(88,166,255,0.22);color:#58a6ff;border-color:rgba(88,166,255,0.55);font-weight:700;">▶ Active Now</span>`);
      if (f.archived) badges.push(`<span class="chip" style="font-size:10px;">📦 Archived</span>`);
      if (isOut && !f.archived) badges.push(`<span class="chip" style="font-size:10px;color:#e3b341;border-color:rgba(227,179,65,0.5);">⚠ Outdated</span>`);
      if (isFail && !f.archived) badges.push(`<span class="chip" style="font-size:10px;color:#f85149;border-color:rgba(248,81,73,0.5);">❌ Failed</span>`);
      if (isDone && !f.archived) badges.push(`<span class="chip ok" style="font-size:10px;">✅ Done</span>`);
      if (f.rtc_id) badges.push(`<span class="chip mono" style="font-size:10px;color:#e3b341;">🎫 RTC ${esc(f.rtc_id)}</span>`);
      if (f.gerrit_cl) badges.push(`<span class="chip mono" style="font-size:10px;color:#58a6ff;">🔗 CL #${esc(f.gerrit_cl)}</span>`);
      if (f.project) badges.push(`<span class="chip mono" style="font-size:10px;">#${esc(f.project)}${f.aosp_version ? "/" + esc(f.aosp_version) : ""}</span>`);
      if (f.tasks_total) badges.push(`<span class="chip mono" style="font-size:10px;">☑ ${f.tasks_done}/${f.tasks_total}</span>`);

      const isCurrent = f.slug === curSlug;
      return `
        <div class="flow-card flow-browser-item" data-slug="${esc(f.slug)}"
          style="padding:9px 12px;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;cursor:pointer;${isCurrent ? "border-color:var(--accent);" : ""}${f.archived ? "opacity:0.7;" : ""}">
          <div style="flex:1;min-width:220px;">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:3px;">
              <span style="font-weight:600;font-size:12.5px;">${f.pinned ? "⭐ " : ""}${esc(f.title || f.slug)}</span>
              ${badges.join(" ")}
            </div>
            <div class="meta mono" style="font-size:10.5px;">${esc(f.slug)} · Updated ${esc((f.updated_at || "").replace("T", " ").replace("Z", ""))}</div>
          </div>
          <div style="display:flex;align-items:center;gap:4px;flex-shrink:0;">
            <button type="button" class="btn btn-xs ghost flow-br-pin" data-slug="${esc(f.slug)}" data-pin="${f.pinned ? "1" : "0"}"
              title="${f.pinned ? "Unpin" : "Pin to top"}" ${f.archived ? "disabled" : ""}>${f.pinned ? "⭐" : "☆"}</button>
            <button type="button" class="btn btn-xs ghost flow-br-arch" data-slug="${esc(f.slug)}" data-arch="${f.archived ? "1" : "0"}"
              title="${f.archived ? "Restore to Active" : "Archive feature"}">${f.archived ? "♻️ Restore" : "📦 Archive"}</button>
            <button type="button" class="btn btn-xs ghost flow-br-del" data-slug="${esc(f.slug)}" style="color:#f85149;" title="Delete feature">🗑</button>
          </div>
        </div>`;
    }).join("");

    listEl.querySelectorAll(".flow-browser-item").forEach(row => {
      row.addEventListener("click", async (e) => {
        if (e.target.closest("button")) return;
        const slug = row.dataset.slug;
        if (!slug) return;
        $("#modal-flow-browser")?.classList.add("hidden");
        await loadFlowFeatureDetail(slug);
      });
    });

    listEl.querySelectorAll(".flow-br-pin").forEach(btn => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const slug = btn.dataset.slug;
        const nextPin = btn.dataset.pin !== "1";
        try {
          await api(`/api/flow/features/${encodeURIComponent(slug)}/meta`, {
            method: "POST",
            body: JSON.stringify({ pinned: nextPin }),
          });
          await loadFlowFeatures(true);
          await loadFlowBrowserList();
        } catch (err) {
          toast("Pin Failed", err.message, "err", 3500);
        }
      });
    });

    listEl.querySelectorAll(".flow-br-arch").forEach(btn => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const slug = btn.dataset.slug;
        const nextArch = btn.dataset.arch !== "1";
        try {
          await api(`/api/flow/features/${encodeURIComponent(slug)}/meta`, {
            method: "POST",
            body: JSON.stringify({ archived: nextArch }),
          });
          toast(nextArch ? "Feature Archived 📦" : "Feature Restored ♻️", slug, "ok", 2200);
          await loadFlowFeatures(true);
          await loadFlowBrowserList();
        } catch (err) {
          toast("Archive Failed", err.message, "err", 3500);
        }
      });
    });

    listEl.querySelectorAll(".flow-br-del").forEach(btn => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const slug = btn.dataset.slug;
        if (!confirm(`Delete Spec-Kit feature "${slug}" permanently?`)) return;
        try {
          await api(`/api/flow/features/${encodeURIComponent(slug)}`, { method: "DELETE" });
          if (_flowCurrent?.meta?.slug === slug) {
            _flowCurrent = null;
            _flowDirty = false;
          }
          await loadFlowFeatures(true);
          await loadFlowBrowserList();
        } catch (err) {
          toast("Delete Failed", err.message, "err", 3500);
        }
      });
    });
  } catch (err) {
    listEl.innerHTML = `<div class="meta" style="padding:16px;color:#f85149;">✕ ${esc(err.message)}</div>`;
  }
}
