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
/* AI MCP Skills, GitHub Private, Gerrit & ChromaDB — Knowledge sources, projects, AOSP versions, GitHub PAT, Gerrit HTTPS & VectorDB sync */
"use strict";

/* ---------------- MCP Skill & ChromaDB Integration ---------------- */
function switchAIMcpSubtab(sub = "sources") {
  const valid = ["sources", "git", "gerrit", "confluence", "rtc", "trello"];
  const target = valid.includes(sub) ? sub : "sources";
  document.querySelectorAll("#ai-cfg-pane-mcp .ai-mcp-subtab").forEach(btn => {
    const active = btn.dataset.aiMcpSubtab === target;
    btn.classList.toggle("active", active);
    btn.classList.toggle("primary", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  document.querySelectorAll("#ai-cfg-pane-mcp .ai-mcp-pane").forEach(pane => {
    pane.classList.toggle("hidden", pane.dataset.aiMcpPane !== target);
  });
}

function _syncAIMcpNewSourceTypeUI() {
  const isGit = ($("#ai-mcp-new-type")?.value || "folder") === "git";
  const row1 = $("#ai-mcp-new-row1");
  const row2 = $("#ai-mcp-new-row2");
  const urlInput = $("#ai-mcp-new-url");
  const pathInput = $("#ai-mcp-new-path");
  const branchWrap = $("#ai-mcp-new-branch-wrap");
  if (urlInput) urlInput.classList.toggle("hidden", !isGit);
  if (pathInput) pathInput.classList.toggle("hidden", isGit);
  if (branchWrap) branchWrap.classList.toggle("hidden", !isGit);
  if (row1) {
    row1.style.gridTemplateColumns = "1fr 1.8fr";
  }
  if (row2) {
    row2.style.gridTemplateColumns = isGit ? "1fr 1.15fr 180px 150px" : "1fr 1.15fr 150px";
  }
}

// Loaded exclusively from backend (/api/ai/mcp/config & /api/ai/mcp/sources) — no frontend hardcoding
let _aiProjects = [];
let _aiAospVersions = [];
let _aiMcpSources = [];
let _aiMcpSourcesLoaded = false;
let _aiMcpSourcesError = "";
let _aiMcpEditingSourceId = "";
let _aiChromaShards = [];

function renderAIChatContextSelects() {
  const projSel = $("#ai-chat-project");
  const verSel = $("#ai-chat-version");

  // Build map of friendly names from configured _aiProjects (respecting enabled flag)
  const projMeta = new Map();
  const disabledProjs = new Set();
  for (const p of _aiProjects) {
    const id = (p.id || "").trim().toLowerCase();
    if (!id) continue;
    if (p.enabled === false) {
      disabledProjs.add(id);
    } else {
      projMeta.set(id, p.name || p.id);
    }
  }

  // Collect projects that actually exist in enabled sources or VectorDB shards
  const activeProjCounts = new Map();
  const enabledSources = (_aiMcpSources || []).filter(s => s.enabled !== false);
  for (const s of enabledSources) {
    const pid = (s.project || "aosp_aaos").trim().toLowerCase();
    if (!pid || disabledProjs.has(pid)) continue;
    activeProjCounts.set(pid, (activeProjCounts.get(pid) || 0) + 1);
    if (!projMeta.has(pid)) projMeta.set(pid, pid);
  }
  for (const sh of (_aiChromaShards || [])) {
    if (sh.is_legacy) continue;
    const pid = (sh.project || "").trim().toLowerCase();
    if (!pid || disabledProjs.has(pid)) continue;
    if (!activeProjCounts.has(pid)) activeProjCounts.set(pid, 0);
    if (!projMeta.has(pid)) projMeta.set(pid, pid);
  }
  // If no sources/shards loaded yet, fall back to enabled _aiProjects
  const projectIds = activeProjCounts.size > 0
    ? Array.from(activeProjCounts.keys())
    : Array.from(projMeta.keys());

  let selectedProj = "";
  if (projSel) {
    let savedProj = "";
    try { savedProj = localStorage.getItem(AI_CHAT_PROJECT_KEY) || ""; } catch { /* ignore */ }
    const cur = projSel.dataset.initialized ? projSel.value : savedProj;
    selectedProj = projectIds.includes(cur) ? cur : "";
    projSel.innerHTML =
      `<option value="">All Projects (${projectIds.length})</option>` +
      projectIds.map(pid => {
        const label = projMeta.get(pid) || pid;
        const cnt = activeProjCounts.get(pid);
        const suffix = cnt ? ` (${cnt})` : "";
        return `<option value="${esc(pid)}" ${pid === selectedProj ? "selected" : ""}>${esc(label)}${suffix}</option>`;
      }).join("");
    projSel.dataset.initialized = "1";
  }

  // Build AOSP Version options that actually exist for the selected project (or all projects)
  if (verSel) {
    const verLabelMap = new Map();
    for (const v of _aiAospVersions) {
      if (v.id && v.id !== "auto") verLabelMap.set(v.id.toLowerCase(), v.name || v.id);
    }
    const existingVers = new Set();
    for (const s of enabledSources) {
      const sp = (s.project || "aosp_aaos").trim().toLowerCase();
      if (selectedProj && sp !== selectedProj) continue;
      const v = (s.aosp_version || "").trim().toLowerCase();
      if (v && v !== "auto") existingVers.add(v);
    }
    for (const sh of (_aiChromaShards || [])) {
      if (sh.is_legacy) continue;
      const sp = (sh.project || "").trim().toLowerCase();
      if (selectedProj && sp !== selectedProj) continue;
      const v = (sh.aosp_version || "").trim().toLowerCase();
      if (v && v !== "shared") existingVers.add(v);
    }
    const verIds = existingVers.size > 0
      ? Array.from(existingVers).sort()
      : Array.from(verLabelMap.keys());

    let savedVer = "";
    try { savedVer = localStorage.getItem(AI_CHAT_VERSION_KEY) || ""; } catch { /* ignore */ }
    const curVer = verSel.dataset.initialized ? verSel.value : savedVer;
    const selectedVer = verIds.includes(curVer) ? curVer : "";
    verSel.innerHTML =
      `<option value="">All AOSP Versions</option>` +
      verIds.map(vid =>
        `<option value="${esc(vid)}" ${vid === selectedVer ? "selected" : ""}>${esc(verLabelMap.get(vid) || vid)}</option>`
      ).join("");
    verSel.dataset.initialized = "1";
  }
}

function renderAIProjectsSelect(selectedId) {
  const sel = $("#ai-mcp-new-project");
  if (!sel) return;
  const enabledList = _aiProjects.filter(p => p.enabled !== false);
  const currentVal = selectedId !== undefined ? selectedId : (sel.value || (enabledList[0] && enabledList[0].id) || "");
  const opts = enabledList.length
    ? enabledList.map(p =>
      `<option value="${esc(p.id)}" ${p.id === currentVal ? "selected" : ""}>${esc(p.name || p.id)} (${esc(p.id)})</option>`
    ).join("")
    : `<option value="" disabled selected>(No enabled projects)</option>`;
  sel.innerHTML = opts + `<option value="__manage__" style="color:var(--accent);font-weight:600;">➕ Manage / Edit projects...</option>`;
  renderAIChatContextSelects();
}

function renderAIProjectsList() {
  const container = $("#ai-projects-list");
  const countEl = $("#ai-project-count");
  if (countEl) countEl.textContent = String(_aiProjects.length);
  if (!container) return;

  container.innerHTML = _aiProjects.map((p, idx) => {
    const isEnabled = p.enabled !== false;
    const statusChip = isEnabled
      ? `<span class="chip ok" style="font-size:10px;padding:1px 6px;">Enabled</span>`
      : `<span class="chip" style="font-size:10px;padding:1px 6px;background:rgba(255,255,255,0.06);color:#8b949e;">Disabled</span>`;
    return `
      <div style="display:flex;flex-direction:column;gap:4px;padding:6px 8px;background:var(--bg);border:1px solid ${isEnabled ? 'var(--border)' : 'rgba(255,255,255,0.06)'};border-radius:4px;opacity:${isEnabled ? '1' : '0.6'};">
        <div style="display:flex;align-items:center;gap:8px;">
          <input type="checkbox" class="ai-proj-toggle" data-idx="${idx}" ${isEnabled ? 'checked' : ''} title="${isEnabled ? 'Enabled (uncheck to disable)' : 'Disabled (check to enable)'}">
          <code class="mono" style="font-size:11px;color:var(--accent);font-weight:700;flex-shrink:0;">${esc(p.id)}</code>
          <input type="text" class="term-input ai-proj-name-input" data-idx="${idx}" value="${esc(p.name || p.id)}" style="flex:1;font-size:11px;padding:3px 6px;min-width:0;" placeholder="Project label">
          ${statusChip}
        </div>
        <div style="display:flex;align-items:center;gap:6px;padding-left:22px;">
          <span class="meta" style="font-size:10px;white-space:nowrap;">📚 Docs:</span>
          <input type="text" class="term-input mono ai-proj-docs-input" data-idx="${idx}" value="${esc(p.docs_path || '')}" style="flex:1;font-size:10px;padding:2px 6px;min-width:0;" placeholder="Sphinx docs dir (optional, e.g. docs or D:\\work\\docs)">
        </div>
      </div>
    `;
  }).join("");

  container.querySelectorAll(".ai-proj-toggle").forEach(cb => {
    cb.addEventListener("change", (e) => {
      const idx = parseInt(e.target.dataset.idx, 10);
      if (_aiProjects[idx]) {
        _aiProjects[idx].enabled = e.target.checked;
        renderAIProjectsList();
        renderAIProjectsSelect();
      }
    });
  });

  container.querySelectorAll(".ai-proj-name-input").forEach(inp => {
    inp.addEventListener("input", (e) => {
      const idx = parseInt(e.target.dataset.idx, 10);
      if (_aiProjects[idx]) {
        _aiProjects[idx].name = e.target.value;
      }
    });
    inp.addEventListener("change", () => renderAIProjectsSelect());
  });

  container.querySelectorAll(".ai-proj-docs-input").forEach(inp => {
    inp.addEventListener("input", (e) => {
      const idx = parseInt(e.target.dataset.idx, 10);
      if (_aiProjects[idx]) {
        _aiProjects[idx].docs_path = e.target.value.trim();
      }
    });
  });
}

function openAIProjectsModal() {
  renderAIProjectsList();
  $("#modal-ai-projects")?.classList.remove("hidden");
}

function renderAIAospVersionsSelect(selectedId) {
  const sel = $("#ai-mcp-new-version");
  if (!sel) return;
  const currentVal = selectedId !== undefined ? selectedId : (sel.value || "auto");
  sel.innerHTML = _aiAospVersions.map(v =>
    `<option value="${esc(v.id)}" ${v.id === currentVal ? "selected" : ""}>${esc(v.name || v.id)}</option>`
  ).join("") + `<option value="__manage__" style="color:var(--accent);font-weight:600;">➕ Manage / Add custom version...</option>`;
  renderAIChatContextSelects();
}

function renderAIAospVersionsList() {
  const container = $("#ai-aosp-versions-list");
  const countEl = $("#ai-version-count");
  if (countEl) countEl.textContent = String(_aiAospVersions.length);
  if (!container) return;

  container.innerHTML = _aiAospVersions.map((v, idx) => {
    const isBuiltin = !v.is_custom && ["auto", "a17", "a16", "a15", "a14", "a13", "a12", "v1", "v2", "v3", "v4", "v5"].includes(v.id);
    const tagBadge = isBuiltin
      ? `<span class="chip" style="font-size:10px;padding:1px 5px;background:rgba(255,255,255,0.06);color:#8b949e;">Standard</span>`
      : `<span class="chip ok" style="font-size:10px;padding:1px 5px;">Custom</span>`;
    const delBtn = isBuiltin
      ? ''
      : `<button class="btn danger ai-ver-del" data-idx="${idx}" style="padding:1px 6px;font-size:10px;" title="Delete this custom version">🗑</button>`;

    return `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 8px;background:var(--bg);border:1px solid var(--border);border-radius:4px;">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0;">
          <code class="mono" style="font-size:11px;color:var(--accent);font-weight:700;">${esc(v.id)}</code>
          <span style="font-size:11px;color:var(--text);">${esc(v.name || v.id)}</span>
          ${tagBadge}
        </div>
        ${delBtn}
      </div>
    `;
  }).join("");

  container.querySelectorAll(".ai-ver-del").forEach(btn => {
    btn.addEventListener("click", (e) => {
      const idx = parseInt(e.target.dataset.idx, 10);
      const item = _aiAospVersions[idx];
      if (!item) return;
      if (!confirm(`Delete custom AOSP version "${item.name || item.id}"?`)) return;
      _aiAospVersions.splice(idx, 1);
      renderAIAospVersionsList();
      renderAIAospVersionsSelect();
    });
  });
}

function openAospVersionsModal() {
  renderAIAospVersionsList();
  $("#modal-aosp-versions")?.classList.remove("hidden");
}

async function loadAIMcpGithubToken() {
  try {
    const res = await api("/api/ai/mcp/github-token");
    const g = res?.github;
    const st = $("#ai-mcp-gh-token-status");
    if (st && g) {
      st.textContent = g.has_token
        ? `✓ Saved (${g.token_masked || "***"}${g.source === "env" ? " · env" : ""})`
        : "Not set";
      st.style.color = g.has_token ? "#3fb950" : "";
    }
    const inp = $("#ai-mcp-gh-token");
    if (inp) inp.value = "";
    const out = $("#ai-mcp-gh-result");
    if (out) out.textContent = "";
  } catch { /* ignore */ }
}

async function saveAIMcpGithubToken() {
  const btn = $("#btn-ai-mcp-gh-save");
  const tok = ($("#ai-mcp-gh-token")?.value || "").trim();
  if (!tok) {
    toast("GitHub Token", "Paste a GitHub PAT first.", "warn", 3000);
    return;
  }
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving..."; }
  try {
    const res = await api("/api/ai/mcp/github-token", {
      method: "POST",
      body: JSON.stringify({ token: tok }),
    });
    if ($("#ai-mcp-gh-token")) $("#ai-mcp-gh-token").value = "";
    const g = res?.github;
    const st = $("#ai-mcp-gh-token-status");
    if (st && g) {
      st.textContent = `✓ Saved (${g.token_masked || "***"})`;
      st.style.color = "#3fb950";
    }
    toast("GitHub PAT Saved 🔐", "Stored privately in config/overlay/github_token.json.", "ok", 3500);
  } catch (err) {
    toast("Save Token Failed", err.message, "err");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "💾 Save Token"; }
  }
}

async function testAIMcpGithubToken() {
  const btn = $("#btn-ai-mcp-gh-test");
  const out = $("#ai-mcp-gh-result");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Testing..."; }
  if (out) { out.textContent = "Checking GitHub API…"; out.style.color = ""; }
  try {
    const res = await api("/api/ai/mcp/github-token/test", {
      method: "POST",
      body: JSON.stringify({ token: ($("#ai-mcp-gh-token")?.value || "").trim() }),
    });
    if (out) { out.textContent = `✅ ${res.message || "OK"}`; out.style.color = "#3fb950"; }
    toast("GitHub Token OK ✅", res.message || "Authenticated!", "ok", 4000);
  } catch (err) {
    if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
    toast("GitHub Token Failed", err.message, "err", 5500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "🔌 Test Token"; }
  }
}

function _renderAIMcpGerritBadge(g) {
  const badge = $("#ai-mcp-gerrit-badge");
  const pwSt = $("#ai-mcp-gerrit-pw-status");
  if (badge) {
    const active = Boolean(g && g.enabled && g.base_url && g.username && g.has_password);
    badge.textContent = active ? "● Active" : (g && g.enabled ? "⚠ Incomplete" : "○ Disabled");
    badge.className = active ? "chip ok" : "chip";
  }
  if (pwSt) {
    pwSt.textContent = (g && g.has_password) ? `✓ Saved (${g.http_password_masked || "***"})` : "Not set";
    pwSt.style.color = (g && g.has_password) ? "#3fb950" : "";
  }
}

async function loadAIMcpGerritConfig() {
  try {
    const res = await api("/api/ai/gerrit");
    const g = res?.gerrit;
    if (!g) return;
    const en = $("#ai-mcp-gerrit-enabled");
    if (en) en.checked = Boolean(g.enabled);
    const vssl = $("#ai-mcp-gerrit-verify-ssl");
    if (vssl) vssl.checked = g.verify_ssl !== false;
    const rdocs = $("#ai-mcp-gerrit-review-docs");
    if (rdocs) rdocs.checked = g.allow_review_docs !== false;
    const url = $("#ai-mcp-gerrit-url");
    if (url) url.value = g.base_url || "";
    const usr = $("#ai-mcp-gerrit-user");
    if (usr) usr.value = g.username || "";
    const pw = $("#ai-mcp-gerrit-pw");
    if (pw) pw.value = "";
    const out = $("#ai-mcp-gerrit-result");
    if (out) out.textContent = "";
    _renderAIMcpGerritBadge(g);
  } catch { /* ignore */ }
}

async function saveAIMcpGerritConfig() {
  const btn = $("#btn-ai-mcp-gerrit-save");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving..."; }
  try {
    const res = await api("/api/ai/gerrit", {
      method: "POST",
      body: JSON.stringify({
        enabled: Boolean($("#ai-mcp-gerrit-enabled")?.checked),
        verify_ssl: Boolean($("#ai-mcp-gerrit-verify-ssl")?.checked),
        allow_review_docs: Boolean($("#ai-mcp-gerrit-review-docs")?.checked),
        base_url: ($("#ai-mcp-gerrit-url")?.value || "").trim(),
        username: ($("#ai-mcp-gerrit-user")?.value || "").trim(),
        http_password: ($("#ai-mcp-gerrit-pw")?.value || "").trim(),
      }),
    });
    if ($("#ai-mcp-gerrit-pw")) $("#ai-mcp-gerrit-pw").value = "";
    if (res?.gerrit) _renderAIMcpGerritBadge(res.gerrit);
    toast("Gerrit Settings Saved 🔧", "Saved privately in config/overlay/ai_agent/ai_gerrit.json.", "ok", 3500);
  } catch (err) {
    toast("Save Gerrit Failed", err.message, "err");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "💾 Save Gerrit"; }
  }
}

function _setAIMcpGerritSslHint(show) {
  const hint = $("#ai-mcp-gerrit-ssl-hint");
  if (hint) hint.style.display = show ? "inline" : "none";
}

async function testAIMcpGerrit() {
  const btn = $("#btn-ai-mcp-gerrit-test");
  const out = $("#ai-mcp-gerrit-result");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Testing..."; }
  if (out) { out.textContent = "Checking Gerrit /a/accounts/self…"; out.style.color = ""; }
  _setAIMcpGerritSslHint(false);
  try {
    const res = await api("/api/ai/gerrit/test", {
      method: "POST",
      body: JSON.stringify({
        base_url: ($("#ai-mcp-gerrit-url")?.value || "").trim(),
        username: ($("#ai-mcp-gerrit-user")?.value || "").trim(),
        http_password: ($("#ai-mcp-gerrit-pw")?.value || "").trim(),
        verify_ssl: Boolean($("#ai-mcp-gerrit-verify-ssl")?.checked),
      }),
    });
    if (out) { out.textContent = `✅ ${res.message || "OK"}`; out.style.color = "#3fb950"; }
    toast("Gerrit Login OK ✅", res.message || "Authenticated!", "ok", 4000);
  } catch (err) {
    const msg = String(err?.message || err || "");
    const sslFail = /CERTIFICATE_VERIFY_FAILED|certificate verify failed|SSL|ssl/i.test(msg);
    if (out) { out.textContent = `❌ ${msg}`; out.style.color = "#f85149"; }
    if (sslFail) {
      _setAIMcpGerritSslHint(true);
      toast("Gerrit Login Failed (SSL)", msg + " — Try unchecking 'Verify SSL' and test again.", "err", 8000);
    } else {
      toast("Gerrit Login Failed", msg, "err", 6000);
    }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "🔌 Test Login"; }
  }
}

async function previewAIMcpGerritChanges() {
  const btn = $("#btn-ai-mcp-gerrit-changes");
  const box = $("#ai-mcp-gerrit-changes-box");
  const out = $("#ai-mcp-gerrit-result");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Loading…"; }
  try {
    const res = await api("/api/ai/gerrit/changes?q=status:open+owner:self&limit=12", { cache: "no-store" });
    const items = res.changes || [];
    if (box) {
      box.classList.remove("hidden");
      box.innerHTML = items.length
        ? items.map(ch => {
          const cr = ch.cr ? `<span class="chip mono" style="font-size:9.5px;padding:0 5px;">CR ${esc(ch.cr)}</span>` : "";
          const vr = ch.verified ? `<span class="chip mono" style="font-size:9.5px;padding:0 5px;">V ${esc(ch.verified)}</span>` : "";
          return `<div style="padding:4px 0;border-bottom:1px solid rgba(255,255,255,0.06);">` +
            `<a href="${esc(ch.url)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent);font-weight:600;text-decoration:none;">#${esc(ch.number)}</a> ` +
            `<b>${esc(ch.subject)}</b> ${cr} ${vr}` +
            `<div class="meta mono" style="font-size:9.5px;">${esc(ch.project)} @ ${esc(ch.branch)} · ${esc(ch.updated)} · +${ch.insertions}/-${ch.deletions}</div>` +
            `</div>`;
        }).join("")
        : `<div class="meta">(No open CLs found for your account.)</div>`;
    }
    if (out) { out.textContent = `📋 Loaded ${items.length} open CL(s)`; out.style.color = "#3fb950"; }
  } catch (err) {
    if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
    toast("Load Gerrit CLs Failed", err.message, "err", 5500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "📋 My Open CLs"; }
  }
}

// ---------------- Confluence (Internal Wiki) ----------------
let _aiConfluenceProjectFilters = [];

function _renderAIMcpConfluenceProjectFilters(effectiveCql = "") {
  const listEl = $("#ai-mcp-confluence-pf-list");
  const cntEl = $("#ai-mcp-confluence-pf-count");
  const cqlEl = $("#ai-mcp-confluence-effective-cql");
  const items = Array.isArray(_aiConfluenceProjectFilters) ? _aiConfluenceProjectFilters : [];
  const activeCount = items.filter(f => f.enabled !== false).length;
  if (cntEl) cntEl.textContent = String(activeCount);
  if (cqlEl) {
    cqlEl.textContent = effectiveCql ? `CQL: ${effectiveCql}` : "CQL: (all accessible pages)";
    cqlEl.title = effectiveCql || "No filter — queries all accessible Confluence pages";
  }
  if (!listEl) return;
  if (!items.length) {
    listEl.innerHTML = `<div class="meta" style="font-size:10.5px;">No project filters yet — queries all accessible Confluence pages.</div>`;
    return;
  }
  listEl.innerHTML = items.map((pf, idx) => {
    const chips = [];
    if (pf.space) chips.push(`<span class="chip mono" style="font-size:10px;padding:1px 5px;">space:${esc(pf.space)}</span>`);
    if (pf.ancestor_id) chips.push(`<span class="chip mono" style="font-size:10px;padding:1px 5px;">tree:#${esc(pf.ancestor_id)}</span>`);
    if (pf.title_contains) chips.push(`<span class="chip" style="font-size:10px;padding:1px 5px;">title~"${esc(pf.title_contains)}"</span>`);
    if (pf.label) chips.push(`<span class="chip mono" style="font-size:10px;padding:1px 5px;">#${esc(pf.label)}</span>`);
    if (pf.custom_cql) chips.push(`<span class="chip mono" style="font-size:10px;padding:1px 5px;">${esc(pf.custom_cql)}</span>`);
    return `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:5px 8px;border:1px solid var(--border);border-radius:6px;background:var(--bg);opacity:${pf.enabled !== false ? "1" : "0.55"};">
        <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;flex:1;min-width:0;flex-wrap:wrap;">
          <input type="checkbox" class="ai-conf-pf-toggle" data-idx="${idx}" ${pf.enabled !== false ? "checked" : ""}>
          <span style="font-size:11px;font-weight:600;color:var(--text);">${esc(pf.name || "Project")}</span>
          ${chips.join(" ")}
        </label>
        <button type="button" class="btn btn-xs ghost ai-conf-pf-del" data-idx="${idx}" style="color:#f85149;padding:2px 6px;" title="Remove project filter">🗑</button>
      </div>`;
  }).join("");

  listEl.querySelectorAll(".ai-conf-pf-toggle").forEach(cb => {
    cb.addEventListener("change", () => {
      const i = parseInt(cb.dataset.idx, 10);
      if (!Number.isNaN(i) && _aiConfluenceProjectFilters[i]) {
        _aiConfluenceProjectFilters[i].enabled = Boolean(cb.checked);
        saveAIMcpConfluenceConfig(true);
      }
    });
  });
  listEl.querySelectorAll(".ai-conf-pf-del").forEach(btn => {
    btn.addEventListener("click", () => {
      const i = parseInt(btn.dataset.idx, 10);
      if (!Number.isNaN(i)) {
        _aiConfluenceProjectFilters.splice(i, 1);
        saveAIMcpConfluenceConfig(true);
      }
    });
  });
}

function addAIMcpConfluenceProjectFilter() {
  const nameEl = $("#ai-mcp-confluence-pf-name");
  const spaceEl = $("#ai-mcp-confluence-pf-space");
  const ancEl = $("#ai-mcp-confluence-pf-ancestor");
  const titleEl = $("#ai-mcp-confluence-pf-title");
  const labelEl = $("#ai-mcp-confluence-pf-label");

  const name = (nameEl?.value || "").trim();
  const space = (spaceEl?.value || "").trim();
  const ancestor_id = (ancEl?.value || "").trim();
  const title_contains = (titleEl?.value || "").trim();
  const label = (labelEl?.value || "").trim();

  if (!space && !ancestor_id && !title_contains && !label) {
    toast("Project Filter Incomplete", "Enter at least one criteria: Space, Root Page ID/URL, Title/Prefix, or Label.", "err", 3500);
    return;
  }
  _aiConfluenceProjectFilters.push({
    id: `pf_${Date.now()}`,
    name: name || space || title_contains || label || "Project",
    enabled: true,
    space,
    ancestor_id,
    title_contains,
    label,
  });
  if (nameEl) nameEl.value = "";
  if (spaceEl) spaceEl.value = "";
  if (ancEl) ancEl.value = "";
  if (titleEl) titleEl.value = "";
  if (labelEl) labelEl.value = "";
  saveAIMcpConfluenceConfig(true);
}

function _renderAIMcpConfluenceCacheStats(stats) {
  const el = $("#ai-mcp-confluence-cache-info");
  if (!el || !stats) return;
  const exp = stats.expired_pages ? ` · ${stats.expired_pages} expired` : "";
  el.textContent = `📦 Cache: ${stats.cached_pages ?? 0} pages (${stats.size_kb ?? 0} KB${exp})`;
}

function _renderAIMcpConfluenceBadge(c) {
  const badge = $("#ai-mcp-confluence-badge");
  const tokSt = $("#ai-mcp-confluence-token-status");
  if (badge) {
    const active = Boolean(c && c.enabled && c.base_url && c.has_token);
    badge.textContent = active ? "● Active" : (c && c.enabled ? "⚠ Incomplete" : "○ Disabled");
    badge.className = active ? "chip ok" : "chip";
  }
  if (tokSt) {
    tokSt.textContent = (c && c.has_token) ? `✓ Saved (${c.pat_token_masked || "***"})` : "Not set";
    tokSt.style.color = (c && c.has_token) ? "#3fb950" : "";
  }
  if (c && c.cache_stats) _renderAIMcpConfluenceCacheStats(c.cache_stats);
}

async function loadAIMcpConfluenceConfig() {
  try {
    const res = await api("/api/ai/confluence");
    const c = res?.confluence;
    if (!c) return;
    const en = $("#ai-mcp-confluence-enabled");
    if (en) en.checked = Boolean(c.enabled);
    const vssl = $("#ai-mcp-confluence-verify-ssl");
    if (vssl) vssl.checked = c.verify_ssl !== false;
    const url = $("#ai-mcp-confluence-url");
    if (url) url.value = c.base_url || "";
    const cql = $("#ai-mcp-confluence-cql");
    if (cql) cql.value = c.cql || "";
    const mp = $("#ai-mcp-confluence-max-pages");
    if (mp && c.max_pages) mp.value = c.max_pages;
    const ttl = $("#ai-mcp-confluence-ttl");
    if (ttl && c.cache_ttl_hours) ttl.value = String(Math.round(c.cache_ttl_hours));
    const tok = $("#ai-mcp-confluence-token");
    if (tok) tok.value = "";
    const out = $("#ai-mcp-confluence-result");
    if (out) out.textContent = "";
    _aiConfluenceProjectFilters = Array.isArray(c.project_filters) ? c.project_filters.map(x => ({ ...x })) : [];
    _renderAIMcpConfluenceProjectFilters(c.effective_cql || "");
    _renderAIMcpConfluenceBadge(c);
  } catch { /* ignore */ }
}

async function saveAIMcpConfluenceConfig(silentToast = false) {
  const btn = $("#btn-ai-mcp-confluence-save");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving..."; }
  try {
    const res = await api("/api/ai/confluence", {
      method: "POST",
      body: JSON.stringify({
        enabled: Boolean($("#ai-mcp-confluence-enabled")?.checked),
        verify_ssl: Boolean($("#ai-mcp-confluence-verify-ssl")?.checked),
        base_url: ($("#ai-mcp-confluence-url")?.value || "").trim(),
        pat_token: ($("#ai-mcp-confluence-token")?.value || "").trim(),
        cql: ($("#ai-mcp-confluence-cql")?.value || "").trim(),
        project_filters: _aiConfluenceProjectFilters,
        max_pages: parseInt($("#ai-mcp-confluence-max-pages")?.value || "0", 10) || undefined,
        cache_ttl_hours: parseFloat($("#ai-mcp-confluence-ttl")?.value || "168") || 168,
      }),
    });
    if ($("#ai-mcp-confluence-token")) $("#ai-mcp-confluence-token").value = "";
    if (res?.confluence) {
      _aiConfluenceProjectFilters = Array.isArray(res.confluence.project_filters)
        ? res.confluence.project_filters.map(x => ({ ...x }))
        : _aiConfluenceProjectFilters;
      _renderAIMcpConfluenceProjectFilters(res.confluence.effective_cql || "");
      _renderAIMcpConfluenceBadge(res.confluence);
    }
    if (!silentToast) {
      toast("Confluence Settings Saved 📚", "Saved privately in config/overlay/ai_agent/ai_confluence.json.", "ok", 3500);
    } else {
      toast("Project Filters Updated 🗂", `${_aiConfluenceProjectFilters.filter(f => f.enabled !== false).length} active project filter(s) saved.`, "ok", 2200);
    }
  } catch (err) {
    toast("Save Confluence Failed", err.message, "err");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "💾 Save Confluence"; }
  }
}

async function testAIMcpConfluence() {
  const btn = $("#btn-ai-mcp-confluence-test");
  const out = $("#ai-mcp-confluence-result");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Testing..."; }
  if (out) { out.textContent = "Checking Confluence /rest/api/currentuser…"; out.style.color = ""; }
  try {
    const res = await api("/api/ai/confluence/test", {
      method: "POST",
      body: JSON.stringify({
        base_url: ($("#ai-mcp-confluence-url")?.value || "").trim(),
        pat_token: ($("#ai-mcp-confluence-token")?.value || "").trim(),
        verify_ssl: Boolean($("#ai-mcp-confluence-verify-ssl")?.checked),
      }),
    });
    if (out) { out.textContent = `✅ ${res.message || "OK"}`; out.style.color = "#3fb950"; }
    toast("Confluence Login OK ✅", res.message || "Authenticated!", "ok", 4000);
  } catch (err) {
    if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
    toast("Confluence Login Failed", err.message, "err", 6000);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "🔌 Test Login"; }
  }
}

async function syncAIMcpConfluenceCache() {
  const btn = $("#btn-ai-mcp-confluence-sync");
  const out = $("#ai-mcp-confluence-result");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Syncing…"; }
  if (out) { out.textContent = "Pruning expired cache & mirroring Confluence pages…"; out.style.color = ""; }
  try {
    const res = await api("/api/ai/confluence/sync", { method: "POST" });
    if (res?.cache_stats) _renderAIMcpConfluenceCacheStats(res.cache_stats);
    const prunedTxt = res.pruned ? `, pruned ${res.pruned} expired` : "";
    const msg = `Fetched ${res.fetched ?? 0}, skipped ${res.skipped ?? 0}${prunedTxt}, failed ${res.failed ?? 0}.`;
    if (out) { out.textContent = `⬇ ${msg}`; out.style.color = "#3fb950"; }
    toast("Confluence Cache Synced 📚", `${msg} Run "🔄 Sync to ChromaDB" to index them.`, "ok", 6000);
  } catch (err) {
    if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
    toast("Confluence Sync Failed", err.message, "err", 6000);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "⬇ Sync Cache"; }
  }
}

async function clearAIMcpConfluenceCache() {
  if (!confirm("Delete all locally cached Confluence markdown files? (You can re-sync anytime.)")) return;
  const btn = $("#btn-ai-mcp-confluence-clear");
  const out = $("#ai-mcp-confluence-result");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Clearing…"; }
  try {
    const res = await api("/api/ai/confluence/cache/clear", { method: "POST" });
    if (res?.cache_stats) _renderAIMcpConfluenceCacheStats(res.cache_stats);
    const msg = `Deleted ${res.deleted ?? 0} cached page(s).`;
    if (out) { out.textContent = `🗑 ${msg}`; out.style.color = "#3fb950"; }
    toast("Confluence Cache Cleared 🗑", msg, "ok", 4000);
  } catch (err) {
    if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
    toast("Clear Cache Failed", err.message, "err");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "🗑 Clear Cache"; }
  }
}

async function searchAIMcpConfluence() {
  const btn = $("#btn-ai-mcp-confluence-search");
  const box = $("#ai-mcp-confluence-results-box");
  const out = $("#ai-mcp-confluence-result");
  const q = ($("#ai-mcp-confluence-search-q")?.value || "").trim();
  if (!q) { toast("Missing Query", "Enter a search keyword first.", "err"); return; }
  if (btn) { btn.disabled = true; btn.textContent = "⏳ …"; }
  try {
    const res = await api(`/api/ai/confluence/search?q=${encodeURIComponent(q)}&limit=12`, { cache: "no-store" });
    const items = res.pages || [];
    if (box) {
      box.classList.remove("hidden");
      box.innerHTML = items.length
        ? items.map(pg =>
          `<div style="padding:4px 0;border-bottom:1px solid rgba(255,255,255,0.06);">` +
          `<a href="${esc(pg.url)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent);font-weight:600;text-decoration:none;">[${esc(pg.space)}]</a> ` +
          `<b>${esc(pg.title)}</b>` +
          `<div class="meta mono" style="font-size:9.5px;">id=${esc(pg.id)} · updated ${esc(pg.updated)}</div>` +
          `</div>`).join("")
        : `<div class="meta">(No pages found for "${esc(q)}".)</div>`;
    }
    if (out) { out.textContent = `🔍 Found ${items.length} page(s)`; out.style.color = "#3fb950"; }
  } catch (err) {
    if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
    toast("Confluence Search Failed", err.message, "err", 5500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "🔍 Search"; }
  }
}

function _getDbSizeSeverity(bytes, isCorrupted = false) {
  const GB = 1024 * 1024 * 1024;
  const b = Number(bytes || 0);
  if (isCorrupted) {
    return {
      level: "corrupted",
      icon: "🚨",
      label: "CORRUPTED",
      color: "#ff6b6b",
      bg: "rgba(248,81,73,0.22)",
      border: "rgba(248,81,73,0.75)",
      bold: true,
    };
  }
  if (b >= 200 * GB) {
    return { level: "extreme", icon: "🚨", label: ">200 GB", color: "#ff6b6b", bg: "rgba(248,81,73,0.22)", border: "rgba(248,81,73,0.75)", bold: true };
  }
  if (b >= 100 * GB) {
    return { level: "critical", icon: "🔴", label: ">100 GB", color: "#f85149", bg: "rgba(248,81,73,0.16)", border: "rgba(248,81,73,0.55)", bold: true };
  }
  if (b >= 50 * GB) {
    return { level: "high", icon: "🟠", label: ">50 GB", color: "#f97316", bg: "rgba(249,115,22,0.16)", border: "rgba(249,115,22,0.5)", bold: true };
  }
  if (b >= 10 * GB) {
    return { level: "warn", icon: "⚠️", label: ">10 GB", color: "#f59e0b", bg: "rgba(245,158,11,0.14)", border: "rgba(245,158,11,0.45)", bold: false };
  }
  if (b >= 5 * GB) {
    return { level: "caution", icon: "⚠️", label: ">5 GB", color: "#eab308", bg: "rgba(234,179,8,0.12)", border: "rgba(234,179,8,0.4)", bold: false };
  }
  return { level: "ok", icon: "💾", label: "", color: "", bg: "", border: "", bold: false };
}

let _aiSplitAospScan = null;

function _renderAISplitAospList() {
  const listEl = $("#ai-split-aosp-list");
  const sumEl = $("#ai-split-aosp-summary");
  if (!listEl || !_aiSplitAospScan) return;
  const isolate = Boolean($("#ai-split-aosp-isolate")?.checked);
  const subs = _aiSplitAospScan.subfolders || [];
  if (!subs.length) {
    listEl.innerHTML = `<div class="meta" style="padding:12px;text-align:center;">No subfolders found inside this directory.</div>`;
    if (sumEl) sumEl.textContent = "0 subfolders";
    return;
  }

  listEl.innerHTML = subs.map((c, idx) => {
    const disabled = Boolean(c.already_added);
    const checked = !disabled && Boolean(c._checked);
    const shardKey = isolate ? c.isolated_shard_key : c.shared_shard_key;
    const badge = disabled
      ? `<span class="chip ok" style="font-size:9.5px;padding:0px 5px;">✓ Added</span>`
      : (c.heavy
        ? `<span class="chip warn" style="font-size:9.5px;padding:0px 5px;">⚠️ Heavy — skip</span>`
        : (c.recommended
          ? `<span class="chip ok" style="font-size:9.5px;padding:0px 5px;">⭐ Recommended</span>`
          : `<span class="chip" style="font-size:9.5px;padding:0px 5px;">Optional</span>`));
    const splitBadge = c.auto_split
      ? `<span class="chip" style="font-size:9px;padding:0px 5px;color:#58a6ff;border-color:rgba(88,166,255,0.35);">✂️ Auto-split</span>`
      : "";
    const sizeBadge = c.size_human
      ? `<span class="chip mono" style="font-size:9.5px;padding:0px 5px;${c.over_limit ? "color:#e3b341;border-color:rgba(227,179,65,0.45);" : ""}" title="${c.est_vdb_human ? `Estimated VectorDB shard size: ~${c.est_vdb_human}` : ""}">📦 ${esc(c.size_human)}${c.file_count != null ? ` · ${Number(c.file_count).toLocaleString()}f` : ""}${c.est_vdb_human ? ` (~${esc(c.est_vdb_human)} DB)` : ""}</span>`
      : "";
    return `
      <label style="display:flex;align-items:flex-start;gap:8px;padding:6px 8px;border:1px solid var(--border);border-radius:6px;background:var(--bg);opacity:${disabled ? 0.55 : 1};cursor:${disabled ? 'default' : 'pointer'};">
        <input type="checkbox" class="ai-split-cb" data-idx="${idx}" ${checked ? "checked" : ""} ${disabled ? "disabled" : ""} style="margin-top:2px;">
        <div style="flex:1;min-width:0;">
          <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;">
            <strong class="mono" style="font-size:11px;">${esc(c.rel_path)}</strong>
            ${badge}
            ${splitBadge}
            ${sizeBadge}
            <span class="meta mono" style="font-size:9.5px;margin-left:auto;">🗄️ ${esc(shardKey)}</span>
          </div>
          <div class="meta" style="font-size:10px;margin-top:1px;">${esc(c.reason || "")}</div>
        </div>
      </label>
    `;
  }).join("");

  const updateSummary = () => {
    const selItems = subs.filter(c => !c.already_added && c._checked);
    const selected = selItems.length;
    const selBytes = selItems.reduce((acc, c) => acc + (Number(c.size_bytes) || 0), 0);
    const selSizeTxt = selBytes > 0 ? ` · ${_fmtBytes(selBytes)}` : "";
    if (sumEl) sumEl.textContent = `${selected} selected of ${subs.length} subfolder(s)${selSizeTxt}`;
    const submitBtn = $("#btn-ai-split-aosp-submit");
    if (submitBtn) {
      submitBtn.disabled = selected === 0;
      submitBtn.textContent = `➕ Add Selected Sources (${selected})`;
    }
  };
  listEl.querySelectorAll(".ai-split-cb").forEach(cb => {
    cb.addEventListener("change", () => {
      const i = parseInt(cb.dataset.idx, 10);
      if (subs[i]) subs[i]._checked = cb.checked;
      updateSummary();
    });
  });
  updateSummary();
}

async function openAISplitAospModal(keepOpen = false) {
  const pathVal = ($("#ai-mcp-new-path")?.value || "").trim();
  if (!pathVal) {
    toast("Split Large Folder", "Paste your AOSP / large folder path into 'Local folder path' first.", "warn", 4000);
    $("#ai-mcp-new-path")?.focus();
    return;
  }
  const projVal = $("#ai-mcp-new-project")?.value || "aosp_aaos";
  const verVal = $("#ai-mcp-new-version")?.value || "auto";
  const globalSplitSel = $("#ai-mcp-auto-split-select");
  const modalSplitSel = $("#ai-split-aosp-max-mb");
  if (!keepOpen && globalSplitSel && modalSplitSel) {
    modalSplitSel.value = globalSplitSel.value;
  }
  const maxMbVal = parseInt((modalSplitSel?.value ?? globalSplitSel?.value ?? "30"), 10);
  const maxSizeMb = Number.isFinite(maxMbVal) ? maxMbVal : 30;
  const btn = $("#btn-ai-mcp-split-aosp");
  const listEl = $("#ai-split-aosp-list");
  if (btn && !keepOpen) { btn.disabled = true; btn.textContent = "⏳ Scanning…"; }
  if (keepOpen && listEl) {
    listEl.innerHTML = `<div class="meta" style="padding:14px;text-align:center;">⏳ Scanning subfolders &amp; auto-splitting &gt; ${maxSizeMb || "Off"} MB…</div>`;
  }
  try {
    const res = await api("/api/ai/mcp/sources/scan-subfolders", {
      method: "POST",
      body: JSON.stringify({
        root_path: pathVal,
        project: projVal,
        aosp_version: verVal,
        max_size_mb: maxSizeMb,
      }),
    });
    _aiSplitAospScan = res;
    (_aiSplitAospScan.subfolders || []).forEach(c => {
      c._checked = Boolean(c.recommended && !c.already_added);
    });
    const sub = $("#ai-split-aosp-subtitle");
    if (sub) {
      const verTxt = res.detected_version ? ` · Detected ${res.detected_version.toUpperCase()}` : "";
      const szTxt = res.total_size_human ? ` · ${res.total_size_human} indexable` : "";
      sub.textContent = `${res.root_path} (${res.is_aosp ? "AOSP Tree" : "Multi-folder"}${verTxt}${szTxt})`;
    }
    _renderAISplitAospList();
    $("#modal-ai-split-aosp")?.classList.remove("hidden");
  } catch (err) {
    toast("Scan Folder Failed ❌", err.message, "err", 5000);
  } finally {
    if (btn && !keepOpen) { btn.disabled = false; btn.textContent = "🌳 Split Large Folder (AOSP)"; }
  }
}

async function submitAISplitAospSelected() {
  if (!_aiSplitAospScan) return;
  const isolate = Boolean($("#ai-split-aosp-isolate")?.checked);
  const vis = $("#ai-mcp-new-visibility")?.value || "private";
  const baseProj = _aiSplitAospScan.base_project || "aosp_aaos";
  const effVer = _aiSplitAospScan.detected_version || "";
  const chosen = (_aiSplitAospScan.subfolders || []).filter(c => !c.already_added && c._checked);
  if (!chosen.length) return;

  const payload = chosen.map(c => ({
    id: c.suggested_id,
    name: c.suggested_name,
    local_path: c.full_path,
    files_only: Boolean(c.files_only),
    project: isolate ? c.suggested_shard_project : baseProj,
    aosp_version: effVer,
    visibility: vis,
    is_private: vis === "private",
    enabled: true,
  }));

  const btn = $("#btn-ai-split-aosp-submit");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Adding…"; }
  try {
    const res = await api("/api/ai/mcp/sources/bulk-add", {
      method: "POST",
      body: JSON.stringify({ sources: payload }),
    });
    $("#modal-ai-split-aosp")?.classList.add("hidden");
    toast(
      "Subfolders Added 🌳",
      `Added ${res.added_count || 0} isolated source(s)${res.skipped_count ? ` (${res.skipped_count} skipped)` : ""}. Click '🔄 Sync to ChromaDB' to index.`,
      "ok",
      5500,
    );
    await loadAIMcpStatus();
  } catch (err) {
    toast("Bulk Add Failed ❌", err.message, "err", 5500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "➕ Add Selected Sources"; }
  }
}

async function pruneUnusedAIMcpDb() {
  const ok = await confirmDialog({
    title: "Clean Unused / Renamed VectorDB Shards?",
    message: "Delete any local VectorDB & BM25s shard folders that no longer match any Configured Knowledge Source?",
    detail: "Active shards belonging to your current sources will NOT be touched. Only orphaned or renamed shard folders under ai_agent/data/shards/ and stale hash entries will be removed.",
    confirmText: "Yes, Clean Unused DB",
    cancelText: "Cancel",
    icon: "🧹",
  });
  if (!ok) return;

  const btn = $("#btn-ai-mcp-prune-db");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Cleaning…"; }
  try {
    const res = await api("/api/ai/mcp/sources/prune-db", { method: "POST" });
    toast("Unused DB Cleaned 🧹", res.message || "Done!", "ok", 5000);
    await loadAIMcpStatus();
    if (typeof loadAIChromaStatus === "function") loadAIChromaStatus();
  } catch (err) {
    toast("Clean Unused DB Failed ❌", err.message, "err", 5500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "🧹 Clean Unused DB"; }
  }
}

let _aiCodeGraphByShard = {};
let _aiCodeGraphLoading = false;

function _fmtBytesShort(bytes) {
  const b = Number(bytes || 0);
  if (b <= 0) return "0 B";
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  return `${(b / (1024 * 1024)).toFixed(1)} MB`;
}

async function refreshAICodeGraphBadge() {
  if (_aiCodeGraphLoading) return;
  _aiCodeGraphLoading = true;
  const badge = $("#ai-mcp-graph-badge");
  try {
    const res = await api("/api/ai/code-graph/status", { cache: "no-store" });
    const nextMap = {};
    (Array.isArray(res?.shards) ? res.shards : []).forEach((sh) => {
      if (sh?.shard) nextMap[sh.shard] = sh;
    });
    const prevKey = JSON.stringify(_aiCodeGraphByShard);
    _aiCodeGraphByShard = nextMap;

    if (badge) {
      if (res?.running) {
        badge.textContent = "🕸️ Code Graph: Syncing…";
        badge.style.color = "#58a6ff";
      } else if ((res?.shards || []).length > 0) {
        const sz = _fmtBytesShort(res.total_size_bytes || 0);
        badge.textContent = `🕸️ Code Graph: ${res.shards.length} shard(s) · ${res.total_nodes || 0} nodes · ${res.total_edges || 0} edges (${sz})`;
        badge.style.color = "#a371f7";
        badge.title = `Indexed ${res.total_files || 0} code file(s)${res.last_run ? ` · Last run: ${res.last_run}` : ""}`;
      } else {
        badge.textContent = "🕸️ Code Graph: Not indexed";
        badge.style.color = "var(--muted)";
      }
    }
    if (_aiMcpSourcesLoaded && JSON.stringify(nextMap) !== prevKey) {
      renderAIMcpSourcesList();
    }
    if (res?.running) {
      setTimeout(() => { if (!_aiCodeGraphLoading) refreshAICodeGraphBadge(); }, 1500);
    }
  } catch {
    if (badge) badge.textContent = "🕸️ Code Graph: —";
  } finally {
    _aiCodeGraphLoading = false;
  }
}

function renderAIMcpSourcesList() {
  const container = $("#ai-mcp-sources-list");
  const toolbar = $("#ai-mcp-sources-toolbar");
  if (toolbar) toolbar.classList.toggle("hidden", !_aiMcpSourcesLoaded);
  if (!container) return;

  if (!_aiMcpSourcesLoaded) {
    if (_aiMcpSourcesError) {
      container.innerHTML =
        `<div style="padding:10px 12px;border:1px solid rgba(248,81,73,0.45);background:rgba(248,81,73,0.08);border-radius:6px;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">` +
        `<div style="font-size:11px;color:#f85149;">⚠️ <b>Failed to load Configured Knowledge Sources from backend:</b> ${esc(_aiMcpSourcesError)}</div>` +
        `<button type="button" class="btn btn-xs primary ai-mcp-src-retry" style="white-space:nowrap;">⟳ Refresh</button>` +
        `</div>`;
      container.querySelector(".ai-mcp-src-retry")?.addEventListener("click", (e) => {
        const b = e.currentTarget;
        if (b) { b.disabled = true; b.textContent = "⏳ Refreshing…"; }
        _aiMcpSourcesError = "";
        loadAIMcpStatus();
      });
    } else {
      container.innerHTML = `<div class="meta" style="padding:8px;text-align:center;">⏳ Loading Configured Knowledge Sources from backend…</div>`;
    }
    return;
  }

  if (!_aiMcpSources.length) {
    container.innerHTML = `<div class="meta" style="padding:8px;text-align:center;">(No knowledge sources configured yet. Enter details below and click "➕ Add Source")</div>`;
    return;
  }
  const buildEditProjectOpts = (curProj) => {
    const cur = String(curProj || "").trim();
    const seen = new Set();
    const opts = [];
    for (const p of (_aiProjects || [])) {
      const pid = String(p?.id || "").trim();
      if (!pid || seen.has(pid.toLowerCase())) continue;
      if (p.enabled === false && pid.toLowerCase() !== cur.toLowerCase()) continue;
      seen.add(pid.toLowerCase());
      opts.push(`<option value="${esc(pid)}" ${pid.toLowerCase() === cur.toLowerCase() ? "selected" : ""}>${esc(p.name || pid)} (${esc(pid)})</option>`);
    }
    if (cur && !seen.has(cur.toLowerCase())) {
      opts.unshift(`<option value="${esc(cur)}" selected>${esc(cur)}</option>`);
    }
    return opts.join("") || `<option value="${esc(cur || "aosp_aaos")}" selected>${esc(cur || "aosp_aaos")}</option>`;
  };

  const buildEditVersionOpts = (curVer) => {
    const cur = String(curVer || "").trim();
    const seen = new Set();
    const opts = [];
    const hasAutoInList = (_aiAospVersions || []).some(v => String(v?.id || "").trim().toLowerCase() === "auto");
    if (!hasAutoInList) {
      opts.push(`<option value="" ${!cur ? "selected" : ""}>⚡ Auto-detect</option>`);
    }
    for (const v of (_aiAospVersions || [])) {
      const vid = String(v?.id || "").trim();
      if (!vid || seen.has(vid.toLowerCase())) continue;
      seen.add(vid.toLowerCase());
      const isAuto = vid.toLowerCase() === "auto" || Boolean(v.is_auto);
      const val = isAuto ? "" : vid;
      const selected = isAuto ? (!cur) : (vid.toLowerCase() === cur.toLowerCase());
      opts.push(`<option value="${esc(val)}" ${selected ? "selected" : ""}>${esc(v.name || vid)}</option>`);
    }
    if (cur && !seen.has(cur.toLowerCase())) {
      opts.push(`<option value="${esc(cur)}" selected>${esc(cur)}</option>`);
    }
    return opts.join("");
  };

  container.innerHTML = _aiMcpSources.map((s, idx) => {
    const srcKey = s.uuid || s.id;
    const isOk = s.exists !== false;
    const isPriv = (s.visibility === "private" || s.is_private === true);
    const isEditing = _aiMcpEditingSourceId && _aiMcpEditingSourceId === srcKey;
    const visBadge = `
      <span class="chip ai-mcp-src-vis-toggle" data-idx="${idx}" style="font-size:10px;padding:1px 6px;cursor:pointer;border:1px solid ${isPriv ? 'rgba(255,165,0,0.3)' : 'rgba(56,139,253,0.3)'};background:${isPriv ? 'rgba(255,165,0,0.12)' : 'rgba(56,139,253,0.12)'};color:${isPriv ? '#f0883e' : '#58a6ff'};" title="Click to toggle between Private (stored in overlay, git-ignored) and Public (shared via git) — saves immediately on backend">
        ${isPriv ? '🔒 Private' : '🌐 Public'}
      </span>
    `;
    const statusChip = isOk
      ? `<span class="chip ok" style="font-size:10px;padding:1px 6px;">${s.count || 0} skills</span>`
      : `<span class="chip err" style="font-size:10px;padding:1px 6px;" title="${esc(s.resolved_path || 'Directory not found on disk')}">⚠️ Directory not found</span>`;
    const syncSt = String(s.sync_status || (s.vectordb_exists ? "READY" : "NOT_SYNCED")).toUpperCase();
    const syncInterrupted = Boolean(s.sync_interrupted);
    const syncBadge = syncSt === "IS_SYNC"
      ? `<span class="chip mono" style="font-size:9.5px;padding:1px 6px;color:#e3b341;background:rgba(227,179,65,0.14);border:1px solid rgba(227,179,65,0.4);" title="Currently syncing / regenerating into VectorDB">🔄 IS_SYNC</span>`
      : (syncSt === "READY" && syncInterrupted
        ? `<span class="chip mono" style="font-size:9.5px;padding:1px 6px;color:#d29922;background:rgba(210,153,34,0.14);border:1px solid rgba(210,153,34,0.4);" title="Last sync was cancelled/aborted mid-way — old chunks are still queryable but this source is stale. Run 🔄 Sync to ChromaDB to finish indexing.">🟡 PARTIAL</span>`
        : (syncSt === "READY"
          ? `<span class="chip mono" style="font-size:9.5px;padding:1px 6px;color:#3fb950;background:rgba(63,185,80,0.12);border:1px solid rgba(63,185,80,0.35);" title="Synced and ready for VectorDB & MCP queries">🟢 READY</span>`
          : (syncSt === "ERROR"
            ? `<span class="chip mono" style="font-size:9.5px;padding:1px 6px;color:#f85149;background:rgba(248,81,73,0.12);border:1px solid rgba(248,81,73,0.35);" title="Last sync failed — click 🔄 to regenerate">🔴 ERROR</span>`
            : `<span class="chip mono" style="font-size:9.5px;padding:1px 6px;opacity:0.75;" title="Not yet synced into VectorDB">⚪ NOT_SYNCED</span>`)));
    const syncDateRaw = String(s.last_synced_at || "").trim();
    const syncDateShort = syncDateRaw.length >= 16 ? syncDateRaw.slice(0, 16) : syncDateRaw;
    const syncDateChip = syncDateShort
      ? `<span class="chip mono" style="font-size:9.5px;padding:1px 6px;opacity:0.8;background:rgba(255,255,255,0.04);" title="Last VectorDB sync: ${esc(syncDateRaw)}">🕒 ${esc(syncDateShort)}</span>`
      : '';
    const gitLink = s.repo_url
      ? `<a href="${esc(s.repo_url)}" target="_blank" style="color:var(--accent);font-size:11px;text-decoration:none;" title="Open Git repo">↗ Git</a>`
      : '';
    const gitSyncBtn = s.repo_url
      ? `<button type="button" class="btn btn-xs ai-mcp-src-git-sync" data-idx="${idx}" style="padding:2px 7px;font-size:10.5px;white-space:nowrap;" title="${isOk ? 'git pull latest changes from remote (uses saved GitHub PAT for private HTTPS repos)' : 'git clone repo into local_path (uses saved GitHub PAT for private HTTPS repos)'}">${isOk ? '🔄 Pull' : '⬇ Clone'}</button>`
      : '';

    return `
      <div style="padding:6px 8px;background:var(--bg);border:1px solid ${s.enabled ? 'var(--border)' : 'rgba(255,255,255,0.06)'};border-radius:6px;opacity:${s.enabled ? '1' : '0.6'};">
        <div style="display:flex;align-items:center;gap:8px;">
          <input type="checkbox" class="ai-mcp-src-toggle" data-idx="${idx}" ${s.enabled ? 'checked' : ''} title="${s.enabled ? 'Source enabled (click to disable on backend)' : 'Source disabled (click to enable on backend)'}">
          <div style="flex:1;min-width:0;">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <strong style="font-size:11px;color:var(--text);">${esc(s.name || s.id)}</strong>
              ${visBadge}
              ${s.project ? `<span class="chip" style="font-size:10px;padding:1px 6px;background:rgba(255,255,255,0.06);color:var(--accent);" title="Project: ${esc(s.project)}">🏷️ ${esc(s.project)}</span>` : ''}
              ${s.aosp_version ? `<span class="chip" style="font-size:10px;padding:1px 6px;background:rgba(74,222,128,0.12);color:#4ade80;border:1px solid rgba(74,222,128,0.3);" title="Version / Target: ${esc(s.aosp_version.toUpperCase())}">🏷️ ${esc(s.aosp_version.toUpperCase())}</span>` : ''}
              ${s.branch ? `<span class="chip mono" style="font-size:10px;padding:1px 6px;background:rgba(163,113,247,0.12);color:#d2a8ff;border:1px solid rgba(163,113,247,0.3);" title="Git Branch: ${esc(s.branch)}">🌿 ${esc(s.branch)}</span>` : ''}
              ${syncBadge}
              ${syncDateChip}
              ${statusChip}
              ${gitLink}
            </div>
            <div class="mono meta" style="font-size:10px;display:flex;align-items:center;gap:6px;margin-top:2px;min-width:0;" title="${esc(s.resolved_path || s.local_path)}${s.source_size_human ? ` (${esc(s.source_size_human)})` : ''}">
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(s.local_path)}</span>
              ${s.source_size_human ? `<span style="flex-shrink:0;opacity:0.85;color:var(--text);">(${esc(s.source_size_human)})</span>` : ''}
            </div>
            ${s.vectordb_rel_path ? (() => {
        const partPrefix = `${s.shard_key}__p`;
        const matchedShards = (_aiChromaShards || []).filter(sh => sh.key === s.shard_key || String(sh.key || "").startsWith(partPrefix));
        const corruptShards = matchedShards.filter(sh => sh.corrupted);
        const shardMeta = corruptShards[0] || matchedShards[0];
        const isCorrupt = corruptShards.length > 0;
        const shardBytes = Number(s.vectordb_size_bytes || 0) + Number(s.bm25_size_bytes || 0);
        const partsCount = Number(s.shard_parts || 1);
        const readyParts = Number(s.ready_parts || 0);
        // Evaluate per-shard size severity when auto-split into multiple small shards
        const perShardBytes = partsCount > 1 ? Math.round(shardBytes / partsCount) : shardBytes;
        const sev = _getDbSizeSeverity(perShardBytes, isCorrupt);
        const vdbColor = sev.level !== "ok" ? sev.color : (s.vectordb_exists ? "#3fb950" : "var(--muted)");
        const tilde = s.is_shared_shard ? "~" : "";
        const vdbSizeTxt = s.vectordb_size_human && s.vectordb_size_bytes > 0 ? ` (${tilde}${esc(s.vectordb_size_human)})` : (s.vectordb_exists ? " (0 B)" : "");
        const bm25SizeTxt = s.bm25_size_human && s.bm25_size_bytes > 0 ? ` (${tilde}${esc(s.bm25_size_human)})` : (s.bm25_exists ? " (0 B)" : "");
        const shareNote = s.is_shared_shard && s.shard_total_size_human
          ? ` · ${s.indexed_chunks || 0} chunks (shared shard total: ${s.shard_total_size_human})`
          : (s.indexed_chunks ? ` · ${s.indexed_chunks} chunks` : "");
        const partsLabel = (syncSt === "IS_SYNC" && partsCount > 1 && readyParts > 0 && readyParts < partsCount)
          ? `🧩 ${readyParts}/${partsCount} ready`
          : `🧩 ${partsCount} shards`;
        const partsPill = partsCount > 1
          ? `<button type="button" class="chip ai-mcp-src-folders" data-idx="${idx}" style="font-size:9px;padding:0px 5px;color:#58a6ff;background:rgba(56,139,253,0.12);border:1px solid rgba(56,139,253,0.35);cursor:pointer;" title="Click to inspect subfolders inside this source (${readyParts}/${partsCount} shards queryable)">${partsLabel}</button>`
          : "";
        const warnPill = sev.level !== "ok"
          ? `<span class="chip" style="font-size:9px;padding:0px 5px;color:${sev.color};background:${sev.bg};border:1px solid ${sev.border};font-weight:${sev.bold ? 700 : 600};" title="${esc(shardMeta?.warning || `Shard size threshold: ${sev.label}`)}">${sev.icon} ${esc(sev.label)}</span>`
          : "";
        const shardKeyFromRel = String(s.vectordb_rel_path || "").replace(/^.*shards\//, "").split("/")[0]
          || `${String(s.project || "default").toLowerCase()}__${String(s.aosp_version || "shared").toLowerCase()}`;
        const cgMeta = (_aiCodeGraphByShard && _aiCodeGraphByShard[shardKeyFromRel]) || null;
        const cgHasCode = Boolean(cgMeta && (cgMeta.nodes > 0 || cgMeta.files > 0));
        const cgSizeTxt = cgMeta && cgMeta.size_bytes > 0 ? ` (${_fmtBytesShort(cgMeta.size_bytes)})` : "";
        const cgTxt = cgHasCode
          ? `${cgMeta.nodes || 0}n · ${cgMeta.edges || 0}e${cgSizeTxt}`
          : (cgMeta ? "0 code files" : "not indexed");
        const cgColor = cgHasCode ? "#a371f7" : "var(--muted)";
        return `
            <div class="mono meta" style="font-size:9.5px;display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:2px;opacity:0.9;">
              <span title="VectorDB shard path: ${esc(s.vectordb_path || s.vectordb_rel_path)}${esc(shareNote)}${shardMeta?.warning ? ` — ${esc(shardMeta.warning)}` : ''}" style="color:${vdbColor};font-weight:${sev.bold ? 700 : 400};">🗄️ VectorDB: ${esc(s.vectordb_rel_path)}${vdbSizeTxt}</span>
              <span title="BM25s index path: ${esc(s.bm25_path || s.bm25_rel_path)}${esc(shareNote)}" style="color:${s.bm25_exists ? '#58a6ff' : 'var(--muted)'};">⚡ BM25s: ${esc(s.bm25_rel_path)}${bm25SizeTxt}</span>
              <span title="Code Graph SQLite: shards/${esc(shardKeyFromRel)}/code_graph.db (${cgMeta ? `${cgMeta.files || 0} files` : 'synced after BM25s'})" style="color:${cgColor};">🕸️ Graph: ${esc(cgTxt)}</span>
              ${partsPill}
              ${warnPill}
            </div>`;
      })() : ''}
          </div>
          ${gitSyncBtn}
          <button type="button" class="btn btn-xs ghost ai-mcp-src-folders" data-idx="${idx}" style="padding:2px 7px;font-size:11px;" title="Inspect subfolders & optionally split selected folders into independent sources (no rigid 30 MB cut)" ${!isOk ? 'disabled' : ''}>📂</button>
          <button type="button" class="btn btn-xs ghost ai-mcp-src-reindex" data-idx="${idx}" style="padding:2px 7px;font-size:11px;" title="Regenerate / Re-index only this source (cleans old chunks & re-syncs with current Auto-Split setting)" ${(!s.enabled || !isOk) ? 'disabled' : ''}>🔄</button>
          <button type="button" class="btn btn-xs ghost ai-mcp-src-edit" data-key="${esc(srcKey)}" style="padding:2px 7px;font-size:11px;" title="Edit this source">✏️</button>
          <button type="button" class="btn danger ai-mcp-src-del" data-idx="${idx}" style="padding:2px 7px;font-size:11px;" title="Delete this source">🗑</button>
        </div>
        <div class="ai-mcp-src-folders-panel hidden" data-key="${esc(srcKey)}" style="margin-top:6px;padding:8px 10px;border-top:1px dashed var(--border);background:rgba(255,255,255,0.02);border-radius:4px;"></div>
      </div>
    `;
  }).join("");

  container.querySelectorAll(".ai-mcp-src-vis-toggle").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      const idx = parseInt(e.currentTarget.dataset.idx, 10);
      const src = _aiMcpSources[idx];
      const srcKey = src?.uuid || src?.id;
      if (!srcKey) return;
      const wasPriv = (src.visibility === "private" || src.is_private === true);
      const nextVis = wasPriv ? "public" : "private";
      try {
        const res = await api(`/api/ai/mcp/sources/${encodeURIComponent(srcKey)}`, {
          method: "PUT",
          body: JSON.stringify({ visibility: nextVis, is_private: !wasPriv }),
        });
        if (Array.isArray(res?.sources)) _aiMcpSources = res.sources;
        renderAIMcpSourcesList();
        renderAIChatContextSelects();
        toast("Source Updated ✅", `"${src.name || src.id}" is now ${!wasPriv ? "🔒 Private" : "🌐 Public"}.`, "ok", 2500);
      } catch (err) {
        toast("Update Visibility Failed", err.message, "err");
      }
    });
  });

  container.querySelectorAll(".ai-mcp-src-toggle").forEach(cb => {
    cb.addEventListener("change", async (e) => {
      const idx = parseInt(e.currentTarget.dataset.idx, 10);
      const src = _aiMcpSources[idx];
      const srcKey = src?.uuid || src?.id;
      if (!srcKey) return;
      const nextEnabled = Boolean(e.currentTarget.checked);
      try {
        const res = await api(`/api/ai/mcp/sources/${encodeURIComponent(srcKey)}`, {
          method: "PUT",
          body: JSON.stringify({ enabled: nextEnabled }),
        });
        if (Array.isArray(res?.sources)) _aiMcpSources = res.sources;
        renderAIMcpSourcesList();
        renderAIChatContextSelects();
        toast("Source Updated ✅", `"${src.name || src.id}" ${nextEnabled ? "enabled" : "disabled"}.`, "ok", 2200);
      } catch (err) {
        e.currentTarget.checked = !nextEnabled;
        toast("Update Source Failed", err.message, "err");
      }
    });
  });

  const openEditSourceDialog = (skey) => {
    const src = (_aiMcpSources || []).find(item => (item.uuid || item.id) === skey);
    if (!src) return;
    document.getElementById("ai-mcp-edit-source-modal")?.remove();
    const isPriv = (src.visibility === "private" || src.is_private === true);
    const hasRepoUrl = Boolean((src.repo_url || "").trim());
    const hasGit = Boolean(hasRepoUrl || src.is_git_repo || (src.branch || "").trim());
    const curBranch = (src.branch || "").trim();
    const branchPresets = ["main", "master", "release", "dev", "develop"];
    const isCustomBranch = Boolean(curBranch && !branchPresets.includes(curBranch));
    const branchSelectOpts = [
      `<option value="" ${!curBranch ? "selected" : ""}>(Auto / Default branch)</option>`,
      ...(isCustomBranch ? [`<option value="${esc(curBranch)}" selected>🌿 ${esc(curBranch)}</option>`] : []),
      ...branchPresets.map(b => `<option value="${b}" ${curBranch === b ? "selected" : ""}>🌿 ${b}</option>`),
      `<option value="__custom__">✏️ Custom branch…</option>`,
    ].join("");

    const backdrop = document.createElement("div");
    backdrop.id = "ai-mcp-edit-source-modal";
    backdrop.style.cssText = "position:fixed;inset:0;z-index:10050;background:rgba(0,0,0,0.62);display:flex;align-items:center;justify-content:center;padding:16px;";
    backdrop.innerHTML = `
      <div style="width:96vw;max-width:1200px;background:var(--surface, #161b22);border:1px solid var(--border);border-radius:10px;box-shadow:0 18px 48px rgba(0,0,0,0.55);overflow:hidden;">
        <div style="display:flex;align-items:center;justify-content:space-between;padding:12px 16px;border-bottom:1px solid var(--border);">
          <div style="display:flex;align-items:center;gap:8px;">
            <span style="font-size:15px;">✏️</span>
            <strong style="font-size:13.5px;color:var(--text);">Edit Knowledge Source</strong>
            <span class="chip" style="font-size:10px;padding:1px 7px;opacity:0.85;">${hasRepoUrl ? "🔗 Git Repository" : "📁 Local Folder"}</span>
          </div>
          <button type="button" class="btn btn-xs ghost ai-mcp-dlg-close" title="Close">✕</button>
        </div>
        <div style="padding:16px 18px;display:flex;flex-direction:column;gap:12px;">
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;">
            <label style="display:flex;flex-direction:column;gap:4px;">
              <span class="meta" style="font-size:11px;">Source Name</span>
              <input type="text" class="term-input ai-mcp-dlg-name" value="${esc(src.name || '')}" placeholder="e.g. AAOS Car Service" style="font-size:12.5px;padding:6px 10px;height:36px;box-sizing:border-box;width:100%;">
            </label>
            <label style="display:flex;flex-direction:column;gap:4px;">
              <span class="meta" style="font-size:11px;">Visibility</span>
              <select class="theme-select ai-mcp-dlg-vis" style="font-size:12.5px;padding:6px 10px;height:36px;line-height:1.4;box-sizing:border-box;width:100%;">
                <option value="public" ${!isPriv ? "selected" : ""}>🌐 Public (Shared)</option>
                <option value="private" ${isPriv ? "selected" : ""}>🔒 Private (Local Overlay)</option>
              </select>
            </label>
          </div>
          <label style="display:flex;flex-direction:column;gap:4px;">
            <span class="meta" style="font-size:11px;">Local Folder Path <span style="opacity:0.65;">(🔒 locked — delete &amp; add new source to change path)</span></span>
            <input type="text" class="term-input mono ai-mcp-dlg-path" value="${esc(src.local_path || '')}" readonly disabled style="font-size:12.5px;padding:6px 10px;height:36px;box-sizing:border-box;width:100%;opacity:0.68;cursor:not-allowed;">
          </label>
          ${hasRepoUrl ? `
          <label style="display:flex;flex-direction:column;gap:4px;">
            <span class="meta" style="font-size:11px;">Git Repository URL <span style="opacity:0.65;">(🔒 locked)</span></span>
            <input type="text" class="term-input mono ai-mcp-dlg-url" value="${esc(src.repo_url || '')}" readonly disabled style="font-size:12.5px;padding:6px 10px;height:36px;box-sizing:border-box;width:100%;opacity:0.68;cursor:not-allowed;">
          </label>
          ` : ""}
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;">
            <label style="display:flex;flex-direction:column;gap:4px;">
              <span class="meta" style="font-size:11px;">Project Target</span>
              <select class="theme-select ai-mcp-dlg-project" style="font-size:12.5px;padding:6px 10px;height:36px;line-height:1.4;box-sizing:border-box;width:100%;">${buildEditProjectOpts(src.project)}</select>
            </label>
            <label style="display:flex;flex-direction:column;gap:4px;">
              <span class="meta" style="font-size:11px;">AOSP / Target Version</span>
              <select class="theme-select ai-mcp-dlg-version" style="font-size:12.5px;padding:6px 10px;height:36px;line-height:1.4;box-sizing:border-box;width:100%;">${buildEditVersionOpts(src.aosp_version)}</select>
            </label>
          </div>
          ${hasGit ? `
          <div class="ai-mcp-dlg-branch-row" style="display:flex;flex-direction:column;gap:4px;padding:8px 10px;border-radius:6px;background:rgba(163,113,247,0.08);border:1px solid rgba(163,113,247,0.28);">
            <span class="meta" style="font-size:11px;color:#d2a8ff;">🌿 Git Branch <span style="opacity:0.75;">(used for <code>git pull --ff-only origin &lt;branch&gt;</code>)</span></span>
            <div style="display:flex;gap:8px;align-items:center;width:100%;">
              <select class="theme-select ai-mcp-dlg-branch-sel" style="flex:1;font-size:12.5px;padding:6px 10px;height:36px;line-height:1.4;box-sizing:border-box;width:100%;">${branchSelectOpts}</select>
              <input type="text" class="term-input mono ai-mcp-dlg-branch-custom hidden" value="" placeholder="Type custom branch name..." style="flex:1;font-size:12.5px;padding:6px 10px;height:36px;box-sizing:border-box;width:100%;">
            </div>
          </div>
          ` : ""}
          <label style="display:flex;align-items:center;gap:8px;margin-top:2px;cursor:pointer;">
            <input type="checkbox" class="ai-mcp-dlg-enabled" ${src.enabled !== false ? "checked" : ""}>
            <span style="font-size:12px;color:var(--text);">Enabled for VectorDB sync &amp; search</span>
          </label>
        </div>
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:10px 16px;border-top:1px solid var(--border);background:rgba(255,255,255,0.02);">
          <span class="meta mono" style="font-size:10px;opacity:0.7;">${src.uuid ? `uuid: ${esc(src.uuid)}` : `id: ${esc(src.id)}`}</span>
          <div style="display:flex;gap:8px;">
            <button type="button" class="btn btn-xs ai-mcp-dlg-cancel">Cancel</button>
            <button type="button" class="btn btn-xs primary ai-mcp-dlg-save">💾 Save Changes</button>
          </div>
        </div>
      </div>
    `;

    const closeDlg = () => {
      document.removeEventListener("keydown", onEsc);
      backdrop.remove();
    };
    const onEsc = (ev) => {
      if (ev.key === "Escape") closeDlg();
    };
    document.addEventListener("keydown", onEsc);
    backdrop.addEventListener("click", (ev) => {
      if (ev.target === backdrop) closeDlg();
    });
    backdrop.querySelector(".ai-mcp-dlg-close")?.addEventListener("click", closeDlg);
    backdrop.querySelector(".ai-mcp-dlg-cancel")?.addEventListener("click", closeDlg);

    const branchSel = backdrop.querySelector(".ai-mcp-dlg-branch-sel");
    const branchCustomInp = backdrop.querySelector(".ai-mcp-dlg-branch-custom");
    const getSelectedBranch = () => {
      if (!hasGit || !branchSel) return (src.branch || "").trim();
      const sv = (branchSel.value || "").trim();
      return sv === "__custom__" ? (branchCustomInp?.value || "").trim() : sv;
    };
    branchSel?.addEventListener("change", () => {
      const isCust = branchSel.value === "__custom__";
      branchCustomInp?.classList.toggle("hidden", !isCust);
      if (isCust) branchCustomInp?.focus();
    });

    backdrop.querySelector(".ai-mcp-dlg-save")?.addEventListener("click", async (ev) => {
      const saveBtn = ev.currentTarget;
      const vis = backdrop.querySelector(".ai-mcp-dlg-vis")?.value || "public";
      const payload = {
        name: (backdrop.querySelector(".ai-mcp-dlg-name")?.value || "").trim(),
        local_path: (src.local_path || "").trim(),
        project: (backdrop.querySelector(".ai-mcp-dlg-project")?.value || "").trim(),
        aosp_version: (backdrop.querySelector(".ai-mcp-dlg-version")?.value || "").trim(),
        repo_url: (src.repo_url || "").trim(),
        branch: getSelectedBranch(),
        visibility: vis,
        is_private: vis === "private",
        enabled: Boolean(backdrop.querySelector(".ai-mcp-dlg-enabled")?.checked),
      };
      if (!payload.local_path) {
        toast("Missing Path", "Local folder path cannot be empty.", "err");
        return;
      }
      saveBtn.disabled = true;
      saveBtn.textContent = "⏳ Saving…";
      try {
        await api(`/api/ai/mcp/sources/${encodeURIComponent(skey)}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        closeDlg();
        toast("Source Updated 💾", `Saved changes to "${payload.name || skey}".`, "ok", 2800);
        await loadAIMcpStatus();
      } catch (err) {
        toast("Edit Source Failed", err.message, "err");
        saveBtn.disabled = false;
        saveBtn.textContent = "💾 Save Changes";
      }
    });

    document.body.appendChild(backdrop);
    backdrop.querySelector(".ai-mcp-dlg-name")?.focus();
  };

  container.querySelectorAll(".ai-mcp-src-edit").forEach(btn => {
    btn.addEventListener("click", (e) => {
      const skey = e.currentTarget.dataset.key || "";
      if (skey) openEditSourceDialog(skey);
    });
  });

  container.querySelectorAll(".ai-mcp-src-git-sync").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      const b = e.currentTarget;
      const idx = parseInt(b.dataset.idx, 10);
      const src = _aiMcpSources[idx];
      if (!src) return;
      const origText = b.textContent;
      b.disabled = true;
      b.textContent = "⏳ Git…";
      try {
        const res = await api("/api/ai/mcp/source/git-sync", {
          method: "POST",
          body: JSON.stringify({
            source_id: src.id || "",
            repo_url: src.repo_url || "",
            local_path: src.local_path || "",
            branch: src.branch || "",
          }),
        });
        toast("Git Sync OK 🔄", res.message || "Repository synced!", "ok", 4500);
        await loadAIMcpStatus();
      } catch (err) {
        toast("Git Sync Failed ❌", err.message, "err", 6500);
      } finally {
        b.disabled = false;
        b.textContent = origText;
      }
    });
  });

  container.querySelectorAll(".ai-mcp-src-folders").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      const idx = parseInt(e.currentTarget.dataset.idx, 10);
      const src = _aiMcpSources[idx];
      const srcKey = src?.uuid || src?.id;
      if (!srcKey) return;
      const card = e.currentTarget.closest(".ai-mcp-src-folders-panel")?.parentElement || e.currentTarget.parentElement?.parentElement;
      const panel = container.querySelector(`.ai-mcp-src-folders-panel[data-key="${CSS.escape(srcKey)}"]`) || card?.querySelector(".ai-mcp-src-folders-panel");
      if (!panel) return;
      if (!panel.classList.contains("hidden")) {
        panel.classList.add("hidden");
        return;
      }
      panel.classList.remove("hidden");
      await _loadAndRenderSourceFolders(panel, srcKey, src);
    });
  });

  container.querySelectorAll(".ai-mcp-src-reindex").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      const idx = parseInt(e.currentTarget.dataset.idx, 10);
      const src = _aiMcpSources[idx];
      const srcKey = src?.uuid || src?.id;
      if (!srcKey) return;
      const name = src.name || src.id;
      const splitSel = $("#ai-mcp-auto-split-select")?.value ?? "30";
      const splitLbl = splitSel === "0" ? "Off (single shard)" : `> ${splitSel} MB`;
      const ok = typeof confirmDialog === "function"
        ? await confirmDialog({
          title: `🔄 Regenerate VectorDB for "${name}"?`,
          icon: "🔄",
          message: `Clear existing VectorDB chunks & hashes for ONLY "${name}" and re-index it from scratch?`,
          detail: `Path: ${src.local_path || ""}\nAuto-Split threshold: ${splitLbl}\nOther Knowledge Sources will NOT be affected.`,
          hint: "💡 Use this after changing Auto-Split MB or repairing a stale/corrupted source without deleting it.",
          confirmText: "🔄 Regenerate Source",
          cancelText: "Cancel",
        })
        : window.confirm(`Regenerate VectorDB for "${name}"?`);
      if (!ok) return;
      const prevStatus = src.sync_status;
      src.sync_status = "IS_SYNC";
      setAIMcpSyncButtons(true);
      renderAIMcpSourcesList();
      try {
        const res = await api(`/api/ai/mcp/sources/${encodeURIComponent(srcKey)}/reindex`, { method: "POST" });
        if (res.sync_status) src.sync_status = res.sync_status;
        if (res.progress) {
          renderAIMcpSyncProgress(res.progress);
        } else {
          renderAIMcpSourcesList();
        }
        toast("Regenerating Source 🔄", `Started full re-index for "${res.source_name || name}".`, "ok", 4000);
        startAIMcpSyncPolling(true);
        $("#ai-mcp-sync-progress")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      } catch (err) {
        src.sync_status = prevStatus;
        setAIMcpSyncButtons(false);
        renderAIMcpSourcesList();
        toast("Regenerate Failed ❌", err.message, "err", 5000);
      }
    });
  });

  container.querySelectorAll(".ai-mcp-src-del").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      const idx = parseInt(e.currentTarget.dataset.idx, 10);
      const src = _aiMcpSources[idx];
      const srcKey = src?.uuid || src?.id;
      if (!srcKey) return;
      const name = src.name || src.id || "this source";
      const ok = await confirmDialog({
        title: "Delete Knowledge Source?",
        message: `Are you sure you want to permanently remove "${name}"?`,
        detail: `Path: ${src.local_path || "—"}\nProject: ${src.project || "aosp_aaos"} | AOSP: ${src.aosp_version || "shared"}`,
        hint: "⚠️ All indexed VectorDB chunks & hash cache for this source will also be deleted. Uncheck the source instead if you only want to disable it.",
        confirmText: "Yes, Delete",
        cancelText: "No",
        icon: "🗑",
      });
      if (!ok) return;

      try {
        await api(`/api/ai/mcp/sources/${encodeURIComponent(srcKey)}`, { method: "DELETE" });
        toast("Source Deleted 🗑", `Removed "${name}" and cleaned its VectorDB data.`, "ok", 4000);
        await loadAIMcpStatus();
      } catch (err) {
        toast("Delete Source Error", err.message, "err");
      }
    });
  });
}

const _aiMcpFoldersCache = {};

async function _loadAndRenderSourceFolders(panel, srcKey, src, forceRefresh = false, targetMb = 0) {
  if (!panel || !srcKey) return;
  const cacheKey = `${srcKey}::${targetMb}`;
  if (!forceRefresh && _aiMcpFoldersCache[cacheKey]) {
    _renderSourceFoldersPanel(panel, srcKey, src, _aiMcpFoldersCache[cacheKey], targetMb);
    return;
  }
  panel.innerHTML = `<div class="meta" style="font-size:10.5px;padding:6px 0;">⏳ Scanning &amp; balancing subfolders of <b>${esc(src?.name || srcKey)}</b>…</div>`;
  try {
    const q = targetMb ? `?target_mb=${encodeURIComponent(targetMb)}` : "";
    const res = await api(`/api/ai/mcp/sources/${encodeURIComponent(srcKey)}/folders${q}`, { cache: "no-store" });
    _aiMcpFoldersCache[cacheKey] = res;
    _renderSourceFoldersPanel(panel, srcKey, src, res, targetMb);
  } catch (err) {
    panel.innerHTML = `<div style="font-size:10.5px;color:#f85149;padding:4px 0;">⚠️ Failed to scan subfolders: ${esc(err?.message || err)}</div>`;
  }
}

function _renderSourceFoldersPanel(panel, srcKey, src, data, targetMb = 0) {
  const folders = Array.isArray(data?.folders) ? data.folders : [];
  if (!folders.length) {
    panel.innerHTML = `<div class="meta" style="font-size:10.5px;padding:4px 0;">No indexable subfolders found inside this source.</div>`;
    return;
  }
  const stChip = (st, added) => {
    if (added) return `<span class="chip mono" style="font-size:9px;padding:0px 5px;color:#58a6ff;background:rgba(56,139,253,0.12);border:1px solid rgba(56,139,253,0.35);">✓ Separate Source</span>`;
    const u = String(st || "").toUpperCase();
    if (u === "IS_SYNC") return `<span class="chip mono" style="font-size:9px;padding:0px 5px;color:#e3b341;background:rgba(227,179,65,0.14);border:1px solid rgba(227,179,65,0.4);">🔄 IS_SYNC</span>`;
    if (u === "READY") return `<span class="chip mono" style="font-size:9px;padding:0px 5px;color:#3fb950;background:rgba(63,185,80,0.12);border:1px solid rgba(63,185,80,0.35);">🟢 READY</span>`;
    return `<span class="chip mono" style="font-size:9px;padding:0px 5px;opacity:0.75;">⚪ NOT_SYNCED</span>`;
  };
  const rowsHtml = folders.map((f, i) => {
    const canSplit = !f.already_added && f.rel_path !== ".";
    const subTag = f.auto_split ? `<span class="chip" style="font-size:8.5px;padding:0px 4px;color:#a371f7;border-color:rgba(163,113,247,0.35);">✂️ sub</span>` : "";
    return `
      <label style="display:flex;align-items:center;gap:8px;padding:3px 4px;border-bottom:1px solid rgba(255,255,255,0.05);font-size:10.5px;cursor:${canSplit ? "pointer" : "default"};opacity:${canSplit ? "1" : "0.75"};">
        <input type="checkbox" class="ai-mcp-fld-chk" data-fidx="${i}" ${canSplit ? "" : "disabled"}>
        <span class="mono" style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text);" title="${esc(f.full_path)}">📁 ${esc(f.name)}</span>
        ${subTag}
        <span class="mono meta" style="font-size:9.5px;flex-shrink:0;">📦 ${esc(f.size_human)} · ${Number(f.file_count || 0).toLocaleString()}f</span>
        ${stChip(f.status, f.already_added && f.rel_path !== ".")}
      </label>
    `;
  }).join("");

  const splittableCount = folders.filter(f => !f.already_added && f.rel_path !== ".").length;
  const effLbl = data?.effective_target_human ? ` · split target: ${esc(data.effective_target_human)}` : "";
  panel.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;flex-wrap:wrap;">
      <span style="font-size:10.5px;font-weight:600;color:var(--text);">📂 Subfolders (${folders.length}) · ${esc(data.total_human || "")} · ${Number(data.total_files || 0).toLocaleString()} files${effLbl}</span>
      <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
        <select class="ai-mcp-fld-target" style="font-size:9.5px;padding:1px 5px;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:4px;" title="Subfolder split threshold (defaults to configured Auto-Split MB)">
          <option value="0" ${targetMb === 0 ? "selected" : ""}>Auto (config MB)</option>
          <option value="-1" ${targetMb === -1 ? "selected" : ""}>Top-level only</option>
          <option value="20" ${targetMb === 20 ? "selected" : ""}>~20 MB</option>
          <option value="30" ${targetMb === 30 ? "selected" : ""}>~30 MB</option>
          <option value="40" ${targetMb === 40 ? "selected" : ""}>~40 MB</option>
          <option value="60" ${targetMb === 60 ? "selected" : ""}>~60 MB</option>
        </select>
        ${splittableCount ? `<button type="button" class="btn btn-xs ghost ai-mcp-fld-all" style="font-size:9.5px;padding:1px 6px;">Select All</button>` : ""}
        ${splittableCount ? `<button type="button" class="btn btn-xs ghost ai-mcp-fld-none" style="font-size:9.5px;padding:1px 6px;">None</button>` : ""}
        <button type="button" class="btn btn-xs ghost ai-mcp-fld-refresh" style="font-size:9.5px;padding:1px 6px;" title="Re-scan subfolders">⟳</button>
      </div>
    </div>
    <div style="max-height:240px;overflow-y:auto;padding-right:4px;">${rowsHtml}</div>
    ${splittableCount ? `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:6px;padding-top:6px;border-top:1px solid rgba(255,255,255,0.06);flex-wrap:wrap;">
        <span class="meta ai-mcp-fld-sel-info" style="font-size:10px;">Select balanced folders to split into independent sources</span>
        <button type="button" class="btn btn-xs primary ai-mcp-fld-split-btn" disabled style="font-size:10px;padding:3px 9px;">✂️ Split Selected into Sources (0)</button>
      </div>
    ` : ""}
  `;

  const updateBtn = () => {
    const checked = Array.from(panel.querySelectorAll(".ai-mcp-fld-chk:checked"));
    const splitBtn = panel.querySelector(".ai-mcp-fld-split-btn");
    if (splitBtn) {
      splitBtn.disabled = checked.length === 0;
      splitBtn.textContent = `✂️ Split Selected into Sources (${checked.length})`;
    }
  };
  panel.querySelector(".ai-mcp-fld-target")?.addEventListener("change", (e) => {
    const nextMb = parseInt(e.currentTarget.value, 10) || 0;
    _loadAndRenderSourceFolders(panel, srcKey, src, false, nextMb);
  });
  panel.querySelectorAll(".ai-mcp-fld-chk").forEach(cb => cb.addEventListener("change", updateBtn));
  panel.querySelector(".ai-mcp-fld-all")?.addEventListener("click", () => {
    panel.querySelectorAll(".ai-mcp-fld-chk:not(:disabled)").forEach(cb => { cb.checked = true; });
    updateBtn();
  });
  panel.querySelector(".ai-mcp-fld-none")?.addEventListener("click", () => {
    panel.querySelectorAll(".ai-mcp-fld-chk").forEach(cb => { cb.checked = false; });
    updateBtn();
  });
  panel.querySelector(".ai-mcp-fld-refresh")?.addEventListener("click", () => {
    _loadAndRenderSourceFolders(panel, srcKey, src, true, targetMb);
  });
  panel.querySelector(".ai-mcp-fld-split-btn")?.addEventListener("click", async (e) => {
    const b = e.currentTarget;
    const chosen = Array.from(panel.querySelectorAll(".ai-mcp-fld-chk:checked"))
      .map(cb => folders[parseInt(cb.dataset.fidx, 10)])
      .filter(Boolean);
    if (!chosen.length) return;
    const payloadSources = chosen.map(f => ({
      id: f.suggested_id,
      name: f.suggested_name,
      local_path: f.full_path,
      project: data.project || src?.project || "aosp_aaos",
      aosp_version: data.aosp_version || src?.aosp_version || "",
      visibility: data.visibility || src?.visibility || "private",
      enabled: true,
    }));
    b.disabled = true;
    b.textContent = "⏳ Adding…";
    try {
      const res = await api("/api/ai/mcp/sources/bulk-add", {
        method: "POST",
        body: JSON.stringify({ sources: payloadSources }),
      });
      delete _aiMcpFoldersCache[srcKey];
      toast("Subfolders Split ✂️", `Added ${res.added_count || 0} folder source(s). You can now disable the parent or sync each folder independently.`, "ok", 5500);
      await loadAIMcpStatus();
    } catch (err) {
      toast("Split Failed ❌", err?.message || String(err), "err", 5000);
      updateBtn();
    }
  });
}

let _aiMcpStatusInFlight = null;

async function loadAIMcpStatus() {
  if (_aiMcpStatusInFlight) return _aiMcpStatusInFlight;
  _aiMcpStatusInFlight = _loadAIMcpStatusImpl().finally(() => {
    _aiMcpStatusInFlight = null;
  });
  return _aiMcpStatusInFlight;
}

async function _loadAIMcpStatusImpl() {
  const _MCP_CACHE_KEY = "telua_ai_mcp_sources_cache_v1";
  const _withTimeout = (ms) => (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function")
    ? { cache: "no-store", signal: AbortSignal.timeout(ms) }
    : { cache: "no-store" };

  // Step 0 (0ms instant paint): show cached Configured Knowledge Sources from localStorage immediately
  // while fresh backend config loads in <20ms.
  if (!_aiMcpSourcesLoaded) {
    try {
      const rawSnap = localStorage.getItem(_MCP_CACHE_KEY);
      if (rawSnap) {
        const snap = JSON.parse(rawSnap);
        if (snap && Array.isArray(snap.sources)) {
          if (Array.isArray(snap.projects)) _aiProjects = snap.projects;
          if (Array.isArray(snap.aosp_versions)) _aiAospVersions = snap.aosp_versions;
          _aiMcpSources = snap.sources;
          _aiMcpSourcesLoaded = true;
          _aiMcpSourcesError = "";
          renderAIProjectsSelect();
          renderAIAospVersionsSelect();
          renderAIMcpSourcesList();
        }
      }
    } catch { /* ignore cache parse errors */ }
  }

  // Helper to update ChromaDB status pill independently (never blocks Configured Knowledge Sources!)
  const _applyChromaStatus = (st, errReason = "") => {
    const pill = $("#ai-mcp-status-pill");
    if (pill) {
      if (!st) {
        pill.textContent = "ChromaDB: status unavailable";
        pill.title = `Failed to load /api/ai/chroma/status: ${errReason || "timeout"}`;
        pill.className = "chip warn";
      } else if (st.installed) {
        const sc = st.shard_count || (st.shards ? st.shards.length : 0);
        const bad = Array.isArray(st.corrupted_shards) ? st.corrupted_shards : [];
        const baseTxt = sc > 0
          ? `ChromaDB: ${Number(st.doc_count || 0).toLocaleString()} docs (${sc} shard${sc > 1 ? "s" : ""})`
          : `ChromaDB: ${Number(st.doc_count || 0).toLocaleString()} docs`;
        pill.textContent = bad.length
          ? `${baseTxt} · ⚠️ ${bad.length} corrupted`
          : baseTxt;
        if (Array.isArray(st.shards) && st.shards.length) {
          pill.title = st.shards.map(sh =>
            sh.corrupted
              ? `⚠️ ${sh.key}: ${sh.warning || "corrupted HNSW"}`
              : `${sh.key}: ${sh.doc_count} docs`
          ).join("\n");
        }
        pill.className = bad.length ? "chip warn" : "chip ok";
      } else {
        pill.textContent = "ChromaDB: uninitialized";
        pill.className = "chip";
      }
    }
    if (st && Array.isArray(st.shards)) {
      _aiChromaShards = st.shards;
    }
  };

  let _latestChromaStatus = null;

  try {
    // Phase 1 (instant, <20ms): fetch lightweight /api/ai/mcp/config?lite=1 FIRST
    // BEFORE firing /api/ai/chroma/status (which opens SQLite/HNSW shards and can stall on HGFS).
    // Retry once after a short 600ms backoff if a background sync momentarily saturated the server.
    let cfgRes = null;
    try {
      cfgRes = await api("/api/ai/mcp/config?lite=1", _withTimeout(30000));
    } catch (_firstErr) {
      await new Promise(r => setTimeout(r, 600));
      cfgRes = await api("/api/ai/mcp/config?lite=1", _withTimeout(30000));
    }
    if (!cfgRes) {
      throw new Error("Failed to fetch /api/ai/mcp/config");
    }

    // Fire /api/ai/chroma/status in background AFTER config+sources have already loaded
    api("/api/ai/chroma/status", _withTimeout(20000))
      .then((st) => {
        _latestChromaStatus = st || null;
        _applyChromaStatus(_latestChromaStatus);
      })
      .catch((err) => {
        _applyChromaStatus(null, err?.message || "timeout");
      });

    const st = _latestChromaStatus;
    const srcRes = cfgRes;

    _aiProjects = Array.isArray(cfgRes?.projects)
      ? cfgRes.projects
      : (Array.isArray(cfgRes?.config?.projects) ? cfgRes.config.projects : []);
    _aiAospVersions = Array.isArray(cfgRes?.aosp_versions)
      ? cfgRes.aosp_versions
      : (Array.isArray(cfgRes?.config?.aosp_versions) ? cfgRes.config.aosp_versions : []);
    _aiMcpSources = Array.isArray(cfgRes?.sources) ? cfgRes.sources : [];
    _aiMcpSourcesLoaded = true;
    _aiMcpSourcesError = "";

    // Persist lightweight snapshot for 0ms instant paint next time the modal opens
    try {
      localStorage.setItem(_MCP_CACHE_KEY, JSON.stringify({
        ts: Date.now(),
        projects: _aiProjects,
        aosp_versions: _aiAospVersions,
        sources: _aiMcpSources,
      }));
    } catch { /* ignore quota errors */ }
    const dbUsage = srcRes?.db_usage || cfgRes?.db_usage || null;
    const dbSizeBadge = $("#ai-mcp-db-size-badge");
    if (dbSizeBadge && dbUsage) {
      const corruptedList = Array.isArray(st?.corrupted_shards) ? st.corrupted_shards : [];
      const hasCorrupted = corruptedList.length > 0;
      const sev = _getDbSizeSeverity(dbUsage.total_bytes || 0, hasCorrupted);
      const tagSuffix = sev.label ? ` · ${sev.label}` : "";
      dbSizeBadge.textContent = `${sev.icon} Total DB: ${dbUsage.total_human || "0 B"} (VectorDB ${dbUsage.vectordb_human || "0 B"} · BM25s ${dbUsage.bm25_human || "0 B"})${tagSuffix}`;
      dbSizeBadge.style.color = sev.color || "";
      dbSizeBadge.style.background = sev.bg || "";
      dbSizeBadge.style.border = sev.border ? `1px solid ${sev.border}` : "";
      dbSizeBadge.style.fontWeight = sev.bold ? "700" : "";
      const corruptTip = hasCorrupted
        ? "\n⚠️ Corrupted shards:\n" + corruptedList.map(c => `- ${c.key}: ${c.warning}`).join("\n")
        : "";
      dbSizeBadge.title = `${dbUsage.shard_count || 0} shard folder(s) under ai_agent/data/shards/${corruptTip}`;
    }
    refreshAICodeGraphBadge();
    const extsEl = $("#ai-mcp-sync-exts");
    if (extsEl && Array.isArray(cfgRes?.supported_exts) && cfgRes.supported_exts.length) {
      const codeSet = new Set(Array.isArray(cfgRes.code_exts) ? cfgRes.code_exts : []);
      extsEl.innerHTML =
        `<span style="opacity:0.8;margin-right:2px;">📄 Indexed formats (${cfgRes.supported_exts.length}):</span>` +
        cfgRes.supported_exts.map(ext => {
          const isCode = codeSet.has(ext);
          const style = isCode
            ? "font-size:9px;padding:0px 4px;border-radius:3px;background:rgba(56,139,253,0.14);color:#58a6ff;border:1px solid rgba(56,139,253,0.3);"
            : "font-size:9px;padding:0px 4px;border-radius:3px;background:rgba(255,255,255,0.06);color:var(--muted);border:1px solid var(--border);";
          const tip = isCode ? "Code file (AST/structure-aware chunking)" : "Doc / config / template file";
          return `<span style="${style}" title="${tip}">${esc(ext)}</span>`;
        }).join("");
    }
    const ignEl = $("#ai-mcp-sync-ignored-dirs");
    if (ignEl && Array.isArray(cfgRes?.ignored_dirs) && cfgRes.ignored_dirs.length) {
      const ignStyle = "font-size:9px;padding:0px 4px;border-radius:3px;background:rgba(210,153,34,0.10);color:#d29922;border:1px solid rgba(210,153,34,0.28);";
      ignEl.innerHTML =
        `<span style="opacity:0.8;margin-right:2px;">🚫 Ignored folders (${cfgRes.ignored_dirs.length}):</span>` +
        cfgRes.ignored_dirs.map(d => `<span style="${ignStyle}" title="Pruned & skipped during VectorDB sync">${esc(d)}</span>`).join("");
    }
    renderAIProjectsSelect();
    renderAIAospVersionsSelect();
    renderAIMcpSourcesList();
    loadAIMcpConfluenceConfig();

    const schedSel = $("#ai-mcp-schedule-select");
    if (schedSel && cfgRes?.config) {
      const delayH = Number(cfgRes.config.startup_delay_hours ?? 1);
      const intH = Number(cfgRes.config.sync_interval_hours ?? 3);
      if (!cfgRes.config.auto_sync_enabled) {
        schedSel.value = "manual";
      } else if (!intH) {
        schedSel.value = "startup_only";
      } else if (delayH >= 1 && intH === 3) {
        schedSel.value = "delay1_every3";
      } else {
        schedSel.value = String(intH || "3");
      }
    }
    const ramLimSel = $("#ai-mcp-ram-limit-select");
    if (ramLimSel && cfgRes?.config) {
      const lim = cfgRes.config.sync_max_ram_gb;
      ramLimSel.value = (lim !== undefined && lim !== null) ? String(lim) : "64";
    }
    const splitMbSel = $("#ai-mcp-auto-split-select");
    if (splitMbSel && cfgRes?.config) {
      const smb = cfgRes.config.sync_auto_split_mb;
      const eff = (smb !== undefined && smb !== null) ? String(smb) : "30";
      splitMbSel.value = eff;
      const modalSplit = $("#ai-split-aosp-max-mb");
      if (modalSplit) modalSplit.value = eff;
    }

    const info = $("#ai-mcp-sync-info");
    if (info) {
      const syncTime = cfgRes?.config?.last_sync || "never synced";
      const total = cfgRes?.skills_count || 0;
      const delayH = Number(cfgRes?.config?.startup_delay_hours ?? 1);
      const intH = Number(cfgRes?.config?.sync_interval_hours ?? 3);
      const sched = !cfgRes?.config?.auto_sync_enabled
        ? "manual"
        : (!intH ? "startup only" : (delayH > 0 ? `After ${delayH}h + Every ${intH}h` : `Every ${intH}h`));
      const activeCount = (_aiMcpSources || []).filter(s => s.enabled).length;
      info.textContent = `Total ${total} skills (${activeCount}/${_aiMcpSources.length} sources enabled) · Schedule: ${sched} · Last sync: ${syncTime}`;
    }

    const countEl = $("#ai-mcp-count");
    if (countEl && cfgRes?.skills_count != null) countEl.textContent = String(cfgRes.skills_count);

    // Phase 2 (non-blocking background): load skill file preview list without ever delaying Configured Knowledge Sources
    const listEl = $("#ai-mcp-skills-list");
    if (listEl) {
      api("/api/ai/mcp/skills?limit=150", _withTimeout(25000)).then((skillsRes) => {
        if (!skillsRes || !Array.isArray(skillsRes.skills)) return;
        if (countEl) countEl.textContent = String(skillsRes.count ?? skillsRes.skills.length);
        const more = skillsRes.truncated
          ? `<div class="meta" style="padding:4px 0;">… showing first ${skillsRes.skills.length} of ${skillsRes.count} files</div>`
          : "";
        listEl.innerHTML = (skillsRes.skills.map(s =>
          `<div style="padding:4px 0;border-bottom:1px solid rgba(255,255,255,0.06);display:flex;justify-content:space-between;align-items:baseline;gap:8px;">
            <div>
              <span style="color:var(--accent);font-weight:600;">[${esc(s.source_id || 'skill')}:${esc(s.category)}]</span>
              <span class="mono">${esc(s.name)}</span>
              ${s.title && s.title !== s.name ? `<span style="color:var(--text);opacity:0.85;margin-left:4px;">— ${esc(s.title)}</span>` : ''}
            </div>
            <span style="color:#8b949e;font-size:10px;flex-shrink:0;">${Math.round(s.size_bytes / 1024 * 10) / 10}KB</span>
          </div>`
        ).join("") + more) || "(no skill files found)";
      }).catch(() => { /* non-blocking preview */ });
    }
  } catch (err) {
    const errMsg = err?.message || String(err || "Failed to connect to backend");
    if (Array.isArray(_aiMcpSources) && _aiMcpSources.length > 0 && _aiMcpSourcesLoaded) {
      // Keep the last loaded list visible instead of wiping it out on a transient refresh hiccup
      toast("Refresh Warning ⚠️", `Could not refresh from backend (${errMsg}). Showing last loaded list.`, "warn", 4500);
    } else {
      _aiMcpSourcesLoaded = false;
      _aiMcpSourcesError = errMsg;
      renderAIMcpSourcesList();
    }
    const info = $("#ai-mcp-sync-info");
    if (info && !_aiMcpSources.length) info.textContent = `Error reading MCP config: ${errMsg}`;
  }
  // If a sync is running (started earlier, by the scheduler, or before a page
  // reload) re-attach the live progress view.
  resumeAIMcpSyncProgress();
}

/* ---------------- ChromaDB sync live progress ---------------- */
let _aiMcpSyncTimer = null;

function _fmtBytes(n) {
  if (!n) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i ? 1 : 0)} ${u[i]}`;
}

function _fmtDuration(s) {
  if (s == null) return "—";
  s = Math.round(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return h ? `${h}h${String(m).padStart(2, "0")}m` : m ? `${m}m${String(sec).padStart(2, "0")}s` : `${sec}s`;
}

function setAIMcpSyncButtons(running) {
  const isRun = !!running;
  const btn = $("#btn-ai-mcp-sync");
  if (btn) {
    btn.disabled = isRun;
    btn.textContent = isRun ? "⏳ Syncing..." : "🔄 Sync to ChromaDB";
  }
  $("#btn-ai-mcp-sync-cancel")?.classList.toggle("hidden", !isRun);
  document.querySelectorAll(".ai-mcp-src-reindex").forEach(b => {
    if (isRun) {
      b.disabled = true;
    } else {
      const idx = parseInt(b.dataset.idx, 10);
      const s = _aiMcpSources[idx];
      b.disabled = !(s && s.enabled && s.exists !== false);
    }
  });
}

function _applyBackendSourceStatuses(p) {
  if (!p || !Array.isArray(_aiMcpSources) || !_aiMcpSources.length) return;
  const statusMap = (p.source_statuses && typeof p.source_statuses === "object") ? p.source_statuses : null;
  const syncedMap = (p.source_last_synced && typeof p.source_last_synced === "object") ? p.source_last_synced : null;
  const activeSet = new Set(Array.isArray(p.active_syncing_sources) ? p.active_syncing_sources : []);
  if (!statusMap && !syncedMap && !activeSet.size) return;
  let changed = false;
  for (const s of _aiMcpSources) {
    const sid = s.id || "";
    const suuid = s.uuid || "";
    let nextSt = null;
    if (p.running && (activeSet.has(sid) || (suuid && activeSet.has(suuid)))) {
      nextSt = "IS_SYNC";
    } else if (statusMap) {
      if (sid && statusMap[sid]) nextSt = statusMap[sid];
      else if (suuid && statusMap[suuid]) nextSt = statusMap[suuid];
    }
    if (nextSt && s.sync_status !== nextSt) {
      s.sync_status = nextSt;
      changed = true;
    }
    if (syncedMap) {
      const nextTs = (sid && syncedMap[sid]) || (suuid && syncedMap[suuid]) || "";
      if (nextTs && s.last_synced_at !== nextTs) {
        s.last_synced_at = nextTs;
        changed = true;
      }
    }
  }
  if (changed) {
    renderAIMcpSourcesList();
  }
}

function renderAIMcpSyncProgress(p) {
  const box = $("#ai-mcp-sync-progress");
  if (!box || !p || p.phase === "idle") return;
  box.classList.remove("hidden");
  setAIMcpSyncButtons(p.running);
  _applyBackendSourceStatuses(p);

  const n = (v) => Number(v || 0).toLocaleString();
  const titles = {
    starting: "⏳ Starting…",
    indexing: p.scan_done ? "⚙️ Indexing into ChromaDB…" : "🔍 Scanning folders + indexing…",
    cancelling: "⏹ Cancelling…",
    done: "✅ Sync complete",
    cancelled: "⏹ Sync cancelled",
    error: "❌ Sync failed",
  };
  const _fmtClock = (ts) => {
    if (!ts) return "";
    try {
      const d = new Date(Number(ts) * 1000);
      if (isNaN(d.getTime())) return "";
      const pad = (x) => String(x).padStart(2, "0");
      return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
    } catch { return ""; }
  };

  const title = $("#ai-mcp-sync-progress-title");
  if (title) {
    const startClock = _fmtClock(p.started_at);
    const totalDur = p.elapsed_s != null ? _fmtDuration(p.elapsed_s) : "";
    if (p.running) {
      const srcPart = p.current_source ? ` — ${p.current_source}` : "";
      const startPart = startClock ? ` · 🕒 Start: ${startClock}` : "";
      title.textContent = `${titles[p.phase] || p.phase}${srcPart}${startPart}`;
    } else {
      const timeParts = [];
      if (startClock) timeParts.push(`🕒 Start: ${startClock}`);
      if (totalDur) timeParts.push(`⏱ Total: ${totalDur}`);
      title.textContent = `${titles[p.phase] || p.phase}${timeParts.length ? ` · ${timeParts.join(" · ")}` : ""}`;
    }
    if (p.started_at) {
      const fullStart = new Date(Number(p.started_at) * 1000).toLocaleString();
      const fullEnd = p.finished_at ? new Date(Number(p.finished_at) * 1000).toLocaleString() : "running";
      title.title = `Started: ${fullStart} | Finished: ${fullEnd}${totalDur ? ` | Duration: ${totalDur}` : ""}`;
    }
  }

  const bar = $("#ai-mcp-sync-progress-bar");
  const pctEl = $("#ai-mcp-sync-progress-pct");
  let pct = p.percent;
  if (!p.running && p.phase === "done") pct = 100;
  if (bar) {
    bar.style.width = `${pct != null ? pct : 0}%`;
    bar.style.background = p.phase === "error" ? "var(--err, #f85149)" : "var(--accent)";
  }
  if (pctEl) {
    pctEl.textContent = pct != null
      ? `${pct}%${p.running && p.eta_s != null ? ` · ETA ${_fmtDuration(p.eta_s)}` : ""}`
      : `${n(p.files_discovered)} files found…`;
  }

  const hwEl = $("#ai-mcp-sync-progress-hw");
  if (hwEl) {
    const rCnt = Number(p.reader_threads || 0);
    const eCnt = Number(p.embed_workers || 0);
    const wCnt = Number(p.writer_threads || 1);
    const totalThreads = 1 + rCnt + eCnt + wCnt; // +1 walker
    const ramFree = Number(p.ram_avail_gb || 0);
    const ramTot = Number(p.ram_total_gb || 0);
    const bSz = Number(p.batch_size || 50);
    const pills = [];
    if (rCnt || eCnt || wCnt) {
      if (p.embedding_model) {
        pills.push(
          `<span style="padding:1px 7px;border-radius:999px;background:rgba(56,139,253,0.12);border:1px solid rgba(56,139,253,0.35);color:#58a6ff;cursor:help;" ` +
          `title="Active embedding model loaded from VectorDB config (AI Config → Embedding Model)">` +
          `🧬 Model: <b>${esc(p.embedding_model)}</b></span>`
        );
      }
      pills.push(
        `<span style="padding:1px 7px;border-radius:999px;background:rgba(88,166,255,0.12);border:1px solid rgba(88,166,255,0.35);color:#79c0ff;cursor:help;" ` +
        `title="Auto-scaled sync threads: 1 Walker + ${rCnt} Readers (file scan/AST chunking) + ${eCnt} Parallel Embedders (vector compute) + ${wCnt} Shard Writer(s) (SQLite/HNSW commit)">` +
        `🧵 Threads: <b>${totalThreads}</b> (${rCnt}R · ${eCnt}E · ${wCnt}W)</span>`
      );
      pills.push(
        `<span style="padding:1px 7px;border-radius:999px;background:rgba(163,113,247,0.12);border:1px solid rgba(163,113,247,0.35);color:#d2a8ff;cursor:help;" ` +
        `title="Chunks per VectorDB upsert() batch: groups ${bSz} code/doc chunks per write for fast commits while yielding cleanly to AI Agent queries between batches">` +
        `📦 Batch: <b>${bSz}</b></span>`
      );
    }
    if (ramFree > 0 || ramTot > 0) {
      const ramColor = ramFree >= 12 ? "#3fb950" : (ramFree >= 6 ? "#d29922" : "#f85149");
      const ramBg = ramFree >= 12 ? "rgba(63,185,80,0.12)" : (ramFree >= 6 ? "rgba(210,153,34,0.12)" : "rgba(248,81,73,0.12)");
      const ramText = ramTot > 0 ? `${ramFree.toFixed(1)} / ${ramTot.toFixed(1)} GB free` : `${ramFree.toFixed(1)} GB free`;
      const procNow = Number(p.proc_ram_gb || 0);
      const procPeak = Number(p.proc_ram_peak_gb || 0);
      const ramMin = Number(p.ram_min_avail_gb || 0);
      const ramLim = Number(p.ram_limit_gb ?? 64);
      const limSeg = ramLim > 0 ? ` · Cap: ${ramLim} GB` : "";
      const procSeg = procPeak > 0
        ? ` · Used: <b>${procNow > 0 ? procNow.toFixed(2) : procPeak.toFixed(2)} GB</b> (Peak <b>${procPeak.toFixed(2)} GB</b>)`
        : (procNow > 0 ? ` · Used: <b>${procNow.toFixed(2)} GB</b>` : "");
      const minTip = ramMin > 0 ? ` | Lowest free RAM during sync: ${ramMin.toFixed(1)} GB` : "";
      const capTip = ramLim > 0 ? ` | Configured cap: ${ramLim} GB (effective: min(${ramLim}, free))` : " | Configured cap: Unlimited";
      pills.push(
        `<span style="padding:1px 7px;border-radius:999px;background:${ramBg};border:1px solid ${ramColor}55;color:${ramColor};cursor:help;" ` +
        `title="Live available system RAM & Telua process RSS / Peak RAM during sync${capTip}${minTip}">` +
        `💾 RAM: <b>${ramText}</b>${limSeg}${procSeg}</span>`
      );
    }
    hwEl.innerHTML = pills.join("");
    hwEl.style.display = pills.length ? "flex" : "none";
  }

  const stats = $("#ai-mcp-sync-progress-stats");
  if (stats) {
    stats.textContent =
      `Files ${n(p.files_processed)}/${n(p.files_discovered)}${p.scan_done ? "" : "+"}` +
      ` · ${_fmtBytes(p.bytes_processed)}/${_fmtBytes(p.bytes_discovered)}` +
      ` · indexed ${n(p.files_indexed)} (${n(p.chunks_written)} chunks, ${n(p.batches_written)} batches)` +
      ` · cached ${n(p.files_skipped)}` +
      (p.files_too_large ? ` · too large ${n(p.files_too_large)}` : "") +
      (p.files_failed ? ` · failed ${n(p.files_failed)}` : "") +
      ` · ${p.files_per_s || 0} files/s, ${p.chunks_per_s || 0} chunks/s, ${p.mb_per_s || 0} MB/s` +
      (p.running && p.active_stage ? ` · ⚙️ ${p.active_stage}` : "") +
      ` · elapsed ${_fmtDuration(p.elapsed_s)}`;
  }
  const fileEl = $("#ai-mcp-sync-progress-file");
  if (fileEl) {
    fileEl.textContent = p.running
      ? (p.current_file ? `→ ${p.current_file}` : "")
      : (p.last_error ? `Last error: ${p.last_error}` : "");
    fileEl.title = fileEl.textContent;
  }
  const logEl = $("#ai-mcp-sync-progress-log");
  if (logEl) {
    const evts = Array.isArray(p.recent_events) ? p.recent_events : [];
    if (evts.length > 0) {
      logEl.textContent = evts.join("\n");
      logEl.classList.remove("hidden");
      logEl.scrollTop = logEl.scrollHeight;
    } else {
      logEl.textContent = "";
      logEl.classList.add("hidden");
    }
  }
  const bm25El = $("#ai-mcp-sync-bm25-log");
  if (bm25El) {
    const bEvts = Array.isArray(p.bm25_events) ? p.bm25_events : [];
    if (bEvts.length > 0 || p.bm25_running) {
      const hdr = p.bm25_running ? "⚡ BM25s Indexer (running in parallel…)\n" : "⚡ BM25s Indexer\n";
      bm25El.textContent = hdr + (bEvts.length ? bEvts.join("\n") : "Waiting for shard warmup…");
      bm25El.classList.remove("hidden");
      bm25El.scrollTop = bm25El.scrollHeight;
    } else {
      bm25El.textContent = "";
      bm25El.classList.add("hidden");
    }
  }
}

function startAIMcpSyncPolling(forceRestart = false) {
  if (_aiMcpSyncTimer) {
    if (!forceRestart) return;
    clearTimeout(_aiMcpSyncTimer);
    _aiMcpSyncTimer = null;
  }
  let _announcedDone = false;
  const tick = async () => {
    let p = null;
    try {
      const res = await api("/api/ai/mcp/sync/status");
      p = res.progress;
      renderAIMcpSyncProgress(p);
    } catch (_) { /* transient network error: keep polling */ }
    if (p && !p.running) {
      setAIMcpSyncButtons(false);
      if (!_announcedDone) {
        _announcedDone = true;
        const r = p.result || {};
        if (p.phase === "done") {
          toast("MCP Sync Success 🎉", `Indexed ${r.indexed ?? 0} files (${r.chunks ?? 0} chunks), ${r.skipped ?? 0} cached, in ${_fmtDuration(r.elapsed_s)}.`, "ok", 6000);
        } else if (p.phase === "cancelled") {
          toast("Sync Cancelled", `Indexed ${r.indexed ?? 0} files before stopping.`, "ok", 4500);
        } else {
          toast("Sync Error", r.error || p.last_error || "Sync failed", "err");
        }
        loadAIMcpStatus();
        loadAIMcpGithubToken();
        loadAIMcpGerritConfig();
      }
      // Keep polling briefly while post-sync BM25s warmup finishes in parallel so its log updates live
      if (!p.bm25_running) {
        _aiMcpSyncTimer = null;
        loadAIMcpStatus();
        return;
      }
    }
    _aiMcpSyncTimer = setTimeout(tick, 1000);
  };
  _aiMcpSyncTimer = setTimeout(tick, 300);
}

async function resumeAIMcpSyncProgress() {
  if (_aiMcpSyncTimer) return;
  try {
    const res = await api("/api/ai/mcp/sync/status");
    if (res.progress && res.progress.phase && res.progress.phase !== "idle") {
      renderAIMcpSyncProgress(res.progress);
      if (res.progress.running) {
        startAIMcpSyncPolling();
      }
    }
  } catch (_) { /* ignore */ }
}

/* ---------------- IBM RTC (Rational Team Concert / EWM) ---------------- */
function _syncAIRtcAuthModeUI() {
  const mode = $("#ai-mcp-rtc-auth-mode")?.value || "jazz_form";
  const needUser = mode === "jazz_form" || mode === "basic";
  const userWrap = $("#ai-mcp-rtc-user-wrap");
  if (userWrap) userWrap.style.opacity = needUser ? "1" : "0.45";
  const userInp = $("#ai-mcp-rtc-user");
  if (userInp) userInp.disabled = !needUser;

  const lbl = $("#ai-mcp-rtc-secret-label");
  const inp = $("#ai-mcp-rtc-secret");
  if (mode === "cookie") {
    if (lbl) lbl.textContent = "Session Cookie (JSESSIONID / LtpaToken2)";
    if (inp) inp.placeholder = "Paste browser Cookie header (leave empty to keep saved)";
  } else if (mode === "bearer") {
    if (lbl) lbl.textContent = "Bearer / Personal Access Token";
    if (inp) inp.placeholder = "Paste Bearer token (leave empty to keep saved)";
  } else {
    if (lbl) lbl.textContent = "Password";
    if (inp) inp.placeholder = "Password (leave empty to keep saved)";
  }
}

function _renderAIRtcBadge(r) {
  const badge = $("#ai-mcp-rtc-badge");
  const secStatus = $("#ai-mcp-rtc-secret-status");
  if (secStatus) {
    secStatus.textContent = r?.has_password ? `Saved (${r.password_masked || "****"})` : "Not set";
  }
  if (!badge) return;
  if (r?.enabled && r?.base_url && r?.has_password) {
    const perm = r.allow_comment ? "R/W" : "Read-Only";
    badge.textContent = `● Active (${r.auth_mode || "jazz_form"} · ${perm})`;
    badge.className = "chip ok";
  } else if (r?.enabled) {
    badge.textContent = "⚠ Incomplete";
    badge.className = "chip";
  } else {
    badge.textContent = "○ Disabled";
    badge.className = "chip";
  }
}

const RTC_ONLY_MY_ITEMS_STORAGE_KEY = "telua_rtc_only_my_items";

function _getCachedRtcOnlyMyItems() {
  try {
    const raw = localStorage.getItem(RTC_ONLY_MY_ITEMS_STORAGE_KEY);
    if (raw === "true") return true;
    if (raw === "false") return false;
  } catch { /* ignore */ }
  return null;
}

function _setCachedRtcOnlyMyItems(val) {
  try {
    localStorage.setItem(RTC_ONLY_MY_ITEMS_STORAGE_KEY, val ? "true" : "false");
  } catch { /* ignore */ }
}

function _initRtcOnlyMyItemsCache() {
  const el = $("#ai-mcp-rtc-only-mine");
  if (!el) return;
  const cached = _getCachedRtcOnlyMyItems();
  el.checked = cached !== null ? cached : true;
  el.addEventListener("change", () => {
    _setCachedRtcOnlyMyItems(Boolean(el.checked));
  });
}

async function loadAIMcpRtcConfig() {
  try {
    const res = await api("/api/ai/rtc");
    const r = res?.rtc;
    if (!r) return;
    if ($("#ai-mcp-rtc-enabled")) $("#ai-mcp-rtc-enabled").checked = Boolean(r.enabled);
    if ($("#ai-mcp-rtc-verify-ssl")) $("#ai-mcp-rtc-verify-ssl").checked = r.verify_ssl !== false;
    if ($("#ai-mcp-rtc-only-mine")) {
      const cached = _getCachedRtcOnlyMyItems();
      const onlyMine = cached !== null ? cached : (r.only_my_items !== false);
      $("#ai-mcp-rtc-only-mine").checked = onlyMine;
      if (cached === null) _setCachedRtcOnlyMyItems(onlyMine);
    }
    if ($("#ai-mcp-rtc-allow-comment")) $("#ai-mcp-rtc-allow-comment").checked = Boolean(r.allow_comment);
    if ($("#ai-mcp-rtc-url")) $("#ai-mcp-rtc-url").value = r.base_url || "";
    if ($("#ai-mcp-rtc-auth-mode")) $("#ai-mcp-rtc-auth-mode").value = r.auth_mode || "jazz_form";
    if ($("#ai-mcp-rtc-user")) $("#ai-mcp-rtc-user").value = r.username || "";
    if ($("#ai-mcp-rtc-secret")) $("#ai-mcp-rtc-secret").value = "";
    if ($("#ai-mcp-rtc-project")) $("#ai-mcp-rtc-project").value = r.project_area || "";
    if ($("#ai-mcp-rtc-query")) $("#ai-mcp-rtc-query").value = r.default_query || "oslc_cm:closed=false";
    _syncAIRtcAuthModeUI();
    _renderAIRtcBadge(r);
  } catch { /* ignore */ }
}

function _collectAIRtcFormPayload() {
  return {
    enabled: Boolean($("#ai-mcp-rtc-enabled")?.checked),
    verify_ssl: Boolean($("#ai-mcp-rtc-verify-ssl")?.checked),
    only_my_items: Boolean($("#ai-mcp-rtc-only-mine")?.checked),
    allow_comment: Boolean($("#ai-mcp-rtc-allow-comment")?.checked),
    base_url: ($("#ai-mcp-rtc-url")?.value || "").trim(),
    auth_mode: $("#ai-mcp-rtc-auth-mode")?.value || "jazz_form",
    username: ($("#ai-mcp-rtc-user")?.value || "").trim(),
    password: ($("#ai-mcp-rtc-secret")?.value || "").trim(),
    project_area: ($("#ai-mcp-rtc-project")?.value || "").trim(),
    default_query: ($("#ai-mcp-rtc-query")?.value || "").trim() || "oslc_cm:closed=false",
  };
}

async function saveAIMcpRtcConfig() {
  const btn = $("#btn-ai-mcp-rtc-save");
  const resEl = $("#ai-mcp-rtc-result");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving…"; }
  try {
    const payload = _collectAIRtcFormPayload();
    _setCachedRtcOnlyMyItems(payload.only_my_items);
    const res = await api("/api/ai/rtc", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if ($("#ai-mcp-rtc-secret")) $("#ai-mcp-rtc-secret").value = "";
    _renderAIRtcBadge(res?.rtc);
    if (typeof loadTasks === "function") loadTasks();
    if (resEl) resEl.innerHTML = `<span style="color:#3fb950;">✓ Saved</span>`;
    toast("IBM RTC Saved 🎫", "Đã lưu cấu hình IBM RTC vào ai_rtc.json.", "ok", 2600);
  } catch (err) {
    if (resEl) resEl.innerHTML = `<span style="color:#f85149;">✕ ${esc(err.message)}</span>`;
    toast("Save RTC Failed", err.message, "err", 4000);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "💾 Save RTC"; }
  }
}

async function testAIMcpRtcConnection() {
  const btn = $("#btn-ai-mcp-rtc-test");
  const resEl = $("#ai-mcp-rtc-result");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Testing…"; }
  if (resEl) resEl.textContent = "Connecting to IBM RTC (timeout 30s)…";
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 32000);
  try {
    const res = await api("/api/ai/rtc/test", {
      method: "POST",
      body: JSON.stringify(_collectAIRtcFormPayload()),
      signal: ctrl.signal,
    });
    const info = res?.info || {};
    const msg = `✓ Connected (${info.auth_mode || "ok"} · ${info.project_areas_count || 0} project areas)`;
    if (resEl) resEl.innerHTML = `<span style="color:#3fb950;">${esc(msg)}</span>`;
    toast("IBM RTC Connected 🎫", msg, "ok", 3200);
  } catch (err) {
    const msg = err?.name === "AbortError"
      ? "Timeout sau 30s — không nhận được phản hồi từ server IBM RTC (kiểm tra VPN/URL/Proxy)."
      : (err?.message || "Connection failed");
    if (resEl) resEl.innerHTML = `<span style="color:#f85149;">✕ ${esc(msg)}</span>`;
    toast("IBM RTC Test Failed", msg, "err", 4500);
  } finally {
    clearTimeout(timer);
    if (btn) { btn.disabled = false; btn.textContent = "🔌 Test Connection"; }
  }
}

async function previewAIMcpRtcWorkItems() {
  const btn = $("#btn-ai-mcp-rtc-preview");
  const box = $("#ai-mcp-rtc-preview-box");
  const resEl = $("#ai-mcp-rtc-result");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Loading…"; }
  try {
    const payload = _collectAIRtcFormPayload();
    const res = await api("/api/ai/rtc/preview", {
      method: "POST",
      body: JSON.stringify({ ...payload, query: payload.default_query, limit: 15 }),
    });
    const items = res?.items || [];
    if (resEl) resEl.innerHTML = `<span style="color:#3fb950;">✓ ${items.length} work item(s)</span>`;
    if (box) {
      box.classList.remove("hidden");
      if (!items.length) {
        box.innerHTML = `<div class="meta">Không tìm thấy Work Item nào khớp query hiện tại.</div>`;
      } else {
        box.innerHTML = items.map(it =>
          `<div style="padding:5px 0;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;gap:8px;align-items:center;">` +
          `<div style="min-width:0;">` +
          `<a href="${esc(it.url || "#")}" target="_blank" rel="noopener" class="mono" style="color:var(--accent);font-weight:700;">#${esc(it.id)}</a> ` +
          `<span>${esc(it.title)}</span>` +
          `</div>` +
          `<span class="chip mono" style="font-size:10px;flex-shrink:0;">${esc(it.status || it.type || "-")}</span>` +
          `</div>`
        ).join("");
      }
    }
  } catch (err) {
    if (resEl) resEl.innerHTML = `<span style="color:#f85149;">✕ ${esc(err.message)}</span>`;
    toast("Preview RTC Failed", err.message, "err", 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "📥 Preview Work Items"; }
  }
}

async function syncAIMcpRtcToTasks() {
  const btn = $("#btn-ai-mcp-rtc-sync-tasks");
  const resEl = $("#ai-mcp-rtc-result");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Syncing…"; }
  try {
    const query = ($("#ai-mcp-rtc-query")?.value || "").trim();
    const project_area = ($("#ai-mcp-rtc-project")?.value || "").trim();
    const only_my_items = Boolean($("#ai-mcp-rtc-only-mine")?.checked);
    _setCachedRtcOnlyMyItems(only_my_items);
    const res = await api("/api/tasks/sync-rtc", {
      method: "POST",
      body: JSON.stringify({ query, project_area, limit: 25, only_my_items }),
    });
    const msg = `✓ Synced ${res.total_fetched || 0} RTC items (+${res.created || 0} new, ${res.updated || 0} updated)`;
    if (resEl) resEl.innerHTML = `<span style="color:#3fb950;">${esc(msg)}</span>`;
    if (typeof loadTasks === "function") loadTasks();
    toast("RTC Synced to Tasks ✅", msg, "ok", 3500);
  } catch (err) {
    if (resEl) resEl.innerHTML = `<span style="color:#f85149;">✕ ${esc(err.message)}</span>`;
    toast("Sync RTC Failed", err.message, "err", 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "📋 Sync to Tasks"; }
  }
}

/* ---------------- Trello REST API Integration ---------------- */
function _renderAITrelloBadge(cfg) {
  const badge = $("#ai-mcp-trello-badge");
  const keyStatus = $("#ai-mcp-trello-key-status");
  const tokStatus = $("#ai-mcp-trello-token-status");
  const ready = Boolean(cfg?.enabled && cfg?.has_api_key && cfg?.has_api_token);
  if (badge) {
    if (ready) {
      badge.className = "chip ok";
      const mode = cfg.allow_write ? "R/W" : "Read-Only";
      badge.textContent = `● Enabled (${mode})`;
    } else if (cfg?.has_api_key || cfg?.has_api_token) {
      badge.className = "chip";
      badge.textContent = "○ Configured (Disabled)";
    } else {
      badge.className = "chip";
      badge.textContent = "Not configured";
    }
  }
  if (keyStatus) keyStatus.textContent = cfg?.has_api_key ? `(saved: ${cfg.api_key_masked})` : "";
  if (tokStatus) tokStatus.textContent = cfg?.has_api_token ? `(saved: ${cfg.api_token_masked})` : "";
}

async function loadAIMcpTrelloConfig() {
  try {
    const res = await api("/api/ai/trello");
    const cfg = res?.trello || {};
    if ($("#ai-mcp-trello-enabled")) $("#ai-mcp-trello-enabled").checked = Boolean(cfg.enabled);
    if ($("#ai-mcp-trello-allow-write")) $("#ai-mcp-trello-allow-write").checked = Boolean(cfg.allow_write);
    if ($("#ai-mcp-trello-board")) $("#ai-mcp-trello-board").value = cfg.board_id || "";
    if ($("#ai-mcp-trello-list")) $("#ai-mcp-trello-list").value = cfg.list_id || "";
    if ($("#ai-mcp-trello-key")) $("#ai-mcp-trello-key").value = "";
    if ($("#ai-mcp-trello-token")) $("#ai-mcp-trello-token").value = "";
    _renderAITrelloBadge(cfg);
  } catch { /* ignore */ }
}

function _collectAITrelloFormPayload() {
  return {
    enabled: Boolean($("#ai-mcp-trello-enabled")?.checked),
    allow_write: Boolean($("#ai-mcp-trello-allow-write")?.checked),
    api_key: ($("#ai-mcp-trello-key")?.value || "").trim(),
    api_token: ($("#ai-mcp-trello-token")?.value || "").trim(),
    board_id: ($("#ai-mcp-trello-board")?.value || "").trim(),
    list_id: ($("#ai-mcp-trello-list")?.value || "").trim(),
  };
}

async function saveAIMcpTrelloConfig() {
  const btn = $("#btn-ai-mcp-trello-save");
  const resEl = $("#ai-mcp-trello-result");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving…"; }
  try {
    const res = await api("/api/ai/trello", {
      method: "POST",
      body: JSON.stringify(_collectAITrelloFormPayload()),
    });
    if ($("#ai-mcp-trello-key")) $("#ai-mcp-trello-key").value = "";
    if ($("#ai-mcp-trello-token")) $("#ai-mcp-trello-token").value = "";
    _renderAITrelloBadge(res?.trello);
    if (typeof loadTasks === "function") loadTasks();
    if (resEl) resEl.innerHTML = `<span style="color:#3fb950;">✓ Saved</span>`;
    toast("Trello Saved 📌", "Đã lưu cấu hình Trello vào ai_trello.json.", "ok", 2600);
  } catch (err) {
    if (resEl) resEl.innerHTML = `<span style="color:#f85149;">✕ ${esc(err.message)}</span>`;
    toast("Save Trello Failed", err.message, "err", 4000);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "💾 Save Trello"; }
  }
}

async function testAIMcpTrelloConnection() {
  const btn = $("#btn-ai-mcp-trello-test");
  const resEl = $("#ai-mcp-trello-result");
  const boardsBox = $("#ai-mcp-trello-boards-box");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Testing…"; }
  if (resEl) resEl.textContent = "Connecting to Trello…";
  try {
    const res = await api("/api/ai/trello/test", {
      method: "POST",
      body: JSON.stringify(_collectAITrelloFormPayload()),
    });
    const info = res?.info || {};
    const boards = info.boards || [];
    const userLabel = info.username ? `@${info.username}` : (info.fullName || "ok");
    const msg = `✓ Connected as ${userLabel} · ${boards.length} open board(s)`;
    if (resEl) resEl.innerHTML = `<span style="color:#3fb950;">${esc(msg)}</span>`;
    if (boardsBox) {
      boardsBox.classList.remove("hidden");
      if (!boards.length) {
        boardsBox.innerHTML = `<div class="meta">Không có Board nào đang mở trên tài khoản này.</div>`;
      } else {
        boardsBox.innerHTML =
          `<div class="meta" style="margin-bottom:5px;font-weight:600;">Click một Board để điền vào ô Default Board ID:</div>` +
          `<div style="display:flex;flex-wrap:wrap;gap:6px;">` +
          boards.map(b =>
            `<button type="button" class="btn btn-xs btn-3d-subtle ai-trello-board-pick" ` +
            `data-board-id="${esc(b.shortLink || b.id)}" title="${esc(b.url || b.id)}">` +
            `📌 ${esc(b.name)} <span class="mono" style="opacity:0.7;">(${esc(b.shortLink || b.id)})</span>` +
            `</button>`
          ).join("") +
          `</div>`;
        boardsBox.querySelectorAll(".ai-trello-board-pick").forEach(pickBtn => {
          pickBtn.addEventListener("click", () => {
            const bid = pickBtn.dataset.boardId || "";
            const inp = $("#ai-mcp-trello-board");
            if (inp) inp.value = bid;
            toast("Board Selected 📌", `Đã chọn Board ID: ${bid}. Nhấn Save Trello để lưu.`, "ok", 2400);
          });
        });
      }
    }
    toast("Trello Connected 📌", msg, "ok", 3200);
  } catch (err) {
    if (resEl) resEl.innerHTML = `<span style="color:#f85149;">✕ ${esc(err.message)}</span>`;
    toast("Trello Test Failed", err.message, "err", 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "🔌 Test & List Boards"; }
  }
}

async function previewAIMcpTrelloCards() {
  const btn = $("#btn-ai-mcp-trello-preview");
  const box = $("#ai-mcp-trello-preview-box");
  const resEl = $("#ai-mcp-trello-result");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Loading…"; }
  try {
    const payload = _collectAITrelloFormPayload();
    const res = await api("/api/ai/trello/preview", {
      method: "POST",
      body: JSON.stringify({ ...payload, limit: 20 }),
    });
    const cards = res?.cards || [];
    if (resEl) resEl.innerHTML = `<span style="color:#3fb950;">✓ ${cards.length} card(s)</span>`;
    if (box) {
      box.classList.remove("hidden");
      if (!cards.length) {
        box.innerHTML = `<div class="meta">Không tìm thấy Card nào đang mở trong Board/List này.</div>`;
      } else {
        box.innerHTML = cards.map(c =>
          `<div style="padding:5px 0;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;gap:8px;align-items:center;">` +
          `<div style="min-width:0;">` +
          `<a href="${esc(c.url || "#")}" target="_blank" rel="noopener" class="mono" style="color:var(--accent);font-weight:700;">#${esc(c.shortId || c.id.slice(-6))}</a> ` +
          `<span>${esc(c.title || c.name || "(untitled)")}</span>` +
          (c.due ? ` <span class="meta mono" style="font-size:10px;">(due ${esc(String(c.due).slice(0, 10))})</span>` : "") +
          `</div>` +
          `<span class="chip mono" style="font-size:10px;flex-shrink:0;">${esc(c.list_name || "-")}</span>` +
          `</div>`
        ).join("");
      }
    }
  } catch (err) {
    if (resEl) resEl.innerHTML = `<span style="color:#f85149;">✕ ${esc(err.message)}</span>`;
    toast("Preview Trello Failed", err.message, "err", 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "📥 Preview Cards"; }
  }
}

async function syncAIMcpTrelloToTasks() {
  const btn = $("#btn-ai-mcp-trello-sync-tasks");
  const resEl = $("#ai-mcp-trello-result");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Syncing…"; }
  try {
    const board_id = ($("#ai-mcp-trello-board")?.value || "").trim();
    const list_id = ($("#ai-mcp-trello-list")?.value || "").trim();
    const res = await api("/api/tasks/sync-trello", {
      method: "POST",
      body: JSON.stringify({ board_id, list_id, limit: 30 }),
    });
    const msg = `✓ Synced ${res.total_fetched || 0} Trello cards (+${res.created || 0} new, ${res.updated || 0} updated)`;
    if (resEl) resEl.innerHTML = `<span style="color:#3fb950;">${esc(msg)}</span>`;
    if (typeof loadTasks === "function") loadTasks();
    toast("Trello Synced to Tasks ✅", msg, "ok", 3500);
  } catch (err) {
    if (resEl) resEl.innerHTML = `<span style="color:#f85149;">✕ ${esc(err.message)}</span>`;
    toast("Sync Trello Failed", err.message, "err", 4500);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "📋 Sync to Tasks"; }
  }
}

/* ---------------- HTTP MCP Quick Check & IDE Helper ---------------- */
(function _initAIMcpQuickCheck() {
  const _mcpUrl = () => `${window.location.origin}/mcp`;

  const _syncUrlBadge = () => {
    const el = $("#ai-mcp-endpoint-url");
    if (el) {
      const u = _mcpUrl();
      el.textContent = `${u} ↗`;
      if (el.tagName === "A") el.href = u;
    }
  };

  const _copyText = async (txt, okTitle) => {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(txt);
      } else {
        const ta = document.createElement("textarea");
        ta.value = txt;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      }
      toast(okTitle, "Copied to clipboard.", "ok", 2200);
    } catch (err) {
      toast("Copy Failed", err?.message || "Clipboard unavailable", "err", 3000);
    }
  };

  async function _runQuickMcpTest() {
    const btn = $("#btn-ai-mcp-quick-test");
    const out = $("#ai-mcp-quick-test-result");
    const q = ($("#ai-mcp-quick-query")?.value || "").trim();
    const mode = $("#ai-mcp-quick-mode")?.value || "hybrid";
    const url = _mcpUrl();
    if (!out) return;
    out.classList.remove("hidden");
    out.style.color = "var(--muted)";
    out.textContent = `⏳ Testing HTTP MCP at ${url}…`;
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Testing…"; }

    const _rpc = async (payload, sid) => {
      const hdrs = { "Content-Type": "application/json", "Accept": "application/json, text/event-stream" };
      if (sid) hdrs["Mcp-Session-Id"] = sid;
      const t0 = performance.now();
      const resp = await fetch(url, { method: "POST", headers: hdrs, body: JSON.stringify(payload), cache: "no-store" });
      const ms = Math.round(performance.now() - t0);
      const nextSid = resp.headers.get("Mcp-Session-Id") || sid || "";
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data.error) {
        throw new Error(data?.error?.message || `HTTP ${resp.status}`);
      }
      return { data, ms, sid: nextSid };
    };

    try {
      // 1. Handshake
      const initR = await _rpc({
        jsonrpc: "2.0",
        id: 1,
        method: "initialize",
        params: { protocolVersion: "2025-03-26", capabilities: {}, clientInfo: { name: "telua-web-quick-check", version: "1.0" } },
      });
      const sid = initR.sid;
      const proto = initR.data?.result?.protocolVersion || "ok";
      const srvName = initR.data?.result?.serverInfo?.name || "telua-vectordb";

      // 2. vectordb_status
      const stR = await _rpc({
        jsonrpc: "2.0",
        id: 2,
        method: "tools/call",
        params: { name: "vectordb_status", arguments: {} },
      }, sid);
      const stTxt = stR.data?.result?.content?.[0]?.text || "";
      const stPreview = stTxt.split("\n").slice(0, 6).join("\n");

      const lines = [
        `✅ MCP Handshake OK (${initR.ms} ms) — ${srvName} [protocol ${proto}]`,
        `✅ vectordb_status OK (${stR.ms} ms):`,
        stPreview,
      ];

      // 3. Optional search_vectordb or query_code_graph test
      const effQuery = q || "CarAudioService";
      const isGraph = mode === "code_graph";
      const srR = await _rpc({
        jsonrpc: "2.0",
        id: 3,
        method: "tools/call",
        params: isGraph
          ? { name: "query_code_graph", arguments: { symbol: effQuery, direction: "both", depth: 2 } }
          : { name: "search_vectordb", arguments: { query: effQuery, search_mode: mode, n_results: 3 } },
      }, sid);
      const srTxt = srR.data?.result?.content?.[0]?.text || "(empty)";
      const srHeader = srTxt.split("\n").slice(0, isGraph ? 14 : 8).join("\n");
      const label = isGraph
        ? `🕸️ query_code_graph("${effQuery}") OK (${srR.ms} ms):`
        : `🔎 search_vectordb("${effQuery}", mode=${mode}) OK (${srR.ms} ms):`;
      lines.push("", label, srHeader);

      // Clean up session
      if (sid) {
        fetch(url, { method: "DELETE", headers: { "Mcp-Session-Id": sid } }).catch(() => { });
      }

      out.style.color = "var(--text)";
      out.textContent = lines.join("\n");
      toast("MCP Quick Test OK ✅", `Handshake ${initR.ms}ms · Search ${srR.ms}ms`, "ok", 3000);
    } catch (err) {
      out.style.color = "#f85149";
      out.textContent = `❌ MCP Quick Test Failed: ${err?.message || err}\nEndpoint: ${url}`;
      toast("MCP Test Failed ❌", err?.message || String(err), "err", 4500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "🧪 Quick Test MCP"; }
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    _syncUrlBadge();
    $("#btn-ai-mcp-copy-url")?.addEventListener("click", () => _copyText(_mcpUrl(), "MCP URL Copied 📋"));
    $("#btn-ai-mcp-copy-json")?.addEventListener("click", () => {
      const cfg = JSON.stringify({
        mcpServers: {
          "telua-vectordb": {
            type: "http",
            url: _mcpUrl(),
          },
        },
      }, null, 2);
      _copyText(cfg, "IDE MCP JSON Copied 📋");
    });
    $("#btn-ai-mcp-quick-test")?.addEventListener("click", _runQuickMcpTest);
    $("#ai-mcp-quick-query")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        _runQuickMcpTest();
      }
    });
  });
})();

/* ---------------- HTTP MCP Quick Check & IDE Helper ---------------- */
(function _initAIMcpQuickCheck() {
  const _mcpUrl = () => `${window.location.origin}/mcp`;

  const _syncUrlBadge = () => {
    const el = $("#ai-mcp-endpoint-url");
    if (el) {
      const u = _mcpUrl();
      el.textContent = `${u} ↗`;
      if (el.tagName === "A") el.href = u;
    }
  };

  const _copyText = async (txt, okTitle) => {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(txt);
      } else {
        const ta = document.createElement("textarea");
        ta.value = txt;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      }
      toast(okTitle, "Copied to clipboard.", "ok", 2200);
    } catch (err) {
      toast("Copy Failed", err?.message || "Clipboard unavailable", "err", 3000);
    }
  };

  async function _runQuickMcpTest() {
    const btn = $("#btn-ai-mcp-quick-test");
    const out = $("#ai-mcp-quick-test-result");
    const q = ($("#ai-mcp-quick-query")?.value || "").trim();
    const mode = $("#ai-mcp-quick-mode")?.value || "hybrid";
    const url = _mcpUrl();
    if (!out) return;
    out.classList.remove("hidden");
    out.style.color = "var(--muted)";
    out.textContent = `⏳ Testing HTTP MCP at ${url}…`;
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Testing…"; }

    const _rpc = async (payload, sid) => {
      const hdrs = { "Content-Type": "application/json", "Accept": "application/json, text/event-stream" };
      if (sid) hdrs["Mcp-Session-Id"] = sid;
      const t0 = performance.now();
      const resp = await fetch(url, { method: "POST", headers: hdrs, body: JSON.stringify(payload), cache: "no-store" });
      const ms = Math.round(performance.now() - t0);
      const nextSid = resp.headers.get("Mcp-Session-Id") || sid || "";
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data.error) {
        throw new Error(data?.error?.message || `HTTP ${resp.status}`);
      }
      return { data, ms, sid: nextSid };
    };

    try {
      // 1. Handshake
      const initR = await _rpc({
        jsonrpc: "2.0",
        id: 1,
        method: "initialize",
        params: { protocolVersion: "2025-03-26", capabilities: {}, clientInfo: { name: "telua-web-quick-check", version: "1.0" } },
      });
      const sid = initR.sid;
      const proto = initR.data?.result?.protocolVersion || "ok";
      const srvName = initR.data?.result?.serverInfo?.name || "telua-vectordb";

      // 2. vectordb_status
      const stR = await _rpc({
        jsonrpc: "2.0",
        id: 2,
        method: "tools/call",
        params: { name: "vectordb_status", arguments: {} },
      }, sid);
      const stTxt = stR.data?.result?.content?.[0]?.text || "";
      const stPreview = stTxt.split("\n").slice(0, 6).join("\n");

      const lines = [
        `✅ MCP Handshake OK (${initR.ms} ms) — ${srvName} [protocol ${proto}]`,
        `✅ vectordb_status OK (${stR.ms} ms):`,
        stPreview,
      ];

      // 3. Optional search_vectordb or query_code_graph test
      const effQuery = q || "CarAudioService";
      const isGraph = mode === "code_graph";
      const srR = await _rpc({
        jsonrpc: "2.0",
        id: 3,
        method: "tools/call",
        params: isGraph
          ? { name: "query_code_graph", arguments: { symbol: effQuery, direction: "both", depth: 2 } }
          : { name: "search_vectordb", arguments: { query: effQuery, search_mode: mode, n_results: 3 } },
      }, sid);
      const srTxt = srR.data?.result?.content?.[0]?.text || "(empty)";
      const srHeader = srTxt.split("\n").slice(0, isGraph ? 14 : 8).join("\n");
      const label = isGraph
        ? `🕸️ query_code_graph("${effQuery}") OK (${srR.ms} ms):`
        : `🔎 search_vectordb("${effQuery}", mode=${mode}) OK (${srR.ms} ms):`;
      lines.push("", label, srHeader);

      // Clean up session
      if (sid) {
        fetch(url, { method: "DELETE", headers: { "Mcp-Session-Id": sid } }).catch(() => { });
      }

      out.style.color = "var(--text)";
      out.textContent = lines.join("\n");
      toast("MCP Quick Test OK ✅", `Handshake ${initR.ms}ms · Search ${srR.ms}ms`, "ok", 3000);
    } catch (err) {
      out.style.color = "#f85149";
      out.textContent = `❌ MCP Quick Test Failed: ${err?.message || err}\nEndpoint: ${url}`;
      toast("MCP Test Failed ❌", err?.message || String(err), "err", 4500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "🧪 Quick Test MCP"; }
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    _syncUrlBadge();
    $("#btn-ai-mcp-copy-url")?.addEventListener("click", () => _copyText(_mcpUrl(), "MCP URL Copied 📋"));
    $("#btn-ai-mcp-copy-json")?.addEventListener("click", () => {
      const cfg = JSON.stringify({
        mcpServers: {
          "telua-vectordb": {
            type: "http",
            url: _mcpUrl(),
          },
        },
      }, null, 2);
      _copyText(cfg, "IDE MCP JSON Copied 📋");
    });
    $("#btn-ai-mcp-quick-test")?.addEventListener("click", _runQuickMcpTest);
    $("#ai-mcp-quick-query")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        _runQuickMcpTest();
      }
    });
  });
})();

/* ---------------- Code Graph Parser Engine (Built-in AST vs py-tree-sitter) ---------------- */
(function _initCodeGraphParserConfigUI() {
  function _renderCgParserUI(cgCfg) {
    const parser = (cgCfg?.parser || "ast").toLowerCase();
    const astRadio = $("#ai-cg-parser-ast");
    const tsRadio = $("#ai-cg-parser-ts");
    if (astRadio) astRadio.checked = parser !== "tree_sitter";
    if (tsRadio) tsRadio.checked = parser === "tree_sitter";

    const ts = cgCfg?.treesitter || {};
    const chip = $("#ai-cg-ts-status-chip");
    const hint = $("#ai-cg-ts-hint");
    if (chip) {
      if (ts.installed) {
        chip.className = "chip ok";
        chip.textContent = `✓ Installed (${(ts.languages || []).join(", ")})`;
      } else {
        chip.className = "chip warn";
        chip.textContent = "Not installed (auto-fallback to Built-in)";
      }
    }
    if (hint) {
      hint.textContent = ts.installed
        ? `Ready grammars: ${(ts.languages || []).join(", ")}`
        : `Install optional grammars: ${ts.install_hint || "pip install tree-sitter tree-sitter-java tree-sitter-cpp"}`;
    }
  }

  async function _loadCgParser() {
    try {
      const res = await api("/api/ai/vectordb/config");
      const cgCfg = res?.vectordb?.code_graph || res?.code_graph;
      if (cgCfg) _renderCgParserUI(cgCfg);
    } catch { /* ignore */ }
  }

  async function _saveCgParser() {
    const btn = $("#btn-ai-cg-parser-save");
    const resEl = $("#ai-cg-parser-result");
    const parser = $("#ai-cg-parser-ts")?.checked ? "tree_sitter" : "ast";
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving…"; }
    try {
      const res = await api("/api/ai/vectordb/code-graph-parser", {
        method: "POST",
        body: JSON.stringify({ parser }),
      });
      if (res?.vectordb?.code_graph) _renderCgParserUI(res.vectordb.code_graph);
      if (resEl) resEl.innerHTML = `<span style="color:#3fb950;">✓ ${esc(res?.message || "Saved")}</span>`;
      toast("Code Graph Parser Saved 🕸️", res?.message || `Parser: ${parser}`, "ok", 3500);
    } catch (err) {
      if (resEl) resEl.innerHTML = `<span style="color:#f85149;">✕ ${esc(err.message)}</span>`;
      toast("Save Parser Failed", err.message, "err", 4000);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "💾 Save Parser"; }
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    $("#btn-ai-vdb-subtab-codegraph")?.addEventListener("click", _loadCgParser);
    $("#btn-ai-cg-parser-save")?.addEventListener("click", _saveCgParser);
    _loadCgParser();
  });
})();
