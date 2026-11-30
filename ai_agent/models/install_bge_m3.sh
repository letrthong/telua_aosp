#!/usr/bin/env bash
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0
# ==============================================================================
#
# install_bge_m3.sh — Pre-download bge-m3 ONNX INT8 embedding model (100% offline)
#
# Just like install_model.sh for all-MiniLM-L6-v2, this script downloads the
# quantized ONNX bge-m3 model (~570 MB) + tokenizer.json into:
#   ai_agent/models/bge-m3/
#
# Runs directly on CPU via onnxruntime + tokenizers (already installed with
# chromadb) — NO Ollama, NO Docker, NO PyTorch required!
#
# Usage:
#   ./install_bge_m3.sh
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="${SCRIPT_DIR}/bge-m3"
HF_BASE="${BGE_M3_HF_BASE:-https://huggingface.co/Xenova/bge-m3/resolve/main}"

log()  { echo -e "[install_bge_m3] $*"; }
die()  { echo -e "[install_bge_m3][ERROR] $*" >&2; exit 1; }

mkdir -p "${TARGET_DIR}"

# 1. Download tokenizer.json (~17 MB)
if [[ -f "${TARGET_DIR}/tokenizer.json" ]]; then
    log "tokenizer.json already present — skipping."
else
    log "Downloading tokenizer.json ..."
    curl -k -L --connect-timeout 30 --retry 3 \
        -o "${TARGET_DIR}/tokenizer.json" \
        "${HF_BASE}/tokenizer.json" \
        || die "Failed to download tokenizer.json"
fi

# 2. Download quantized INT8 ONNX model (~570 MB)
if [[ -f "${TARGET_DIR}/model_quantized.onnx" ]]; then
    log "model_quantized.onnx already present — skipping."
else
    log "Downloading model_quantized.onnx (~570 MB) from ${HF_BASE}/onnx/model_quantized.onnx ..."
    curl -k -L --connect-timeout 30 --retry 3 \
        -o "${TARGET_DIR}/model_quantized.onnx" \
        "${HF_BASE}/onnx/model_quantized.onnx" \
        || die "Failed to download model_quantized.onnx"
fi

log "Installed files in ${TARGET_DIR}:"
ls -lh "${TARGET_DIR}/tokenizer.json" "${TARGET_DIR}/model_quantized.onnx"

cat <<EOF

[install_bge_m3] Done! Next steps:
  1. Open Telua Web -> AI Agent -> ⚙ Config -> 🗄️ VectorDB -> 🧬 Embedding Model
  2. Select "bge-m3 (Local ONNX)" -> click "🔌 Test Embedding" -> "💾 Save & Switch Model"
  3. Confirm wiping old 384-dim shards, then run "🔄 Sync to ChromaDB" to re-index in 1024 dims!

EOF
