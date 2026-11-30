#!/usr/bin/env bash
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Licensed under the Apache License, Version 2.0
# ==============================================================================
#
# start_bge_m3_docker.sh — Start bge-m3 Embedding Server via Docker (Ollama)
#
# Optional Docker alternative if you prefer serving bge-m3 as an HTTP service
# on http://localhost:11434 instead of local ONNX files.
#
# Usage:
#   ./start_bge_m3_docker.sh          # Start container & pull bge-m3
#   ./start_bge_m3_docker.sh stop     # Stop container
#   ./start_bge_m3_docker.sh status   # Check container & test /api/embed
# ==============================================================================

set -euo pipefail

CONTAINER_NAME="${TELUA_BGE_CONTAINER:-telua-bge-m3}"
VOLUME_NAME="${TELUA_BGE_VOLUME:-telua_ollama_models}"
PORT="${TELUA_BGE_PORT:-11434}"
IMAGE="${TELUA_OLLAMA_IMAGE:-ollama/ollama:latest}"

log() { echo -e "[start_bge_m3_docker] $*"; }
die() { echo -e "[start_bge_m3_docker][ERROR] $*" >&2; exit 1; }

command -v docker >/dev/null 2>&1 || die "Docker is not installed or not in PATH."

ACTION="${1:-start}"

if [[ "${ACTION}" == "stop" ]]; then
    log "Stopping container ${CONTAINER_NAME} ..."
    docker stop "${CONTAINER_NAME}" 2>/dev/null || true
    log "Stopped."
    exit 0
fi

if [[ "${ACTION}" == "status" ]]; then
    docker ps --filter "name=^/${CONTAINER_NAME}$" --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
    curl -sS "http://127.0.0.1:${PORT}/api/tags" || true
    echo ""
    exit 0
fi

# Start or create container
if docker ps -a --format '{{.Names}}' | grep -qx "${CONTAINER_NAME}"; then
    log "Starting existing container ${CONTAINER_NAME} ..."
    docker start "${CONTAINER_NAME}" >/dev/null
else
    GPU_ARGS=()
    if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi >/dev/null 2>&1; then
        log "NVIDIA GPU detected — enabling --gpus all"
        GPU_ARGS=(--gpus all)
    else
        log "Running in CPU mode"
    fi
    log "Creating container ${CONTAINER_NAME} on port ${PORT} ..."
    docker run -d \
        --name "${CONTAINER_NAME}" \
        --restart unless-stopped \
        "${GPU_ARGS[@]}" \
        -p "${PORT}:11434" \
        -v "${VOLUME_NAME}:/root/.ollama" \
        "${IMAGE}" >/dev/null
fi

log "Waiting for Ollama API on http://127.0.0.1:${PORT} ..."
for _ in $(seq 1 30); do
    if curl -sS "http://127.0.0.1:${PORT}/api/tags" >/dev/null 2>&1; then
        break
    fi
    sleep 1
done

log "Pulling bge-m3 model inside ${CONTAINER_NAME} ..."
docker exec "${CONTAINER_NAME}" ollama pull bge-m3

log "Verifying /api/embed ..."
curl -sS -X POST "http://127.0.0.1:${PORT}/api/embed" \
    -H "Content-Type: application/json" \
    -d '{"model":"bge-m3","input":"Telua AOSP test"}' | head -c 160
echo ""
log "Ready! Select 'bge-m3' -> 'Docker / Ollama HTTP' (http://localhost:${PORT}) in Telua Web -> VectorDB -> Embedding Model."
