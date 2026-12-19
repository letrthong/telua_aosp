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
   Telua Web - Tasks Manager Tab Module (Vanilla JS)
   Manages Today Focus, Current Sprint (1-2 Weeks), and 3-Month Roadmap.
   Default view focuses on the current active horizon (Today + 1-2w Sprint).
   Supports manual editing (status, 0-100% progress, Today pin) and AI Agent sync.
   ============================================================================== */
"use strict";

const TASKS_FILTER_KEY = "telua_web_tasks_filter";

let _tasksInitialized = false;
let _tasksSubtab = "current"; // "current" | "review" | "digest"
let _tasksGerritConnected = false;
let _tasksRtcConnected = false;
let _tasksRtcUsername = "";
let _tasksTrelloConnected = false;
let _tasksReviewStatus = "all"; // "all" | "pending" | "reviewing" | "changes_requested" | "approved"
let _tasksGerritQuery = "";
let _tasksDigestSource = "all"; // "all" | "email" | "teams"
let _tasksDigestSender = "";
let _tasksDigestGroup = "";
let _digestFilterConfig = {
  source: "all",
  today_only: false,
  unread_only: false,
  senders: [],
  groups: [],
  keywords: [],
  exclude_keywords: [],
  limit: 20,
  ai_instruction:
    "Tóm tắt ngắn gọn theo nhóm chủ đề và người gửi. " +
    "Ưu tiên các email/tin nhắn có yêu cầu hành động, bug, review code, hoặc deadline; " +
    "bỏ qua thông báo tự động/quảng cáo không liên quan.",
};
let _digestData = { loaded: false, email: null, teams: null };
let _tasksScope = "current"; // "current" | "today" | "sprint_2w" | "quarter_3m" | "all"
let _tasksYear = "";         // "" (active/current) | "2026"
let _tasksMonth = "";        // "" | "2026-11"
let _tasksPeriods = { years: [], months: [] };
let _tasksHideDone = false;
let _tasksSearch = "";
let _tasksCalDays = "7";
let _tasksCalCollapsed = false;
let _tasksQuickHorizon = "sprint_2w";
let _tasksQuickPriority = "medium";
let _tasksList = [];
let _tasksStats = {};
let _taskSliderTimers = new Map();
let _taskDetailId = "";

function _saveTasksFilterState() {
  try {
    localStorage.setItem(TASKS_FILTER_KEY, JSON.stringify({
      subtab: _tasksSubtab,
      reviewStatus: _tasksReviewStatus,
      gerritQuery: _tasksGerritQuery,
      digestSource: _tasksDigestSource,
      digestSender: _tasksDigestSender,
      digestGroup: _tasksDigestGroup,
      digestFilterConfig: _digestFilterConfig,
      scope: _tasksScope,
      year: _tasksYear,
      month: _tasksMonth,
      hideDone: _tasksHideDone,
      search: _tasksSearch,
      calDays: _tasksCalDays,
      calCollapsed: _tasksCalCollapsed,
      quickHorizon: _tasksQuickHorizon,
      quickPriority: _tasksQuickPriority,
    }));
  } catch { /* ignore */ }
}

function _restoreTasksFilterState() {
  try {
    const raw = localStorage.getItem(TASKS_FILTER_KEY);
    if (!raw) return;
    const saved = JSON.parse(raw);
    if (saved && typeof saved === "object") {
      if (saved.subtab === "current" || saved.subtab === "review" || saved.subtab === "digest") _tasksSubtab = saved.subtab;
      if (["all", "pending", "reviewing", "changes_requested", "approved"].includes(saved.reviewStatus)) {
        _tasksReviewStatus = saved.reviewStatus;
      }
      if (typeof saved.gerritQuery === "string") _tasksGerritQuery = saved.gerritQuery;
      if (["all", "email", "teams"].includes(saved.digestSource)) _tasksDigestSource = saved.digestSource;
      if (typeof saved.digestSender === "string") _tasksDigestSender = saved.digestSender;
      if (typeof saved.digestGroup === "string") _tasksDigestGroup = saved.digestGroup;
      if (saved.digestFilterConfig && typeof saved.digestFilterConfig === "object") {
        _digestFilterConfig = { ..._digestFilterConfig, ...saved.digestFilterConfig };
      }
      if (saved.scope) _tasksScope = saved.scope;
      if (typeof saved.year === "string") _tasksYear = saved.year;
      if (typeof saved.month === "string") _tasksMonth = saved.month;
      if (typeof saved.hideDone === "boolean") _tasksHideDone = saved.hideDone;
      if (typeof saved.search === "string") _tasksSearch = saved.search;
      if (typeof saved.calDays === "string" && saved.calDays) _tasksCalDays = saved.calDays;
      if (typeof saved.calCollapsed === "boolean") _tasksCalCollapsed = saved.calCollapsed;
      if (typeof saved.quickHorizon === "string" && saved.quickHorizon) _tasksQuickHorizon = saved.quickHorizon;
      if (typeof saved.quickPriority === "string" && saved.quickPriority) _tasksQuickPriority = saved.quickPriority;
    }
  } catch { /* ignore */ }
}

const TASK_REVIEW_STATUS_META = {
  pending: { label: "⏳ Pending (0)", color: "#e3b341", bg: "rgba(227,179,65,0.16)" },
  reviewing: { label: "🔎 Reviewing (+1)", color: "#58a6ff", bg: "rgba(88,166,255,0.16)" },
  changes_requested: { label: "🔧 Changes Req (-1/-2)", color: "#f85149", bg: "rgba(248,81,73,0.16)" },
  approved: { label: "✅ Approved (+2)", color: "#3fb950", bg: "rgba(63,185,80,0.16)" },
  merged: { label: "🟣 Merged", color: "#bc8cff", bg: "rgba(188,140,255,0.18)" },
};

const TASK_HORIZON_META = {
  today: { label: "☀ Today", color: "#e3b341", bg: "rgba(227,179,65,0.16)" },
  sprint_2w: { label: "🏃 1–2w Sprint", color: "#58a6ff", bg: "rgba(88,166,255,0.15)" },
  quarter_3m: { label: "🗓 3M Roadmap", color: "#bc8cff", bg: "rgba(188,140,255,0.15)" },
};

const TASK_PRIORITY_META = {
  high: { label: "High", dot: "#f85149" },
  medium: { label: "Med", dot: "#e3b341" },
  low: { label: "Low", dot: "#58a6ff" },
};

const TASK_STATUS_LABELS = {
  todo: "Todo",
  in_progress: "In Progress",
  blocked: "Blocked",
  done: "Done",
};

function _taskBarColor(status, progress) {
  if (status === "done" || progress >= 100) return "#3fb950";
  if (status === "blocked") return "#f85149";
  if (progress > 0 || status === "in_progress") return "#58a6ff";
  return "#6e7681";
}

function renderTasksStats(stats) {
  _tasksStats = stats || {};
  const s = _tasksStats;
  const todayBadge = $("#tasks-stat-today");
  const sprintBadge = $("#tasks-stat-sprint");
  const quarterBadge = $("#tasks-stat-quarter");
  if (todayBadge) {
    todayBadge.textContent = `☀ Today: ${s.today_done || 0}/${s.today_count || 0} (${s.today_avg_progress || 0}%)`;
  }
  if (sprintBadge) {
    sprintBadge.textContent = `🏃 1–2w: ${s.sprint_done || 0}/${s.sprint_count || 0} (${s.sprint_avg_progress || 0}%)`;
  }
  if (quarterBadge) {
    quarterBadge.textContent = `🗓 3M Roadmap: ${s.quarter_count || 0}`;
  }
  const curBadge = $("#tasks-subtab-current-badge");
  if (curBadge) {
    curBadge.textContent = String(s.total || 0);
  }
  const revBadge = $("#tasks-subtab-review-badge");
  if (revBadge) {
    revBadge.textContent = String(s.review_open || 0);
  }

  // Update Today Focus summary strip (only in Current Tasks sub-tab)
  const strip = $("#tasks-today-strip");
  if (strip) {
    const showStrip = _tasksSubtab === "current" && (_tasksScope === "current" || _tasksScope === "today");
    strip.classList.toggle("hidden", !showStrip);
    if (showStrip) {
      const pct = s.today_avg_progress || 0;
      const fill = $("#tasks-today-bar-fill");
      const meta = $("#tasks-today-summary-text");
      if (fill) fill.style.width = `${pct}%`;
      if (meta) {
        const cnt = s.today_count || 0;
        const done = s.today_done || 0;
        const ip = s.in_progress_count || 0;
        const blk = s.blocked_count || 0;
        meta.textContent = cnt > 0
          ? `${done}/${cnt} completed (${pct}%) · ${ip} in progress` + (blk ? ` · ${blk} blocked` : "")
          : "No tasks pinned for Today yet — pin a sprint task with ☀ Today, add one below, or click 🤖 AI Plan Today.";
      }
    }
  }
}

function _isMyRtcTask(t) {
  if (!t || !t.rtc_id || (t.category || "current") === "review") return false;
  if (t.rtc_is_mine === true) return true;
  if (t.rtc_is_mine === false) return false;
  const user = (_tasksRtcUsername || "").trim().toLowerCase();
  if (!user) return false;
  const owner = String(t.rtc_owner || "").trim().toLowerCase();
  if (owner) return owner.includes(user);
  const notes = String(t.notes || "").toLowerCase();
  if (notes.includes("owner:")) {
    const m = notes.match(/owner:\s*([^\n·]+)/i);
    if (m && m[1] && m[1].trim() !== "-") {
      return m[1].toLowerCase().includes(user);
    }
  }
  return notes.includes(`/${user}`);
}

function renderTasksList() {
  const container = $("#tasks-list");
  if (!container) return;

  const q = _tasksSearch.trim().toLowerCase();
  const visible = (_tasksList || []).filter(t => {
    if (_tasksSubtab === "review" && _tasksReviewStatus !== "all") {
      if ((t.review_status || "pending") !== _tasksReviewStatus) return false;
    }
    if (!q) return true;
    const hay = `${t.title || ""} ${t.notes || ""} ${t.project || ""} ${t.id || ""} ${t.gerrit_change_id || ""} ${t.review_owner || ""} ${t.gerrit_branch || ""} ${t.rtc_owner || ""}`.toLowerCase();
    return hay.includes(q);
  });

  // In Current Tasks, strictly pin IBM RTC tasks assigned to me to the very top.
  if (_tasksSubtab !== "review" && visible.length > 1) {
    const statusRank = { in_progress: 0, blocked: 1, todo: 2, done: 3 };
    const prioRank = { high: 0, medium: 1, low: 2 };
    visible.sort((a, b) => {
      const aDone = a.status === "done" ? 1 : 0;
      const bDone = b.status === "done" ? 1 : 0;
      if (aDone !== bDone) return aDone - bDone;
      const aMine = _isMyRtcTask(a) ? 0 : 1;
      const bMine = _isMyRtcTask(b) ? 0 : 1;
      if (aMine !== bMine) return aMine - bMine;
      if (aMine === 0 && bMine === 0) {
        const sr = (statusRank[a.status] ?? 2) - (statusRank[b.status] ?? 2);
        if (sr !== 0) return sr;
        const pr = (prioRank[a.priority] ?? 1) - (prioRank[b.priority] ?? 1);
        if (pr !== 0) return pr;
      }
      const aToday = (Boolean(a.is_today) || a.horizon === "today") ? 0 : 1;
      const bToday = (Boolean(b.is_today) || b.horizon === "today") ? 0 : 1;
      if (aToday !== bToday) return aToday - bToday;
      return 0;
    });
  }

  if (visible.length === 0) {
    const hiddenTotal = (_tasksStats.total || 0);
    const quarterCnt = (_tasksStats.quarter_count || 0);
    const isReviewFilterActive = _tasksSubtab === "review" && _tasksReviewStatus !== "all";
    const extraBtn = isReviewFilterActive
      ? `<div style="margin-top:10px;">` +
          `<button class="btn primary" id="btn-tasks-reset-review-filter" style="font-size:11px;">` +
            `📋 Xem tất cả Review Tasks` +
          `</button>` +
        `</div>`
      : (_tasksScope !== "all" && hiddenTotal > 0)
        ? `<div style="margin-top:10px;">` +
            `<button class="btn primary" id="btn-tasks-show-all-hint" style="font-size:11px;">` +
              `📋 Xem tất cả ${hiddenTotal} task` + (quarterCnt ? ` (gồm ${quarterCnt} task 3M Roadmap)` : "") +
            `</button>` +
          `</div>`
        : "";
    const scopeHint = isReviewFilterActive
      ? `Không có Review Task nào ở trạng thái "${(TASK_REVIEW_STATUS_META[_tasksReviewStatus]?.label || _tasksReviewStatus)}".`
      : (_tasksScope === "current"
        ? "Chưa có task nào trong tuần / sprint hiện tại (1–2 tuần). Thêm nhanh ở ô trên hoặc nhờ 🤖 AI Agent tạo kế hoạch!"
        : "Không có task nào khớp bộ lọc hiện tại.");
    container.innerHTML =
      `<div class="flow-card" style="text-align:center;padding:28px 16px;opacity:0.9;">` +
        `<div style="font-size:24px;margin-bottom:6px;">📋</div>` +
        `<div class="meta">${esc(scopeHint)}</div>` +
        extraBtn +
      `</div>`;
    $("#btn-tasks-reset-review-filter")?.addEventListener("click", () => {
      _tasksReviewStatus = "all";
      _saveTasksFilterState();
      applyTasksSubtabUI();
      renderTasksList();
    });
    $("#btn-tasks-show-all-hint")?.addEventListener("click", () => {
      _tasksScope = "all";
      _tasksYear = "";
      _tasksMonth = "";
      _saveTasksFilterState();
      document.querySelectorAll("#tasks-scope-bar .src-btn").forEach(b =>
        b.classList.toggle("active", b.dataset.scope === "all")
      );
      renderTasksPeriodSelects();
      loadTasks();
    });
    return;
  }

  container.innerHTML = visible.map(t => {
    const isReview = (t.category || "current") === "review";
    const hm = TASK_HORIZON_META[t.horizon] || TASK_HORIZON_META.sprint_2w;
    const pm = TASK_PRIORITY_META[t.priority] || TASK_PRIORITY_META.medium;
    const rsm = TASK_REVIEW_STATUS_META[t.review_status] || TASK_REVIEW_STATUS_META.pending;
    const prog = Math.max(0, Math.min(100, parseInt(t.progress || 0, 10)));
    const barColor = _taskBarColor(t.status, prog);
    const isDone = t.status === "done";
    const isToday = Boolean(t.is_today) || t.horizon === "today";

    const statusOpts = Object.entries(TASK_STATUS_LABELS).map(([k, lbl]) =>
      `<option value="${k}" ${t.status === k ? "selected" : ""}>${lbl}</option>`
    ).join("");
    const reviewStatusOpts = Object.entries(TASK_REVIEW_STATUS_META).map(([k, m]) =>
      `<option value="${k}" ${(t.review_status || "pending") === k ? "selected" : ""}>${m.label}</option>`
    ).join("");

    const aiBadge = t.created_by === "ai"
      ? `<span class="chip" style="font-size:10px;padding:1px 6px;background:rgba(163,113,247,0.18);color:#d2a8ff;">🤖 AI</span>`
      : "";
    const clChip = isReview && t.gerrit_change_id
      ? (t.gerrit_url
        ? `<a href="${esc(t.gerrit_url)}" target="_blank" rel="noopener" class="chip mono" style="font-size:10px;padding:1px 6px;background:rgba(88,166,255,0.16);color:#58a6ff;text-decoration:none;" title="Open Gerrit CL #${esc(t.gerrit_change_id)}">🔗 CL #${esc(t.gerrit_change_id)}</a>`
        : `<span class="chip mono" style="font-size:10px;padding:1px 6px;background:rgba(88,166,255,0.16);color:#58a6ff;">CL #${esc(t.gerrit_change_id)}</span>`)
      : "";
    const isMyRtc = _isMyRtcTask(t);
    const rtcChip = !isReview && t.rtc_id
      ? (t.rtc_url
        ? `<a href="${esc(t.rtc_url)}" target="_blank" rel="noopener" class="chip mono" style="font-size:10px;padding:1px 6px;background:rgba(210,153,34,0.2);color:#e3b341;border:1px solid rgba(227,179,65,0.45);text-decoration:none;font-weight:600;" title="Open IBM RTC #${esc(t.rtc_id)}" onclick="event.stopPropagation();">🎫 RTC #${esc(t.rtc_id)} ↗</a>`
        : `<span class="chip mono" style="font-size:10px;padding:1px 6px;background:rgba(210,153,34,0.2);color:#e3b341;border:1px solid rgba(227,179,65,0.45);font-weight:600;">🎫 RTC #${esc(t.rtc_id)}</span>`)
      : "";
    const rtcMineBadge = isMyRtc
      ? `<span class="chip" style="font-size:10px;padding:1px 6px;background:rgba(56,189,248,0.18);color:#38bdf8;border:1px solid rgba(56,189,248,0.4);font-weight:600;" title="IBM RTC Work Item assigned to ${esc(t.rtc_owner || _tasksRtcUsername || "me")}">👤 Assigned to Me</span>`
      : "";
    const trelloChip = !isReview && t.trello_id
      ? (t.trello_url
        ? `<a href="${esc(t.trello_url)}" target="_blank" rel="noopener" class="chip mono" style="font-size:10px;padding:1px 6px;background:rgba(56,189,248,0.16);color:#38bdf8;text-decoration:none;" title="Open Trello Card" onclick="event.stopPropagation();">📌 Trello ↗</a>`
        : `<span class="chip mono" style="font-size:10px;padding:1px 6px;background:rgba(56,189,248,0.16);color:#38bdf8;">📌 Trello</span>`)
      : "";
    const flowChip = !isReview && t.flow_slug
      ? `<button type="button" class="chip mono task-btn-open-flow" data-id="${esc(t.id)}" data-slug="${esc(t.flow_slug)}" style="font-size:10px;padding:1px 6px;background:rgba(88,166,255,0.16);color:#58a6ff;border:1px solid rgba(88,166,255,0.4);cursor:pointer;" title="Open linked Spec-Kit feature in Flow tab: ${esc(t.flow_slug)}" onclick="event.stopPropagation();">🌊 Spec-Kit ↗</button>`
      : "";
    const branchChip = isReview && t.gerrit_branch
      ? `<span class="chip mono" style="font-size:10px;padding:1px 6px;background:rgba(139,148,158,0.16);color:var(--text);" title="Gerrit Branch: ${esc(t.gerrit_branch)}">🌿 ${esc(t.gerrit_branch)}</span>`
      : "";
    const ownerChip = isReview && t.review_owner
      ? `<span class="chip" style="font-size:10px;padding:1px 6px;">👤 ${esc(t.review_owner)}</span>`
      : "";
    const crScoreColor = (t.gerrit_cr === "-1" || t.gerrit_cr === "-2")
      ? "background:rgba(248,81,73,0.18);color:#f85149;"
      : (t.gerrit_cr === "+2"
        ? "background:rgba(63,185,80,0.18);color:#3fb950;"
        : (t.gerrit_cr === "+1"
          ? "background:rgba(88,166,255,0.18);color:#58a6ff;"
          : ""));
    const crChip = isReview && (t.gerrit_cr || t.gerrit_verified || t.gerrit_status === "MERGED")
      ? `<span class="chip mono" style="font-size:10px;padding:1px 6px;${crScoreColor}">CR:${esc(t.gerrit_cr || "0")}${t.gerrit_verified ? ` V:${esc(t.gerrit_verified)}` : ""}${t.gerrit_status === "MERGED" ? " · MERGED" : ""}</span>`
      : "";
    const docChip = isReview && t.review_doc_path
      ? `<button type="button" class="chip mono task-btn-open-rst" data-doc-path="${esc(t.review_doc_path)}" style="font-size:10px;padding:1px 6px;background:rgba(63,185,80,0.16);color:#3fb950;border:1px solid rgba(63,185,80,0.4);cursor:pointer;" title="Mở file Review RST trong tab Docs: ${esc(t.review_doc_path)}">📄 ${esc(t.review_doc_path.split("/").pop())} ↗</button>`
      : "";
    const dueChip = t.due_date
      ? `<span class="chip mono" style="font-size:10px;padding:1px 6px;" title="Due: ${esc(t.due_date)}">📅 ${esc(fmtDateTimeDM(t.due_date))}</span>`
      : "";
    const createdChip = t.created_at
      ? `<span class="chip mono" style="font-size:10px;padding:1px 6px;opacity:0.85;" title="Created: ${esc(fmtDateTimeDM(t.created_at))}${t.updated_at ? ` | Updated: ${esc(fmtDateTimeDM(t.updated_at))}` : ""}">🕒 ${esc(fmtDateTimeDM(t.created_at))}</span>`
      : "";
    const doneChip = t.completed_at
      ? `<span class="chip ok mono" style="font-size:10px;padding:1px 6px;">✓ ${esc(fmtDateTimeDM(t.completed_at))}</span>`
      : "";
    const projChip = t.project
      ? `<span class="chip mono" style="font-size:10px;padding:1px 6px;color:var(--accent);">#${esc(t.project)}</span>`
      : "";
    const cmtCount = Array.isArray(t.comments) ? t.comments.length : 0;
    const cmtChip = cmtCount > 0
      ? `<span class="chip mono" style="font-size:10px;padding:1px 6px;" title="${cmtCount} comment(s)">💬 ${cmtCount}</span>`
      : "";
    const notesHtml = t.notes
      ? `<div class="meta" style="font-size:11px;margin-top:4px;white-space:pre-wrap;line-height:1.45;">${esc(t.notes)}</div>`
      : "";

    const primaryBadge = isReview
      ? `<span class="chip" style="font-size:10px;padding:1px 6px;background:${rsm.bg};color:${rsm.color};">${rsm.label}</span>`
      : `<span class="chip" style="font-size:10px;padding:1px 6px;background:${hm.bg};color:${hm.color};">${hm.label}</span>`;

    const rightControls = isReview
      ? `<button class="btn btn-3d btn-3d-violet task-btn-ai-rst" data-id="${esc(t.id)}"
            style="font-size:11px;padding:3px 9px;"
            title="Nhờ AI Agent review CL này và tạo tài liệu nhận xét .rst">📝 AI Review → RST</button>
          <select class="theme-select task-review-status-select" data-id="${esc(t.id)}"
            style="font-size:11px;padding:3px 6px;" title="Review status">${reviewStatusOpts}</select>
          <select class="theme-select task-status-select" data-id="${esc(t.id)}"
            style="font-size:11px;padding:3px 6px;" title="Task status">${statusOpts}</select>
          <button class="btn ghost task-btn-edit" data-id="${esc(t.id)}" style="font-size:11px;padding:3px 7px;" title="Edit review ticket">✎</button>
          <button class="btn ghost task-btn-del" data-id="${esc(t.id)}" style="font-size:11px;padding:3px 7px;color:#f85149;" title="Delete review ticket">🗑</button>`
      : `<button class="btn ghost task-btn-open-flow" data-id="${esc(t.id)}" data-slug="${esc(t.flow_slug || "")}"
            style="font-size:11px;padding:3px 7px;"
            title="${t.flow_slug ? "Open linked Spec-Kit feature in Flow tab" : "Start Spec-Kit workflow in Flow tab (for coding/feature tasks)"}">🌊</button>
          <button class="btn task-btn-today" data-id="${esc(t.id)}" data-today="${isToday ? "1" : "0"}"
            style="font-size:11px;padding:3px 8px;${isToday ? "background:rgba(227,179,65,0.2);border-color:rgba(227,179,65,0.55);color:#e3b341;" : ""}"
            title="Pin/unpin to Today Focus">☀ Today</button>
          <select class="theme-select task-status-select" data-id="${esc(t.id)}"
            style="font-size:11px;padding:3px 6px;" title="Task status">${statusOpts}</select>
          <button class="btn ghost task-btn-edit" data-id="${esc(t.id)}" style="font-size:11px;padding:3px 7px;" title="Edit task">✎</button>
          <button class="btn ghost task-btn-del" data-id="${esc(t.id)}" style="font-size:11px;padding:3px 7px;color:#f85149;" title="Delete task">🗑</button>`;

    const cardClass = `flow-card task-card${isMyRtc && !isDone ? " task-card-rtc-mine" : ""}`;
    const cardLeftBorder = isReview ? rsm.color : (isMyRtc && !isDone ? "#e3b341" : barColor);

    return `
      <div class="${cardClass}" data-task-id="${esc(t.id)}"
        style="padding:11px 14px;border-left:${isMyRtc && !isDone ? "4px" : "3px"} solid ${cardLeftBorder};opacity:${isDone ? "0.72" : "1"};cursor:pointer;"
        title="Click to view full task details">
        <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:10px;flex-wrap:wrap;">
          <div style="flex:1;min-width:220px;">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <span title="Priority: ${pm.label}" style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${pm.dot};flex-shrink:0;"></span>
              <span style="font-weight:600;font-size:13px;${isDone ? "text-decoration:line-through;" : ""}">${esc(t.title)}</span>
              ${primaryBadge}
              ${clChip}
              ${branchChip}
              ${rtcChip}
              ${rtcMineBadge}
              ${trelloChip}
              ${flowChip}
              ${ownerChip}
              ${crChip}
              ${docChip}
              ${aiBadge}
              ${projChip}
              ${dueChip}
              ${createdChip}
              ${doneChip}
              ${cmtChip}
            </div>
            ${notesHtml}
          </div>

          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;flex-shrink:0;">
            ${rightControls}
          </div>
        </div>

        <!-- Progress bar & manual quick controls -->
        <div style="display:flex;align-items:center;gap:10px;margin-top:9px;flex-wrap:wrap;">
          <div style="flex:1;min-width:140px;display:flex;align-items:center;gap:8px;">
            <input type="range" min="0" max="100" step="5" value="${prog}"
              class="task-progress-slider" data-id="${esc(t.id)}"
              style="flex:1;cursor:pointer;accent-color:${barColor};">
            <span class="mono task-progress-label" style="font-size:11px;font-weight:700;min-width:36px;text-align:right;color:${barColor};">${prog}%</span>
          </div>
          <div style="display:flex;gap:4px;flex-shrink:0;">
            ${[25, 50, 75, 100].map(v =>
              `<button class="btn ghost task-btn-pct" data-id="${esc(t.id)}" data-pct="${v}"
                style="font-size:10px;padding:2px 6px;${prog === v ? "border-color:var(--accent);color:var(--accent);" : ""}">${v}%</button>`
            ).join("")}
          </div>
        </div>
      </div>
    `;
  }).join("");

  // Click anywhere on card (outside interactive controls) -> open Task Detail Dialog
  container.querySelectorAll(".task-card").forEach(card => {
    card.addEventListener("click", (e) => {
      if (e.target.closest("button, select, input, a, label")) return;
      const t = _tasksList.find(x => x.id === card.dataset.taskId);
      if (t) openTaskDetailModal(t);
    });
  });

  // Wire card controls
  container.querySelectorAll(".task-status-select").forEach(sel => {
    sel.addEventListener("change", (e) => {
      patchTask(e.target.dataset.id, { status: e.target.value });
    });
  });

  container.querySelectorAll(".task-review-status-select").forEach(sel => {
    sel.addEventListener("change", (e) => {
      const revSt = e.target.value;
      const patch = { review_status: revSt };
      if (revSt === "merged" || revSt === "approved") { patch.status = "done"; patch.progress = 100; }
      else if (revSt === "reviewing") { patch.status = "in_progress"; }
      else if (revSt === "changes_requested") { patch.status = "blocked"; }
      patchTask(e.target.dataset.id, patch);
    });
  });

  container.querySelectorAll(".task-btn-ai-rst").forEach(btn => {
    btn.addEventListener("click", () => {
      const t = _tasksList.find(x => x.id === btn.dataset.id);
      if (t) askAIReviewToRst(t);
    });
  });

  container.querySelectorAll(".task-btn-open-rst").forEach(btn => {
    btn.addEventListener("click", () => {
      openReviewDocInDocsTab(btn.dataset.docPath || "");
    });
  });

  container.querySelectorAll(".task-btn-open-flow").forEach(btn => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openOrStartTaskInFlow(btn.dataset.id, btn.dataset.slug || "");
    });
  });

  container.querySelectorAll(".task-btn-today").forEach(btn => {
    btn.addEventListener("click", () => {
      const next = btn.dataset.today !== "1";
      patchTask(btn.dataset.id, { is_today: next });
    });
  });

  container.querySelectorAll(".task-progress-slider").forEach(slider => {
    slider.addEventListener("input", (e) => {
      const val = parseInt(e.target.value, 10);
      const card = e.target.closest(".task-card");
      const lbl = card?.querySelector(".task-progress-label");
      if (lbl) lbl.textContent = `${val}%`;
      const id = e.target.dataset.id;
      clearTimeout(_taskSliderTimers.get(id));
      _taskSliderTimers.set(id, setTimeout(() => {
        patchTask(id, { progress: val });
      }, 250));
    });
  });

  container.querySelectorAll(".task-btn-pct").forEach(btn => {
    btn.addEventListener("click", () => {
      patchTask(btn.dataset.id, { progress: parseInt(btn.dataset.pct, 10) });
    });
  });

  container.querySelectorAll(".task-btn-edit").forEach(btn => {
    btn.addEventListener("click", () => {
      const t = _tasksList.find(x => x.id === btn.dataset.id);
      if (t) openTaskEditModal(t);
    });
  });

  container.querySelectorAll(".task-btn-del").forEach(btn => {
    btn.addEventListener("click", async () => {
      const t = _tasksList.find(x => x.id === btn.dataset.id);
      const ok = await confirmDialog({
        title: "🗑 Delete Task",
        message: `Delete task "${t ? t.title : btn.dataset.id}"?`,
        confirmText: "🗑 Delete",
        icon: "🗑",
      });
      if (!ok) return;
      try {
        const res = await api(`/api/tasks/${encodeURIComponent(btn.dataset.id)}`, { method: "DELETE" });
        if (res.stats) renderTasksStats(res.stats);
        await loadTasks();
        toast("Task Deleted", "Task removed.", "ok", 2200);
      } catch (err) {
        toast("Delete Failed", err.message, "err");
      }
    });
  });
}

function renderTasksPeriodSelects(periods) {
  if (periods) _tasksPeriods = periods;
  const ySel = $("#tasks-filter-year");
  const mSel = $("#tasks-filter-month");
  const years = _tasksPeriods.years || [];
  const allMonths = _tasksPeriods.months || [];

  if (ySel) {
    ySel.innerHTML = `<option value="">📅 Active (Now)</option>` +
      years.map(y => `<option value="${esc(y)}" ${y === _tasksYear ? "selected" : ""}>📆 Year ${esc(y)}</option>`).join("");
  }
  if (mSel) {
    const monthsForYear = _tasksYear ? allMonths.filter(m => m.startsWith(_tasksYear + "-")) : allMonths;
    if (_tasksMonth && !monthsForYear.includes(_tasksMonth)) _tasksMonth = "";
    mSel.innerHTML = `<option value="">All Months</option>` +
      monthsForYear.map(m => `<option value="${esc(m)}" ${m === _tasksMonth ? "selected" : ""}>🗓 ${esc(m)}</option>`).join("");
  }
}

function updateTasksGerritStatusUI(connected) {
  _tasksGerritConnected = Boolean(connected);
  const el = $("#tasks-gerrit-status");
  if (el) {
    if (_tasksGerritConnected) {
      el.textContent = "🟢 Gerrit: Connected";
      el.style.color = "#3fb950";
      el.style.borderColor = "rgba(63,185,80,0.4)";
    } else {
      el.textContent = "○ Gerrit: Not connected";
      el.style.color = "";
      el.style.borderColor = "";
    }
  }
  const syncBtn = $("#btn-tasks-sync-gerrit");
  if (syncBtn) syncBtn.disabled = !_tasksGerritConnected;
}

function _syncCurrentExternalToolbarVisibility() {
  const isCurrent = _tasksSubtab === "current";
  const hasAny = _tasksRtcConnected || _tasksTrelloConnected;
  $("#tasks-rtc-sync-group")?.classList.toggle("hidden", !_tasksRtcConnected);
  $("#tasks-trello-sync-group")?.classList.toggle("hidden", !_tasksTrelloConnected);
  $("#tasks-ext-sep")?.classList.toggle("hidden", !(_tasksRtcConnected && _tasksTrelloConnected));
  $("#tasks-current-toolbar")?.classList.toggle("hidden", !(isCurrent && hasAny));
}

function updateTasksExternalSyncStatusUI(rtcConnected, trelloConnected) {
  _tasksRtcConnected = Boolean(rtcConnected);
  _tasksTrelloConnected = Boolean(trelloConnected);
  _syncCurrentExternalToolbarVisibility();
}

function applyTasksSubtabUI() {
  const isReview = _tasksSubtab === "review";
  const isDigest = _tasksSubtab === "digest";
  const isCurrent = !isReview && !isDigest;
  document.querySelectorAll("#tasks-subtab-bar .tasks-subtab-btn").forEach(b => {
    const active = b.dataset.subtab === _tasksSubtab;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", active ? "true" : "false");
  });
  _syncCurrentExternalToolbarVisibility();
  $("#tasks-review-toolbar")?.classList.toggle("hidden", !isReview);
  $("#tasks-digest-toolbar")?.classList.toggle("hidden", !isDigest);
  $("#tasks-scope-bar")?.classList.toggle("hidden", !isCurrent);
  $("#tasks-review-status-bar")?.classList.toggle("hidden", !isReview);
  $("#tasks-digest-source-bar")?.classList.toggle("hidden", !isDigest);
  $("#tasks-filter-year")?.classList.toggle("hidden", isDigest);
  $("#tasks-filter-month")?.classList.toggle("hidden", isDigest);
  $("#tasks-hide-done")?.closest("label")?.classList.toggle("hidden", isDigest);
  document.querySelectorAll("#tasks-review-status-bar .src-btn").forEach(b =>
    b.classList.toggle("active", b.dataset.reviewStatus === _tasksReviewStatus)
  );
  document.querySelectorAll("#tasks-digest-source-bar .src-btn").forEach(b =>
    b.classList.toggle("active", b.dataset.digestSource === _tasksDigestSource)
  );
  $("#tasks-quick-add-bar")?.classList.toggle("hidden", !isCurrent);
  $("#tasks-calendar-card")?.classList.toggle("hidden", !isCurrent);
  $("#tasks-today-strip")?.classList.toggle("hidden", !isCurrent || !(_tasksScope === "current" || _tasksScope === "today"));
  const newBtn = $("#btn-tasks-new");
  if (newBtn) newBtn.textContent = isReview ? "➕ New Review Ticket" : "➕ New Task";
}

function _buildDigestUnifiedItems() {
  const items = [];
  const emailItems = (_digestData.email?.items || []);
  for (const em of emailItems) {
    items.push({
      source: "email",
      provider: _digestData.email?.provider || "outlook",
      sender: String(em.from || "").trim() || "Unknown",
      group: "",
      subject: String(em.subject || "(no subject)"),
      preview: String(em.snippet || em.preview || em.body || ""),
      date: String(em.date || ""),
      unread: Boolean(em.unread),
      raw: em,
    });
  }
  const teamsItems = (_digestData.teams?.items || []);
  for (const tm of teamsItems) {
    items.push({
      source: "teams",
      provider: "teams",
      sender: String(tm.from || "").trim() || "Unknown",
      group: String(tm.topic || "").trim(),
      subject: String(tm.topic || "MS Teams Chat"),
      preview: String(tm.text || ""),
      date: String(tm.date || ""),
      unread: false,
      chat_id: String(tm.chat_id || ""),
      raw: tm,
    });
  }
  return items;
}

function _populateDigestFilterSelects(items) {
  const senderSel = $("#tasks-digest-sender");
  if (senderSel) {
    const senders = Array.from(new Set(items.map(i => i.sender).filter(Boolean))).sort((a, b) => a.localeCompare(b));
    if (_tasksDigestSender && !senders.includes(_tasksDigestSender)) {
      senders.unshift(_tasksDigestSender);
    }
    senderSel.innerHTML = `<option value="">👤 All Senders (${senders.length})</option>` +
      senders.map(s => `<option value="${esc(s)}" ${s === _tasksDigestSender ? "selected" : ""}>${esc(s)}</option>`).join("");
  }

  const groupSel = $("#tasks-digest-group");
  if (groupSel) {
    const chats = (_digestData.teams?.chats || []);
    const groupNames = Array.from(new Set([
      ...chats.map(c => String(c.topic || "").trim()).filter(Boolean),
      ...items.map(i => i.group).filter(Boolean),
    ])).sort((a, b) => a.localeCompare(b));
    if (_tasksDigestGroup && !groupNames.includes(_tasksDigestGroup)) {
      groupNames.unshift(_tasksDigestGroup);
    }
    groupSel.innerHTML = `<option value="">💬 All Teams / Groups (${groupNames.length})</option>` +
      groupNames.map(g => `<option value="${esc(g)}" ${g === _tasksDigestGroup ? "selected" : ""}>${esc(g)}</option>`).join("");
  }
}

function _isTodayDateStr(dateStr) {
  if (!dateStr) return false;
  const now = new Date();
  const dd = String(now.getDate()).padStart(2, "0");
  const mm = String(now.getMonth() + 1).padStart(2, "0");
  const yyyy = String(now.getFullYear());
  return dateStr.includes(`${dd}/${mm}`) || dateStr.includes(`${yyyy}-${mm}-${dd}`);
}

function _getFilteredDigestItems() {
  const all = _buildDigestUnifiedItems();
  const q = _tasksSearch.trim().toLowerCase();
  const cfg = _digestFilterConfig || {};
  const cfgSenders = (cfg.senders || []).map(s => String(s).toLowerCase()).filter(Boolean);
  const cfgGroups = (cfg.groups || []).map(s => String(s).toLowerCase()).filter(Boolean);
  const cfgKeywords = (cfg.keywords || []).map(s => String(s).toLowerCase()).filter(Boolean);
  const cfgExclude = (cfg.exclude_keywords || []).map(s => String(s).toLowerCase()).filter(Boolean);

  return all.filter(it => {
    if (_tasksDigestSource !== "all" && it.source !== _tasksDigestSource) return false;
    if (_tasksDigestSender && it.sender !== _tasksDigestSender) return false;
    if (_tasksDigestGroup && it.group !== _tasksDigestGroup) return false;
    if (cfg.today_only && it.date && !_isTodayDateStr(it.date)) return false;
    if (cfg.unread_only && it.source === "email" && !it.unread) return false;
    if (cfgSenders.length > 0 && !cfgSenders.some(s => it.sender.toLowerCase().includes(s))) return false;
    if (cfgGroups.length > 0 && !cfgGroups.some(g => it.group.toLowerCase().includes(g))) return false;

    const hay = `${it.sender} ${it.group} ${it.subject} ${it.preview} ${it.date}`.toLowerCase();
    if (cfgKeywords.length > 0 && !cfgKeywords.some(kw => hay.includes(kw))) return false;
    if (cfgExclude.length > 0 && cfgExclude.some(ex => hay.includes(ex))) return false;
    if (q && !hay.includes(q)) return false;
    return true;
  });
}

function renderDailyDigest() {
  if (_tasksSubtab !== "digest") return;
  const container = $("#tasks-list");
  if (!container) return;

  const emailBadge = $("#tasks-digest-email-status");
  if (emailBadge) {
    const em = _digestData.email;
    if (em?.connected) {
      emailBadge.textContent = `🟢 Email (${em.provider === "outlook" ? "Outlook" : "Gmail"}): ${(em.items || []).length}`;
      emailBadge.style.color = "#3fb950";
      emailBadge.style.borderColor = "rgba(63,185,80,0.4)";
    } else {
      emailBadge.textContent = em?.error ? "⚠ Email: Not connected" : "○ Email: —";
      emailBadge.style.color = "";
      emailBadge.style.borderColor = "";
      if (em?.error) emailBadge.title = em.error;
    }
  }
  const teamsBadge = $("#tasks-digest-teams-status");
  if (teamsBadge) {
    const tm = _digestData.teams;
    if (tm?.connected) {
      teamsBadge.textContent = `🟢 Teams: ${(tm.items || []).length}`;
      teamsBadge.style.color = "#3fb950";
      teamsBadge.style.borderColor = "rgba(63,185,80,0.4)";
    } else {
      teamsBadge.textContent = tm?.error ? "⚠ Teams: Not connected" : "○ Teams: —";
      teamsBadge.style.color = "";
      teamsBadge.style.borderColor = "";
      if (tm?.error) teamsBadge.title = tm.error;
    }
  }

  const allItems = _buildDigestUnifiedItems();
  const digestTabBadge = $("#tasks-subtab-digest-badge");
  if (digestTabBadge) digestTabBadge.textContent = String(allItems.length);
  _populateDigestFilterSelects(allItems);

  const visible = _getFilteredDigestItems();
  if (!_digestData.loaded) {
    container.innerHTML =
      `<div class="flow-card" style="text-align:center;padding:28px 16px;opacity:0.9;">` +
        `<div style="font-size:24px;margin-bottom:6px;">📬</div>` +
        `<div class="meta">Đang tải Email &amp; tin nhắn MS Teams…</div>` +
      `</div>`;
    return;
  }

  if (visible.length === 0) {
    const hint = allItems.length > 0
      ? "Không có Email / Teams nào khớp bộ lọc hiện tại."
      : (_digestData.email?.error || _digestData.teams?.error || "Chưa có dữ liệu Email / MS Teams.");
    container.innerHTML =
      `<div class="flow-card" style="text-align:center;padding:28px 16px;opacity:0.9;">` +
        `<div style="font-size:24px;margin-bottom:6px;">📬</div>` +
        `<div class="meta">${esc(hint)}</div>` +
      `</div>`;
    return;
  }

  container.innerHTML = visible.map((it, idx) => {
    const isEmail = it.source === "email";
    const accent = isEmail ? "#58a6ff" : "#bc8cff";
    const srcLabel = isEmail ? `📧 ${it.provider === "outlook" ? "Outlook" : "Gmail"}` : "💬 MS Teams";
    const groupChip = (!isEmail && it.group)
      ? `<span class="chip" style="font-size:10px;padding:1px 6px;background:rgba(188,140,255,0.16);color:#bc8cff;">👥 ${esc(it.group)}</span>`
      : "";
    const unreadChip = it.unread
      ? `<span class="chip" style="font-size:10px;padding:1px 6px;background:rgba(227,179,65,0.18);color:#e3b341;">● Unread</span>`
      : "";
    return (
      `<div class="flow-card digest-item-card" style="padding:11px 14px;border-left:3px solid ${accent};">` +
        `<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;flex-wrap:wrap;">` +
          `<div style="flex:1;min-width:240px;">` +
            `<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:4px;">` +
              `<span class="chip" style="font-size:10px;padding:1px 6px;background:${isEmail ? "rgba(88,166,255,0.16)" : "rgba(188,140,255,0.16)"};color:${accent};font-weight:700;">${srcLabel}</span>` +
              `<strong style="font-size:13px;">${esc(it.subject)}</strong>` +
              unreadChip +
              groupChip +
              `<span class="chip" style="font-size:10px;padding:1px 6px;">👤 ${esc(it.sender)}</span>` +
              (it.date ? `<span class="meta mono" style="font-size:10px;">🕒 ${esc(it.date)}</span>` : "") +
            `</div>` +
            `<div class="meta" style="font-size:11.5px;white-space:pre-wrap;word-break:break-word;line-height:1.45;">${esc(it.preview || "(empty)")}</div>` +
          `</div>` +
          `<div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">` +
            `<button type="button" class="btn ghost digest-btn-to-task" data-idx="${idx}" style="font-size:11px;padding:3px 8px;" title="Tạo Task từ nội dung này">➕ Task</button>` +
            `<button type="button" class="btn ghost digest-btn-ask-ai" data-idx="${idx}" style="font-size:11px;padding:3px 8px;" title="Nhờ AI Agent tóm tắt / gợi ý trả lời">🤖 AI</button>` +
          `</div>` +
        `</div>` +
      `</div>`
    );
  }).join("");

  container.querySelectorAll(".digest-btn-to-task").forEach(btn => {
    btn.addEventListener("click", async () => {
      const it = visible[parseInt(btn.dataset.idx || "-1", 10)];
      if (!it) return;
      try {
        await api("/api/tasks", {
          method: "POST",
          body: JSON.stringify({
            title: `[${it.source === "email" ? "Email" : "Teams"}] ${it.subject}`.slice(0, 140),
            horizon: "today",
            priority: "medium",
            notes: `From: ${it.sender}${it.group ? `\nGroup: ${it.group}` : ""}\nDate: ${it.date}\n\n${it.preview}`,
          }),
        });
        toast("Task Created ✅", "Đã thêm vào Current Tasks (Today).", "ok", 2500);
        loadTasks();
      } catch (err) {
        toast("Create Task Failed", err.message, "err");
      }
    });
  });

  container.querySelectorAll(".digest-btn-ask-ai").forEach(btn => {
    btn.addEventListener("click", () => {
      const it = visible[parseInt(btn.dataset.idx || "-1", 10)];
      if (!it) return;
      askAIAboutTasks(
        `Summarize the following message and suggest a clear response or action items:\n` +
        `- Source: ${it.source === "email" ? "Email" : "MS Teams"}\n` +
        `- Sender: ${it.sender}\n` +
        (it.group ? `- Group/Chat: ${it.group}\n` : "") +
        `- Subject: ${it.subject}\n` +
        `- Date: ${it.date}\n` +
        `- Content:\n${it.preview}`
      );
    });
  });
}

async function loadDailyDigest() {
  const btn = $("#btn-tasks-digest-sync");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "⟳ Syncing…";
  }
  try {
    const lim = parseInt(_digestFilterConfig?.limit || 20, 10) || 20;
    const res = await api(`/api/tasks/daily-digest?limit=${lim}&_t=${Date.now()}`, { cache: "no-store" });
    if (res.filter && typeof res.filter === "object") {
      _digestFilterConfig = { ..._digestFilterConfig, ...res.filter };
      _saveTasksFilterState();
    }
    _digestData = {
      loaded: true,
      email: res.email || { connected: false, items: [] },
      teams: res.teams || { connected: false, chats: [], items: [] },
    };
    renderDailyDigest();
  } catch (err) {
    _digestData.loaded = true;
    toast("Daily Digest Failed", err.message, "err");
    renderDailyDigest();
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "⟳ Sync Email & Teams";
    }
  }
}

function _parseListInput(str) {
  return String(str || "")
    .split(/[,;\n]+/)
    .map(s => s.trim())
    .filter(Boolean);
}

function _renderDigestConfigChips(containerId, items, targetTextareaId) {
  const box = $(containerId);
  const ta = $(targetTextareaId);
  if (!box || !ta) return;
  const uniq = Array.from(new Set(items.filter(Boolean))).slice(0, 16);
  box.innerHTML = uniq.map(val =>
    `<button type="button" class="term-chip digest-cfg-chip" data-val="${esc(val)}" style="font-size:10px;padding:2px 7px;">+ ${esc(val)}</button>`
  ).join("");
  box.querySelectorAll(".digest-cfg-chip").forEach(btn => {
    btn.addEventListener("click", () => {
      const v = btn.dataset.val || "";
      if (!v) return;
      const cur = _parseListInput(ta.value);
      if (!cur.some(x => x.toLowerCase() === v.toLowerCase())) {
        cur.push(v);
        ta.value = cur.join(", ");
      }
    });
  });
}

function _fillDigestFilterConfigModalFields() {
  const cfg = _digestFilterConfig;
  if ($("#digest-cfg-source")) $("#digest-cfg-source").value = cfg.source || "all";
  if ($("#digest-cfg-limit")) $("#digest-cfg-limit").value = String(cfg.limit || 20);
  if ($("#digest-cfg-today-only")) $("#digest-cfg-today-only").checked = Boolean(cfg.today_only);
  if ($("#digest-cfg-unread-only")) $("#digest-cfg-unread-only").checked = Boolean(cfg.unread_only);
  if ($("#digest-cfg-senders")) $("#digest-cfg-senders").value = (cfg.senders || []).join(", ");
  if ($("#digest-cfg-groups")) $("#digest-cfg-groups").value = (cfg.groups || []).join(", ");
  if ($("#digest-cfg-keywords")) $("#digest-cfg-keywords").value = (cfg.keywords || []).join(", ");
  if ($("#digest-cfg-exclude")) $("#digest-cfg-exclude").value = (cfg.exclude_keywords || []).join(", ");
  if ($("#digest-cfg-ai-instruction")) $("#digest-cfg-ai-instruction").value = cfg.ai_instruction || "";

  const allItems = _buildDigestUnifiedItems();
  _renderDigestConfigChips("#digest-cfg-sender-chips", allItems.map(i => i.sender), "#digest-cfg-senders");
  const chats = (_digestData.teams?.chats || []).map(c => c.topic);
  _renderDigestConfigChips("#digest-cfg-group-chips", [...chats, ...allItems.map(i => i.group)], "#digest-cfg-groups");
}

async function openDigestFilterConfigModal() {
  _fillDigestFilterConfigModalFields();
  $("#modal-digest-filter-config")?.classList.remove("hidden");
  try {
    const res = await api(`/api/tasks/daily-digest/filter?_t=${Date.now()}`, { cache: "no-store" });
    if (res?.filter) {
      _digestFilterConfig = { ..._digestFilterConfig, ...res.filter };
      _saveTasksFilterState();
      _fillDigestFilterConfigModalFields();
    }
  } catch { /* fallback to cached _digestFilterConfig */ }
}

async function saveDigestFilterConfigFromModal(runAiAfter = false) {
  const btn = $("#btn-digest-cfg-save");
  if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving…"; }
  try {
    const payload = {
      source: $("#digest-cfg-source")?.value || "all",
      limit: parseInt($("#digest-cfg-limit")?.value || "20", 10) || 20,
      today_only: Boolean($("#digest-cfg-today-only")?.checked),
      unread_only: Boolean($("#digest-cfg-unread-only")?.checked),
      senders: _parseListInput($("#digest-cfg-senders")?.value),
      groups: _parseListInput($("#digest-cfg-groups")?.value),
      keywords: _parseListInput($("#digest-cfg-keywords")?.value),
      exclude_keywords: _parseListInput($("#digest-cfg-exclude")?.value),
      ai_instruction: ($("#digest-cfg-ai-instruction")?.value || "").trim(),
    };
    const res = await api("/api/tasks/daily-digest/filter", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    _digestFilterConfig = { ..._digestFilterConfig, ...(res.filter || payload) };
    _tasksDigestSource = _digestFilterConfig.source || "all";
    _saveTasksFilterState();
    applyTasksSubtabUI();
    renderDailyDigest();
    $("#modal-digest-filter-config")?.classList.add("hidden");
    toast("Daily Digest Filter Saved 💾", "Đã lưu bộ lọc & chỉ dẫn cho AI Agent.", "ok", 3000);
    if (runAiAfter) {
      summarizeDailyDigestWithAI();
    }
  } catch (err) {
    toast("Save Filter Failed", err.message, "err");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "💾 Save Filter"; }
  }
}

function summarizeDailyDigestWithAI() {
  const visible = _getFilteredDigestItems();
  if (visible.length === 0) {
    toast("No Messages", "Không có Email / Teams nào theo bộ lọc hiện tại để tóm tắt.", "warn");
    return;
  }
  const instruction = (_digestFilterConfig?.ai_instruction || "").trim()
    || "Summarize concisely by topic and sender, highlighting action items, questions requiring a reply, and important deadlines.";
  const lines = visible.slice(0, 20).map((it, idx) =>
    `${idx + 1}. [${it.source === "email" ? "Email" : "Teams"}${it.group ? ` | ${it.group}` : ""}] ` +
    `From: ${it.sender} | ${it.date}\n   Subject: ${it.subject}\n   Snippet: ${it.preview.slice(0, 260)}`
  ).join("\n");
  askAIAboutTasks(
    `Filter and summarize the following Email & MS Teams messages according to the instruction below:\n` +
    `Instruction: ${instruction}\n\n` +
    `${lines}`
  );
}

async function syncGerritReviewTasks() {
  const btn = $("#btn-tasks-sync-gerrit");
  const query = ($("#tasks-gerrit-query")?.value || "").trim() || "reviewer:self status:open";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "⟳ Syncing…";
  }
  try {
    const res = await api("/api/tasks/sync-gerrit", {
      method: "POST",
      body: JSON.stringify({ query, limit: 25 }),
    });
    toast(
      "Gerrit Synced ✅",
      `Đã lấy ${res.total_fetched || 0} CL (+${res.created || 0} mới, ${res.updated || 0} cập nhật).`,
      "ok",
      3200
    );
    await loadTasks();
  } catch (err) {
    toast("Sync Gerrit Failed", err.message, "err", 4500);
  } finally {
    if (btn) {
      btn.disabled = !_tasksGerritConnected;
      btn.textContent = "⟳ Sync Gerrit";
    }
  }
}

function _openTasksMcpSubtab(subtab) {
  if (typeof openAIConfigModal === "function") {
    openAIConfigModal("mcp");
    if (typeof switchAIMcpSubtab === "function") {
      switchAIMcpSubtab(subtab);
    }
  } else {
    toast("MCP Config", `Open AI Agent → ⚙ Config → MCP & Knowledge → ${subtab.toUpperCase()}.`, "info", 4000);
  }
}

async function syncRtcCurrentTasks() {
  if (!_tasksRtcConnected) {
    toast("IBM RTC chưa cấu hình", "Mở AI Config → MCP → 🎫 IBM RTC để thiết lập kết nối.", "info", 3200);
    _openTasksMcpSubtab("rtc");
    return;
  }
  const btn = $("#btn-tasks-sync-rtc");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "⟳ Syncing…";
  }
  try {
    let onlyMyItems = true;
    try {
      const cached = localStorage.getItem("telua_rtc_only_my_items");
      if (cached === "false") onlyMyItems = false;
      else if (cached === "true") onlyMyItems = true;
    } catch { /* ignore */ }
    const res = await api("/api/tasks/sync-rtc", {
      method: "POST",
      body: JSON.stringify({ limit: 25, only_my_items: onlyMyItems }),
    });
    toast(
      "IBM RTC Synced 🎫",
      `Đã lấy ${res.total_fetched || 0} Work Item (+${res.created || 0} mới, ${res.updated || 0} cập nhật).`,
      "ok",
      3200
    );
    await loadTasks();
  } catch (err) {
    toast("Sync RTC Failed", err.message, "err", 4500);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "🎫 Sync RTC";
    }
  }
}

async function syncTrelloCurrentTasks() {
  if (!_tasksTrelloConnected) {
    toast("Trello chưa cấu hình", "Mở AI Config → MCP → 📌 Trello để nhập API Key, Token & Board ID.", "info", 3200);
    _openTasksMcpSubtab("trello");
    return;
  }
  const btn = $("#btn-tasks-sync-trello");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "⟳ Syncing…";
  }
  try {
    const res = await api("/api/tasks/sync-trello", {
      method: "POST",
      body: JSON.stringify({ limit: 30 }),
    });
    toast(
      "Trello Synced 📌",
      `Đã lấy ${res.total_fetched || 0} Card (+${res.created || 0} mới, ${res.updated || 0} cập nhật).`,
      "ok",
      3200
    );
    await loadTasks();
  } catch (err) {
    toast("Sync Trello Failed", err.message, "err", 4500);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "📌 Sync Trello";
    }
  }
}

function openReviewDocInDocsTab(docPath) {
  const p = String(docPath || "").trim();
  if (!p) return;
  if (typeof switchTab === "function") switchTab("docs");
  setTimeout(() => {
    if (typeof refreshDocsFiles === "function") {
      refreshDocsFiles(p);
    } else if (typeof openDocFile === "function") {
      openDocFile(p);
    }
  }, 120);
}

async function openOrStartTaskInFlow(taskId, existingSlug = "") {
  if (!taskId) return;
  try {
    let targetSlug = String(existingSlug || "").trim();
    if (!targetSlug) {
      const res = await api(`/api/flow/open-for-task/${encodeURIComponent(taskId)}`, { method: "POST" });
      targetSlug = res?.feature?.meta?.slug || "";
      if (res?.created) {
        toast("Linked to Flow · Spec-Kit 🌊", `Created feature '${targetSlug}' — progress will auto-sync back to Tasks.`, "ok", 3200);
      }
      await loadTasks();
    }
    if (typeof switchTab === "function") switchTab("flow");
    if (targetSlug) {
      setTimeout(() => {
        if (typeof loadFlowFeatureDetail === "function") loadFlowFeatureDetail(targetSlug);
      }, 150);
    }
  } catch (err) {
    toast("Open in Flow Failed", err.message, "err", 4000);
  }
}

async function askAIReviewToRst(task) {
  if (!task) return;
  // Ensure Active_Docs_Dir from the Docs tab is resolved before composing the .rst target path
  let rawDocsDir = typeof aiGetActiveDocsDir === "function" ? aiGetActiveDocsDir() : "";
  if (!rawDocsDir && typeof aiRefreshDocsPathFromServer === "function") {
    await aiRefreshDocsPathFromServer();
    rawDocsDir = typeof aiGetActiveDocsDir === "function" ? aiGetActiveDocsDir() : "";
  }
  const activeDocsDir = String(rawDocsDir || "").replace(/\\/g, "/").replace(/\/+$/, "");

  const clId = (task.gerrit_change_id || "").trim();
  const safeStem = clId
    ? `cl_${clId.replace(/[^a-zA-Z0-9_-]/g, "_")}`
    : `review_${(task.id || "ticket").replace(/[^a-zA-Z0-9_-]/g, "_")}`;
  const safeFile = `${safeStem}.rst`;
  const _now = new Date();
  const mmYY = `${String(_now.getMonth() + 1).padStart(2, "0")}-${String(_now.getFullYear()).slice(-2)}`;
  const reviewedAt =
    `${String(_now.getHours()).padStart(2, "0")}:${String(_now.getMinutes()).padStart(2, "0")} ` +
    `${String(_now.getDate()).padStart(2, "0")}/${String(_now.getMonth() + 1).padStart(2, "0")}/${_now.getFullYear()}`;
  const defaultDocPath = activeDocsDir ? `${activeDocsDir}/review/${mmYY}/${safeFile}` : `review/${mmYY}/${safeFile}`;
  const reviewIndexPath = activeDocsDir ? `${activeDocsDir}/review/index.rst` : `review/index.rst`;
  const rootIndexPath = activeDocsDir ? `${activeDocsDir}/index.rst` : `index.rst`;
  const toctreeEntry = `${mmYY}/${safeStem}`;
  const existingDoc = (task.review_doc_path || "").trim().replace(/\\/g, "/");
  // Only reuse task.review_doc_path if it already resides inside the currently active Docs dir
  // (prevents stale/legacy paths like 'docs/source/reviews/cl_..._review.rst' from overriding Active_Docs_Dir).
  const existingMatchesActive = existingDoc && (!activeDocsDir || existingDoc.startsWith(`${activeDocsDir}/`));
  const suggestedDoc = existingMatchesActive ? existingDoc : defaultDocPath;

  const gerritStep = clId
    ? `1. **Full File Context (Before & After — Remote Gerrit Only)**:\n` +
      `   - **NOTE — LOCAL REPO USUALLY DOES NOT HAVE GERRIT CL CODE:** Do NOT assume the local workspace has this unmerged Gerrit CL (or even has this repository checked out locally). Do NOT waste tool calls grepping/reading local files for symbols introduced by this CL.\n` +
      `   - Use \`gerrit_get_change_detail\`, \`gerrit_get_change_diff\`, and \`gerrit_get_file_content\` (both current patchset and \`parent=true\`) for CL #${clId}${task.project ? ` (project: ${task.project})` : ""}${task.gerrit_branch ? ` (branch: ${task.gerrit_branch})` : ""} to inspect the full surrounding class/method context (locks, lifecycle, state machine) — fetched data is automatically cached under \`ai_agent/data/gerrit_cache/\` for fast multi-slice reads.\n`
    : `1. **Full File Context**: Read the full relevant source files for Review Ticket [${task.id}] "${task.title}"${task.project ? ` (project: ${task.project})` : ""} via \`read_file\` or \`gerrit_get_file_content\`.\n`;

  const rtcMatch = `${task.title || ""} ${task.notes || ""}`.match(/\b(?:RTC|WI|WorkItem)\s*[-#:]?\s*(\d{4,10})\b/i);
  const detectedRtcId = rtcMatch ? rtcMatch[1] : "";
  const rtcStep = detectedRtcId
    ? `2. **Requirement Verification (IBM RTC #${detectedRtcId})**: Call \`rtc_get_work_item(work_item_id="${detectedRtcId}")\` (and \`rtc_get_comments\` if needed) to read the full requirement, description, and discussion of **RTC-${detectedRtcId}** (also check any additional \`RTC-...\` IDs in the commit message). Include RTC details (ID, link, title, owner, core requirements) in the \`.rst\` report and verify every requirement against the actual CL diff (PASS / MISSING / DEVIATION).\n`
    : `2. **Requirement Verification (IBM RTC)**: Check the Gerrit CL Subject & Commit Message for any **\`RTC-<id>\`** (or \`RTC #<id>\`, \`WI-<id>\`) reference. If found and IBM RTC is enabled, **MANDATORY: call \`rtc_get_work_item(work_item_id="<id>")\`**, include a **Requirement Verification (IBM RTC)** section in the \`.rst\` report (ID, link, title, summary, Requirement vs. Code Implementation table), and verify compliance (if no RTC ID exists or RTC is disabled, note it briefly and continue).\n`;

  const prompt =
    `Perform a **Deep Code & Requirement Review** for Review Ticket [${task.id}] "${task.title}" and export a Sphinx \`.rst\` report into the active Docs directory (\`${activeDocsDir || "Active_Docs_Dir"}\`):\n` +
    gerritStep +
    rtcStep +
    `3. **Big-Picture Architecture & Cross-File Context via VectorDB (MANDATORY)**: Call \`search_knowledge\` (VectorDB) on the modified class/module/feature names and related AIDL/HAL interfaces to get the **system-wide big picture** — understand **WHY** this code is being added/modified, how callers/callees/state machines interact with it, and whether it aligns with existing architecture docs or past bug lessons (supplement with \`gerrit_get_file_content(project, branch, file_path)\` for exact caller code; only fall back to local \`grep_search\` if that repo exists locally).\n` +
    `4. **Spec, Docs & Coding Rules Baseline**: Call \`search_knowledge\` (VectorDB), \`get_telua_skill\`, and \`get_sphinx_templates(kind="uml")\` to verify compliance with Java/Android/C++ Clean Code rules (modularity, thread-safety, locking, error handling) and supported Mermaid syntax.\n` +
    `5. **Regression & History Check**: Inspect \`parent=true\` vs current patchset (and local \`get_file_git_history\` ONLY if the repo exists locally) to verify the CL does not accidentally regress an earlier bugfix or workaround.\n` +
    `6. **Export Sphinx \`.rst\` Report under \`${mmYY}/\` & Register in \`index.rst\`**: Follow \`sphinx/templates/review/review/cl_sample.rst\` and call \`write_file\` to save at \`${suggestedDoc}\` (overwrite if it already exists; never modify template files under \`sphinx/templates/review/\`). Register \`${toctreeEntry}\` in \`${reviewIndexPath}\` \`.. toctree::\` (and ensure \`${rootIndexPath}\` includes \`review/index\`). Include: **Quick Verification & References** (Gerrit HTTPS link${task.gerrit_url ? ` \`${task.gerrit_url}\`` : ""}, IBM RTC link if any, Project/Branch, \`file:line\` list, Verdict), **Requirement Verification (IBM RTC)**, **Executive Summary (Before -> After)**, **Mermaid diagrams** (\`.. mermaid::\` with \`sequenceDiagram\`, \`graph LR\` Impact Analysis, and \`pie showData\` — quote labels containing \`()\` or \`&\`, NEVER use ASCII art or \`.. uml::\`), **Detailed Review Findings**, **Regression Check**, **Unit Test Coverage**, and **Unverified Assumptions & Questions for Author**. Always append a horizontal rule \`----\` and \`*Reviewed at: ${reviewedAt}*\` (format \`HH:MM DD/MM/YYYY\`) at the very bottom of the \`.rst\` file.\n` +
    `7. **Update Review Task & Report Links**: Call \`update_task(task_id="${task.id}", review_doc_path="${suggestedDoc}", review_status="reviewing" or "changes_requested"/"approved", progress=80, comment="<concise review & RTC verification summary>")\`, and return the created \`.rst\` path, Gerrit CL link, and RTC verification verdict in chat.`;

  askAIAboutTasks(prompt);
}

async function loadTasks() {
  if (_tasksSubtab === "digest") {
    renderDailyDigest();
    return;
  }
  try {
    const effectiveHorizon = _tasksSubtab === "review"
      ? "all"
      : ((_tasksYear || _tasksMonth) && _tasksScope === "current" ? "all" : _tasksScope);
    const params = new URLSearchParams({
      category: _tasksSubtab,
      horizon: effectiveHorizon,
      include_done: _tasksHideDone ? "0" : "1",
      _t: String(Date.now()),
    });
    if (_tasksYear) params.set("year", _tasksYear);
    if (_tasksMonth) params.set("month", _tasksMonth);
    const res = await api(`/api/tasks?${params.toString()}`, { cache: "no-store" });
    _tasksList = res.tasks || [];
    updateTasksGerritStatusUI(res.gerrit_connected);
    _tasksRtcUsername = String(res.rtc_username || "");
    updateTasksExternalSyncStatusUI(res.rtc_connected, res.trello_connected);
    if (res.periods) renderTasksPeriodSelects(res.periods);
    renderTasksStats(res.stats || {});
    renderTasksList();
    // Keep detail dialog in sync if it is currently open
    if (_taskDetailId && !$("#modal-task-detail")?.classList.contains("hidden")) {
      const updated = _tasksList.find(x => x.id === _taskDetailId);
      if (updated) openTaskDetailModal(updated);
    }
  } catch (err) {
    toast("Tasks Load Failed", err.message, "err");
  }
}

function openTaskDetailModal(task) {
  if (!task) return;
  _taskDetailId = task.id;
  const hm = TASK_HORIZON_META[task.horizon] || TASK_HORIZON_META.sprint_2w;
  const pm = TASK_PRIORITY_META[task.priority] || TASK_PRIORITY_META.medium;
  const prog = Math.max(0, Math.min(100, parseInt(task.progress || 0, 10)));
  const barColor = _taskBarColor(task.status, prog);
  const statusLabel = TASK_STATUS_LABELS[task.status] || task.status || "Todo";
  const isToday = Boolean(task.is_today) || task.horizon === "today";

  const titleEl = $("#task-detail-title");
  if (titleEl) titleEl.textContent = task.title || "(Untitled)";

  const badgesEl = $("#task-detail-badges");
  if (badgesEl) {
    badgesEl.innerHTML =
      `<span class="chip mono" style="font-size:10px;">${esc(task.id)}</span>` +
      `<span class="chip" style="font-size:10px;background:${hm.bg};color:${hm.color};">${hm.label}</span>` +
      `<span class="chip" style="font-size:10px;color:${barColor};">● ${esc(statusLabel)}</span>` +
      `<span class="chip" style="font-size:10px;"><span style="display:inline-block;width:7px;height:7px;border-radius:50%;background:${pm.dot};margin-right:4px;"></span>${pm.label}</span>` +
      (isToday ? `<span class="chip" style="font-size:10px;background:rgba(227,179,65,0.2);color:#e3b341;">☀ Today Focus</span>` : "") +
      (task.created_by === "ai"
        ? `<span class="chip" style="font-size:10px;background:rgba(163,113,247,0.18);color:#d2a8ff;">🤖 Created by AI</span>`
        : `<span class="chip" style="font-size:10px;">👤 Manual</span>`);
  }

  const pctEl = $("#task-detail-progress-pct");
  if (pctEl) {
    pctEl.textContent = `${prog}%`;
    pctEl.style.color = barColor;
  }
  const barEl = $("#task-detail-progress-bar");
  if (barEl) {
    barEl.style.width = `${prog}%`;
    barEl.style.background = barColor;
  }
  const pctBtnsEl = $("#task-detail-quick-pcts");
  if (pctBtnsEl) {
    pctBtnsEl.innerHTML = [0, 25, 50, 75, 100].map(v =>
      `<button class="btn ghost task-detail-pct-btn" data-pct="${v}" style="font-size:11px;padding:3px 9px;${prog === v ? "border-color:var(--accent);color:var(--accent);" : ""}">${v}%</button>`
    ).join("");
    pctBtnsEl.querySelectorAll(".task-detail-pct-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        patchTask(task.id, { progress: parseInt(btn.dataset.pct, 10) });
      });
    });
  }

  const metaEl = $("#task-detail-meta");
  const isReview = (task.category || "current") === "review";
  if (metaEl) {
    const fmt = (s) => s ? esc(fmtDateTimeDM(s)) : "—";
    let reviewRows = "";
    if (isReview) {
      const rsm = TASK_REVIEW_STATUS_META[task.review_status] || TASK_REVIEW_STATUS_META.pending;
      const clHtml = task.gerrit_change_id
        ? (task.gerrit_url
          ? `<a href="${esc(task.gerrit_url)}" target="_blank" rel="noopener" class="mono" style="color:#58a6ff;">CL #${esc(task.gerrit_change_id)} ↗</a>`
          : `<code class="mono">CL #${esc(task.gerrit_change_id)}</code>`)
        : "—";
      reviewRows =
        `<div><span class="meta">🔗 Gerrit CL:</span> ${clHtml}</div>` +
        `<div><span class="meta">👤 Owner:</span> <code class="mono">${esc(task.review_owner || "—")}</code></div>` +
        `<div><span class="meta">🔎 Review Status:</span> <span class="mono" style="color:${rsm.color};">${rsm.label}</span></div>` +
        `<div><span class="meta">🌿 Branch / Score:</span> <code class="mono">${esc(task.gerrit_branch || "—")}${task.gerrit_cr ? ` · CR:${esc(task.gerrit_cr)}` : ""}</code></div>` +
        (task.review_doc_path
          ? `<div style="grid-column:1 / -1;"><span class="meta">📄 Review Doc (.rst):</span> <code class="mono" style="color:#3fb950;">${esc(task.review_doc_path)}</code></div>`
          : "");
    }
    metaEl.innerHTML =
      reviewRows +
      `<div><span class="meta">📁 Project:</span> <code class="mono">${esc(task.project || "—")}</code></div>` +
      `<div><span class="meta">📅 Due Date:</span> <code class="mono">${esc(task.due_date || "—")}</code></div>` +
      `<div><span class="meta">🕒 Created:</span> <span class="mono">${fmt(task.created_at)}</span></div>` +
      `<div><span class="meta">🔄 Updated:</span> <span class="mono">${fmt(task.updated_at)}</span></div>` +
      (task.completed_at
        ? `<div style="grid-column:1 / -1;"><span class="meta">✅ Completed:</span> <span class="mono" style="color:#3fb950;">${fmt(task.completed_at)}</span></div>`
        : "");
  }

  const rstBtn = $("#btn-task-detail-ai-review-rst");
  if (rstBtn) rstBtn.classList.toggle("hidden", !isReview);

  const notesEl = $("#task-detail-notes");
  if (notesEl) {
    if (task.notes && task.notes.trim()) {
      notesEl.textContent = task.notes;
      notesEl.style.opacity = "1";
    } else {
      notesEl.textContent = "(No notes added yet. Click ✎ Edit to add details or checklist.)";
      notesEl.style.opacity = "0.65";
    }
  }

  renderTaskDetailComments(task);
  $("#modal-task-detail")?.classList.remove("hidden");
}

function renderTaskDetailComments(task) {
  const listEl = $("#task-detail-comments-list");
  const cntEl = $("#task-detail-comment-count");
  const comments = Array.isArray(task?.comments) ? task.comments : [];
  if (cntEl) cntEl.textContent = String(comments.length);
  if (!listEl) return;

  if (comments.length === 0) {
    listEl.innerHTML = `<div class="meta" style="font-size:11px;padding:6px 8px;opacity:0.7;">(No comments yet — post a note below or ask AI Agent to log findings.)</div>`;
    return;
  }

  listEl.innerHTML = comments.map(c => {
    const isAi = c.author === "ai";
    const badge = isAi
      ? `<span class="chip" style="font-size:10px;padding:1px 6px;background:rgba(163,113,247,0.18);color:#d2a8ff;">🤖 AI</span>`
      : `<span class="chip" style="font-size:10px;padding:1px 6px;background:rgba(88,166,255,0.16);color:#58a6ff;">👤 User</span>`;
    const ts = c.created_at ? esc(fmtDateTimeDM(c.created_at)) : "";
    return `
      <div style="background:var(--bg);border:1px solid var(--border);border-left:3px solid ${isAi ? "#bc8cff" : "#58a6ff"};border-radius:6px;padding:7px 10px;">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;margin-bottom:4px;">
          <div style="display:flex;align-items:center;gap:6px;">
            ${badge}
            <span class="meta mono" style="font-size:10px;">${ts}</span>
          </div>
          <button class="btn ghost task-cmt-del" data-cid="${esc(c.id)}" style="font-size:10px;padding:1px 5px;opacity:0.7;" title="Delete comment">✕</button>
        </div>
        <div style="font-size:12px;line-height:1.45;white-space:pre-wrap;word-break:break-word;">${esc(c.text || "")}</div>
      </div>
    `;
  }).join("");

  listEl.scrollTop = listEl.scrollHeight;
  listEl.querySelectorAll(".task-cmt-del").forEach(btn => {
    btn.addEventListener("click", async () => {
      if (!_taskDetailId) return;
      try {
        const res = await api(`/api/tasks/${encodeURIComponent(_taskDetailId)}/comments/${encodeURIComponent(btn.dataset.cid)}`, {
          method: "DELETE",
        });
        if (res.task) renderTaskDetailComments(res.task);
        await loadTasks();
      } catch (err) {
        toast("Delete Comment Failed", err.message, "err");
      }
    });
  });
}

async function postTaskDetailComment() {
  if (!_taskDetailId) return;
  const inp = $("#task-detail-comment-input");
  const text = (inp?.value || "").trim();
  if (!text) {
    inp?.focus();
    return;
  }
  const btn = $("#btn-task-detail-comment-send");
  if (btn) btn.disabled = true;
  try {
    const res = await api(`/api/tasks/${encodeURIComponent(_taskDetailId)}/comments`, {
      method: "POST",
      body: JSON.stringify({ text, author: "user" }),
    });
    if (inp) inp.value = "";
    if (res.task) renderTaskDetailComments(res.task);
    await loadTasks();
  } catch (err) {
    toast("Post Comment Failed", err.message, "err");
  } finally {
    if (btn) btn.disabled = false;
    inp?.focus();
  }
}

async function patchTask(taskId, fields) {
  try {
    const res = await api(`/api/tasks/${encodeURIComponent(taskId)}`, {
      method: "PATCH",
      body: JSON.stringify(fields),
    });
    if (res.stats) renderTasksStats(res.stats);
    await loadTasks();
  } catch (err) {
    toast("Update Task Failed", err.message, "err");
  }
}

async function quickAddTask() {
  const titleEl = $("#task-quick-title");
  const title = (titleEl?.value || "").trim();
  if (!title) {
    titleEl?.focus();
    return;
  }
  const horizon = $("#task-quick-horizon")?.value || "sprint_2w";
  const priority = $("#task-quick-priority")?.value || "medium";
  const dueDate = ($("#task-quick-due")?.value || "").trim();
  try {
    await api("/api/tasks", {
      method: "POST",
      body: JSON.stringify({
        title,
        horizon,
        is_today: horizon === "today",
        priority,
        due_date: dueDate,
      }),
    });
    if (titleEl) titleEl.value = "";
    toast("Task Added ✅", title, "ok", 2200);
    await loadTasks();
  } catch (err) {
    toast("Add Task Failed", err.message, "err");
  }
}

function toggleTaskEditReviewFields() {
  const cat = $("#task-edit-category")?.value || "current";
  $("#task-edit-review-fields")?.classList.toggle("hidden", cat !== "review");
}

function openTaskEditModal(task = null, defaultCategory = null) {
  const cat = task ? (task.category || "current") : (defaultCategory || _tasksSubtab || "current");
  $("#task-edit-id").value = task ? task.id : "";
  $("#task-edit-modal-title").textContent = task
    ? (cat === "review" ? "✎ Edit Review Ticket" : "✎ Edit Task")
    : (cat === "review" ? "➕ New Review Ticket" : "➕ New Task");
  $("#task-edit-title").value = task ? (task.title || "") : "";
  if ($("#task-edit-category")) $("#task-edit-category").value = cat;
  $("#task-edit-horizon").value = task ? (task.horizon || "sprint_2w") : (cat === "review" ? "today" : "sprint_2w");
  $("#task-edit-priority").value = task ? (task.priority || "medium") : "medium";
  $("#task-edit-status").value = task ? (task.status || "todo") : "todo";
  $("#task-edit-progress").value = task ? String(task.progress || 0) : "0";
  $("#task-edit-progress-val").textContent = `${$("#task-edit-progress").value}%`;
  $("#task-edit-today").checked = task ? Boolean(task.is_today) : (cat === "review");
  $("#task-edit-due").value = task ? (task.due_date || "") : "";
  $("#task-edit-project").value = task ? (task.project || "") : "";
  $("#task-edit-notes").value = task ? (task.notes || "") : "";
  if ($("#task-edit-gerrit-cl")) $("#task-edit-gerrit-cl").value = task ? (task.gerrit_change_id || "") : "";
  if ($("#task-edit-review-owner")) $("#task-edit-review-owner").value = task ? (task.review_owner || "") : "";
  if ($("#task-edit-review-status")) $("#task-edit-review-status").value = task ? (task.review_status || "pending") : "pending";
  if ($("#task-edit-gerrit-url")) $("#task-edit-gerrit-url").value = task ? (task.gerrit_url || "") : "";
  if ($("#task-edit-review-doc")) $("#task-edit-review-doc").value = task ? (task.review_doc_path || "") : "";
  toggleTaskEditReviewFields();
  $("#modal-task-edit")?.classList.remove("hidden");
  setTimeout(() => $("#task-edit-title")?.focus(), 40);
}

async function saveTaskEditModal() {
  const id = ($("#task-edit-id")?.value || "").trim();
  const category = $("#task-edit-category")?.value || "current";
  const payload = {
    title: ($("#task-edit-title")?.value || "").trim(),
    category,
    horizon: $("#task-edit-horizon")?.value || "sprint_2w",
    priority: $("#task-edit-priority")?.value || "medium",
    status: $("#task-edit-status")?.value || "todo",
    progress: parseInt($("#task-edit-progress")?.value || "0", 10),
    is_today: Boolean($("#task-edit-today")?.checked),
    due_date: ($("#task-edit-due")?.value || "").trim(),
    project: ($("#task-edit-project")?.value || "").trim(),
    notes: ($("#task-edit-notes")?.value || "").trim(),
  };
  if (category === "review") {
    payload.gerrit_change_id = ($("#task-edit-gerrit-cl")?.value || "").trim();
    payload.review_owner = ($("#task-edit-review-owner")?.value || "").trim();
    payload.review_status = $("#task-edit-review-status")?.value || "pending";
    payload.gerrit_url = ($("#task-edit-gerrit-url")?.value || "").trim();
    payload.review_doc_path = ($("#task-edit-review-doc")?.value || "").trim();
  }
  if (!payload.title) {
    toast("Missing Title", "Please enter a task title.", "err");
    $("#task-edit-title")?.focus();
    return;
  }
  try {
    if (id) {
      await api(`/api/tasks/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(payload) });
      toast("Task Updated ✅", payload.title, "ok", 2200);
    } else {
      await api("/api/tasks", { method: "POST", body: JSON.stringify(payload) });
      toast("Task Created ✅", payload.title, "ok", 2200);
    }
    $("#modal-task-edit")?.classList.add("hidden");
    await loadTasks();
  } catch (err) {
    toast("Save Failed", err.message, "err");
  }
}

function askAIAboutTasks(prompt) {
  switchTab("ai");
  setTimeout(() => {
    const inp = $("#ai-input");
    if (inp) {
      inp.value = prompt;
      if (typeof aiSend === "function") aiSend();
    }
  }, 80);
}

function initTasksTab() {
  if (!_tasksInitialized) {
    _tasksInitialized = true;
    _restoreTasksFilterState();

    // Sync restored sub-tab, scope, review status, search & hide-done UI
    applyTasksSubtabUI();
    document.querySelectorAll("#tasks-scope-bar .src-btn").forEach(b =>
      b.classList.toggle("active", b.dataset.scope === _tasksScope)
    );
    const hideCb = $("#tasks-hide-done");
    if (hideCb) hideCb.checked = _tasksHideDone;
    const searchEl = $("#tasks-search");
    if (searchEl && _tasksSearch) searchEl.value = _tasksSearch;
    const gerritQueryEl = $("#tasks-gerrit-query");
    if (gerritQueryEl && _tasksGerritQuery) gerritQueryEl.value = _tasksGerritQuery;
    const calDaysEl = $("#tasks-cal-days");
    if (calDaysEl && _tasksCalDays) calDaysEl.value = _tasksCalDays;
    if (_tasksCalCollapsed) {
      $("#tasks-cal-body")?.classList.add("hidden");
      const calToggleBtn = $("#btn-tasks-cal-toggle");
      if (calToggleBtn) calToggleBtn.textContent = "▸";
    }
    const qHorizonEl = $("#task-quick-horizon");
    if (qHorizonEl && _tasksQuickHorizon) qHorizonEl.value = _tasksQuickHorizon;
    const qPriorityEl = $("#task-quick-priority");
    if (qPriorityEl && _tasksQuickPriority) qPriorityEl.value = _tasksQuickPriority;

    // Sub-tabs: Current Tasks vs Review Tasks vs Daily Digest
    document.querySelectorAll("#tasks-subtab-bar .tasks-subtab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        const sub = btn.dataset.subtab;
        _tasksSubtab = (sub === "review" || sub === "digest") ? sub : "current";
        _saveTasksFilterState();
        applyTasksSubtabUI();
        if (_tasksSubtab === "digest") {
          if (!_digestData.loaded) loadDailyDigest();
          else renderDailyDigest();
        } else {
          loadTasks();
        }
      });
    });

    // Daily Digest filters & actions
    document.querySelectorAll("#tasks-digest-source-bar .src-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        _tasksDigestSource = btn.dataset.digestSource || "all";
        _saveTasksFilterState();
        document.querySelectorAll("#tasks-digest-source-bar .src-btn").forEach(b =>
          b.classList.toggle("active", b === btn)
        );
        renderDailyDigest();
      });
    });
    $("#tasks-digest-sender")?.addEventListener("change", (e) => {
      _tasksDigestSender = e.target.value || "";
      _saveTasksFilterState();
      renderDailyDigest();
    });
    $("#tasks-digest-group")?.addEventListener("change", (e) => {
      _tasksDigestGroup = e.target.value || "";
      _saveTasksFilterState();
      renderDailyDigest();
    });
    $("#btn-tasks-digest-sync")?.addEventListener("click", loadDailyDigest);
    $("#btn-tasks-digest-ai-summary")?.addEventListener("click", summarizeDailyDigestWithAI);
    $("#btn-tasks-digest-config")?.addEventListener("click", openDigestFilterConfigModal);
    $("#btn-digest-cfg-cancel")?.addEventListener("click", () => $("#modal-digest-filter-config")?.classList.add("hidden"));
    $("#btn-digest-cfg-save")?.addEventListener("click", () => saveDigestFilterConfigFromModal(false));
    $("#btn-digest-cfg-save-ai")?.addEventListener("click", () => saveDigestFilterConfigFromModal(true));
    $("#btn-digest-cfg-open-keys")?.addEventListener("click", () => {
      $("#modal-digest-filter-config")?.classList.add("hidden");
      if (typeof openAIConfigModal === "function") openAIConfigModal("email");
    });
    $("#btn-digest-cfg-preset")?.addEventListener("click", () => {
      const el = $("#digest-cfg-ai-instruction");
      if (el) {
        el.value =
          "Summarize concisely by topic and sender. " +
          "Prioritize emails/messages with action items, bugs, code reviews, or deadlines; " +
          "skip automated notifications and irrelevant announcements.";
      }
    });
    $("#btn-digest-cfg-reset")?.addEventListener("click", () => {
      if ($("#digest-cfg-source")) $("#digest-cfg-source").value = "all";
      if ($("#digest-cfg-limit")) $("#digest-cfg-limit").value = "20";
      if ($("#digest-cfg-today-only")) $("#digest-cfg-today-only").checked = false;
      if ($("#digest-cfg-unread-only")) $("#digest-cfg-unread-only").checked = false;
      if ($("#digest-cfg-senders")) $("#digest-cfg-senders").value = "";
      if ($("#digest-cfg-groups")) $("#digest-cfg-groups").value = "";
      if ($("#digest-cfg-keywords")) $("#digest-cfg-keywords").value = "";
      if ($("#digest-cfg-exclude")) $("#digest-cfg-exclude").value = "";
    });

    // Review Tasks status filter (All | Pending | Reviewing | Changes Req | Approved)
    document.querySelectorAll("#tasks-review-status-bar .src-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        _tasksReviewStatus = btn.dataset.reviewStatus || "all";
        _saveTasksFilterState();
        document.querySelectorAll("#tasks-review-status-bar .src-btn").forEach(b =>
          b.classList.toggle("active", b === btn)
        );
        renderTasksList();
      });
    });

    $("#btn-tasks-sync-gerrit")?.addEventListener("click", syncGerritReviewTasks);
    $("#btn-tasks-sync-rtc")?.addEventListener("click", syncRtcCurrentTasks);
    $("#btn-tasks-rtc-config")?.addEventListener("click", () => _openTasksMcpSubtab("rtc"));
    $("#btn-tasks-sync-trello")?.addEventListener("click", syncTrelloCurrentTasks);
    $("#btn-tasks-trello-config")?.addEventListener("click", () => _openTasksMcpSubtab("trello"));
    $("#tasks-gerrit-query")?.addEventListener("input", (e) => {
      _tasksGerritQuery = e.target.value || "";
      _saveTasksFilterState();
    });
    $("#tasks-gerrit-query")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        syncGerritReviewTasks();
      }
    });
    $("#btn-tasks-gerrit-connect")?.addEventListener("click", () => {
      if (typeof openAIConfigModal === "function") {
        openAIConfigModal("mcp");
      } else {
        toast("Connect Gerrit", "Open AI Agent → ⚙ Config → MCP & Knowledge → Gerrit HTTPS.", "info", 4000);
      }
    });
    $("#btn-tasks-ai-scan-reviews")?.addEventListener("click", () => {
      const q = ($("#tasks-gerrit-query")?.value || "").trim() || "reviewer:self status:open";
      askAIAboutTasks(
        `Use \`gerrit_list_changes(query="${q}")\` to inspect open team Gerrit CLs that need review. ` +
        `For each important CL, call \`create_task(category="review", title="CL <num>: <subject>", gerrit_change_id="<num>", gerrit_url="<url>", project="<project>", gerrit_branch="<branch>", review_owner="<owner>", priority="high/medium")\` to create a Review Ticket in the Review Tasks tab for tracking.`
      );
    });
    $("#btn-tasks-new-review")?.addEventListener("click", () => openTaskEditModal(null, "review"));
    $("#task-edit-category")?.addEventListener("change", toggleTaskEditReviewFields);

    // Scope tabs (default: current = Today + 1-2w Sprint)
    document.querySelectorAll("#tasks-scope-bar .src-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        _tasksScope = btn.dataset.scope || "current";
        _saveTasksFilterState();
        document.querySelectorAll("#tasks-scope-bar .src-btn").forEach(b =>
          b.classList.toggle("active", b === btn)
        );
        applyTasksSubtabUI();
        loadTasks();
      });
    });

    $("#tasks-filter-year")?.addEventListener("change", (e) => {
      _tasksYear = e.target.value || "";
      if (!_tasksYear) _tasksMonth = "";
      _saveTasksFilterState();
      renderTasksPeriodSelects();
      loadTasks();
    });
    $("#tasks-filter-month")?.addEventListener("change", (e) => {
      _tasksMonth = e.target.value || "";
      if (_tasksMonth && !_tasksYear) {
        _tasksYear = _tasksMonth.slice(0, 4);
        renderTasksPeriodSelects();
      }
      _saveTasksFilterState();
      loadTasks();
    });
    $("#tasks-hide-done")?.addEventListener("change", (e) => {
      _tasksHideDone = e.target.checked;
      _saveTasksFilterState();
      loadTasks();
    });
    $("#tasks-search")?.addEventListener("input", (e) => {
      _tasksSearch = e.target.value || "";
      _saveTasksFilterState();
      renderTasksList();
    });

    $("#btn-task-quick-add")?.addEventListener("click", quickAddTask);
    $("#task-quick-title")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        quickAddTask();
      }
    });

    $("#btn-tasks-new")?.addEventListener("click", () => openTaskEditModal(null));
    $("#btn-tasks-refresh")?.addEventListener("click", () => {
      loadTasks();
      loadTasksCalendar();
    });
    $("#task-quick-horizon")?.addEventListener("change", (e) => {
      _tasksQuickHorizon = e.target.value || "sprint_2w";
      _saveTasksFilterState();
    });
    $("#task-quick-priority")?.addEventListener("change", (e) => {
      _tasksQuickPriority = e.target.value || "medium";
      _saveTasksFilterState();
    });
    $("#tasks-cal-days")?.addEventListener("change", (e) => {
      _tasksCalDays = e.target.value || "7";
      _saveTasksFilterState();
      loadTasksCalendar();
    });
    $("#btn-tasks-cal-refresh")?.addEventListener("click", loadTasksCalendar);
    $("#btn-tasks-cal-connect")?.addEventListener("click", () => {
      if (typeof openAIConfigModal === "function") {
        openAIConfigModal("email");
        setTimeout(() => {
          if (typeof switchAIEmailSubtab === "function") switchAIEmailSubtab("outlook");
        }, 60);
      } else {
        toast("Connect Calendar", "Open AI Agent → ⚙ Config → Email (Outlook) or Notify (MS Teams).", "info", 4000);
      }
    });
    $("#btn-tasks-cal-toggle")?.addEventListener("click", () => {
      const body = $("#tasks-cal-body");
      const btn = $("#btn-tasks-cal-toggle");
      if (!body) return;
      const hidden = body.classList.toggle("hidden");
      _tasksCalCollapsed = hidden;
      _saveTasksFilterState();
      if (btn) btn.textContent = hidden ? "▸" : "▾";
    });
    $("#btn-tasks-ai-today")?.addEventListener("click", () => {
      askAIAboutTasks(
        "Use `list_tasks(horizon='current')` to inspect current tasks (Today & 1-2 week sprint), then propose a prioritized plan for Today and pin the most important tasks to Today if needed."
      );
    });
    $("#btn-tasks-ai-report")?.addEventListener("click", () => {
      askAIAboutTasks(
        "Use `list_tasks(horizon='all')` to summarize current progress: Today completion %, 1-2 week Sprint status, 3-month Roadmap remaining items, any blocked tasks, and recommended next steps."
      );
    });

    $("#task-edit-progress")?.addEventListener("input", (e) => {
      const lbl = $("#task-edit-progress-val");
      if (lbl) lbl.textContent = `${e.target.value}%`;
    });
    $("#btn-task-edit-cancel")?.addEventListener("click", () => $("#modal-task-edit")?.classList.add("hidden"));
    $("#btn-task-edit-save")?.addEventListener("click", saveTaskEditModal);

    // Task Detail Dialog actions
    const closeDetail = () => {
      _taskDetailId = "";
      $("#modal-task-detail")?.classList.add("hidden");
    };
    $("#btn-task-detail-close")?.addEventListener("click", closeDetail);
    $("#btn-task-detail-close-x")?.addEventListener("click", closeDetail);
    $("#btn-task-detail-comment-send")?.addEventListener("click", postTaskDetailComment);
    $("#task-detail-comment-input")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        postTaskDetailComment();
      }
    });
    $("#modal-task-detail")?.addEventListener("click", (e) => {
      if (e.target && e.target.id === "modal-task-detail") closeDetail();
    });
    $("#btn-task-detail-edit")?.addEventListener("click", () => {
      const t = _tasksList.find(x => x.id === _taskDetailId);
      closeDetail();
      if (t) openTaskEditModal(t);
    });
    $("#btn-task-detail-ai-review-rst")?.addEventListener("click", () => {
      const t = _tasksList.find(x => x.id === _taskDetailId);
      closeDetail();
      if (t) askAIReviewToRst(t);
    });
    $("#btn-task-detail-ask-ai")?.addEventListener("click", () => {
      const t = _tasksList.find(x => x.id === _taskDetailId);
      closeDetail();
      if (t) {
        askAIAboutTasks(
          `Help me work on task [${t.id}] "${t.title}" (status: ${t.status}, progress: ${t.progress}%). ` +
          (t.notes ? `Notes: ${t.notes}` : "Propose concrete next steps.")
        );
      }
    });
    $("#btn-task-detail-delete")?.addEventListener("click", async () => {
      const t = _tasksList.find(x => x.id === _taskDetailId);
      if (!t) return;
      const ok = await confirmDialog({
        title: "🗑 Delete Task",
        message: `Delete task "${t.title}"?`,
        confirmText: "🗑 Delete",
        icon: "🗑",
      });
      if (!ok) return;
      try {
        await api(`/api/tasks/${encodeURIComponent(t.id)}`, { method: "DELETE" });
        closeDetail();
        await loadTasks();
        toast("Task Deleted", "Task removed.", "ok", 2200);
      } catch (err) {
        toast("Delete Failed", err.message, "err");
      }
    });
  }

  // Always refresh on tab focus so tasks created/updated by AI Agent show up immediately
  if (_tasksSubtab === "digest") {
    if (!_digestData.loaded) loadDailyDigest();
    else renderDailyDigest();
  } else {
    loadTasks();
  }
  loadTasksCalendar();
}

async function loadTasksCalendar() {
  const statusEl = $("#tasks-cal-status");
  const bodyEl = $("#tasks-cal-body");
  if (!bodyEl) return;
  const days = parseInt($("#tasks-cal-days")?.value || "7", 10) || 7;

  try {
    const res = await fetch(`/api/ai/calendar/events?days=${days}&_t=${Date.now()}`, { cache: "no-store" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) {
      if (statusEl) {
        statusEl.textContent = "⚠ Calendar Error";
        statusEl.className = "chip err";
      }
      bodyEl.innerHTML = `<div class="meta" style="font-size:11px;color:#f85149;">❌ ${esc(data.error || "Failed to load calendar")}</div>`;
      return;
    }

    if (!data.connected) {
      if (statusEl) {
        statusEl.textContent = "○ Not connected";
        statusEl.className = "chip";
      }
      bodyEl.innerHTML =
        `<div class="meta" style="font-size:11px;">` +
          `Chưa kết nối lịch họp. Bấm <b>⚙ Connect</b> để cấu hình <b>Outlook (Graph Token có quyền <code>Calendars.Read</code> hoặc Outlook Desktop COM)</b>.` +
        `</div>`;
      return;
    }

    const events = data.events || [];
    const srcLabel = data.source === "desktop_com" ? "Outlook Desktop" : "Microsoft Graph";
    if (statusEl) {
      statusEl.textContent = `● ${srcLabel} (${events.length})`;
      statusEl.className = "chip ok";
    }

    if (events.length === 0) {
      bodyEl.innerHTML = `<div class="meta" style="font-size:11px;">Không có lịch họp nào trong ${days === 1 ? "hôm nay" : `${days} ngày tới`}.</div>`;
      return;
    }

    bodyEl.innerHTML = `<div style="display:flex;flex-direction:column;gap:5px;max-height:170px;overflow-y:auto;">` +
      events.map((ev, idx) => {
        const todayBadge = ev.is_today
          ? `<span class="chip" style="font-size:9.5px;padding:1px 5px;background:rgba(227,179,65,0.2);color:#e3b341;">☀ Today</span>`
          : "";
        const joinBtn = ev.join_url
          ? `<a href="${esc(ev.join_url)}" target="_blank" rel="noopener noreferrer" class="btn btn-xs" style="padding:1px 6px;font-size:10px;text-decoration:none;" title="Join Teams meeting">🎥 Join</a>`
          : "";
        const metaTxt = [ev.organizer ? `👤 ${ev.organizer}` : "", ev.location ? `📍 ${ev.location}` : ""].filter(Boolean).join(" · ");
        return `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:5px 8px;background:var(--bg);border:1px solid var(--border);border-radius:6px;flex-wrap:wrap;">
            <div style="min-width:0;flex:1;">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <span class="mono" style="font-size:10.5px;color:var(--accent);font-weight:600;">${esc(ev.start)}–${esc(ev.end)}</span>
                ${todayBadge}
                <b style="font-size:11.5px;color:var(--text);">${esc(ev.subject)}</b>
              </div>
              ${metaTxt ? `<div class="meta" style="font-size:10px;margin-top:2px;">${esc(metaTxt)}</div>` : ""}
            </div>
            <div style="display:flex;align-items:center;gap:5px;flex-shrink:0;">
              ${joinBtn}
              <button type="button" class="btn btn-xs tasks-cal-to-task" data-idx="${idx}"
                style="padding:1px 7px;font-size:10px;" title="Create a Task from this meeting">➕ To Task</button>
            </div>
          </div>`;
      }).join("") + `</div>`;

    bodyEl.querySelectorAll(".tasks-cal-to-task").forEach(btn => {
      btn.addEventListener("click", async () => {
        const ev = events[parseInt(btn.dataset.idx, 10)];
        if (!ev) return;
        btn.disabled = true;
        try {
          await api("/api/tasks", {
            method: "POST",
            body: JSON.stringify({
              title: `[Meeting] ${ev.subject} (${ev.start})`,
              horizon: ev.is_today ? "today" : "sprint_2w",
              is_today: Boolean(ev.is_today),
              priority: "medium",
              due_date: ev.date_ymd || "",
              notes: [ev.organizer ? `Organizer: ${ev.organizer}` : "", ev.location ? `Location: ${ev.location}` : "", ev.join_url ? `Join: ${ev.join_url}` : ""].filter(Boolean).join("\n"),
            }),
          });
          toast("Task Created 📅", `Added meeting "${ev.subject}" to Tasks!`, "ok", 3000);
          await loadTasks();
        } catch (err) {
          toast("Create Task Failed", err.message, "err");
        } finally {
          btn.disabled = false;
        }
      });
    });
  } catch (err) {
    if (statusEl) {
      statusEl.textContent = "○ Offline";
      statusEl.className = "chip";
    }
    bodyEl.innerHTML = `<div class="meta" style="font-size:11px;">Không tải được lịch họp (${esc(err.message)}).</div>`;
  }
}
