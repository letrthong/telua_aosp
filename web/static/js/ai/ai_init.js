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
/* AI Agent Tab Initializer — initAI() entry point and DOM event wiring across AI sub-modules */
"use strict";

async function initAI() {
    if (typeof aiRefreshDocsPathFromServer === "function") aiRefreshDocsPathFromServer();
    if (_aiInitialized) return;
    _aiInitialized = true;

    // Wire Provider Config modal triggers FIRST so the Config button always works
    // even if downstream cache restore or status fetches fail.
    $("#btn-ai-config")?.addEventListener("click", () => {
      if (typeof openAIConfigModal === "function") openAIConfigModal("provider");
    });
    $("#btn-ai-popout-window")?.addEventListener("click", () => {
      const win = window.open("/?tab=ai&popout=ai", "telua_ai_agent_window", "width=980,height=920");
      if (!win) {
        toast("Popup bị chặn", "Hãy cho phép popup cho Tel Web để mở cửa sổ AI Agent riêng.", "warn", 3500);
      } else {
        try { win.focus(); } catch { /* ignore */ }
      }
    });
    $("#ai-docs-path-chip")?.addEventListener("click", () => {
      if (typeof switchTab === "function") switchTab("docs");
      setTimeout(() => $("#btn-docs-change-dir")?.click(), 80);
    });
    $("#ai-header-token-badge")?.addEventListener("click", () => {
      if (typeof openAIConfigModal === "function") openAIConfigModal("usage");
    });
    $("#btn-ai-cfg-cancel")?.addEventListener("click", () => $("#modal-ai-config")?.classList.add("hidden"));

    // Restore cached chat conversation & unsent prompt draft across page refresh / tab reopen
    restoreAIChatCache();
    const aiInputEl = $("#ai-input");
    if (aiInputEl) {
      try {
        const savedDraft = localStorage.getItem(AI_INPUT_DRAFT_KEY);
        if (savedDraft && !aiInputEl.value) aiInputEl.value = savedDraft;
      } catch { /* ignore */ }
      aiInputEl.addEventListener("input", () => {
        try {
          if (aiInputEl.value) localStorage.setItem(AI_INPUT_DRAFT_KEY, aiInputEl.value);
          else localStorage.removeItem(AI_INPUT_DRAFT_KEY);
        } catch { /* ignore */ }
      });
    }

    $("#ai-chat-project")?.addEventListener("change", (e) => {
      try { localStorage.setItem(AI_CHAT_PROJECT_KEY, e.target.value || ""); } catch { /* ignore */ }
      renderAIChatContextSelects();
    });
    $("#ai-chat-version")?.addEventListener("change", (e) => {
      try { localStorage.setItem(AI_CHAT_VERSION_KEY, e.target.value || ""); } catch { /* ignore */ }
    });
    // Populate Chat Project / AOSP Version selectors + default Target Path gradually in background
    // so initial UI paint is 100% instant and never contends with HTTP/1.1 connection slots.
    renderAIChatContextSelects();
    setTimeout(() => {
      api("/api/ai/mcp/config?lite=1").then((cfgRes) => {
        if (cfgRes) {
          _aiProjects = Array.isArray(cfgRes.projects)
            ? cfgRes.projects
            : (Array.isArray(cfgRes.config?.projects) ? cfgRes.config.projects : []);
          _aiAospVersions = Array.isArray(cfgRes.aosp_versions)
            ? cfgRes.aosp_versions
            : (Array.isArray(cfgRes.config?.aosp_versions) ? cfgRes.config.aosp_versions : []);
          if (Array.isArray(cfgRes.sources)) {
            _aiMcpSources = cfgRes.sources;
            _aiMcpSourcesLoaded = true;
            _aiMcpSourcesError = "";
          }
        }
        renderAIChatContextSelects();
      }).catch(() => null);
    }, 200);

    setTimeout(() => {
      api("/api/aosp/config").then((aospCfg) => {
        if (aospCfg && aospCfg.ok) {
          const fullAospSrc = (aospCfg.source_dir || "").trim()
            || ((aospCfg.aosp_root_dir || "").trim().replace(/[\\/]+$/, "")
                + "/" + (aospCfg.source_path || "").trim().replace(/^[\\/]+/, ""));
          const targetEl = $("#ai-target-file");
          if (targetEl && fullAospSrc) {
            targetEl.placeholder = fullAospSrc;
            if (!targetEl.value.trim()) {
              targetEl.value = fullAospSrc;
            }
          }
        }
      }).catch(() => null);
    }, 450);

    // Defer cold-start VectorDB shard status load until the UI is fully idle
    const loadChromaDeferred = () => {
      api("/api/ai/chroma/status").then((chromaSt) => {
        if (Array.isArray(chromaSt?.shards)) {
          _aiChromaShards = chromaSt.shards;
          renderAIChatContextSelects();
        }
      }).catch(() => null);
    };
    setTimeout(() => {
      if (typeof requestIdleCallback === "function") {
        requestIdleCallback(loadChromaDeferred, { timeout: 3000 });
      } else {
        loadChromaDeferred();
      }
    }, 2200);

    $("#btn-ai-send")?.addEventListener("click", aiSend);
    $("#ai-input")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        aiSend();
      }
    });
    $("#btn-ai-clear")?.addEventListener("click", () => {
      clearAIChatCache();
      const log = $("#ai-chat-log");
      if (log) log.innerHTML =
        `<div class="ai-msg ai-msg-assistant">✨ New session started. Conversation history cleared — how can I help you with AOSP?</div>`;
    });

    // ---- Target Path (File / Folder) Quick Actions & LocalStorage Cache ----
    const AI_TARGET_PATH_KEY = "telua_web_ai_target_path";
    const targetPathEl = $("#ai-target-file");
    if (targetPathEl) {
      try {
        const cachedPath = localStorage.getItem(AI_TARGET_PATH_KEY);
        if (cachedPath && !targetPathEl.value) targetPathEl.value = cachedPath;
      } catch { /* ignore storage errors */ }
      const persistTargetPath = () => {
        try {
          const val = targetPathEl.value.trim();
          if (val) localStorage.setItem(AI_TARGET_PATH_KEY, val);
          else localStorage.removeItem(AI_TARGET_PATH_KEY);
        } catch { /* ignore storage errors */ }
      };
      targetPathEl.addEventListener("input", persistTargetPath);
      targetPathEl.addEventListener("change", persistTargetPath);
    }

    $("#btn-ai-target-read")?.addEventListener("click", () => {
      const targetInput = $("#ai-target-file");
      const targetPath = (targetInput?.value || "").trim();
      if (!targetPath) {
        toast("Target Path", "Please enter a file or directory path first.", "err");
        targetInput?.focus();
        return;
      }
      const isFolder = !targetPath.includes(".") || targetPath.endsWith("/") || targetPath.endsWith("\\");
      const input = $("#ai-input");
      if (input) {
        input.value = isFolder
          ? `Use list_files to scan directory structure '${targetPath}', inspect key files, and summarize the architecture of this component.`
          : `Read and perform a comprehensive code analysis of file: ${targetPath}`;
        aiSend();
      }
    });

    // ---- Provider config modal (⚙ Config) ----
    document.querySelectorAll("#modal-ai-config .ai-cfg-tab").forEach(btn => {
      btn.addEventListener("click", () => switchAIConfigTab(btn.dataset.aiCfgTab || "provider"));
    });
    document.querySelectorAll("#ai-cfg-pane-mcp .ai-mcp-subtab").forEach(btn => {
      btn.addEventListener("click", () => switchAIMcpSubtab(btn.dataset.aiMcpSubtab || "sources"));
    });
    $("#btn-ai-compact")?.addEventListener("click", () => {
      if (typeof compactAISession === "function") compactAISession();
    });
    $("#ai-cfg-provider-select")?.addEventListener("change", () => {
      renderAIConfigModels();
    });
    $("#ai-cfg-model-select")?.addEventListener("change", () => {
      const provSel = $("#ai-cfg-provider-select");
      const modelSel = $("#ai-cfg-model-select");
      const entry = _aiProviders.find(p => p.name === provSel?.value);
      const models = (entry && entry.models) || [];
      const m = models.find(x => x.id === modelSel?.value);
      const minfo = $("#ai-cfg-model-info");
      if (minfo) minfo.textContent = m ? `url: ${m.url || "—"}${m.url1 ? "  |  fallback: " + m.url1 : ""} · toolCalling: ${m.toolCalling ? "✓" : "✗"}` : "";
      const testSt = $("#ai-cfg-test-status");
      if (testSt) { testSt.textContent = ""; testSt.style.color = ""; }
    });
    $("#btn-ai-save-guardrails")?.addEventListener("click", saveAIGuardrails);
    document.querySelectorAll("#ai-cfg-pane-vectordb .ai-vdb-subtab").forEach(btn => {
      btn.addEventListener("click", () => switchAIVectorDbSubtab(btn.dataset.aiVdbSubtab || "backend"));
    });
    $("#btn-ai-vdb-test")?.addEventListener("click", testAIVectorDbConnection);
    $("#btn-ai-vdb-save")?.addEventListener("click", saveAIVectorDbConfig);
    $("#ai-vdb-radio-chroma")?.addEventListener("change", _syncAIVectorDbUI);
    $("#ai-vdb-radio-weaviate")?.addEventListener("change", _syncAIVectorDbUI);
    $("#ai-emb-radio-minilm")?.addEventListener("change", _syncAIEmbedModelUI);
    $("#ai-emb-radio-bgem3")?.addEventListener("change", _syncAIEmbedModelUI);
    $("#ai-emb-radio-gemini")?.addEventListener("change", _syncAIEmbedModelUI);
    $("#ai-emb-bge-runtime")?.addEventListener("change", _syncAIEmbedModelUI);
    $("#btn-ai-emb-test")?.addEventListener("click", testAIEmbeddingModel);
    $("#btn-ai-emb-save")?.addEventListener("click", saveAIEmbeddingModel);
    $("#ai-rerank-enabled")?.addEventListener("change", _syncAIRerankerUI);
    $("#ai-rerank-mode")?.addEventListener("change", _syncAIRerankerUI);
    $("#btn-ai-rerank-save")?.addEventListener("click", saveAIRerankerConfig);
    $("#btn-ai-rerank-test")?.addEventListener("click", testAIRerankerCompare);
    $("#ai-rerank-test-query")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); testAIRerankerCompare(); }
    });
    $("#btn-ai-vdb-wipe")?.addEventListener("click", wipeAllAIVectorDb);
    $("#btn-ai-cfg-about")?.addEventListener("click", () => {
      $("#ai-cfg-about-box")?.classList.toggle("hidden");
    });
    $("#btn-ai-notify-save")?.addEventListener("click", saveAINotifyConfig);
    $("#btn-ai-notify-test")?.addEventListener("click", testAINotifyTelegram);
    $("#btn-ai-notify-read")?.addEventListener("click", readAINotifyMessages);
    $("#btn-ai-notify-get-chat-id")?.addEventListener("click", fetchAINotifyChatId);
    $("#ai-notify-bot-token")?.addEventListener("input", () => _updateAIGetChatIdBtn());
    $("#btn-ai-notify-subtab-telegram")?.addEventListener("click", () => switchAINotifySubtab("telegram"));
    $("#btn-ai-notify-subtab-teams")?.addEventListener("click", () => switchAINotifySubtab("teams"));
    $("#ai-teams-mode")?.addEventListener("change", _syncAITeamsModeUI);
    $("#btn-ai-teams-save")?.addEventListener("click", saveAITeamsConfig);
    $("#btn-ai-teams-test-webhook")?.addEventListener("click", () => testAITeams("webhook"));
    $("#btn-ai-teams-test-graph")?.addEventListener("click", () => testAITeams("graph"));
    $("#btn-ai-teams-chats")?.addEventListener("click", previewAITeamsChats);
    $("#btn-ai-teams-guide")?.addEventListener("click", () => {
      $("#ai-teams-guide-box")?.classList.toggle("hidden");
    });
    $("#btn-ai-teams-guide-close")?.addEventListener("click", () => {
      $("#ai-teams-guide-box")?.classList.add("hidden");
    });
    $("#btn-ai-email-gmail-save")?.addEventListener("click", saveAIEmailGmailConfig);
    $("#btn-ai-email-gmail-test")?.addEventListener("click", () => testAIEmailGmail(false));
    $("#btn-ai-email-gmail-test-send")?.addEventListener("click", () => testAIEmailGmail(true));
    $("#btn-ai-email-gmail-inbox")?.addEventListener("click", previewAIEmailGmailInbox);
    $("#btn-ai-email-gmail-guide")?.addEventListener("click", () => {
      $("#ai-email-gmail-guide-box")?.classList.toggle("hidden");
    });
    $("#btn-ai-email-gmail-guide-close")?.addEventListener("click", () => {
      $("#ai-email-gmail-guide-box")?.classList.add("hidden");
    });
    $("#btn-ai-email-subtab-gmail")?.addEventListener("click", () => switchAIEmailSubtab("gmail"));
    $("#btn-ai-email-subtab-outlook")?.addEventListener("click", () => switchAIEmailSubtab("outlook"));
    $("#ai-email-active-provider")?.addEventListener("change", async (e) => {
      const prov = e.target.value || "gmail";
      try {
        await api("/api/ai/email", { method: "POST", body: JSON.stringify({ active_provider: prov }) });
        toast("Default Email Provider Updated 📧", `AI Agent will default to: ${prov === "outlook" ? "Corporate Outlook" : "Gmail"}`, "ok", 2500);
      } catch (err) {
        toast("Update Failed", err.message, "err");
      }
    });
    $("#ai-email-outlook-mode")?.addEventListener("change", _syncAIOutlookModeUI);
    $("#btn-ai-email-outlook-save")?.addEventListener("click", saveAIEmailOutlookConfig);
    $("#btn-ai-email-outlook-test")?.addEventListener("click", () => testAIEmailOutlook(false));
    $("#btn-ai-email-outlook-test-draft")?.addEventListener("click", () => testAIEmailOutlook(true));
    $("#btn-ai-email-outlook-inbox")?.addEventListener("click", previewAIEmailOutlookInbox);
    $("#btn-ai-email-outlook-guide")?.addEventListener("click", () => {
      $("#ai-email-outlook-guide-box")?.classList.toggle("hidden");
    });
    $("#btn-ai-email-outlook-guide-close")?.addEventListener("click", () => {
      $("#ai-email-outlook-guide-box")?.classList.add("hidden");
    });
    $("#btn-ai-schedule-refresh")?.addEventListener("click", loadAISchedules);
    $("#btn-ai-schedule-test-tg")?.addEventListener("click", async () => {
      const btn = $("#btn-ai-schedule-test-tg");
      const st = $("#ai-sched-form-status");
      if (btn) { btn.disabled = true; btn.textContent = "⏳ Testing…"; }
      if (st) { st.textContent = "⏳ Sending test Telegram…"; st.style.color = ""; }
      try {
        const res = await api("/api/ai/notify/test", { method: "POST", body: JSON.stringify({}) });
        if (st) { st.textContent = "✅ Telegram OK!"; st.style.color = "#3fb950"; }
        toast("Telegram OK ✅", res.message || "Test message delivered to Telegram.", "ok", 3500);
      } catch (err) {
        if (st) { st.textContent = `❌ Telegram: ${err.message}`; st.style.color = "#f85149"; }
        toast("Telegram Test Failed", err.message, "err");
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = "🧪 Test Notification"; }
      }
    });
    $("#btn-ai-sched-add")?.addEventListener("click", addAISchedule);
    $("#ai-sched-mode")?.addEventListener("change", () => {
      const isInterval = $("#ai-sched-mode")?.value === "interval";
      $("#ai-sched-time")?.classList.toggle("hidden", isInterval);
      $("#ai-sched-interval")?.classList.toggle("hidden", !isInterval);
    });
    $("#btn-ai-sched-preset-morning")?.addEventListener("click", () => {
      if ($("#ai-sched-name")) $("#ai-sched-name").value = "Morning Today Plan";
      if ($("#ai-sched-mode")) { $("#ai-sched-mode").value = "weekdays"; $("#ai-sched-mode").dispatchEvent(new Event("change")); }
      if ($("#ai-sched-time")) $("#ai-sched-time").value = "08:30";
      if ($("#ai-sched-prompt")) $("#ai-sched-prompt").value =
        "Dùng list_tasks(horizon='current') xem các task đang làm và đề xuất kế hoạch Today ngắn gọn (top 3 việc ưu tiên nhất hôm nay).";
      const st = $("#ai-sched-form-status");
      if (st) { st.textContent = "✓ Đã điền mẫu — bấm '➕ Add Schedule' để lưu"; st.style.color = "#58a6ff"; }
      $("#btn-ai-sched-add")?.focus();
    });
    $("#btn-ai-sched-preset-evening")?.addEventListener("click", () => {
      if ($("#ai-sched-name")) $("#ai-sched-name").value = "Evening Progress Summary";
      if ($("#ai-sched-mode")) { $("#ai-sched-mode").value = "weekdays"; $("#ai-sched-mode").dispatchEvent(new Event("change")); }
      if ($("#ai-sched-time")) $("#ai-sched-time").value = "17:30";
      if ($("#ai-sched-prompt")) $("#ai-sched-prompt").value =
        "Dùng list_tasks(horizon='current') tổng hợp tiến độ hôm nay: việc đã xong, việc còn dở %, blocker (nếu có) và gợi ý cho ngày mai.";
      const st = $("#ai-sched-form-status");
      if (st) { st.textContent = "✓ Đã điền mẫu — bấm '➕ Add Schedule' để lưu"; st.style.color = "#58a6ff"; }
      $("#btn-ai-sched-add")?.focus();
    });
    $("#btn-ai-model-save")?.addEventListener("click", saveAIModel);
    $("#btn-ai-model-test")?.addEventListener("click", testAIConnection);
    $("#ai-cfg-show-model-badge")?.addEventListener("change", saveAIHeaderDisplayPrefs);
    $("#ai-cfg-show-token-badge")?.addEventListener("change", saveAIHeaderDisplayPrefs);
    $("#btn-ai-json-toggle")?.addEventListener("click", () => {
      const wrap = $("#ai-cfg-json-wrap");
      const icon = $("#ai-cfg-json-toggle-icon");
      const btn = $("#btn-ai-json-toggle");
      if (!wrap) return;
      const isHidden = wrap.classList.toggle("hidden");
      if (icon) icon.textContent = isHidden ? "▶" : "▼";
      if (btn) btn.setAttribute("aria-expanded", String(!isHidden));
    });
    $("#btn-ai-key-save")?.addEventListener("click", saveAIKey);
    $("#btn-ai-cfg-save")?.addEventListener("click", saveAIConfigJson);
    $("#btn-ai-mcp-sync")?.addEventListener("click", async () => {
      const btn = $("#btn-ai-mcp-sync");
      if (btn) {
        btn.disabled = true;
        btn.textContent = "⏳ Syncing...";
      }
      try {
        // Returns immediately; the sync runs in a background thread on the server.
        const res = await api("/api/ai/mcp/sync", { method: "POST", body: JSON.stringify({ incremental: true }) });
        if (res && res.ok) {
          if (res.already_running) toast("Sync Running", "A sync is already in progress — showing its progress.", "ok", 3000);
          renderAIMcpSyncProgress(res.progress);
          startAIMcpSyncPolling();
        } else {
          toast("Sync Error", res.error || "Failed to start sync", "err");
          setAIMcpSyncButtons(false);
        }
      } catch (err) {
        toast("Sync Error", err.message, "err");
        setAIMcpSyncButtons(false);
      }
    });
    $("#btn-ai-mcp-sync-cancel")?.addEventListener("click", async () => {
      const ok = typeof confirmDialog === "function"
        ? await confirmDialog({
            title: "⏹ Stop ChromaDB Vector Sync?",
            icon: "⏹",
            message:
              "Stop the currently running ChromaDB sync?\n\n" +
              "• All batches already written to VectorDB and their file hashes are safely kept.\n" +
              "• The next sync will resume incrementally from where it stopped.",
            confirmText: "⏹ Stop Sync",
            cancelText: "Keep Syncing",
            danger: true,
          })
        : confirm("Stop the running ChromaDB sync? Already indexed batches are kept and the next sync resumes incrementally.");
      if (!ok) return;
      try {
        const res = await api("/api/ai/mcp/sync/cancel", { method: "POST" });
        if (res.ok) {
          toast("Cancelling Sync ⏹", "Finishing current batch cleanly before stopping…", "info", 3200);
        } else {
          toast("Cancel", res.error || "No sync running", "err");
        }
      } catch (err) {
        toast("Cancel Error", err.message, "err");
      }
    });
    $("#btn-ai-mcp-refresh-sources")?.addEventListener("click", async () => {
      const btn = $("#btn-ai-mcp-refresh-sources");
      if (btn) { btn.disabled = true; btn.textContent = "⏳…"; }
      try {
        await loadAIMcpStatus();
        if (_aiMcpSourcesLoaded) {
          toast("Sources Refreshed ⟳", `Loaded ${_aiMcpSources.length} configured knowledge source(s) from backend.`, "ok", 2200);
        }
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = "⟳ Refresh"; }
      }
    });

    // Export knowledge bundle as a downloadable .zip
    // (knowledge sources + AI provider config + MCP sync state)
    $("#btn-ai-mcp-prune-db")?.addEventListener("click", () => {
      if (typeof pruneUnusedAIMcpDb === "function") pruneUnusedAIMcpDb();
    });
    $("#btn-ai-mcp-export-bundle")?.addEventListener("click", () => {
      const a = document.createElement("a");
      a.href = "/api/ai/mcp/bundle/export";
      a.download = "telua_knowledge_bundle.zip";
      document.body.appendChild(a);
      a.click();
      a.remove();
      toast("Exporting Bundle ⬇", "Downloading knowledge_sources + ai_providers + state as one ZIP.", "ok", 3500);
    });

    // Import knowledge bundle from an uploaded .zip (or .json) — merge by id/name
    $("#btn-ai-mcp-import-bundle")?.addEventListener("click", () => $("#ai-mcp-import-bundle-file")?.click());
    $("#ai-mcp-import-bundle-file")?.addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      e.target.value = "";
      if (!f) return;
      const lname = f.name.toLowerCase();
      if (!lname.endsWith(".zip") && !lname.endsWith(".json")) {
        toast("Wrong file type ❌", `Expected a .zip bundle or .json file, got "${f.name}".`, "danger", 5000);
        return;
      }
      const fd = new FormData();
      fd.append("file", f);
      try {
        const res = await fetch("/api/ai/mcp/bundle/import", { method: "POST", body: fd });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) throw new Error(data.error || data.description || "Import failed");
        const bits = [];
        if (data.imported_sources) bits.push(`${data.imported_sources} source(s)`);
        if (data.imported_providers) bits.push(`${data.imported_providers} provider(s)`);
        if (data.state_restored) bits.push("sync state");
        toast("Bundle Imported ⬆", `Merged: ${bits.join(", ") || "nothing new"}.`, "ok", 4500);
        await loadAIMcpStatus();
        // Refresh the model badge (provider config may have changed)
        try {
          const st = await api("/api/ai/status");
          const badge = $("#ai-model-badge");
          if (badge && st.model) badge.textContent = `model: ${st.model}`;
        } catch { /* ignore */ }
      } catch (err) {
        toast("Import Failed ❌", String(err.message || err), "danger", 6500);
      }
    });

    $("#btn-ai-mcp-gh-save")?.addEventListener("click", saveAIMcpGithubToken);
    $("#btn-ai-mcp-gh-test")?.addEventListener("click", testAIMcpGithubToken);
    $("#btn-ai-mcp-gh-guide")?.addEventListener("click", () => {
      $("#ai-mcp-gh-guide-box")?.classList.toggle("hidden");
    });
    $("#btn-ai-mcp-gh-guide-close")?.addEventListener("click", () => {
      $("#ai-mcp-gh-guide-box")?.classList.add("hidden");
    });
    $("#btn-ai-mcp-gerrit-save")?.addEventListener("click", saveAIMcpGerritConfig);
    $("#btn-ai-mcp-gerrit-test")?.addEventListener("click", testAIMcpGerrit);
    $("#btn-ai-mcp-gerrit-changes")?.addEventListener("click", previewAIMcpGerritChanges);
    $("#btn-ai-mcp-gerrit-guide")?.addEventListener("click", () => {
      $("#ai-mcp-gerrit-guide-box")?.classList.toggle("hidden");
    });
    $("#btn-ai-mcp-gerrit-guide-close")?.addEventListener("click", () => {
      $("#ai-mcp-gerrit-guide-box")?.classList.add("hidden");
    });
    $("#btn-ai-mcp-confluence-save")?.addEventListener("click", () => saveAIMcpConfluenceConfig(false));
    $("#btn-ai-mcp-confluence-pf-add")?.addEventListener("click", addAIMcpConfluenceProjectFilter);
    $("#btn-ai-mcp-confluence-test")?.addEventListener("click", testAIMcpConfluence);
    $("#btn-ai-mcp-confluence-sync")?.addEventListener("click", syncAIMcpConfluenceCache);
    $("#btn-ai-mcp-confluence-clear")?.addEventListener("click", clearAIMcpConfluenceCache);
    $("#ai-mcp-rtc-auth-mode")?.addEventListener("change", _syncAIRtcAuthModeUI);
    if (typeof _initRtcOnlyMyItemsCache === "function") _initRtcOnlyMyItemsCache();
    $("#btn-ai-mcp-rtc-save")?.addEventListener("click", saveAIMcpRtcConfig);
    $("#btn-ai-mcp-rtc-test")?.addEventListener("click", testAIMcpRtcConnection);
    $("#btn-ai-mcp-rtc-preview")?.addEventListener("click", previewAIMcpRtcWorkItems);
    $("#btn-ai-mcp-rtc-sync-tasks")?.addEventListener("click", syncAIMcpRtcToTasks);
    $("#btn-ai-mcp-rtc-guide")?.addEventListener("click", () => {
      $("#ai-mcp-rtc-guide-box")?.classList.toggle("hidden");
    });
    $("#btn-ai-mcp-rtc-guide-close")?.addEventListener("click", () => {
      $("#ai-mcp-rtc-guide-box")?.classList.add("hidden");
    });
    $("#btn-ai-mcp-trello-save")?.addEventListener("click", saveAIMcpTrelloConfig);
    $("#btn-ai-mcp-trello-test")?.addEventListener("click", testAIMcpTrelloConnection);
    $("#btn-ai-mcp-trello-preview")?.addEventListener("click", previewAIMcpTrelloCards);
    $("#btn-ai-mcp-trello-sync-tasks")?.addEventListener("click", syncAIMcpTrelloToTasks);
    $("#btn-ai-mcp-trello-guide")?.addEventListener("click", () => {
      $("#ai-mcp-trello-guide-box")?.classList.toggle("hidden");
    });
    $("#btn-ai-mcp-trello-guide-close")?.addEventListener("click", () => {
      $("#ai-mcp-trello-guide-box")?.classList.add("hidden");
    });
    $("#btn-ai-mcp-confluence-search")?.addEventListener("click", searchAIMcpConfluence);
    $("#ai-mcp-confluence-search-q")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") searchAIMcpConfluence();
    });
    $("#btn-ai-mcp-confluence-guide")?.addEventListener("click", () => {
      $("#ai-mcp-confluence-guide-box")?.classList.toggle("hidden");
    });
    $("#btn-ai-mcp-confluence-guide-close")?.addEventListener("click", () => {
      $("#ai-mcp-confluence-guide-box")?.classList.add("hidden");
    });

    $("#ai-mcp-new-type")?.addEventListener("change", _syncAIMcpNewSourceTypeUI);
    _syncAIMcpNewSourceTypeUI();

    const _closeAddSourceModal = () => {
      $("#modal-ai-mcp-add-source")?.classList.add("hidden");
    };
    $("#btn-ai-mcp-open-add-modal")?.addEventListener("click", () => {
      const m = $("#modal-ai-mcp-add-source");
      if (!m) return;
      _syncAIMcpNewSourceTypeUI();
      m.classList.remove("hidden");
      $("#ai-mcp-new-name")?.focus();
    });
    $("#btn-ai-mcp-add-modal-close")?.addEventListener("click", _closeAddSourceModal);
    $("#btn-ai-mcp-add-modal-cancel")?.addEventListener("click", _closeAddSourceModal);
    $("#modal-ai-mcp-add-source")?.addEventListener("click", (ev) => {
      if (ev.target && ev.target.id === "modal-ai-mcp-add-source") _closeAddSourceModal();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && !$("#modal-ai-mcp-add-source")?.classList.contains("hidden")) {
        _closeAddSourceModal();
      }
    });

    $("#btn-ai-mcp-split-aosp")?.addEventListener("click", () => {
      if (typeof openAISplitAospModal === "function") openAISplitAospModal();
    });
    $("#btn-ai-split-aosp-close")?.addEventListener("click", () => $("#modal-ai-split-aosp")?.classList.add("hidden"));
    $("#btn-ai-split-aosp-cancel")?.addEventListener("click", () => $("#modal-ai-split-aosp")?.classList.add("hidden"));
    $("#ai-split-aosp-isolate")?.addEventListener("change", () => {
      if (typeof _renderAISplitAospList === "function") _renderAISplitAospList();
    });
    $("#ai-split-aosp-max-mb")?.addEventListener("change", () => {
      if (typeof openAISplitAospModal === "function") openAISplitAospModal(true);
    });
    $("#btn-ai-split-sel-rec")?.addEventListener("click", () => {
      if (_aiSplitAospScan?.subfolders) {
        _aiSplitAospScan.subfolders.forEach(c => { c._checked = Boolean(c.recommended && !c.already_added); });
        _renderAISplitAospList();
      }
    });
    $("#btn-ai-split-sel-all")?.addEventListener("click", () => {
      if (_aiSplitAospScan?.subfolders) {
        _aiSplitAospScan.subfolders.forEach(c => { c._checked = !c.already_added; });
        _renderAISplitAospList();
      }
    });
    $("#btn-ai-split-sel-none")?.addEventListener("click", () => {
      if (_aiSplitAospScan?.subfolders) {
        _aiSplitAospScan.subfolders.forEach(c => { c._checked = false; });
        _renderAISplitAospList();
      }
    });
    $("#btn-ai-split-aosp-submit")?.addEventListener("click", () => {
      if (typeof submitAISplitAospSelected === "function") submitAISplitAospSelected();
    });
    $("#btn-ai-mcp-add-source")?.addEventListener("click", async () => {
      const addBtn = $("#btn-ai-mcp-add-source");
      const typeSel = $("#ai-mcp-new-type");
      const nameInput = $("#ai-mcp-new-name");
      const pathInput = $("#ai-mcp-new-path");
      const urlInput = $("#ai-mcp-new-url");
      const visInput = $("#ai-mcp-new-visibility");
      const projInput = $("#ai-mcp-new-project");
      const verInput = $("#ai-mcp-new-version");
      const sourceType = typeSel?.value || "folder";
      const url = sourceType === "git" ? (urlInput?.value.trim() || "") : "";
      let path = pathInput?.value.trim() || "";

      if (sourceType === "git") {
        if (!url) {
          toast("Missing Git URL", "Please enter a Git repository URL (GitHub / Gerrit).", "err");
          urlInput?.focus();
          return;
        }
        const repoSlug = url.replace(/\/+$/, "").split("/").pop().replace(/\.git$/i, "").replace(/[^a-zA-Z0-9._-]/g, "_") || "git_repo";
        path = `repos/${repoSlug}`;
      } else if (!path) {
        toast("Missing Path", "Please enter a local directory path.", "err");
        pathInput?.focus();
        return;
      }

      const name = (nameInput?.value.trim()) || path.split("/").pop().split("\\").pop() || "Custom Source";
      const cleanId = path.replace(/[\\/]/g, "_").toLowerCase().replace(/[^a-z0-9_]/g, "");
      const visibility = visInput?.value || "private";
      const isPrivate = (visibility === "private");
      let project = (projInput?.value || "").trim();
      if (!project || project === "__manage__") {
        const firstEnabled = _aiProjects.find(p => p.enabled !== false);
        project = firstEnabled ? firstEnabled.id : "aosp_aaos";
      }
      let aospVer = verInput?.value || "";
      if (aospVer === "auto" || aospVer === "__manage__" || aospVer === "custom") aospVer = "";

      if (!_aiMcpSourcesLoaded) {
        toast("Sources Not Loaded", "Please click Refresh to load sources from backend first.", "err");
        return;
      }

      const branchInput = $("#ai-mcp-new-branch");
      const branch = (branchInput?.value || "").trim();

      const newSrc = {
        id: cleanId,
        name: name,
        local_path: path,
        repo_url: url,
        branch: branch,
        project: project,
        aosp_version: aospVer,
        enabled: true,
        visibility: visibility,
        is_private: isPrivate,
      };

      if (addBtn) {
        addBtn.disabled = true;
        addBtn.textContent = "⏳ Adding...";
      }
      try {
        await api("/api/ai/mcp/sources", {
          method: "POST",
          body: JSON.stringify(newSrc),
        });
        if (nameInput) nameInput.value = "";
        if (pathInput) pathInput.value = "";
        if (urlInput) urlInput.value = "";
        if (branchInput) branchInput.value = "";
        _closeAddSourceModal();
        toast(
          `Added ${isPrivate ? '🔒 Private' : '🌐 Public'} source 💾`,
          `"${name}" saved on backend (${isPrivate ? 'config/overlay/ai_agent' : 'config/ai_agent'}).`,
          "ok",
          3500
        );
        await loadAIMcpStatus();
      } catch (err) {
        toast("Add Source Error", err.message, "err");
      } finally {
        if (addBtn) {
          addBtn.disabled = false;
          addBtn.textContent = "➕ Add Source";
        }
      }
    });

    // ---- Projects Manager Dialog (editable & disable-only, no delete) ----
    $("#btn-ai-manage-projects")?.addEventListener("click", openAIProjectsModal);
    $("#ai-mcp-new-project")?.addEventListener("change", (e) => {
      if (e.target.value === "__manage__") {
        const firstEnabled = _aiProjects.find(p => p.enabled !== false);
        e.target.value = firstEnabled ? firstEnabled.id : "";
        openAIProjectsModal();
      }
    });
    $("#btn-ai-project-close")?.addEventListener("click", () => {
      $("#modal-ai-projects")?.classList.add("hidden");
      renderAIProjectsSelect();
    });
    $("#btn-ai-project-add")?.addEventListener("click", () => {
      const idInput = $("#ai-project-new-id");
      const nameInput = $("#ai-project-new-name");
      const docsInput = $("#ai-project-new-docs");
      const id = (idInput?.value || "").trim().toLowerCase().replace(/[^a-z0-9_\-]/g, "_").replace(/^_+|_+$/g, "");
      if (!id) {
        toast("Invalid ID", "Please enter a valid project ID (alphanumeric, e.g. car_ivi).", "err");
        idInput?.focus();
        return;
      }
      if (_aiProjects.some(p => p.id === id)) {
        toast("Duplicate ID", `Project ID "${id}" already exists.`, "err");
        idInput?.focus();
        return;
      }
      const name = (nameInput?.value || "").trim() || id;
      const docsPath = (docsInput?.value || "").trim();
      _aiProjects.push({ id, name, enabled: true, docs_path: docsPath });
      if (idInput) idInput.value = "";
      if (nameInput) nameInput.value = "";
      if (docsInput) docsInput.value = "";
      renderAIProjectsList();
      renderAIProjectsSelect(id);
      toast("Project Added 📁", `Added "${name}" (${id}). Click "Save Projects" to persist.`, "ok", 3000);
    });
    $("#btn-ai-project-save")?.addEventListener("click", async () => {
      const btn = $("#btn-ai-project-save");
      if (btn) {
        btn.disabled = true;
        btn.textContent = "⏳ Saving...";
      }
      try {
        const res = await api("/api/ai/mcp/config", {
          method: "POST",
          body: JSON.stringify({ projects: _aiProjects }),
        });
        if (res?.config?.projects) _aiProjects = res.config.projects;
        toast("Projects Saved 💾", "Project list updated successfully.", "ok", 3500);
        $("#modal-ai-projects")?.classList.add("hidden");
        renderAIProjectsSelect();
      } catch (err) {
        toast("Save Projects Error", err.message, "err");
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = "💾 Save Projects";
        }
      }
    });

    // ---- AOSP Versions Manager Dialog ----
    $("#btn-ai-manage-versions")?.addEventListener("click", openAospVersionsModal);
    $("#ai-mcp-new-version")?.addEventListener("change", (e) => {
      if (e.target.value === "__manage__") {
        e.target.value = "auto";
        openAospVersionsModal();
      }
    });
    $("#btn-ai-version-close")?.addEventListener("click", () => {
      $("#modal-aosp-versions")?.classList.add("hidden");
      renderAIAospVersionsSelect();
    });
    $("#btn-ai-version-add")?.addEventListener("click", () => {
      const idInput = $("#ai-version-new-id");
      const nameInput = $("#ai-version-new-name");
      const id = (idInput?.value || "").trim().toLowerCase().replace(/[^a-z0-9_\-]/g, "_");
      if (!id) {
        toast("Invalid ID", "Please enter a valid version ID (alphanumeric, e.g. a14_qssi).", "err");
        idInput?.focus();
        return;
      }
      if (_aiAospVersions.some(v => v.id === id)) {
        toast("Duplicate ID", `AOSP version ID "${id}" already exists.`, "err");
        idInput?.focus();
        return;
      }
      const name = (nameInput?.value || "").trim() || id;

      _aiAospVersions.push({
        id: id,
        name: name,
        is_custom: true,
        is_auto: false,
      });

      if (idInput) idInput.value = "";
      if (nameInput) nameInput.value = "";

      renderAIAospVersionsList();
      renderAIAospVersionsSelect(id);
      toast("Version Added 🏷️", `Added "${name}" (${id}). Click "Save Versions" to persist.`, "ok", 3000);
    });

    $("#btn-ai-version-save")?.addEventListener("click", async () => {
      const btn = $("#btn-ai-version-save");
      if (btn) {
        btn.disabled = true;
        btn.textContent = "⏳ Saving...";
      }
      try {
        await api("/api/ai/mcp/config", {
          method: "POST",
          body: JSON.stringify({ aosp_versions: _aiAospVersions }),
        });
        toast("Versions Saved 💾", "AOSP target versions updated successfully.", "ok", 3500);
        $("#modal-aosp-versions")?.classList.add("hidden");
        renderAIAospVersionsSelect();
      } catch (err) {
        toast("Save Versions Error", err.message, "err");
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = "💾 Save Versions";
        }
      }
    });

    $("#btn-ai-mcp-save-schedule")?.addEventListener("click", async () => {
      const sel = $("#ai-mcp-schedule-select");
      if (!sel) return;
      const val = sel.value;
      let payload = {};
      if (val === "manual") {
        payload = { auto_sync_enabled: false, startup_delay_hours: 0 };
      } else if (val === "delay1_every3") {
        payload = { auto_sync_enabled: true, sync_on_startup: true, startup_delay_hours: 1, sync_interval_hours: 3 };
      } else if (val === "startup_only") {
        payload = { auto_sync_enabled: true, sync_on_startup: true, startup_delay_hours: 0, sync_interval_hours: 0 };
      } else {
        payload = { auto_sync_enabled: true, sync_on_startup: true, startup_delay_hours: 0, sync_interval_hours: parseFloat(val) || 3 };
      }
      const ramLimRaw = $("#ai-mcp-ram-limit-select")?.value;
      if (ramLimRaw !== undefined && ramLimRaw !== "") {
        payload.sync_max_ram_gb = parseInt(ramLimRaw, 10);
      }
      const autoSplitRaw = $("#ai-mcp-auto-split-select")?.value;
      if (autoSplitRaw !== undefined && autoSplitRaw !== "") {
        payload.sync_auto_split_mb = parseInt(autoSplitRaw, 10);
      }
      try {
        await api("/api/ai/mcp/config", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        const capLbl = payload.sync_max_ram_gb === 0 ? "Unlimited" : `${payload.sync_max_ram_gb ?? 64} GB`;
        const splitLbl = payload.sync_auto_split_mb === 0 ? "Off" : `${payload.sync_auto_split_mb ?? 30} MB`;
        toast("Sync Config Saved ⏱", `Saved schedule, RAM limit (${capLbl}) & Auto-Split (> ${splitLbl}).`, "ok", 3500);
        await loadAIMcpStatus();
      } catch (err) {
        toast("Save Sync Config Error", err.message, "err");
      }
    });
    $("#btn-ai-load-template")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/ai/template");
        if (res && Array.isArray(res.template) && res.template.length > 0) {
          _aiProviders = res.template;
          const jsonArea = $("#ai-cfg-json");
          if (jsonArea) jsonArea.value = JSON.stringify(_aiProviders, null, 2);
          const provSel = $("#ai-cfg-provider-select");
          if (provSel) {
            provSel.innerHTML = _aiProviders.map(p =>
              `<option value="${esc(p.name)}">${esc(p.name)}</option>`
            ).join("");
            renderAIConfigModels();
          }
          // Auto-expand Raw JSON so the loaded template is immediately visible
          const wrap = $("#ai-cfg-json-wrap");
          const icon = $("#ai-cfg-json-toggle-icon");
          const tbtn = $("#btn-ai-json-toggle");
          if (wrap && wrap.classList.contains("hidden")) {
            wrap.classList.remove("hidden");
            if (icon) icon.textContent = "▼";
            if (tbtn) tbtn.setAttribute("aria-expanded", "true");
          }
          toast("Template Loaded 📋", "Configuration template loaded from server. Click '💾 Save JSON' to apply.", "ok", 4000);
        } else {
          toast("Load Template", "No configuration template found on server.", "err");
        }
      } catch (err) {
        toast("Load Template Error", err.message, "err");
      }
    });

    // Apply cached header display privacy prefs immediately (zero flicker)
    if (typeof applyAIHeaderDisplayPrefs === "function") {
      applyAIHeaderDisplayPrefs();
    }

    // Load provider/model status
    try {
      const st = await api("/api/ai/status");
      if (typeof applyAIHeaderDisplayPrefs === "function" && (st.show_model_badge !== undefined || st.show_token_badge !== undefined)) {
        applyAIHeaderDisplayPrefs({
          showModelBadge: st.show_model_badge !== false,
          showTokenBadge: st.show_token_badge !== false,
        });
      }
      const badge = $("#ai-model-badge");
      if (badge) {
        badge.textContent = `model: ${st.model}`;
        badge.title = `provider: ${st.provider} · api key: ${st.has_api_key ? "✓ set" : "✗ missing"} · sdk: ${st.sdk_installed}`;
      }
      if (typeof updateAIContextMeter === "function") {
        updateAIContextMeter(null, st.context_window || null);
      }
      const isBuiltin = st.sdk_installed === "builtin"; // chat-completions via urllib, no SDK needed
      if (isBuiltin) {
        if (!st.has_api_key) {
          aiAppendMsg("assistant",
            `ℹ️ Local endpoint has no API key set — if gateway requires auth, open <b>⚙ Config</b> to enter key.`, false);
        }
      } else if (!st.has_api_key || st.sdk_installed === "missing") {
        aiAppendMsg("assistant",
          `⚠️ <b>Not ready:</b> ` +
          (st.sdk_installed === "missing"
            ? `missing SDK (<code>pip install ${st.provider === "openai" ? "openai" : "anthropic"}</code>) — or open <b>⚙ Config</b> to configure a custom endpoint (no SDK needed).`
            : `missing API key (set <code>TELUA_AI_API_KEY</code> or open <b>⚙ Config</b>).`), false);
      }
    } catch { /* status optional */ }

    loadAITokenUsage();
  }

