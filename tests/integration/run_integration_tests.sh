#!/usr/bin/env bash
# ==============================================================================
# Telua AOSP — Integration & Search Quality Test Runner (Linux / macOS)
# Usage:
#   ./tests/integration/run_integration_tests.sh
#   ./tests/integration/run_integration_tests.sh --live http://192.168.124.129:8788/mcp
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
cd "${REPO_ROOT}"

if [[ "${1:-}" == "--live" && -n "${2:-}" ]]; then
    export TELUA_MCP_URL="$2"
    shift 2
fi

echo "=============================================================================="
echo "  Telua AOSP — Integration & Search Quality Test Suite"
echo "  Directory: tests/integration/"
if [[ -n "${TELUA_MCP_URL:-}" ]]; then
    echo "  Live MCP:  ${TELUA_MCP_URL}"
fi
echo "=============================================================================="

python3 -m unittest discover -s tests/integration -p "test_*.py" -v "$@"

