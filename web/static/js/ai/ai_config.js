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
/* AI Provider Config, Guardrails & Usage — Provider modal, API keys, token guardrails & usage stats */
"use strict";

  /* ---------------- Provider config modal ---------------- */
  let _aiProviders = [];
  let _aiActiveProvider = "";
  let _aiActiveModel = "";

  function switchAIConfigTab(tabName = "provider") {
    const target = typeof tabName === "string" && tabName ? tabName : "provider";
    document.querySelectorAll("#modal-ai-config .ai-cfg-tab").forEach(btn => {
      const active = btn.dataset.aiCfgTab === target;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll("#modal-ai-config .ai-cfg-pane").forEach(pane => {
      pane.classList.toggle("hidden", pane.dataset.aiCfgPane !== target);
    });
  }

  async function openAIConfigModal(initialTab = "provider") {
    const tab = typeof initialTab === "string" ? initialTab : "provider";
    switchAIConfigTab(tab);
    // Show modal immediately with a clear loading state so it never appears blank
    // while async fetches complete or while the server is restarting.
    $("#modal-ai-config")?.classList.remove("hidden");
    const provSel = $("#ai-cfg-provider-select");
    const modelSel = $("#ai-cfg-model-select");
    const provInfo = $("#ai-cfg-provider-info");
    if (!_aiProviders.length) {
      if (provSel) provSel.innerHTML = `<option value="">⏳ Đang tải providers…</option>`;
      if (modelSel) modelSel.innerHTML = `<option value="">⏳ Đang tải models…</option>`;
    }
    if (provInfo) provInfo.textContent = "⏳ Đang đồng bộ cấu hình từ server…";

    const maxAttempts = 3;
    let loaded = false;
    let lastErr = null;
    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      try {
        // Fetch BOTH: status (active selection) and raw config (full JSON with
        // apiKey fields — the status endpoint strips keys for display).
        const [st, raw] = await Promise.all([
          api("/api/ai/status"),
          api("/api/ai/config"),
        ]);
        _aiProviders = raw.providers || st.providers || [];
        _aiActiveProvider = st.active_provider || (_aiProviders[0] && _aiProviders[0].name) || "";
        const entry = _aiProviders.find(p => p.name === _aiActiveProvider);
        _aiActiveModel = st.active_model || (entry && entry.models && entry.models[0] && entry.models[0].id) || "";

        if (provSel) {
          provSel.innerHTML = _aiProviders.map(p => {
            const hasK = Boolean(p.has_key || (p.apiKey && String(p.apiKey).trim()));
            return `<option value="${esc(p.name)}" ${p.name === _aiActiveProvider ? "selected" : ""}>${esc(p.name)}${hasK ? " 🔑" : ""}</option>`;
          }).join("") || `<option value="">(no providers configured)</option>`;
        }
        const keyInput = $("#ai-cfg-key-input");
        if (keyInput) keyInput.value = "";
        renderAIConfigModels();

        const jsonArea = $("#ai-cfg-json");
        if (jsonArea) jsonArea.value = JSON.stringify(_aiProviders, null, 2);

        if (typeof updateAIKeyStatus === "function") updateAIKeyStatus(entry);
        loaded = true;
        break;
      } catch (err) {
        lastErr = err;
        if (attempt < maxAttempts) {
          if (provInfo) {
            provInfo.textContent = `⏳ Server đang khởi động lại — tự thử lại (${attempt + 1}/${maxAttempts})…`;
          }
          await new Promise(r => setTimeout(r, attempt * 900));
        }
      }
    }

    if (!loaded && lastErr) {
      if (provSel && !_aiProviders.length) {
        provSel.innerHTML = `<option value="">⚠️ Không kết nối được server</option>`;
      }
      if (provInfo) {
        provInfo.innerHTML =
          `<span style="color:#f85149;">⚠️ Lỗi tải cấu hình (${esc(lastErr.message || "Network error")}).</span> ` +
          `<button type="button" class="btn btn-xs" id="btn-ai-cfg-retry" style="margin-left:6px;padding:1px 8px;">⟳ Thử lại</button>`;
        $("#btn-ai-cfg-retry")?.addEventListener("click", () => openAIConfigModal(tab));
      }
      toast("AI Config", lastErr.message || "Failed to load AI config", "err");
    }
    if (typeof loadAIMcpStatus === "function") loadAIMcpStatus();
    if (typeof loadAIMcpGithubToken === "function") loadAIMcpGithubToken();
    if (typeof loadAIMcpGerritConfig === "function") loadAIMcpGerritConfig();
    if (typeof loadAIMcpRtcConfig === "function") loadAIMcpRtcConfig();
    if (typeof loadAIMcpTrelloConfig === "function") loadAIMcpTrelloConfig();
    if (typeof loadAIVectorDbConfig === "function") loadAIVectorDbConfig();
    if (typeof loadAIGuardrails === "function") loadAIGuardrails();
    if (typeof loadAITokenUsage === "function") loadAITokenUsage();
    if (typeof loadAINotifyConfig === "function") loadAINotifyConfig();
    if (typeof loadAITeamsConfig === "function") loadAITeamsConfig();
    if (typeof loadAIEmailConfig === "function") loadAIEmailConfig();
    if (typeof loadAISchedules === "function") loadAISchedules();
  }


  let _aiVdbWeaviateVerified = false;
  let _aiActiveEmbedModel = "all-MiniLM-L6-v2";
  let _aiActiveGeminiDims = 1536;

  function switchAIVectorDbSubtab(sub = "backend") {
    const target = (sub === "model" || sub === "reranker" || sub === "code_graph") ? sub : "backend";
    document.querySelectorAll("#ai-cfg-pane-vectordb .ai-vdb-subtab").forEach(btn => {
      const active = btn.dataset.aiVdbSubtab === target;
      btn.classList.toggle("active", active);
      btn.classList.toggle("primary", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll("#ai-cfg-pane-vectordb .ai-vdb-subpane").forEach(pane => {
      pane.classList.toggle("hidden", pane.dataset.aiVdbPane !== target);
    });
  }

  function _getSelectedVdbBackend() {
    return $("#ai-vdb-radio-weaviate")?.checked ? "weaviate" : "chroma";
  }

  function _syncAIVectorDbUI() {
    const sel = _getSelectedVdbBackend();
    $("#ai-vdb-col-chroma")?.classList.toggle("vdb-col-active", sel === "chroma");
    $("#ai-vdb-col-weaviate")?.classList.toggle("vdb-col-active", sel === "weaviate");
  }

  function _getSelectedEmbedModel() {
    if ($("#ai-emb-radio-gemini")?.checked) return "gemini-embedding-2";
    if ($("#ai-emb-radio-bgem3")?.checked) return "bge-m3";
    return "all-MiniLM-L6-v2";
  }

  function _syncAIEmbedModelUI() {
    const sel = _getSelectedEmbedModel();
    $("#ai-emb-col-minilm")?.classList.toggle("vdb-col-active", sel === "all-MiniLM-L6-v2");
    $("#ai-emb-col-bgem3")?.classList.toggle("vdb-col-active", sel === "bge-m3");
    $("#ai-emb-col-gemini")?.classList.toggle("vdb-col-active", sel === "gemini-embedding-2");
    const rt = $("#ai-emb-bge-runtime")?.value || "local_onnx";
    const isDocker = rt === "ollama_docker";
    const onnxHint = $("#ai-emb-bge-onnx-hint");
    const dockerBox = $("#ai-emb-bge-docker-box");
    if (onnxHint) onnxHint.style.display = isDocker ? "none" : "";
    if (dockerBox) {
      dockerBox.classList.toggle("hidden", !isDocker);
      dockerBox.style.display = isDocker ? "flex" : "none";
    }
  }

  function _renderAIVectorDbState(v) {
    if (!v) return;
    const isWeaviate = v.backend === "weaviate";
    const badge = $("#ai-vdb-active-badge");
    if (badge) {
      badge.textContent = isWeaviate ? "● Active: Weaviate" : "● Active: ChromaDB";
      badge.className = "chip ok";
    }
    const rChroma = $("#ai-vdb-radio-chroma");
    const rWeav = $("#ai-vdb-radio-weaviate");
    if (rChroma) rChroma.checked = !isWeaviate;
    if (rWeav) rWeav.checked = isWeaviate;

    const cSt = $("#ai-vdb-chroma-status");
    if (cSt && v.chroma) {
      cSt.textContent = v.chroma.available ? `✓ ${v.chroma.message}` : `⚠ ${v.chroma.message}`;
      cSt.style.color = v.chroma.available ? "#3fb950" : "#f85149";
    }
    if (v.chroma) {
      const dirEl = $("#ai-vdb-chroma-dir");
      if (dirEl) dirEl.value = v.chroma.storage_dir || "";
      const dirHint = $("#ai-vdb-chroma-dir-hint");
      if (dirHint) {
        dirHint.textContent = v.chroma.is_custom_dir
          ? `Active shards (custom): ${v.chroma.shards_dir || v.chroma.effective_dir}`
          : "Active shards (default): ai_agent/data/shards/";
      }
    }
    if (v.weaviate) {
      const urlEl = $("#ai-vdb-weaviate-url");
      if (urlEl) urlEl.value = v.weaviate.url || "http://localhost:8080";
      const grpcEl = $("#ai-vdb-weaviate-grpc");
      if (grpcEl) grpcEl.value = String(v.weaviate.grpc_port || 50051);
      const keyEl = $("#ai-vdb-weaviate-key");
      if (keyEl) keyEl.value = "";
      const keySt = $("#ai-vdb-weaviate-key-status");
      if (keySt) {
        keySt.textContent = v.weaviate.has_api_key
          ? `API Key: ✓ Saved (${v.weaviate.api_key_masked || "***"})`
          : "API Key: Not set";
        keySt.style.color = v.weaviate.has_api_key ? "#3fb950" : "";
      }
    }
    if (v.embedding) {
      const e = v.embedding;
      _aiActiveEmbedModel = e.model || "all-MiniLM-L6-v2";
      _aiActiveGeminiDims = parseInt(e.gemini_dims || "1536", 10) || 1536;
      const isBge = _aiActiveEmbedModel === "bge-m3";
      const isGemini = _aiActiveEmbedModel === "gemini-embedding-2";
      const embBadge = $("#ai-vdb-embed-badge");
      if (embBadge) {
        embBadge.textContent = isGemini
          ? `✨ gemini-embedding-2 (${_aiActiveGeminiDims}d)`
          : isBge
            ? "🧬 bge-m3 (1024d)"
            : "🧬 all-MiniLM-L6-v2 (384d)";
        embBadge.className = "chip ok";
      }
      if ($("#ai-emb-radio-minilm")) $("#ai-emb-radio-minilm").checked = (!isBge && !isGemini);
      if ($("#ai-emb-radio-bgem3")) $("#ai-emb-radio-bgem3").checked = isBge;
      if ($("#ai-emb-radio-gemini")) $("#ai-emb-radio-gemini").checked = isGemini;
      if ($("#ai-emb-bge-runtime") && e.bge_runtime) $("#ai-emb-bge-runtime").value = e.bge_runtime;
      if ($("#ai-emb-ollama-url") && e.ollama_url) $("#ai-emb-ollama-url").value = e.ollama_url;
      if ($("#ai-emb-gemini-model-id") && e.gemini_model_id) $("#ai-emb-gemini-model-id").value = e.gemini_model_id;
      if ($("#ai-emb-gemini-dims") && e.gemini_dims) $("#ai-emb-gemini-dims").value = String(e.gemini_dims);
      if ($("#ai-emb-gemini-key")) $("#ai-emb-gemini-key").value = "";

      const gKeySt = $("#ai-emb-gemini-key-status");
      if (gKeySt) {
        gKeySt.textContent = e.has_gemini_api_key
          ? `API Key: ✓ Saved (${e.gemini_api_key_masked || "***"})`
          : "API Key: Not set";
        gKeySt.style.color = e.has_gemini_api_key ? "#3fb950" : "";
      }

      const mSt = $("#ai-emb-minilm-status");
      if (mSt) {
        mSt.textContent = e.minilm_local_installed ? "✓ Local ONNX installed" : "✓ Built-in ChromaDB ONNX";
        mSt.style.color = "#3fb950";
      }
      const bSt = $("#ai-emb-bgem3-status");
      if (bSt) {
        if (e.bge_onnx_installed) {
          bSt.textContent = `✓ Local ONNX ready (${e.bge_onnx_file || "model_quantized.onnx"})`;
          bSt.style.color = "#3fb950";
        } else {
          bSt.textContent = "⚠ Run install_bge_m3.sh or start_bge_m3_docker.sh";
          bSt.style.color = "#d29922";
        }
      }
    }
    if (v.reranker) {
      const rr = v.reranker;
      const enabled = !!rr.enabled;
      const mode = rr.mode || "heuristic";
      const rrBadge = $("#ai-vdb-rerank-badge");
      if (rrBadge) {
        const eff = rr.effective_mode || (enabled ? mode : "off");
        rrBadge.textContent = eff === "off" ? "🎯 Rerank: Off" : `🎯 Rerank: ${eff}`;
        rrBadge.className = eff === "off" ? "chip" : "chip ok";
      }
      if ($("#ai-rerank-enabled")) $("#ai-rerank-enabled").checked = enabled;
      if ($("#ai-rerank-mode")) $("#ai-rerank-mode").value = mode;
      if ($("#ai-rerank-pool")) $("#ai-rerank-pool").value = String(rr.pool_multiplier || 3);
      if ($("#ai-rerank-model")) $("#ai-rerank-model").value = rr.model || "BAAI/bge-reranker-v2-m3";
      const envNote = $("#ai-rerank-env-note");
      if (envNote) {
        if (rr.env_override) {
          envNote.textContent = `ENV TELUA_RERANK=${rr.env_override}`;
          envNote.style.display = "inline-flex";
        } else {
          envNote.style.display = "none";
        }
      }
    }
    _syncAIVectorDbUI();
    _syncAIEmbedModelUI();
    _syncAIRerankerUI();
  }

  function _syncAIRerankerUI() {
    const enabled = !!$("#ai-rerank-enabled")?.checked;
    const mode = $("#ai-rerank-mode")?.value || "heuristic";
    const opts = $("#ai-rerank-options");
    if (opts) opts.style.opacity = enabled ? "1" : "0.5";
    const modeEl = $("#ai-rerank-mode");
    const poolEl = $("#ai-rerank-pool");
    const modelEl = $("#ai-rerank-model");
    if (modeEl) modeEl.disabled = !enabled;
    if (poolEl) poolEl.disabled = !enabled;
    if (modelEl) modelEl.disabled = !enabled;
    const modelWrap = $("#ai-rerank-model-wrap");
    if (modelWrap) modelWrap.style.display = (mode === "cross_encoder") ? "block" : "none";
  }

  async function loadAIVectorDbConfig() {
    try {
      const res = await api("/api/ai/vectordb");
      if (res && res.vectordb) {
        _aiVdbWeaviateVerified = res.vectordb.backend === "weaviate";
        _renderAIVectorDbState(res.vectordb);
        const out = $("#ai-vdb-result");
        if (out) out.textContent = "";
      }
    } catch { /* ignore */ }
  }

  async function testAIVectorDbConnection() {
    const backend = _getSelectedVdbBackend();
    const btn = $("#btn-ai-vdb-test");
    const out = $("#ai-vdb-result");
    const pill = $("#ai-vdb-weaviate-verify-pill");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Verifying…"; }
    if (out) { out.textContent = `Checking ${backend} connection…`; out.style.color = ""; }
    try {
      const res = await api("/api/ai/vectordb/test", {
        method: "POST",
        body: JSON.stringify({
          backend,
          storage_dir: ($("#ai-vdb-chroma-dir")?.value || "").trim(),
          url: ($("#ai-vdb-weaviate-url")?.value || "").trim(),
          api_key: ($("#ai-vdb-weaviate-key")?.value || "").trim(),
        }),
      });
      if (backend === "weaviate") {
        _aiVdbWeaviateVerified = true;
        if (pill) { pill.textContent = "✓ Verified & Reachable"; pill.style.color = "#3fb950"; }
      }
      if (out) { out.textContent = `✅ ${res.message || "OK"}`; out.style.color = "#3fb950"; }
      toast("VectorDB Verified ✅", res.message || "Connected!", "ok", 4000);
    } catch (err) {
      if (backend === "weaviate") {
        _aiVdbWeaviateVerified = false;
        if (pill) { pill.textContent = "✗ Unreachable"; pill.style.color = "#f85149"; }
      }
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("VectorDB Verify Failed ❌", err.message, "err", 6000);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "🔌 Verify Connection"; }
    }
  }

  async function saveAIVectorDbConfig() {
    const backend = _getSelectedVdbBackend();
    const btn = $("#btn-ai-vdb-save");
    const out = $("#ai-vdb-result");
    const pill = $("#ai-vdb-weaviate-verify-pill");
    if (btn) { btn.disabled = true; btn.textContent = backend === "weaviate" ? "⏳ Verifying & Switching…" : "⏳ Saving…"; }
    if (out) { out.textContent = backend === "weaviate" ? "Verifying Weaviate before switching…" : "Switching to ChromaDB…"; out.style.color = ""; }
    try {
      const res = await api("/api/ai/vectordb", {
        method: "POST",
        body: JSON.stringify({
          backend,
          chroma: {
            storage_dir: ($("#ai-vdb-chroma-dir")?.value || "").trim(),
          },
          weaviate: {
            url: ($("#ai-vdb-weaviate-url")?.value || "http://localhost:8080").trim(),
            grpc_port: parseInt($("#ai-vdb-weaviate-grpc")?.value || "50051", 10) || 50051,
            api_key: ($("#ai-vdb-weaviate-key")?.value || "").trim(),
          },
        }),
      });
      if (res && res.vectordb) _renderAIVectorDbState(res.vectordb);
      if (typeof loadAIMcpConfig === "function") loadAIMcpConfig();
      if (backend === "weaviate" && pill) { pill.textContent = "✓ Verified & Active"; pill.style.color = "#3fb950"; }
      if (out) { out.textContent = `✅ ${res.message || "Saved!"}`; out.style.color = "#3fb950"; }
      toast("VectorDB Updated 🗄️", res.message || `Active VectorDB: ${backend}`, "ok", 4000);
    } catch (err) {
      if (backend === "weaviate" && pill) { pill.textContent = "✗ Verification failed (kept ChromaDB)"; pill.style.color = "#f85149"; }
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("Switch VectorDB Blocked ❌", err.message, "err", 6500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "💾 Save & Switch VectorDB"; }
    }
  }

  async function testAIEmbeddingModel() {
    const model = _getSelectedEmbedModel();
    const bgeRuntime = $("#ai-emb-bge-runtime")?.value || "local_onnx";
    const ollamaUrl = ($("#ai-emb-ollama-url")?.value || "http://localhost:11434").trim();
    const geminiApiKey = ($("#ai-emb-gemini-key")?.value || "").trim();
    const geminiModelId = ($("#ai-emb-gemini-model-id")?.value || "gemini-embedding-2").trim();
    const geminiDims = parseInt($("#ai-emb-gemini-dims")?.value || "1536", 10) || 1536;
    const btn = $("#btn-ai-emb-test");
    const out = $("#ai-emb-result");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Testing…"; }
    if (out) { out.textContent = `Testing ${model}…`; out.style.color = ""; }
    try {
      const res = await api("/api/ai/vectordb/embedding/test", {
        method: "POST",
        body: JSON.stringify({
          model,
          bge_runtime: bgeRuntime,
          ollama_url: ollamaUrl,
          gemini_api_key: geminiApiKey,
          gemini_model_id: geminiModelId,
          gemini_dims: geminiDims,
        }),
      });
      if (out) { out.textContent = `✅ ${res.message || "OK"}`; out.style.color = "#3fb950"; }
      toast("Embedding Model OK ✅", res.message || "Verified!", "ok", 4500);
    } catch (err) {
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("Embedding Test Failed ❌", err.message, "err", 6500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "🔌 Test Embedding Model"; }
    }
  }

  async function saveAIEmbeddingModel() {
    const model = _getSelectedEmbedModel();
    const bgeRuntime = $("#ai-emb-bge-runtime")?.value || "local_onnx";
    const ollamaUrl = ($("#ai-emb-ollama-url")?.value || "http://localhost:11434").trim();
    const geminiApiKey = ($("#ai-emb-gemini-key")?.value || "").trim();
    const geminiModelId = ($("#ai-emb-gemini-model-id")?.value || "gemini-embedding-2").trim();
    const geminiDims = parseInt($("#ai-emb-gemini-dims")?.value || "1536", 10) || 1536;
    const isChangingDims = model === "gemini-embedding-2" && _aiActiveEmbedModel === "gemini-embedding-2" && geminiDims !== _aiActiveGeminiDims;
    const isChangingModel = (model !== _aiActiveEmbedModel) || isChangingDims;

    let confirmWipe = false;
    if (isChangingModel) {
      const ok = await confirmDialog({
        title: "Switch Embedding Model & Wipe VectorDB?",
        message: `Switch embedding model from "${_aiActiveEmbedModel}" to "${model}"${model === "gemini-embedding-2" ? ` (${geminiDims}d)` : ""}?`,
        detail: "Vector dimensions or embedding space will change. Existing VectorDB shards are incompatible and MUST be deleted.",
        hint: "⚠️ ALL local VectorDB shards (ai_agent/data/shards/) and incremental hash caches will be permanently deleted. You will need to run '🔄 Sync to ChromaDB' afterward to re-index.",
        confirmText: "Yes, Delete All Data & Switch",
        cancelText: "Cancel",
        icon: "⚠️",
      });
      if (!ok) return;
      confirmWipe = true;
    }

    const btn = $("#btn-ai-emb-save");
    const out = $("#ai-emb-result");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Switching…"; }
    if (out) { out.textContent = isChangingModel ? `Verifying ${model} & wiping old shards…` : "Saving embedding settings…"; out.style.color = ""; }
    try {
      const res = await api("/api/ai/vectordb/embedding", {
        method: "POST",
        body: JSON.stringify({
          model,
          bge_runtime: bgeRuntime,
          ollama_url: ollamaUrl,
          gemini_api_key: geminiApiKey,
          gemini_model_id: geminiModelId,
          gemini_dims: geminiDims,
          confirm_wipe: confirmWipe,
        }),
      });
      if (res?.vectordb) _renderAIVectorDbState(res.vectordb);
      if (out) { out.textContent = `✅ ${res.message || "Saved!"}`; out.style.color = "#3fb950"; }
      toast("Embedding Model Updated 🧬", res.message || `Active: ${model}`, "ok", 5500);
      if (isChangingModel && typeof loadAIMcpStatus === "function") {
        loadAIMcpStatus();
      }
    } catch (err) {
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("Switch Embedding Model Failed ❌", err.message, "err", 6500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "💾 Save & Switch Model"; }
    }
  }

  async function saveAIRerankerConfig() {
    const enabled = !!$("#ai-rerank-enabled")?.checked;
    const mode = $("#ai-rerank-mode")?.value || "heuristic";
    const pool_multiplier = parseInt($("#ai-rerank-pool")?.value || "3", 10) || 3;
    const model = ($("#ai-rerank-model")?.value || "BAAI/bge-reranker-v2-m3").trim();
    const btn = $("#btn-ai-rerank-save");
    const out = $("#ai-rerank-result");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving…"; }
    if (out) { out.textContent = "Saving reranker configuration…"; out.style.color = ""; }
    try {
      const res = await api("/api/ai/vectordb/reranker", {
        method: "POST",
        body: JSON.stringify({ enabled, mode, pool_multiplier, model }),
      });
      if (res?.vectordb) _renderAIVectorDbState(res.vectordb);
      if (out) { out.textContent = `✅ ${res.message || "Saved!"}`; out.style.color = "#3fb950"; }
      toast("Reranker Updated 🎯", res.message || (enabled ? `Enabled (${mode})` : "Disabled"), "ok", 4500);
    } catch (err) {
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("Save Reranker Failed ❌", err.message, "err", 5500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "💾 Save Reranker Config"; }
    }
  }

  async function testAIRerankerCompare() {
    const query = ($("#ai-rerank-test-query")?.value || "").trim();
    const n_results = parseInt($("#ai-rerank-test-k")?.value || "5", 10) || 5;
    const mode = $("#ai-rerank-mode")?.value || "heuristic";
    const pool_multiplier = parseInt($("#ai-rerank-pool")?.value || "3", 10) || 3;
    const btn = $("#btn-ai-rerank-test");
    const logEl = $("#ai-rerank-test-log");
    if (!query) {
      toast("Missing Query", "Enter a test query first.", "err", 3000);
      return;
    }
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Comparing…"; }
    if (logEl) {
      logEl.style.color = "";
      logEl.textContent = `Running hybrid query "${query}" (Top ${n_results}, pool ${pool_multiplier}x, mode=${mode})…`;
    }
    try {
      const res = await api("/api/ai/vectordb/reranker/test", {
        method: "POST",
        body: JSON.stringify({ query, n_results, mode, pool_multiplier }),
      });
      const lines = [];
      lines.push(`Query      : ${res.query}`);
      lines.push(`Mode       : ${res.used_mode || mode} (requested: ${res.requested_mode}) | Pool: ${res.pool_size} hits | Shards: ${(res.shards_queried || []).join(", ") || "none"}`);
      lines.push(`Timing     : Vector+BM25=${res.query_ms} ms | Rerank=${res.rerank_ms} ms | Changed slots: ${res.changed_positions}/${(res.baseline || []).length}`);
      lines.push("");
      if (!res.pool_size) {
        lines.push("(No hits found in VectorDB for this query.)");
      } else {
        lines.push("=== BEFORE: Pure Hybrid RRF ===");
        (res.baseline || []).forEach(h => {
          const sym = h.symbol_name ? ` :: ${h.symbol_name}` : "";
          const ct = h.chunk_type ? ` [${h.chunk_type}]` : "";
          lines.push(`  #${h.rank}  rrf=${h.rrf_score.toFixed(4)}  ${h.rel_path || h.id}${sym}${ct}`);
        });
        lines.push("");
        lines.push(`=== AFTER: RRF + Reranker (${res.used_mode || mode}) ===`);
        (res.reranked || []).forEach(h => {
          const sym = h.symbol_name ? ` :: ${h.symbol_name}` : "";
          const ct = h.chunk_type ? ` [${h.chunk_type}]` : "";
          let tag = "   =";
          if (!h.prev_rank || h.prev_rank > n_results) tag = " NEW";
          else if (h.rank_delta > 0) tag = `  ↑${h.rank_delta}`;
          else if (h.rank_delta < 0) tag = `  ↓${Math.abs(h.rank_delta)}`;
          lines.push(`  #${h.rank} (${tag})  rr=${h.rerank_score.toFixed(4)}  rrf=${h.rrf_score.toFixed(4)}  ${h.rel_path || h.id}${sym}${ct}`);
        });
      }
      if (logEl) logEl.textContent = lines.join("\n");
    } catch (err) {
      if (logEl) {
        logEl.style.color = "#f85149";
        logEl.textContent = `❌ Compare failed: ${err.message}`;
      }
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "⚖️ Test & Compare"; }
    }
  }

  async function wipeAllAIVectorDb() {
    const dbSizeText = ($("#ai-mcp-db-size-badge")?.textContent || "").trim();
    const activeModel = _aiActiveEmbedModel || ($("#ai-emb-model-select")?.value || "all-MiniLM-L6-v2");
    const detailLines = [
      "• Deletes:  ai_agent/data/shards/* (ChromaDB vectors + BM25s indices)",
      "• Resets:   config/overlay/ai_agent/mcp_skills_hashes*.json",
      "• Keeps:    All configured Knowledge Sources & your original source files",
      `• Active:   Model = ${activeModel}${dbSizeText ? ` · ${dbSizeText}` : ""}`,
    ].join("\n");
    const ok = await confirmDialog({
      title: "Delete ALL VectorDB Data?",
      message: "Permanently wipe all local VectorDB shards, BM25s indices, and sync hash caches?",
      detail: detailLines,
      hint: "⚠️ This action cannot be undone. Run '🔄 Sync to ChromaDB' afterward to rebuild a clean index.",
      confirmText: "🗑️ Yes, Delete All DB",
      cancelText: "Cancel",
      icon: "🗑️",
    });
    if (!ok) return;

    const btn = $("#btn-ai-vdb-wipe");
    const out = $("#ai-emb-result");
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Deleting…"; }
    if (out) { out.textContent = "Deleting all VectorDB shards & hash caches…"; out.style.color = ""; }
    try {
      const res = await api("/api/ai/vectordb/wipe", {
        method: "POST",
        body: JSON.stringify({ confirm: true }),
      });
      if (out) { out.textContent = `✅ ${res.message || "VectorDB deleted!"}`; out.style.color = "#3fb950"; }
      toast("VectorDB Deleted 🗑️", res.message || "All VectorDB shards deleted.", "ok", 5500);
      if (typeof loadAIMcpStatus === "function") {
        loadAIMcpStatus();
      }
      if (typeof loadAIChromaStatus === "function") {
        loadAIChromaStatus();
      }
    } catch (err) {
      if (out) { out.textContent = `❌ ${err.message}`; out.style.color = "#f85149"; }
      toast("Delete VectorDB Failed ❌", err.message, "err", 6500);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = "🗑️ Delete All DB"; }
    }
  }

  function _setGuardrailSelect(sel, val, labelSuffix) {
    if (!sel || val === undefined || val === null || val === "") return;
    const strVal = String(val);
    const exists = Array.from(sel.options || []).some(o => o.value === strVal);
    if (!exists) {
      const opt = document.createElement("option");
      opt.value = strVal;
      opt.textContent = `${Number(val).toLocaleString()} ${labelSuffix} (Saved)`;
      sel.insertBefore(opt, sel.firstChild);
    }
    sel.value = strVal;
  }

  async function loadAIGuardrails() {
    try {
      const res = await api("/api/ai/guardrails");
      if (res && res.guardrails) {
        const g = res.guardrails;
        _setGuardrailSelect($("#ai-guard-max-iter"), g.max_iterations, "turns");
        _setGuardrailSelect($("#ai-guard-max-lines"), g.max_lines_per_read, "lines / read");
        _setGuardrailSelect($("#ai-guard-max-chars"), g.max_tool_output_chars, "chars");
        const loopCb = $("#ai-guard-loop-breaker");
        if (loopCb && g.loop_breaker_enabled !== undefined) loopCb.checked = Boolean(g.loop_breaker_enabled);
        const privRagCb = $("#ai-guard-allow-private-rag");
        if (privRagCb) privRagCb.checked = Boolean(g.allow_private_in_rag);
      }
    } catch {
      /* ignore */
    }
  }

  async function saveAIGuardrails() {
    const iter = parseInt($("#ai-guard-max-iter")?.value || "16", 10);
    const lines = parseInt($("#ai-guard-max-lines")?.value || "250", 10);
    const chars = parseInt($("#ai-guard-max-chars")?.value || "100000", 10);
    const loopBreaker = Boolean($("#ai-guard-loop-breaker")?.checked);
    const allowPrivateRag = Boolean($("#ai-guard-allow-private-rag")?.checked);

    try {
      const res = await api("/api/ai/guardrails", {
        method: "POST",
        body: JSON.stringify({
          max_iterations: iter,
          max_lines_per_read: lines,
          max_tool_output_chars: chars,
          loop_breaker_enabled: loopBreaker,
          allow_private_in_rag: allowPrivateRag,
        }),
      });
      if (res && res.ok) {
        toast("Guardrails Saved 🛡", `Max: ${iter} turns | Private RAG: ${allowPrivateRag ? "ON" : "OFF (Safe)"} | Loop Breaker: ${loopBreaker ? "ON" : "OFF"}`, "ok", 3500);
      }
    } catch (err) {
      toast("Guardrails Error", err.message, "err");
    }
  }

  async function loadAITokenUsage() {
    try {
      const res = await api("/api/ai/token_usage");
      if (!res || !res.ok) return;

      const cur = res.current || {};
      const total = cur.total_tokens || 0;
      const prompt = cur.prompt_tokens || 0;
      const compl = cur.completion_tokens || 0;
      const reqs = cur.requests || 0;
      const costUsd = Number(cur.cost_usd || 0);

      const fmt = n => Number(n || 0).toLocaleString();
      const fmtUsd = c => {
        const v = Number(c || 0);
        if (v <= 0) return "$0.00";
        if (v < 0.01) return `~$${v.toFixed(4)}`;
        return `~$${v.toFixed(2)}`;
      };

      // Update Header Badge
      const headerBadge = $("#ai-header-token-badge");
      if (headerBadge) {
        const costTag = total > 0 ? ` (${fmtUsd(costUsd)})` : "";
        headerBadge.textContent = `📊 This month: ${fmt(total)} tokens${costTag}`;
        headerBadge.title = `Month ${res.current_month || ""}: Prompt ${fmt(prompt)} | Output ${fmt(compl)} | ${fmt(reqs)} queries | Est. cost: ${fmtUsd(costUsd)}. Click to view history.`;
      }

      // Update Modal Badge
      const modalBadge = $("#ai-token-current-month-badge");
      if (modalBadge) {
        modalBadge.textContent = `Month ${res.current_month || ""}: ${fmt(total)} tokens (${fmtUsd(costUsd)})`;
      }

      // Update Metric Cards
      const elTot = $("#ai-metric-total-tokens");
      if (elTot) elTot.textContent = fmt(total);
      const elPrompt = $("#ai-metric-prompt-tokens");
      if (elPrompt) elPrompt.textContent = fmt(prompt);
      const elCompl = $("#ai-metric-completion-tokens");
      if (elCompl) elCompl.textContent = fmt(compl);
      const elReqs = $("#ai-metric-requests");
      if (elReqs) elReqs.textContent = fmt(reqs);

      // Update History Table
      const tbody = $("#ai-token-history-tbody");
      if (tbody) {
        const history = res.history || [];
        if (!history.length) {
          tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;padding:10px;color:var(--text-muted);">No token usage recorded yet</td></tr>`;
        } else {
          tbody.innerHTML = history.map(h => {
            const isCurrent = h.month === res.current_month;
            return `
            <tr style="${isCurrent ? 'font-weight:600;background:rgba(255,255,255,0.03);' : ''}">
              <td style="padding:6px 10px;text-align:left;">
                ${esc(h.month)} ${isCurrent ? '<span class="chip ok" style="font-size:10px;padding:1px 5px;margin-left:4px;">Current</span>' : ''}
              </td>
              <td style="padding:6px 10px;text-align:right;" class="mono">${fmt(h.prompt_tokens)}</td>
              <td style="padding:6px 10px;text-align:right;" class="mono">${fmt(h.completion_tokens)}</td>
              <td style="padding:6px 10px;text-align:right;color:var(--accent);" class="mono">${fmt(h.total_tokens)}</td>
              <td style="padding:6px 10px;text-align:right;color:#3fb950;" class="mono">${fmtUsd(h.cost_usd)}</td>
              <td style="padding:6px 10px;text-align:center;" class="mono">${fmt(h.requests)}</td>
            </tr>
          `;
          }).join("");
        }
      }
    } catch {
      /* ignore network / non-fatal */
    }
  }

  function _refreshProviderSelectKeyBadges() {
    const provSel = $("#ai-cfg-provider-select");
    if (!provSel) return;
    Array.from(provSel.options).forEach((opt) => {
      const p = _aiProviders.find(x => x.name === opt.value);
      if (!p) return;
      const hasK = Boolean(p.has_key || (p.apiKey && String(p.apiKey).trim()));
      opt.textContent = `${p.name}${hasK ? " 🔑" : ""}`;
    });
  }

  async function _autoPersistTypedKeyForProvider(providerName, rawKey) {
    const key = String(rawKey || "").trim();
    if (!providerName || !key) return;
    try {
      const res = await api("/api/ai/key", {
        method: "POST",
        body: JSON.stringify({ provider: providerName, apiKey: key }),
      });
      const entry = _aiProviders.find(p => p.name === providerName);
      if (entry) {
        entry.has_key = Boolean(res?.has_key ?? true);
        entry.key_hint = res?.key_hint || entry.key_hint || "";
        entry.apiKey = res?.key_hint || "****";
        const jsonArea = $("#ai-cfg-json");
        if (jsonArea) jsonArea.value = JSON.stringify(_aiProviders, null, 2);
      }
      _refreshProviderSelectKeyBadges();
      toast("API key auto-saved 🔐", `Đã tự động lưu key cho ${providerName} trước khi chuyển provider.`, "ok", 2800);
    } catch { /* non-fatal; user can still click Save key */ }
  }

  function renderAIConfigModels() {
    const provSel = $("#ai-cfg-provider-select");
    const modelSel = $("#ai-cfg-model-select");
    if (!provSel || !modelSel) return;
    const prevProvider = _aiActiveProvider;
    const nextProvider = provSel.value;
    const keyInput = $("#ai-cfg-key-input");

    // If user typed a key for the previous provider and switched dropdown without
    // clicking 'Save key', auto-save it so switching between OpenAI/DeepSeek never loses keys.
    if (prevProvider && prevProvider !== nextProvider && keyInput && keyInput.value.trim()) {
      const typed = keyInput.value.trim();
      keyInput.value = "";
      _autoPersistTypedKeyForProvider(prevProvider, typed);
    } else if (prevProvider && prevProvider !== nextProvider && keyInput) {
      keyInput.value = "";
    }

    _aiActiveProvider = nextProvider;
    const entry = _aiProviders.find(p => p.name === _aiActiveProvider);
    const models = (entry && entry.models) || [];
    modelSel.innerHTML = models.map(m =>
      `<option value="${esc(m.id)}" ${m.id === _aiActiveModel ? "selected" : ""}>${esc(m.name || m.id)}</option>`
    ).join("") || `<option value="">(no models)</option>`;
    const info = $("#ai-cfg-provider-info");
    if (info) info.textContent = entry ? `apiType: ${entry.apiType || "chat-completions"}` : "";
    const minfo = $("#ai-cfg-model-info");
    const m = models.find(x => x.id === modelSel.value);
    if (minfo) minfo.textContent = m ? `url: ${m.url || "—"}${m.url1 ? "  |  fallback: " + m.url1 : ""} · toolCalling: ${m.toolCalling ? "✓" : "✗"}` : "";
    const testSt = $("#ai-cfg-test-status");
    if (testSt) { testSt.textContent = ""; testSt.style.color = ""; }
    updateAIKeyStatus(entry);
  }

  function updateAIKeyStatus(entry) {
    const el = $("#ai-cfg-key-status");
    const keyInput = $("#ai-cfg-key-input");
    if (!entry) {
      if (el) el.textContent = "";
      if (keyInput) keyInput.placeholder = "Paste API key… (leave empty for local endpoints)";
      return;
    }
    const hasKey = Boolean(entry.has_key || (entry.apiKey && String(entry.apiKey).trim()));
    const hint = entry.key_hint ? ` (${entry.key_hint})` : "";
    if (el) {
      el.textContent = hasKey
        ? `✓ API key saved for ${entry.name}${hint} — tự động giữ riêng khi switch provider.`
        : `✗ Chưa có API key cho ${entry.name} (local endpoints không cần key).`;
      el.style.color = hasKey ? "#3fb950" : "";
    }
    if (keyInput) {
      keyInput.placeholder = hasKey
        ? `✓ Đã lưu key${hint} — để trống để giữ nguyên, hoặc dán key mới để đổi`
        : `Paste API key for ${entry.name}…`;
    }
  }

  const _AI_LS_SHOW_MODEL_KEY = "telua_ai_show_model_badge";
  const _AI_LS_SHOW_TOKEN_KEY = "telua_ai_show_token_badge";

  function applyAIHeaderDisplayPrefs(opts = null) {
    let showModel;
    let showToken;
    if (opts && typeof opts === "object") {
      showModel = opts.showModelBadge !== undefined ? Boolean(opts.showModelBadge) : true;
      showToken = opts.showTokenBadge !== undefined ? Boolean(opts.showTokenBadge) : true;
      try {
        localStorage.setItem(_AI_LS_SHOW_MODEL_KEY, showModel ? "1" : "0");
        localStorage.setItem(_AI_LS_SHOW_TOKEN_KEY, showToken ? "1" : "0");
      } catch { /* ignore storage errors */ }
    } else {
      try {
        const lm = localStorage.getItem(_AI_LS_SHOW_MODEL_KEY);
        const lt = localStorage.getItem(_AI_LS_SHOW_TOKEN_KEY);
        showModel = lm === null ? true : lm !== "0";
        showToken = lt === null ? true : lt !== "0";
      } catch {
        showModel = true;
        showToken = true;
      }
    }

    const modelBadge = $("#ai-model-badge");
    if (modelBadge) modelBadge.classList.toggle("hidden", !showModel);
    const tokenBadge = $("#ai-header-token-badge");
    if (tokenBadge) tokenBadge.classList.toggle("hidden", !showToken);

    const chkModel = $("#ai-cfg-show-model-badge");
    if (chkModel) chkModel.checked = showModel;
    const chkToken = $("#ai-cfg-show-token-badge");
    if (chkToken) chkToken.checked = showToken;
  }

  async function saveAIHeaderDisplayPrefs() {
    const chkModel = $("#ai-cfg-show-model-badge");
    const chkToken = $("#ai-cfg-show-token-badge");
    const showModelBadge = chkModel ? Boolean(chkModel.checked) : true;
    const showTokenBadge = chkToken ? Boolean(chkToken.checked) : true;
    applyAIHeaderDisplayPrefs({ showModelBadge, showTokenBadge });
    try {
      await api("/api/ai/config", {
        method: "POST",
        body: JSON.stringify({ showModelBadge, showTokenBadge }),
      });
    } catch (err) {
      toast("Save display option failed", err.message, "err");
    }
  }

  async function saveAIModel() {
    const provSel = $("#ai-cfg-provider-select");
    const modelSel = $("#ai-cfg-model-select");
    const providerName = (provSel?.value || "").trim();
    const modelId = (modelSel?.value || "").trim();
    if (!providerName || !modelId) {
      toast("Missing selection", "Hãy chọn cả Provider và Model trước khi lưu.", "err");
      return;
    }
    const btn = $("#btn-ai-model-save");
    const origText = btn ? btn.textContent : "";
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Saving…"; }
    try {
      await api("/api/ai/config", {
        method: "POST",
        body: JSON.stringify({
          activeProvider: providerName,
          activeModel: modelId,
        }),
      });
      _aiActiveProvider = providerName;
      _aiActiveModel = modelId;
      initAI._statusLoaded = false;
      try {
        const st = await api("/api/ai/status");
        const badge = $("#ai-model-badge");
        if (badge) badge.textContent = `model: ${st.model}`;
        if (typeof updateAIContextMeter === "function") {
          updateAIContextMeter(null, st.context_window || null);
        }
      } catch { /* ignore */ }
      toast("Model saved 💾", `Đã chuyển sang ${providerName} / ${modelId} (giữ nguyên API key).`, "ok", 3500);
    } catch (err) {
      toast("Save model failed", err.message, "err");
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = origText || "💾 Save model"; }
    }
  }

  async function testAIConnection() {
    const provSel = $("#ai-cfg-provider-select");
    const modelSel = $("#ai-cfg-model-select");
    const keyInput = $("#ai-cfg-key-input");
    const statusEl = $("#ai-cfg-test-status");
    const btn = $("#btn-ai-model-test");
    const providerName = (provSel?.value || "").trim();
    const modelId = (modelSel?.value || "").trim();
    if (!providerName) {
      toast("Missing provider", "Hãy chọn Provider trước khi test kết nối.", "err");
      return;
    }
    const origText = btn ? btn.textContent : "";
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Testing…"; }
    if (statusEl) {
      statusEl.textContent = `⏳ Đang test kết nối tới ${providerName}${modelId ? " / " + modelId : ""}…`;
      statusEl.style.color = "#58a6ff";
    }
    try {
      const res = await api("/api/ai/config/test", {
        method: "POST",
        body: JSON.stringify({
          provider: providerName,
          model: modelId,
          apiKey: (keyInput?.value || "").trim(),
        }),
      });
      if (res && res.ok) {
        const ms = res.elapsed_ms != null ? `${res.elapsed_ms} ms` : "ok";
        const reply = res.reply ? ` — "${res.reply}"` : "";
        if (statusEl) {
          statusEl.textContent = `✅ Connected (${ms}) · ${res.model || modelId}${reply}`;
          statusEl.style.color = "#3fb950";
        }
        toast("Connection OK ✅", `${providerName} / ${res.model || modelId} (${ms})`, "ok", 3500);
      } else {
        const ms = res?.elapsed_ms != null ? ` (${res.elapsed_ms} ms)` : "";
        const errMsg = res?.error || "Unknown error";
        if (statusEl) {
          statusEl.textContent = `❌ Connection failed${ms}: ${errMsg}`;
          statusEl.style.color = "#f85149";
        }
        toast("Connection failed ❌", errMsg, "err", 5000);
      }
    } catch (err) {
      if (statusEl) {
        statusEl.textContent = `❌ Connection failed: ${err.message}`;
        statusEl.style.color = "#f85149";
      }
      toast("Connection failed ❌", err.message, "err", 5000);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = origText || "🔌 Test connect"; }
    }
  }

  async function saveAIKey() {
    const provSel = $("#ai-cfg-provider-select");
    const keyInput = $("#ai-cfg-key-input");
    if (!provSel?.value) return;
    const providerName = provSel.value;
    const newKey = (keyInput?.value || "").trim();
    const entry = _aiProviders.find(p => p.name === providerName);
    const alreadyHasKey = Boolean(entry && (entry.has_key || (entry.apiKey && String(entry.apiKey).trim())));

    // Prevent accidental wipe if user clicks 'Save key' with an empty input when a key is already saved
    if (!newKey && alreadyHasKey) {
      const ok = await confirmDialog({
        title: `Xóa API key của ${providerName}?`,
        message: `Ô API key đang trống. Bạn muốn xóa key đã lưu của '${providerName}' hay giữ nguyên?`,
        confirmText: "Xóa key",
        icon: "🔑",
      });
      if (!ok) return;
    }

    try {
      const res = await api("/api/ai/key", {
        method: "POST",
        body: JSON.stringify({ provider: providerName, apiKey: newKey }),
      });
      if (entry) {
        entry.has_key = Boolean(res?.has_key);
        entry.key_hint = res?.key_hint || "";
        entry.apiKey = res?.key_hint || "";
        // Keep the raw JSON textarea in sync with masked hint (backend preserves real key on Save JSON).
        const jsonArea = $("#ai-cfg-json");
        if (jsonArea) jsonArea.value = JSON.stringify(_aiProviders, null, 2);
      }
      _refreshProviderSelectKeyBadges();
      updateAIKeyStatus(entry);
      if (keyInput) keyInput.value = "";
      toast(
        newKey ? "API key saved 🔐" : "API key cleared",
        newKey ? `Đã lưu key riêng cho ${providerName} (${res?.key_hint || "***"}).` : `Đã xóa key của ${providerName}.`,
        "ok",
        3500
      );
    } catch (err) {
      toast("Save key failed", err.message, "err");
    }
  }

  async function saveAIConfigJson() {
    const jsonArea = $("#ai-cfg-json");
    const provSel = $("#ai-cfg-provider-select");
    const modelSel = $("#ai-cfg-model-select");
    const keyInput = $("#ai-cfg-key-input");
    let providers;
    try {
      providers = JSON.parse(jsonArea?.value || "[]");
    } catch (err) {
      toast("Invalid JSON", err.message, "err");
      return;
    }
    // If user typed a key in the input box and clicked 'Save JSON' directly,
    // apply it to the selected provider so it is never lost.
    const pendingKey = (keyInput?.value || "").trim();
    if (pendingKey && provSel?.value && Array.isArray(providers)) {
      const targetEntry = providers.find(p => p && p.name === provSel.value);
      if (targetEntry) targetEntry.apiKey = pendingKey;
    }
    try {
      await api("/api/ai/config", {
        method: "POST",
        body: JSON.stringify({
          providers,
          activeProvider: provSel?.value || "",
          activeModel: modelSel?.value || "",
        }),
      });
      if (keyInput) keyInput.value = "";
      toast("AI config saved 💾", "Provider registry & API keys saved to config/overlay/ai_agent/ai_providers.json", "ok", 4000);
      $("#modal-ai-config")?.classList.add("hidden");
      initAI._statusLoaded = false;
      // Refresh model badge
      try {
        const st = await api("/api/ai/status");
        const badge = $("#ai-model-badge");
        if (badge) badge.textContent = `model: ${st.model}`;
        if (typeof updateAIContextMeter === "function") {
          updateAIContextMeter(null, st.context_window || null);
        }
      } catch { /* ignore */ }
    } catch (err) {
      toast("Save failed", err.message, "err");
    }
  }

