/* ============================================================================
   Telua Bugs — 5-Stage Bug-Fix & Cross-Team Integration Triage Workspace
   Mirrors the modern Flow · Spec-Kit layout:
     01 Evidence -> 02 Triage -> 03 Root Cause -> 04 Fix & Test -> 05 Verify & Docs
   ============================================================================ */

const BUG_STAGES = [
  { id: "evidence",   step: 1, icon: "📋", title: "Evidence",    subtitle: "Symptoms, Repro & Logcat",      file: "evidence.md" },
  { id: "triage",     step: 2, icon: "🔎", title: "Triage",      subtitle: "Logcat -> VectorDB Trace",      file: "triage.md" },
  { id: "root_cause", step: 3, icon: "🎯", title: "Root Cause",  subtitle: "5 Whys & Fix Options (A/B)",    file: "root_cause.md" },
  { id: "fix",        step: 4, icon: "🔧", title: "Fix & Test",  subtitle: "Code Fix + Regression Test",    file: "fix.md" },
  { id: "verify",     step: 5, icon: "🧪", title: "Verify & Docs", subtitle: "E2E Proof, Docs & Lesson",    file: "verify.md" },
];

let _bugsInited = false;
let _bugsList = [];
let _bugsCurrent = null;
let _bugsSelectedStage = "evidence";
let _bugsViewMode = "edit"; // "edit" | "preview"
let _bugsPopoutWin = null;
let _bugsPopoutWatchdog = null;

function _bugStageMeta(id) {
  return BUG_STAGES.find(s => s.id === id) || BUG_STAGES[0];
}

function _bugStageState(stageId) {
  return String(_bugsCurrent?.meta?.stages?.[stageId] || "idle").toLowerCase();
}

function _bugStageUnlocked(stageId) {
  if (!_bugsCurrent?.meta) return stageId === "evidence";
  const idx = BUG_STAGES.findIndex(s => s.id === stageId);
  if (idx <= 0) return true;
  for (let i = 0; i < idx; i++) {
    const st = _bugStageState(BUG_STAGES[i].id);
    if (st !== "approved" && st !== "done") return false;
  }
  return true;
}

function _bugStageReadOnly(stageId) {
  if (!_bugsCurrent?.meta) return false;
  const st = _bugStageState(stageId);
  return st === "approved" || st === "done";
}

function initBugsTab() {
  if (!_bugsInited) {
    _bugsInited = true;
    _wireBugsEvents();
  }
  loadBugsWorkspace();
}

function _wireBugsEvents() {
  $("#bugs-select")?.addEventListener("change", async (e) => {
    const slug = e.target.value;
    if (slug) await selectBugWorkspace(slug);
  });
  $("#btn-bugs-new")?.addEventListener("click", openBugsNewModal);
  $("#btn-bugs-import-logcat-top")?.addEventListener("click", () => {
    if (!_bugsCurrent?.meta?.slug) {
      toast("Add Logcat", "Create or select a Bug workspace first (click ➕ New Bug).", "warn", 3000);
      return;
    }
    openBugsCompareLogcatModal();
  });
  $("#btn-bugs-dumpsys-compare-top")?.addEventListener("click", openBugsDumpsysCompareModal);
  $("#btn-bugs-ds-close")?.addEventListener("click", () => $("#modal-bugs-compare-dumpsys")?.classList.add("hidden"));
  $("#btn-bugs-ds-cancel")?.addEventListener("click", () => $("#modal-bugs-compare-dumpsys")?.classList.add("hidden"));
  $("#btn-bugs-ds-cap-before")?.addEventListener("click", () => captureBugsDumpsysSide("before"));
  $("#btn-bugs-ds-cap-after")?.addEventListener("click", () => captureBugsDumpsysSide("after"));
  $("#btn-bugs-ds-run-step")?.addEventListener("click", runBugsDumpsysStep2);
  $("#btn-bugs-ds-compare")?.addEventListener("click", () => submitBugsDumpsysCompare("manual", ""));
  $("#btn-bugs-ds-auto3")?.addEventListener("click", () => submitBugsDumpsysCompare("auto_3step", ""));
  $("#btn-bugs-ds-append-ev")?.addEventListener("click", () => submitBugsDumpsysCompare("manual", "evidence"));
  $("#btn-bugs-ds-append-ver")?.addEventListener("click", () => submitBugsDumpsysCompare("manual", "verify"));
  $("#bugs-ds-before-file")?.addEventListener("change", (e) => _loadDumpsysFileInto(e, "before"));
  $("#bugs-ds-after-file")?.addEventListener("change", (e) => _loadDumpsysFileInto(e, "after"));
  $("#bugs-ds-target-preset")?.addEventListener("change", (e) => {
    const val = e.target.value;
    if (val && $("#bugs-ds-target")) $("#bugs-ds-target").value = val;
  });
  $("#bugs-ds-step-preset")?.addEventListener("change", (e) => {
    const val = e.target.value;
    if (val && $("#bugs-ds-step-cmd")) $("#bugs-ds-step-cmd").value = val;
  });
  $("#btn-bugs-new-close")?.addEventListener("click", () => $("#modal-bugs-new")?.classList.add("hidden"));
  $("#btn-bugs-new-cancel")?.addEventListener("click", () => $("#modal-bugs-new")?.classList.add("hidden"));
  $("#btn-bugs-new-submit")?.addEventListener("click", submitNewBugModal);
  $("#btn-bugs-cmp-close")?.addEventListener("click", () => $("#modal-bugs-compare-logcat")?.classList.add("hidden"));
  $("#btn-bugs-cmp-cancel")?.addEventListener("click", () => $("#modal-bugs-compare-logcat")?.classList.add("hidden"));
  $("#btn-bugs-cmp-preview")?.addEventListener("click", () => submitBugsCompareLogcat(false));
  $("#btn-bugs-cmp-submit")?.addEventListener("click", () => submitBugsCompareLogcat(true));
  $("#bugs-new-logcat-file")?.addEventListener("change", async (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    try {
      const txt = await f.text();
      const lines = txt.split(/\r?\n/);
      // Keep up to 150 lines (preferring error/warn lines if huge file)
      let picked = lines;
      if (lines.length > 150) {
        const errs = lines.filter(l => /\s[EWF]\s|\s[EWF]\/|Exception|FATAL|avc:\s*denied|timeout/i.test(l));
        picked = errs.length >= 10 ? errs.slice(-150) : lines.slice(-150);
      }
      const ta = $("#bugs-new-logcat");
      if (ta) ta.value = picked.join("\n");
      toast("Logcat Loaded 📂", `Loaded ${picked.length} line(s) from ${f.name}.`, "ok", 2800);
    } catch (err) {
      toast("Read Log File Failed", err.message, "err");
    } finally {
      e.target.value = "";
    }
  });
  $("#btn-bugs-refresh")?.addEventListener("click", () => loadBugsWorkspace(_bugsCurrent?.meta?.slug));
  $("#btn-bugs-delete")?.addEventListener("click", deleteCurrentBugWorkspace);
  $("#btn-bugs-export-rst")?.addEventListener("click", () => exportCurrentBugToDocs(true));

  $("#btn-bugs-view-edit")?.addEventListener("click", () => setBugsViewMode("edit"));
  $("#btn-bugs-view-preview")?.addEventListener("click", () => setBugsViewMode("preview"));
  $("#btn-bugs-full-view")?.addEventListener("click", openBugsFullViewWindow);
  $("#btn-bugs-save-artifact")?.addEventListener("click", () => saveCurrentBugArtifact(false));
  $("#btn-bugs-approve-next")?.addEventListener("click", approveAndAdvanceBugStage);
  $("#btn-bugs-reject-prev")?.addEventListener("click", rejectCurrentBugStage);
  $("#btn-bugs-reopen")?.addEventListener("click", reopenCurrentBugFinalStage);

  $("#btn-bugs-send-ai-note")?.addEventListener("click", () => {
    const inp = $("#bugs-ai-note");
    const note = (inp?.value || "").trim();
    if (!note) {
      toast("Custom Instruction", "Enter an instruction for AI Agent first.", "warn", 2500);
      return;
    }
    if (inp) inp.value = "";
    launchBugAIAgent("custom", note);
  });
  $("#bugs-ai-note")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      $("#btn-bugs-send-ai-note")?.click();
    }
  });
  $("#bugs-artifact-editor")?.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      saveCurrentBugArtifact(false);
    }
  });
}

async function loadBugsWorkspace(preferredSlug = null) {
  try {
    const res = await api("/api/bugs", { cache: "no-store" });
    _bugsList = Array.isArray(res?.bugs) ? res.bugs : [];
    const sel = $("#bugs-select");
    const cnt = $("#bugs-total-count");
    if (cnt) cnt.textContent = String(_bugsList.length);
    if (sel) {
      if (!_bugsList.length) {
        sel.innerHTML = `<option value="">— No bugs yet (click ➕ New Bug) —</option>`;
      } else {
        sel.innerHTML = _bugsList.map(b => {
          const sev = b.severity || "P2";
          const idTag = b.bug_id ? `[${b.bug_id}] ` : "";
          const done = b.stages?.verify === "approved" || b.stages?.verify === "done";
          return `<option value="${esc(b.slug)}">${done ? "✅ " : "🐛 "}[${esc(sev)}] ${esc(idTag)}${esc(b.title)}</option>`;
        }).join("");
      }
    }
    const target = preferredSlug
      || _bugsCurrent?.meta?.slug
      || localStorage.getItem("telua_bugs_last_slug")
      || (_bugsList[0]?.slug || "");
    if (target && _bugsList.some(b => b.slug === target)) {
      if (sel) sel.value = target;
      await selectBugWorkspace(target);
    } else if (_bugsList.length) {
      if (sel) sel.value = _bugsList[0].slug;
      await selectBugWorkspace(_bugsList[0].slug);
    } else {
      _bugsCurrent = null;
      renderBugsAll();
    }
  } catch (err) {
    toast("Bugs Load Error", err.message, "err");
  }
}

async function selectBugWorkspace(slug) {
  try {
    const res = await api(`/api/bugs/${encodeURIComponent(slug)}`, { cache: "no-store" });
    _bugsCurrent = res?.bug || null;
    if (_bugsCurrent?.meta?.slug) {
      try { localStorage.setItem("telua_bugs_last_slug", _bugsCurrent.meta.slug); } catch {}
      _bugsSelectedStage = _bugsCurrent.meta.current_stage || "evidence";
      if (!_bugStageUnlocked(_bugsSelectedStage)) _bugsSelectedStage = "evidence";
    }
    renderBugsAll();
  } catch (err) {
    toast("Load Bug Failed", err.message, "err");
  }
}

function renderBugsAll() {
  renderBugsStepper();
  renderBugsEditorPane();
  renderBugsRightPane();
}

function renderBugsStepper() {
  const canvas = $("#bugs-canvas");
  const fill = $("#bugs-progress-fill");
  const lbl = $("#bugs-progress-label");
  const badge = $("#bugs-status-badge");
  if (!canvas) return;

  let doneCount = 0;
  BUG_STAGES.forEach(st => {
    const sv = _bugStageState(st.id);
    if (sv === "approved" || sv === "done") doneCount++;
  });
  const pct = Math.round((doneCount / BUG_STAGES.length) * 100);
  if (fill) fill.style.width = `${pct}%`;
  if (lbl) lbl.textContent = `${doneCount}/${BUG_STAGES.length} · ${pct}%`;

  if (badge) {
    if (!_bugsCurrent?.meta) {
      badge.textContent = "Ready";
    } else {
      const m = _bugsCurrent.meta;
      const curMeta = _bugStageMeta(_bugsSelectedStage);
      const tStr = m.tasks_total ? ` · ☑ ${m.tasks_done || 0}/${m.tasks_total}` : "";
      badge.textContent = `[${m.severity || "P2"}] Step 0${curMeta.step} ${curMeta.title}${tStr}`;
    }
  }

  canvas.innerHTML = BUG_STAGES.map((st, idx) => {
    const sv = _bugStageState(st.id);
    const unlocked = _bugStageUnlocked(st.id);
    const selected = st.id === _bugsSelectedStage;
    const isDone = sv === "approved" || sv === "done";
    const cls = [
      "flow-node",
      selected ? "selected" : "",
      isDone ? "done" : (sv === "active" ? "active" : ""),
      !unlocked ? "locked" : "",
    ].filter(Boolean).join(" ");
    const tip = !unlocked
      ? `Locked — approve Step 0${idx} first`
      : `Step 0${st.step} ${st.title} (${st.file}) — ${st.subtitle}`;
    const statusIcon = !unlocked ? "🔒" : (isDone ? "✅" : st.icon);
    const arrow = idx < BUG_STAGES.length - 1 ? `<span class="flow-arrow">→</span>` : "";
    return `
      <button type="button" class="${cls}" data-bug-stage="${st.id}" ${!unlocked ? 'aria-disabled="true"' : ""}>
        <span class="flow-node-step">0${st.step}</span>
        <span class="flow-node-icon">${statusIcon}</span>
        <span class="flow-node-title">${esc(st.title)}</span>
        <span class="flow-node-tip">${esc(tip)}</span>
      </button>${arrow}
    `;
  }).join("");

  canvas.querySelectorAll("[data-bug-stage]").forEach(btn => {
    btn.addEventListener("click", () => {
      const stId = btn.dataset.bugStage;
      if (!_bugStageUnlocked(stId)) {
        toast("Stage Locked 🔒", "Approve the current stage first before advancing.", "warn", 2600);
        return;
      }
      _bugsSelectedStage = stId;
      renderBugsAll();
    });
  });

  // Reject banner
  const rBanner = $("#bugs-reject-banner");
  const rText = $("#bugs-reject-banner-text");
  const note = _bugsCurrent?.meta?.reject_note || "";
  if (rBanner && rText) {
    rBanner.classList.toggle("hidden", !note);
    if (note) rText.textContent = `↩ ${note}`;
  }
}

function setBugsViewMode(mode) {
  const ro = _bugStageReadOnly(_bugsSelectedStage);
  if (mode === "edit" && ro) {
    toast("Read-Only Stage 🔒", "Approved stages are read-only. Click ↩ Reject ← Prev on the next stage (or 🔓 Re-open on Step 05) to edit.", "info", 3200);
    return;
  }
  _bugsViewMode = mode;
  renderBugsEditorPane();
}

function renderBugsEditorPane() {
  const stMeta = _bugStageMeta(_bugsSelectedStage);
  const sv = _bugStageState(_bugsSelectedStage);
  const ro = _bugStageReadOnly(_bugsSelectedStage);
  const hasBug = Boolean(_bugsCurrent?.meta);

  if (ro && _bugsViewMode === "edit") _bugsViewMode = "preview";

  const titleEl = $("#bugs-stage-title");
  if (titleEl) titleEl.textContent = `${stMeta.icon} Step 0${stMeta.step}: ${stMeta.title}`;
  const fileChip = $("#bugs-stage-file-chip");
  if (fileChip) fileChip.textContent = stMeta.file;
  const stChip = $("#bugs-stage-state-chip");
  if (stChip) {
    stChip.textContent = sv.toUpperCase();
    stChip.className = `chip ${sv === "approved" || sv === "done" ? "ok" : (sv === "failed" ? "err" : "")}`;
  }

  const editBtn = $("#btn-bugs-view-edit");
  const prevBtn = $("#btn-bugs-view-preview");
  const saveBtn = $("#btn-bugs-save-artifact");
  const approveBtn = $("#btn-bugs-approve-next");
  const rejectBtn = $("#btn-bugs-reject-prev");
  const reopenBtn = $("#btn-bugs-reopen");

  if (editBtn) {
    editBtn.classList.toggle("hidden", ro);
    editBtn.classList.toggle("active", !ro && _bugsViewMode === "edit");
  }
  if (prevBtn) {
    prevBtn.classList.toggle("active", _bugsViewMode === "preview");
  }
  if (saveBtn) saveBtn.classList.toggle("hidden", !hasBug || ro);
  if (approveBtn) {
    approveBtn.classList.toggle("hidden", !hasBug || ro);
    approveBtn.textContent = stMeta.step === BUG_STAGES.length ? "✅ Mark Resolved" : "✅ Approve & Next";
  }
  if (rejectBtn) {
    const showReject = hasBug && !ro && stMeta.step > 1;
    rejectBtn.classList.toggle("hidden", !showReject);
  }
  if (reopenBtn) {
    const showReopen = hasBug && ro && stMeta.id === "verify";
    reopenBtn.classList.toggle("hidden", !showReopen);
  }

  const ta = $("#bugs-artifact-editor");
  const pv = $("#bugs-artifact-preview");
  const content = _bugsCurrent?.artifacts?.[_bugsSelectedStage] ?? "";
  if (ta) {
    ta.value = content;
    ta.readOnly = ro || !hasBug;
    ta.classList.toggle("hidden", _bugsViewMode !== "edit");
  }
  if (pv) {
    pv.classList.toggle("hidden", _bugsViewMode !== "preview");
    if (_bugsViewMode === "preview") {
      _renderBugMarkdownPreview(pv, content);
    }
  }
}

function _renderBugMarkdownPreview(box, raw) {
  if (!box) return;
  if (!String(raw || "").trim()) {
    box.innerHTML = `<div class="meta" style="padding:18px;text-align:center;">(Empty artifact — edit manually or click an AI action on the right)</div>`;
    return;
  }
  const lines = String(raw).split(/\r?\n/);
  let html = "";
  let inCode = false;
  let codeLang = "";
  let codeBuf = [];
  let taskIdx = 0;

  const fmtInline = (s) => {
    let out = esc(s);
    out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, `<a href="$2" target="_blank" rel="noopener">$1 ↗</a>`);
    out = out.replace(/`([A-Za-z0-9_./\\-]+\.(?:java|kt|aidl|cpp|cc|c|h|hpp|py|js|ts|xml|bp|mk|sh|rst|md|json))`/g,
      `<code class="mono flow-jump-file" data-file="$1" style="cursor:pointer;text-decoration:underline;color:var(--accent);" title="Open in Visual Code">$1</code>`);
    out = out.replace(/`([^`]+)`/g, `<code class="mono">$1</code>`);
    out = out.replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
    return out;
  };

  for (const ln of lines) {
    const tr = ln.trim();
    if (tr.startsWith("```")) {
      if (!inCode) {
        inCode = true;
        codeLang = tr.slice(3).trim();
        codeBuf = [];
      } else {
        inCode = false;
        if (codeLang.toLowerCase() === "mermaid") {
          html += `<div class="mermaid-block flow-mmd-white" style="margin:10px 0;padding:12px 14px;background:#ffffff;color:#111827;border:1px solid #d0d7de;border-radius:8px;overflow-x:auto;"><div class="mermaid">${esc(codeBuf.join("\n"))}</div></div>`;
        } else {
          html += `<pre class="mono" style="margin:8px 0;padding:8px 10px;border-radius:6px;background:var(--bg);border:1px solid var(--border);overflow-x:auto;font-size:11.5px;"><code>${esc(codeBuf.join("\n"))}</code></pre>`;
        }
      }
      continue;
    }
    if (inCode) { codeBuf.push(ln); continue; }
    const mChk = ln.match(/^\s*[-*]\s+\[([ xX])\]\s+(.*)$/);
    if (mChk && _bugsSelectedStage === "fix") {
      const done = mChk[1].toLowerCase() === "x";
      const curIdx = taskIdx++;
      html += `<label style="display:flex;align-items:flex-start;gap:7px;padding:3px 0;cursor:pointer;"><input type="checkbox" class="bug-task-cb" data-idx="${curIdx}" ${done ? "checked" : ""} style="margin-top:3px;"><span style="${done ? "text-decoration:line-through;opacity:0.7;" : ""}">${fmtInline(mChk[2])}</span></label>`;
      continue;
    }
    const mH = tr.match(/^(#{1,4})\s+(.+)$/);
    if (mH) {
      const lvl = mH[1].length;
      const sz = lvl === 1 ? "16px" : (lvl === 2 ? "14px" : "12.5px");
      html += `<div style="font-size:${sz};font-weight:700;margin:10px 0 4px;color:var(--text);">${fmtInline(mH[2])}</div>`;
    } else if (!tr) {
      html += `<div style="height:6px;"></div>`;
    } else if (tr.startsWith("- ") || tr.startsWith("* ")) {
      html += `<div style="padding-left:14px;">• ${fmtInline(tr.slice(2))}</div>`;
    } else {
      html += `<div>${fmtInline(ln)}</div>`;
    }
  }
  box.innerHTML = html;

  if (window.mermaid && box.querySelector(".mermaid")) {
    try {
      window.mermaid.initialize({
        startOnLoad: false,
        theme: "default",
        securityLevel: "loose",
        flowchart: { useMaxWidth: false, htmlLabels: true, nodeSpacing: 40, rankSpacing: 55, padding: 16 },
        sequence: { useMaxWidth: false, actorMargin: 50, boxMargin: 12, messageMargin: 35 },
      });
      const nodes = Array.from(box.querySelectorAll(".mermaid"));
      const renderSeq = Date.now();
      (async () => {
        for (let i = 0; i < nodes.length; i++) {
          const el = nodes[i];
          const src = (el.textContent || "").trim();
          if (!src) continue;
          try {
            const out = await window.mermaid.render(`bug_mmd_${renderSeq}_${i}`, src);
            el.innerHTML = out?.svg || "";
            const svg = el.querySelector("svg");
            if (svg) {
              const vb = (svg.getAttribute("viewBox") || "").trim().split(/[\s,]+/).map(Number);
              if (vb.length === 4 && vb[2] > 0 && vb[3] > 0) {
                svg.removeAttribute("width");
                svg.removeAttribute("height");
                svg.style.width = "100%";
                svg.style.maxWidth = `${Math.ceil(vb[2])}px`;
                svg.style.height = "auto";
                svg.style.maxHeight = "440px";
                svg.style.display = "block";
                svg.style.margin = "0 auto";
              }
            }
          } catch (err) {
            el.innerHTML = `<div style="color:#cf222e;font-size:11px;">⚠️ Mermaid error: ${esc(err?.message || String(err))}</div><pre class="mono">${esc(src)}</pre>`;
          }
        }
      })();
    } catch {}
  }

  box.querySelectorAll(".flow-jump-file").forEach(el => {
    el.addEventListener("click", () => {
      if (typeof _openFileInVisualCode === "function") _openFileInVisualCode(el.dataset.file || "");
    });
  });
  box.querySelectorAll(".bug-task-cb").forEach(cb => {
    cb.addEventListener("change", async () => {
      if (!_bugsCurrent?.meta?.slug) return;
      try {
        const res = await api(`/api/bugs/${encodeURIComponent(_bugsCurrent.meta.slug)}/toggle-task`, {
          method: "POST",
          body: JSON.stringify({ index: parseInt(cb.dataset.idx, 10), done: cb.checked }),
        });
        if (res?.bug) {
          _bugsCurrent = res.bug;
          renderBugsStepper();
        }
      } catch (err) {
        toast("Toggle Task Failed", err.message, "err");
      }
    });
  });
}

function renderBugsRightPane() {
  const sumEl = $("#bugs-meta-summary");
  const actEl = $("#bugs-stage-actions");
  const filesWrap = $("#bugs-linked-files-wrap");
  const filesEl = $("#bugs-linked-files");

  if (!_bugsCurrent?.meta) {
    if (sumEl) sumEl.textContent = "Create or select a bug workspace to start 5-stage cross-team triage, root cause analysis, regression testing, and Docs export.";
    if (actEl) actEl.innerHTML = `<button type="button" class="btn btn-xs primary" id="btn-bugs-empty-new">➕ New Bug</button>`;
    $("#btn-bugs-empty-new")?.addEventListener("click", openBugsNewModal);
    if (filesWrap) filesWrap.classList.add("hidden");
    return;
  }

  const m = _bugsCurrent.meta;
  if (sumEl) {
    sumEl.innerHTML =
      `<b>${esc(m.title)}</b> ` +
      `<span class="chip ${m.severity === "P0" || m.severity === "P1" ? "err" : ""}" style="font-size:10px;padding:0 5px;">${esc(m.severity || "P2")}</span>` +
      (m.bug_id ? ` · <code>${esc(m.bug_id)}</code>` : "") +
      (m.project ? ` · 🏷️ ${esc(m.project)}${m.aosp_version ? ` (${esc(m.aosp_version.toUpperCase())})` : ""}` : "") +
      (m.affected_teams ? `<br><span style="opacity:0.85;">Teams: ${esc(m.affected_teams)}</span>` : "") +
      (m.docs_rel_path ? `<br><span style="color:#3fb950;">📚 Docs: <code>${esc(m.docs_rel_path)}</code></span>` : "");
  }

  if (actEl) {
    const btns = [];
    if (_bugsSelectedStage === "evidence") {
      btns.push(`<button type="button" class="btn btn-xs" id="btn-bugs-pull-logcat" title="Capture recent ADB logcat from connected device">📱 Pull ADB Logcat</button>`);
      btns.push(`<button type="button" class="btn btn-xs" id="btn-bugs-compare-logcat" title="Upload 1 FAIL logcat (filtered extract) or 2 files (OK vs FAIL diff) in memory — raw files discarded">📂 Import / Compare Logcat</button>`);
      btns.push(`<button type="button" class="btn btn-xs primary" data-bug-ai="evidence">🤖 Organize Evidence with AI</button>`);
    } else if (_bugsSelectedStage === "triage") {
      btns.push(`<button type="button" class="btn btn-xs primary" data-bug-ai="triage">🤖 AI Cross-Team Triage (VectorDB + Logcat)</button>`);
    } else if (_bugsSelectedStage === "root_cause") {
      btns.push(`<button type="button" class="btn btn-xs primary" data-bug-ai="root_cause">🤖 AI Root Cause &amp; Fix Options (A/B)</button>`);
    } else if (_bugsSelectedStage === "fix") {
      btns.push(`<button type="button" class="btn btn-xs primary" data-bug-ai="fix">🤖 AI Implement Fix + Regression Test</button>`);
      btns.push(`<button type="button" class="btn btn-xs" id="btn-bugs-open-vscode">🧩 Open Visual Code</button>`);
    } else if (_bugsSelectedStage === "verify") {
      btns.push(`<button type="button" class="btn btn-xs primary" data-bug-ai="verify">🤖 AI Verify &amp; Draft Post-Mortem</button>`);
      btns.push(`<button type="button" class="btn btn-xs" id="btn-bugs-stage-export">📚 Sync &amp; Open in Docs (.rst)</button>`);
      btns.push(`<button type="button" class="btn btn-xs" data-bug-ai="save_lesson">🧠 Save Lesson to VectorDB</button>`);
    }
    actEl.innerHTML = btns.join("");
    actEl.querySelectorAll("[data-bug-ai]").forEach(b => {
      b.addEventListener("click", () => launchBugAIAgent(b.dataset.bugAi));
    });
    $("#btn-bugs-pull-logcat")?.addEventListener("click", pullAdbLogcatIntoEvidence);
    $("#btn-bugs-compare-logcat")?.addEventListener("click", openBugsCompareLogcatModal);
    $("#btn-bugs-open-vscode")?.addEventListener("click", () => switchTab("vscode"));
    $("#btn-bugs-stage-export")?.addEventListener("click", () => exportCurrentBugToDocs(true));
  }

  const refs = _bugsCurrent.referenced_files || [];
  if (filesWrap && filesEl) {
    filesWrap.classList.toggle("hidden", refs.length === 0);
    filesEl.innerHTML = refs.map(fp =>
      `<button type="button" class="btn btn-xs ghost mono bug-ref-file" data-file="${esc(fp)}" style="font-size:10px;padding:2px 6px;" title="Open ${esc(fp)} in Visual Code">${esc(fp.split("/").pop())}</button>`
    ).join("");
    filesEl.querySelectorAll(".bug-ref-file").forEach(b => {
      b.addEventListener("click", () => {
        if (typeof _openFileInVisualCode === "function") _openFileInVisualCode(b.dataset.file || "");
      });
    });
  }
}

async function openBugsNewModal() {
  $("#bugs-new-title").value = "";
  $("#bugs-new-id").value = "";
  $("#bugs-new-severity").value = "P1";
  $("#bugs-new-teams").value = "";
  $("#bugs-new-symptoms").value = "";
  $("#bugs-new-logcat").value = "";
  const projSel = $("#bugs-new-project");
  if (projSel) {
    try {
      const cfg = await api("/api/ai/mcp/config?lite=1", { cache: "no-store" });
      const projs = Array.isArray(cfg?.projects) ? cfg.projects : [];
      projSel.innerHTML = `<option value="">— Auto / Default —</option>` + projs.filter(p => p.enabled !== false).map(p =>
        `<option value="${esc(p.id)}">${esc(p.name || p.id)} (${esc(p.id)})</option>`
      ).join("");
    } catch {
      projSel.innerHTML = `<option value="">— Auto / Default —</option>`;
    }
  }
  $("#modal-bugs-new")?.classList.remove("hidden");
  setTimeout(() => $("#bugs-new-title")?.focus(), 40);
}

async function submitNewBugModal() {
  const payload = {
    title: ($("#bugs-new-title")?.value || "").trim(),
    bug_id: ($("#bugs-new-id")?.value || "").trim(),
    severity: $("#bugs-new-severity")?.value || "P1",
    project: $("#bugs-new-project")?.value || "",
    affected_teams: ($("#bugs-new-teams")?.value || "").trim(),
    symptoms: ($("#bugs-new-symptoms")?.value || "").trim(),
    logcat: ($("#bugs-new-logcat")?.value || "").trim(),
  };
  if (!payload.title && !payload.bug_id) {
    toast("New Bug", "Please enter a Bug Title or Bug ID.", "warn", 3000);
    return;
  }
  try {
    const res = await api("/api/bugs", { method: "POST", body: JSON.stringify(payload) });
    $("#modal-bugs-new")?.classList.add("hidden");
    toast("Bug Created 🐛", `Created workspace for "${res.bug?.meta?.title}".`, "ok", 3500);
    await loadBugsWorkspace(res.bug?.meta?.slug);
  } catch (err) {
    toast("Create Bug Failed", err.message, "err");
  }
}

async function saveCurrentBugArtifact(silent = false, extraState = null) {
  if (!_bugsCurrent?.meta?.slug) return false;
  if (_bugStageReadOnly(_bugsSelectedStage) && !extraState) {
    if (!silent) toast("Read-Only Stage 🔒", "Approved stage cannot be edited directly.", "warn", 2800);
    return false;
  }
  const content = $("#bugs-artifact-editor")?.value ?? "";
  try {
    const res = await api(`/api/bugs/${encodeURIComponent(_bugsCurrent.meta.slug)}/artifact`, {
      method: "POST",
      body: JSON.stringify({
        stage: _bugsSelectedStage,
        content,
        ...(extraState ? { stage_state: extraState } : {}),
      }),
    });
    if (res?.bug) _bugsCurrent = res.bug;
    if (!silent) toast("Saved 💾", `Saved ${_bugStageMeta(_bugsSelectedStage).file}`, "ok", 2200);
    renderBugsAll();
    return true;
  } catch (err) {
    toast("Save Failed", err.message, "err");
    return false;
  }
}

async function approveAndAdvanceBugStage() {
  if (!_bugsCurrent?.meta?.slug) return;
  const ok = await saveCurrentBugArtifact(true, "approved");
  if (!ok) return;
  const nextStage = _bugsCurrent?.meta?.current_stage || _bugsSelectedStage;
  _bugsSelectedStage = nextStage;
  _bugsViewMode = _bugStageReadOnly(nextStage) ? "preview" : "edit";
  renderBugsAll();
  toast("Stage Approved ✅", `Advanced to ${_bugStageMeta(nextStage).title}.`, "ok", 2600);
}

async function rejectCurrentBugStage() {
  if (!_bugsCurrent?.meta?.slug) return;
  const reason = window.prompt("Optional reason for rejecting back to previous stage:", "") ?? null;
  if (reason === null) return;
  try {
    const res = await api(`/api/bugs/${encodeURIComponent(_bugsCurrent.meta.slug)}/reject-stage`, {
      method: "POST",
      body: JSON.stringify({ stage: _bugsSelectedStage, reason }),
    });
    if (res?.bug) {
      _bugsCurrent = res.bug;
      _bugsSelectedStage = _bugsCurrent.meta.current_stage || "evidence";
      _bugsViewMode = "edit";
      renderBugsAll();
      toast("Returned to Previous Stage ↩", `Re-opened ${_bugStageMeta(_bugsSelectedStage).title} for revision.`, "info", 3200);
    }
  } catch (err) {
    toast("Reject Failed", err.message, "err");
  }
}

async function reopenCurrentBugFinalStage() {
  if (!_bugsCurrent?.meta?.slug) return;
  try {
    const res = await api(`/api/bugs/${encodeURIComponent(_bugsCurrent.meta.slug)}/reopen`, { method: "POST" });
    if (res?.bug) {
      _bugsCurrent = res.bug;
      _bugsSelectedStage = "verify";
      _bugsViewMode = "edit";
      renderBugsAll();
      toast("Re-opened 🔓", "Step 05 (Verify & Docs) is editable again.", "info", 2600);
    }
  } catch (err) {
    toast("Re-open Failed", err.message, "err");
  }
}

async function deleteCurrentBugWorkspace() {
  if (!_bugsCurrent?.meta?.slug) return;
  const ok = await confirmDialog({
    title: "Delete Bug Workspace?",
    message: `Permanently delete "${_bugsCurrent.meta.title}"?`,
    detail: "This removes all 5 stage Markdown files under config/overlay/bugs/. Exported Sphinx .rst docs are kept.",
    confirmText: "Delete",
    cancelText: "Cancel",
    icon: "🗑",
  });
  if (!ok) return;
  try {
    await api(`/api/bugs/${encodeURIComponent(_bugsCurrent.meta.slug)}`, { method: "DELETE" });
    _bugsCurrent = null;
    toast("Bug Deleted 🗑", "Workspace removed.", "ok", 2800);
    await loadBugsWorkspace();
  } catch (err) {
    toast("Delete Failed", err.message, "err");
  }
}

async function openBugsCompareLogcatModal() {
  if (!_bugsCurrent?.meta?.slug) return;
  const okInp = $("#bugs-cmp-ok-file");
  const failInp = $("#bugs-cmp-fail-file");
  if (okInp) okInp.value = "";
  if (failInp) failInp.value = "";
  $("#modal-bugs-compare-logcat")?.classList.remove("hidden");
}

async function submitBugsCompareLogcat(appendToEvidence = true) {
  if (!_bugsCurrent?.meta?.slug) return;
  const okFile = $("#bugs-cmp-ok-file")?.files?.[0];
  const failFile = $("#bugs-cmp-fail-file")?.files?.[0];
  if (!failFile) {
    toast("Import / Compare Logcat", "Please select at least the FAIL / Buggy logcat file.", "warn", 3500);
    return;
  }
  const btn = appendToEvidence ? $("#btn-bugs-cmp-submit") : $("#btn-bugs-cmp-preview");
  const prevEl = $("#bugs-cmp-preview");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Analyzing…"; }
  if (prevEl) prevEl.textContent = "⏳ Filtering & analyzing logcat in memory…";
  try {
    const fd = new FormData();
    if (okFile) fd.append("ok_file", okFile);
    fd.append("fail_file", failFile);
    fd.append("tags", ($("#bugs-cmp-tags")?.value || "").trim());
    fd.append("keywords", ($("#bugs-cmp-keywords")?.value || "").trim());
    fd.append("min_level", $("#bugs-cmp-level")?.value || "I");
    fd.append("append_to_evidence", appendToEvidence ? "1" : "0");

    const resp = await fetch(`/api/bugs/${encodeURIComponent(_bugsCurrent.meta.slug)}/compare-logcat`, {
      method: "POST",
      body: fd,
    });
    const rawTxt = await resp.text();
    let res = {};
    try { res = JSON.parse(rawTxt); } catch {
      if (resp.status === 404) {
        throw new Error("Backend endpoint /compare-logcat not loaded yet (HTTP 404) — please restart 'telua web' and try again.");
      }
      throw new Error(`HTTP ${resp.status}: ${rawTxt.slice(0, 140)}`);
    }
    if (!resp.ok || !res.ok) throw new Error(res.error || `HTTP ${resp.status}`);
    const d = res.diff || {};
    if (prevEl) prevEl.textContent = d.markdown || "(Empty diff)";
    if (!appendToEvidence) {
      toast("Diff Preview Ready 🔍", `${d.new_error_count || 0} error(s) · ${d.missing_event_count || 0} missing event(s).`, "info", 3500);
      return;
    }
    if (res.bug) _bugsCurrent = res.bug;
    _bugsSelectedStage = "evidence";
    $("#modal-bugs-compare-logcat")?.classList.add("hidden");
    renderBugsAll();
    toast(
      "Logcat Diff Ready ⚖️",
      `Found ${d.new_error_count || 0} new error(s) & ${d.missing_event_count || 0} missing event(s) — saved compactly to evidence.md (raw files discarded).`,
      "ok",
      5500,
    );
  } catch (err) {
    if (prevEl) prevEl.textContent = `❌ ${err.message}`;
    toast("Compare Logcat Failed ❌", err.message, "err", 5500);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = appendToEvidence ? "⚖️ Analyze & Append to Evidence" : "🔍 Preview Diff";
    }
  }
}

async function pullAdbLogcatIntoEvidence() {
  if (!_bugsCurrent?.meta?.slug) return;
  const btn = $("#btn-bugs-pull-logcat");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Pulling…"; }
  try {
    const res = await api(`/api/bugs/${encodeURIComponent(_bugsCurrent.meta.slug)}/pull-logcat`, {
      method: "POST",
      body: JSON.stringify({ lines: 120 }),
    });
    const ta = $("#bugs-artifact-editor");
    if (ta && res?.logcat) {
      ta.value = `${ta.value.trimEnd()}\n\n### Captured ADB Logcat\n\`\`\`text\n${res.logcat}\n\`\`\`\n`;
      await saveCurrentBugArtifact(true);
      toast("Logcat Captured 📱", "Appended recent ADB logcat to evidence.md.", "ok", 3500);
    }
  } catch (err) {
    toast("Pull Logcat Failed", err.message, "err", 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "📱 Pull ADB Logcat"; }
  }
}

/* ============================================================================
   3-Step Dumpsys Compare Modal (Step 1 Dump -> Step 2 Action -> Step 3 Dump & Diff)
   ============================================================================ */

function openBugsDumpsysCompareModal() {
  const hasBug = Boolean(_bugsCurrent?.meta?.slug);
  const evBtn = $("#btn-bugs-ds-append-ev");
  const verBtn = $("#btn-bugs-ds-append-ver");
  if (evBtn) evBtn.disabled = !hasBug;
  if (verBtn) verBtn.disabled = !hasBug;
  $("#modal-bugs-compare-dumpsys")?.classList.remove("hidden");
  loadBugsDumpsysPresets();
  setTimeout(() => $("#bugs-ds-target")?.focus(), 40);
}

async function loadBugsDumpsysPresets() {
  try {
    const res = await api("/api/bugs/dumpsys/presets", { cache: "no-store" });
    const tSel = $("#bugs-ds-target-preset");
    if (tSel && Array.isArray(res?.dumpsys_targets)) {
      const prev = tSel.value;
      tSel.innerHTML = `<option value="">— Select preset —</option>` + res.dumpsys_targets.map(
        p => `<option value="${esc(p.target)}">${esc(p.label)}</option>`
      ).join("");
      if (prev) tSel.value = prev;
    }
    const sSel = $("#bugs-ds-step-preset");
    if (sSel && Array.isArray(res?.step2_presets)) {
      const prevS = sSel.value;
      sSel.innerHTML = `<option value="">— Step 2 Preset (car / multi) —</option>` + res.step2_presets.map(
        p => `<option value="${esc(p.cmd)}">${esc(p.label)}</option>`
      ).join("");
      if (prevS) sSel.value = prevS;
    }
  } catch {
    // Non-blocking: user can still type target/command manually
  }
}

async function _loadDumpsysFileInto(e, side) {
  const f = e.target.files?.[0];
  if (!f) return;
  try {
    const txt = await f.text();
    const ta = $(side === "before" ? "#bugs-ds-before" : "#bugs-ds-after");
    const meta = $(side === "before" ? "#bugs-ds-before-meta" : "#bugs-ds-after-meta");
    if (ta) ta.value = txt;
    if (meta) meta.textContent = `(${txt.split(/\r?\n/).length} lines · ${f.name})`;
    toast("Dumpsys Loaded 📂", `Loaded ${f.name} into ${side.toUpperCase()}.`, "ok", 2500);
  } catch (err) {
    toast("Load File Failed", err.message, "err");
  } finally {
    e.target.value = "";
  }
}

async function captureBugsDumpsysSide(side) {
  const target = ($("#bugs-ds-target")?.value || "").trim();
  const serial = ($("#bugs-ds-serial")?.value || "").trim();
  if (!target) {
    toast("Dumpsys Target Required", "Enter a dumpsys target (e.g. power, audio, car_service).", "warn", 2800);
    $("#bugs-ds-target")?.focus();
    return;
  }
  const btn = $(side === "before" ? "#btn-bugs-ds-cap-before" : "#btn-bugs-ds-cap-after");
  const orig = btn?.textContent || "";
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Capturing…"; }
  try {
    const res = await api("/api/bugs/dumpsys/capture", {
      method: "POST",
      body: JSON.stringify({ target, serial }),
    });
    const ta = $(side === "before" ? "#bugs-ds-before" : "#bugs-ds-after");
    const meta = $(side === "before" ? "#bugs-ds-before-meta" : "#bugs-ds-after-meta");
    if (ta) ta.value = res.text || "";
    if (meta) meta.textContent = `(${res.line_count || 0} lines · ${new Date().toTimeString().slice(0, 8)})`;
    toast(`Step ${side === "before" ? "1" : "3"} Captured 📸`, `Captured ${res.line_count || 0} line(s) from dumpsys ${target}.`, "ok", 2800);
    // Auto-compare right away when Step 3 finishes and Step 1 already has data
    if (side === "after" && ($("#bugs-ds-before")?.value || "").trim()) {
      await submitBugsDumpsysCompare("manual", "");
    }
  } catch (err) {
    toast("Capture Dumpsys Failed ❌", err.message, "err", 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = orig; }
  }
}

async function runBugsDumpsysStep2() {
  const stepCmd = ($("#bugs-ds-step-cmd")?.value || "").trim();
  const serial = ($("#bugs-ds-serial")?.value || "").trim();
  const waitS = parseFloat($("#bugs-ds-wait")?.value || "1.5") || 0;
  const stEl = $("#bugs-ds-step-status");
  if (!stepCmd) {
    if (stEl) stEl.textContent = "ℹ️ No ADB command — perform manual action on DUT, then click Capture AFTER.";
    toast("Step 2 Manual Mode", "No ADB command entered — perform your action on DUT, then capture Step 3.", "info", 3200);
    return;
  }
  const btn = $("#btn-bugs-ds-run-step");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Running…"; }
  if (stEl) stEl.textContent = "⏳ Running Step 2 trigger…";
  try {
    const res = await api("/api/bugs/dumpsys/run-step", {
      method: "POST",
      body: JSON.stringify({ step_cmd: stepCmd, serial, wait_s: waitS }),
    });
    const sr = res.step_result || {};
    if (stEl) stEl.textContent = `✅ exit=${sr.exit_code ?? 0} (${sr.elapsed_ms ?? 0}ms)${sr.stdout ? " · " + sr.stdout.slice(0, 80) : ""}`;
    toast("Step 2 Trigger Done ▶", `Completed in ${sr.elapsed_ms ?? 0}ms. Now capture Step 3 AFTER.`, "ok", 3000);
  } catch (err) {
    if (stEl) stEl.textContent = `❌ ${err.message}`;
    toast("Step 2 Failed ❌", err.message, "err", 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "▶ Run Step 2"; }
  }
}

function _renderDumpsysDiffResult(d) {
  const view = $("#bugs-ds-diff-view");
  const stats = $("#bugs-ds-diff-stats");
  const banner = $("#bugs-ds-leak-banner");
  if (!d) return;

  if (stats) {
    const secNote = d.section ? ` · section="${d.section}"` : "";
    stats.textContent = `BEFORE ${d.before_lines || 0}L → AFTER ${d.after_lines || 0}L · +${d.added_count || 0} / -${d.removed_count || 0}${secNote}`;
  }

  if (banner) {
    const leaks = Array.isArray(d.leak_warnings) ? d.leak_warnings : [];
    const deltas = Array.isArray(d.counter_deltas) ? d.counter_deltas : [];
    if (leaks.length) {
      banner.classList.remove("hidden");
      banner.style.borderColor = "rgba(248,81,73,0.55)";
      banner.style.background = "rgba(248,81,73,0.12)";
      banner.innerHTML = `<b>⚠️ Potential State / Resource Leak (after &gt; before):</b> ` +
        leaks.map(w => `<code style="margin-right:8px;">${esc(w.label)}: ${w.before} → ${w.after} (+${w.delta})</code>`).join("");
    } else if (deltas.length) {
      banner.classList.remove("hidden");
      banner.style.borderColor = "rgba(56,139,253,0.45)";
      banner.style.background = "rgba(56,139,253,0.08)";
      banner.innerHTML = `<b>📊 Counter Deltas:</b> ` +
        deltas.map(c => `<code style="margin-right:8px;">${esc(c.label)}: ${c.before} → ${c.after} (${c.delta > 0 ? "+" : ""}${c.delta})</code>`).join("");
    } else {
      banner.classList.add("hidden");
      banner.innerHTML = "";
    }
  }

  if (!view) return;
  if (d.identical) {
    const secWarn = (d.section && (!d.section_found_before || !d.section_found_after))
      ? `\n⚠️ Section "${d.section}" found: BEFORE=${d.section_found_before}, AFTER=${d.section_found_after}`
      : "";
    view.innerHTML = `<span style="color:#3fb950;">✅ No state difference detected (BEFORE and AFTER match).</span>${esc(secWarn)}`;
    return;
  }

  const lines = Array.isArray(d.diff_lines) ? d.diff_lines : [];
  view.innerHTML = lines.map(ln => {
    let style = "display:block;padding:0 4px;";
    if (ln.startsWith("+++") || ln.startsWith("---")) {
      style += "color:var(--muted);font-weight:600;";
    } else if (ln.startsWith("@@")) {
      style += "color:#58a6ff;background:rgba(56,139,253,0.1);";
    } else if (ln.startsWith("+")) {
      style += "color:#3fb950;background:rgba(63,185,80,0.12);";
    } else if (ln.startsWith("-")) {
      style += "color:#f85149;background:rgba(248,81,73,0.12);";
    }
    return `<span style="${style}">${esc(ln)}</span>`;
  }).join("");
}

async function submitBugsDumpsysCompare(mode = "manual", appendStage = "") {
  const slug = _bugsCurrent?.meta?.slug || "_scratch";
  if (appendStage && slug === "_scratch") {
    toast("No Bug Selected", "Select or create a Bug workspace to append diff.", "warn", 3000);
    return;
  }
  const target = ($("#bugs-ds-target")?.value || "").trim();
  const section = ($("#bugs-ds-section")?.value || "").trim();
  const serial = ($("#bugs-ds-serial")?.value || "").trim();
  const stepCmd = ($("#bugs-ds-step-cmd")?.value || "").trim();
  const waitS = parseFloat($("#bugs-ds-wait")?.value || "1.5") || 0;
  const normalize = Boolean($("#bugs-ds-normalize")?.checked);
  const beforeText = $("#bugs-ds-before")?.value || "";
  const afterText = $("#bugs-ds-after")?.value || "";

  if (mode === "auto_3step" && !target) {
    toast("Dumpsys Target Required", "Enter a dumpsys target before running Auto 3-Step.", "warn", 2800);
    return;
  }
  if (mode !== "auto_3step" && !beforeText.trim() && !afterText.trim()) {
    toast("Snapshots Empty", "Capture or paste BEFORE and AFTER dumpsys first.", "warn", 2800);
    return;
  }

  const btnId = mode === "auto_3step"
    ? "#btn-bugs-ds-auto3"
    : (appendStage === "evidence" ? "#btn-bugs-ds-append-ev" : (appendStage === "verify" ? "#btn-bugs-ds-append-ver" : "#btn-bugs-ds-compare"));
  const btn = $(btnId);
  const orig = btn?.textContent || "";
  if (btn) { btn.disabled = true; btn.textContent = mode === "auto_3step" ? "⏳ Running 1→2→3…" : "⏳ Comparing…"; }

  try {
    const res = await api(`/api/bugs/${encodeURIComponent(slug)}/compare-dumpsys`, {
      method: "POST",
      body: JSON.stringify({
        mode,
        target,
        step_cmd: stepCmd,
        serial,
        section,
        normalize,
        wait_s: waitS,
        before_text: beforeText,
        after_text: afterText,
        append_stage: appendStage,
      }),
    });
    if (mode === "auto_3step") {
      if ($("#bugs-ds-before")) $("#bugs-ds-before").value = res.before_text || "";
      if ($("#bugs-ds-after")) $("#bugs-ds-after").value = res.after_text || "";
      if ($("#bugs-ds-before-meta")) $("#bugs-ds-before-meta").textContent = `(${(res.before_text || "").split(/\r?\n/).length} lines)`;
      if ($("#bugs-ds-after-meta")) $("#bugs-ds-after-meta").textContent = `(${(res.after_text || "").split(/\r?\n/).length} lines)`;
      const sr = res.step_result || {};
      if ($("#bugs-ds-step-status")) {
        $("#bugs-ds-step-status").textContent = sr.ok
          ? `✅ Step 2 exit=${sr.exit_code ?? 0} (${sr.elapsed_ms ?? 0}ms)`
          : `⚠️ Step 2 exit=${sr.exit_code ?? -1}: ${sr.error || ""}`;
      }
    }
    _renderDumpsysDiffResult(res.diff);

    if (appendStage && res.bug) {
      _bugsCurrent = res.bug;
      _bugsSelectedStage = appendStage;
      renderBugsAll();
      toast("Dumpsys Diff Saved 📎", `Appended compact diff to ${appendStage}.md.`, "ok", 3500);
    } else {
      const d = res.diff || {};
      const leakCnt = (d.leak_warnings || []).length;
      toast(
        leakCnt ? "State Leak Warning ⚠️" : "Dumpsys Diff Ready ⚖️",
        d.identical
          ? "BEFORE and AFTER match (no state diff)."
          : `+${d.added_count || 0} / -${d.removed_count || 0} changed line(s)${leakCnt ? ` · ${leakCnt} leak warning(s)` : ""}.`,
        leakCnt ? "warn" : "ok",
        3800,
      );
    }
  } catch (err) {
    toast("Dumpsys Compare Failed ❌", err.message, "err", 5000);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = orig; }
  }
}

async function exportCurrentBugToDocs(openInDocsTab = true) {
  if (!_bugsCurrent?.meta?.slug) {
    toast("Export to Docs", "Select a bug workspace first.", "warn", 2600);
    return;
  }
  await saveCurrentBugArtifact(true);
  try {
    const res = await api(`/api/bugs/${encodeURIComponent(_bugsCurrent.meta.slug)}/export-docs`, { method: "POST" });
    if (res?.bug) _bugsCurrent = res.bug;
    renderBugsRightPane();
    toast("Exported to Sphinx Docs 📚", `Saved ${res.rel_path} and registered in bugs/index.rst.`, "ok", 4500);
    if (openInDocsTab) {
      switchTab("docs");
      if (typeof loadDocsFiles === "function") {
        await loadDocsFiles();
      }
      if (res.rel_path && typeof openDocsFile === "function") {
        setTimeout(() => openDocsFile(res.rel_path), 250);
      }
    }
  } catch (err) {
    toast("Export to Docs Failed ❌", err.message, "err", 6500);
  }
}

async function openBugsFullViewWindow() {
  if (!_bugsCurrent?.meta) return;
  const raw = ($("#bugs-artifact-editor")?.value ?? _bugsCurrent.artifacts?.[_bugsSelectedStage]) || "";
  const temp = document.createElement("div");
  _renderBugMarkdownPreview(temp, raw);
  // Wait briefly for inline Mermaid SVGs if any
  await new Promise(r => setTimeout(r, 250));
  const payload = {
    type: "render",
    filename: `bugs/${_bugsCurrent.meta.slug}/${_bugStageMeta(_bugsSelectedStage).file}`,
    html: temp.innerHTML,
    theme: document.documentElement.getAttribute("data-theme") || "",
    updatedAt: new Date().toTimeString().slice(0, 8),
  };
  try { localStorage.setItem("telua_docs_preview_snapshot", JSON.stringify(payload)); } catch {}
  try {
    const bc = new BroadcastChannel("telua_docs_preview");
    bc.postMessage(payload);
    bc.close();
  } catch {}
  if (_bugsPopoutWin && !_bugsPopoutWin.closed) {
    _bugsPopoutWin.focus();
    return;
  }
  _bugsPopoutWin = window.open("/static/docs_preview.html", "telua_bugs_full_view", "width=1180,height=820,left=120,top=60");
  if (!_bugsPopoutWin) toast("Popup Blocked", "Allow popups to open Bug Full View.", "warn", 3500);
}

function launchBugAIAgent(mode, customNote = "") {
  if (!_bugsCurrent?.meta?.slug) return;
  const slug = _bugsCurrent.meta.slug;
  const m = _bugsCurrent.meta;
  const rejectNote = m.reject_note ? `\n⚠️ REVISION NOTE: ${m.reject_note}\n` : "";
  let prompt = "";

  if (mode === "evidence") {
    prompt =
      `[Bug-Fix Step 01: Evidence] for bug \`${slug}\` ("${m.title}"):\n` +
      `1. Call \`bug_read_context(slug="${slug}", stage="evidence")\`.\n` +
      `2. If \`evidence.md\` lacks logcat/dumpsys and an ADB device is connected, you may directly capture compact diagnostics via \`run_tel\` — prefer Telua CLI commands (\`telua dump <target>\`, \`telua car status\`, \`telua sec avc\`, \`telua sec privapp\`) or filtered \`adb logcat -d -v time -t 200 *:W\` / \`adb logcat -d -t 200 -s <RelevantTag>\` (ALWAYS use \`-d -t\` so it returns immediately and stays compact).\n` +
      `3. Organize the symptoms, repro steps, and highlight key error lines/stacktraces/SELinux denials/timestamps from the logcat.\n` +
      `4. If no device is connected and critical evidence (logcat, repro steps, or target module) is still missing, STOP and ask me ONE concise question with (A)/(B)/(C) options instead of guessing.\n` +
      `5. Save the structured evidence via \`bug_write_artifact(slug="${slug}", stage="evidence", content=...)\`.`;
  } else if (mode === "triage") {
    prompt =
      `[Bug-Fix Step 02: Cross-Team Integration Triage] for bug \`${slug}\` ("${m.title}"):${rejectNote}\n` +
      `1. Call \`bug_read_context(slug="${slug}", stage="triage")\` to read \`evidence.md\` and the Triage template. If more runtime proof is needed and an ADB device is connected, you may run targeted \`adb logcat -d -t 200 -s <Tag>\` or \`adb shell dumpsys <service>\` via \`run_tel\`.\n` +
      `2. Query VectorDB (\`search_knowledge\`) with exact log tags, error messages, class/method names from \`evidence.md\` to trace the full cross-team call chain (Sender Team A -> IPC/AIDL/HAL Contract -> Receiver Team B). Check \`get_file_git_history\` if relevant.\n` +
      `3. NO GUESSING: If VectorDB is unavailable/empty or target files cannot be found, STOP and ask me for the exact path/module.\n` +
      `4. Write \`triage.md\` with Event Timeline, Cross-Team Failure Sequence (Mermaid \`sequenceDiagram\` — quote labels containing \`()\` or \`&\`), and verified backticked file paths & symbols, then save via \`bug_write_artifact(slug="${slug}", stage="triage", content=...)\`.`;
  } else if (mode === "root_cause") {
    prompt =
      `[Bug-Fix Step 03: Root Cause & Fix Options] for bug \`${slug}\` ("${m.title}"):${rejectNote}\n` +
      `1. Call \`bug_read_context(slug="${slug}", stage="root_cause")\` and check Telua Clean Code skills (\`search_knowledge\`, \`get_telua_skill\`).\n` +
      `2. Pinpoint the exact root cause (\`file:line\`, owner module, 5 Whys) from real source files.\n` +
      `3. Present 2–3 Candidate Fix Options (Option A Recommended vs Option B) with Pros/Cons/Blast Radius in \`root_cause.md\` AND ask me to confirm the chosen fix if multiple viable options exist.\n` +
      `4. Include a concrete Regression Test + Manual E2E TX/RX \`logcat\` & \`dumpsys\` verification plan, and save via \`bug_write_artifact(slug="${slug}", stage="root_cause", content=...)\`.`;
  } else if (mode === "fix") {
    prompt =
      `[Bug-Fix Step 04: Implement Fix & Regression Unit Test] for bug \`${slug}\` ("${m.title}"):${rejectNote}\n` +
      `1. Call \`bug_read_context(slug="${slug}", stage="fix")\` and query VectorDB/Telua coding rules (\`search_knowledge\`, \`get_telua_skill\`) BEFORE editing any code.\n` +
      `2. If \`fix.md\` is empty, first write an ordered checklist (code fix + mandatory regression unit test reproducing the exact bug) via \`bug_write_artifact(slug="${slug}", stage="fix", content=...)\`.\n` +
      `3. Implement the fix and regression unit test cleanly using \`edit_file\` / \`write_file\`, obeying all Telua Clean Code rules.`;
  } else if (mode === "verify") {
    prompt =
      `[Bug-Fix Step 05: Verify & Post-Mortem] for bug \`${slug}\` ("${m.title}"):\n` +
      `1. Call \`bug_read_context(slug="${slug}", stage="verify")\`.\n` +
      `2. Run \`tel b\` / \`tel t\` via \`run_tel\` (in the target project directory) if requested, or analyze verification output, and draft \`verify.md\` with Build/Test results, Manual E2E TX/RX proof, and a concise Post-Mortem Lesson.\n` +
      `3. Save via \`bug_write_artifact(slug="${slug}", stage="verify", content=...)\`.`;
  } else if (mode === "save_lesson") {
    prompt =
      `[Bug-Fix Post-Mortem -> VectorDB] for bug \`${slug}\` ("${m.title}"):\n` +
      `1. Call \`bug_read_context(slug="${slug}")\` to read the confirmed root cause and post-mortem lesson.\n` +
      `2. Call \`save_training_knowledge\` to persist this verified Symptom -> Root Cause -> Prevention Rule into VectorDB so future AI reviews & plans avoid this bug.`;
  } else {
    prompt =
      `[Active Bug Context: \`${slug}\` ("${m.title}", stage=${_bugsSelectedStage})]\n` +
      `First call \`bug_read_context(slug="${slug}", stage="${_bugsSelectedStage}")\`, then address:\n${customNote}`;
  }

  switchTab("ai");
  setTimeout(() => {
    const inp = $("#ai-input");
    if (inp) {
      inp.value = prompt;
      inp.focus();
      if (typeof sendAIChat === "function") sendAIChat();
    }
  }, 120);
}
