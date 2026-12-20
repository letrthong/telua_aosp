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
/* AI Scheduled Triggers — Recurring AI Agent schedules list & creation */
"use strict";

  async function loadAISchedules() {
    const listEl = $("#ai-schedule-list");
    try {
      const res = await api("/api/ai/schedules", { cache: "no-store" });
      const clock = $("#ai-schedule-server-time");
      if (clock && res.server_time) clock.textContent = `🕒 Server: ${res.server_time}`;
      const items = res.schedules || [];
      if (!listEl) return;
      if (items.length === 0) {
        listEl.innerHTML = `<div class="meta" style="font-size:11px;padding:10px;text-align:center;border:1px solid var(--border);border-radius:6px;">No scheduled triggers yet — add one below (or click ☀ Morning Plan / 📊 Evening Report preset).</div>`;
        return;
      }
      listEl.innerHTML = items.map(s => {
        const cadence = s.mode === "interval"
          ? `Every ${s.interval_minutes || 60}m`
          : (s.mode === "weekdays" ? `Mon–Fri ${s.time_of_day || "08:30"}` : `Daily ${s.time_of_day || "08:30"}`);
        const stColor = s.last_status === "ok" ? "#3fb950" : (s.last_status === "error" ? "#f85149" : (s.last_status === "running" ? "#e3b341" : ""));
        const stBadge = s.last_status
          ? `<span class="chip mono" style="font-size:10px;padding:1px 6px;color:${stColor};">${s.last_status === "ok" ? "✅" : (s.last_status === "error" ? "❌" : "⏳")} ${esc(s.last_status)}</span>`
          : "";
        const lastRun = s.last_run_at ? `Last: ${esc(fmtDateTimeDM(s.last_run_at))}` : "Never run";
        const outSnippet = s.last_output
          ? `<div class="meta mono" style="font-size:10px;margin-top:4px;max-height:48px;overflow:hidden;text-overflow:ellipsis;white-space:pre-wrap;opacity:0.8;">${esc(s.last_output.slice(0, 220))}</div>`
          : "";
        return `
        <div style="background:var(--bg);border:1px solid var(--border);border-radius:6px;padding:8px 10px;opacity:${s.enabled ? "1" : "0.6"};">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0;">
              <input type="checkbox" class="ai-sched-toggle" data-id="${esc(s.id)}" ${s.enabled ? "checked" : ""} title="Enable / disable schedule">
              <b style="font-size:12px;">${esc(s.name)}</b>
              <span class="chip mono" style="font-size:10px;padding:1px 6px;color:var(--accent);">⏰ ${esc(cadence)}</span>
              ${s.notify_telegram ? `<span class="chip" style="font-size:10px;padding:1px 6px;">🔔 TG</span>` : ""}
              ${stBadge}
            </div>
            <div style="display:flex;align-items:center;gap:5px;flex-shrink:0;">
              <span class="meta mono" style="font-size:10px;">${lastRun}</span>
              <button type="button" class="btn ai-sched-run" data-id="${esc(s.id)}" style="font-size:10px;padding:2px 8px;" ${s.last_status === "running" ? "disabled" : ""}>▶ Run Now</button>
              <button type="button" class="btn ghost ai-sched-del" data-id="${esc(s.id)}" title="Delete scheduled trigger" style="font-size:10px;padding:2px 6px;color:#f85149;">🗑</button>
            </div>
          </div>
          <div class="meta" style="font-size:11px;margin-top:4px;">${esc(s.prompt)}</div>
          ${outSnippet}
        </div>
      `;
      }).join("");

      listEl.querySelectorAll(".ai-sched-toggle").forEach(cb => {
        cb.addEventListener("change", async (e) => {
          try {
            await api(`/api/ai/schedules/${encodeURIComponent(e.target.dataset.id)}`, {
              method: "PATCH",
              body: JSON.stringify({ enabled: e.target.checked }),
            });
            await loadAISchedules();
          } catch (err) {
            toast("Toggle Schedule Failed", err.message, "err");
          }
        });
      });

      listEl.querySelectorAll(".ai-sched-run").forEach(btn => {
        btn.addEventListener("click", async () => {
          btn.disabled = true;
          btn.textContent = "⏳ Running…";
          try {
            await api(`/api/ai/schedules/${encodeURIComponent(btn.dataset.id)}/run`, { method: "POST" });
            toast("Schedule Triggered ⏰", "AI Agent is running in the background. Click ⟳ Refresh in a few seconds to view output.", "ok", 3500);
            setTimeout(loadAISchedules, 1500);
          } catch (err) {
            toast("Run Failed", err.message, "err");
            await loadAISchedules();
          }
        });
      });

      listEl.querySelectorAll(".ai-sched-del").forEach(btn => {
        btn.addEventListener("click", async () => {
          const id = btn.dataset.id;
          const item = items.find(x => String(x.id) === String(id));
          const name = item?.name || id;
          const cadence = item
            ? (item.mode === "interval"
                ? `Every ${item.interval_minutes || 60}m`
                : (item.mode === "weekdays" ? `Mon–Fri ${item.time_of_day || "08:30"}` : `Daily ${item.time_of_day || "08:30"}`))
            : "";
          const promptPreview = item?.prompt
            ? (item.prompt.length > 140 ? item.prompt.slice(0, 140) + "…" : item.prompt)
            : "";
          const detailLines = [
            `Name: ${name}`,
            cadence ? `Schedule: ${cadence}` : "",
            promptPreview ? `Prompt: ${promptPreview}` : "",
          ].filter(Boolean).join("\n");

          const ok = typeof confirmDialog === "function"
            ? await confirmDialog({
                title: "🗑 Delete Scheduled AI Trigger?",
                icon: "🗑",
                message: `Are you sure you want to delete "${name}"?`,
                detail: detailLines,
                hint: "💡 This removes the recurring trigger immediately. You can recreate it anytime below.",
                confirmText: "🗑 Delete Trigger",
                cancelText: "Cancel",
              })
            : window.confirm(`Delete scheduled AI trigger "${name}"?`);
          if (!ok) return;

          btn.disabled = true;
          try {
            await api(`/api/ai/schedules/${encodeURIComponent(id)}`, { method: "DELETE" });
            toast("Schedule Deleted", `Removed "${name}".`, "ok", 2200);
            await loadAISchedules();
          } catch (err) {
            btn.disabled = false;
            toast("Delete Failed", err.message, "err");
          }
        });
      });
    } catch (err) {
      if (listEl) listEl.innerHTML = `<div class="meta" style="color:#f85149;">Failed to load schedules: ${esc(err.message)}</div>`;
    }
  }

  async function addAISchedule() {
    const name = ($("#ai-sched-name")?.value || "").trim();
    const mode = $("#ai-sched-mode")?.value || "weekdays";
    const timeOfDay = ($("#ai-sched-time")?.value || "08:30").trim();
    const intervalMinutes = parseInt($("#ai-sched-interval")?.value || "60", 10);
    const prompt = ($("#ai-sched-prompt")?.value || "").trim();
    const notifyTelegram = Boolean($("#ai-sched-telegram")?.checked);
    const st = $("#ai-sched-form-status");
    if (!name || !prompt) {
      if (st) { st.textContent = "⚠️ Nhập Name & Prompt trước."; st.style.color = "#f85149"; }
      toast("Missing Fields", "Please enter both a schedule name and a prompt.", "err");
      return;
    }
    const btn = $("#btn-ai-sched-add");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving…"; }
    if (st) { st.textContent = "⏳ Saving…"; st.style.color = ""; }
    try {
      await api("/api/ai/schedules", {
        method: "POST",
        body: JSON.stringify({
          name,
          mode,
          time_of_day: timeOfDay,
          interval_minutes: intervalMinutes,
          prompt,
          notify_telegram: notifyTelegram,
          enabled: true,
        }),
      });
      if ($("#ai-sched-name")) $("#ai-sched-name").value = "";
      if ($("#ai-sched-prompt")) $("#ai-sched-prompt").value = "";
      if (st) { st.textContent = `✅ Đã thêm "${name}"`; st.style.color = "#3fb950"; }
      toast("Schedule Added ⏰", `"${name}" is now active.`, "ok", 3000);
      await loadAISchedules();
    } catch (err) {
      const msg = String(err.message || err);
      const hint = msg.includes("404") ? " (Hãy restart lại 'telua web' để nạp API /api/ai/schedules)" : "";
      if (st) { st.textContent = `❌ ${msg}${hint}`; st.style.color = "#f85149"; }
      toast("Add Schedule Failed", msg + hint, "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "➕ Add Schedule"; }
    }
  }

