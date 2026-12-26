#!/bin/bash
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
# ==============================================================================
#
# telua_web.sh - Web UI (Flask) module for the Telua toolkit.
# Single source of truth for the code behind 'telua web <action>':
#   - 'telua web start [port] [-public]'   : install Flask if missing, launch the web UI
#                                           server in the background & open the browser
#                                           (-public / --public binds 0.0.0.0 for LAN)
#   - 'telua web stop'                    : stop the background web UI server
#   - 'telua web status'                  : show server state (PID, port, URL, health)
#   - 'telua web restart [port] [-public]': stop + start
#   - 'telua web log'                     : tail the server log file
#   - 'telua web help'                    : this help
#
# Server engine : web/telua_web.py (Flask backend, stdlib-free besides Flask)
# Frontend      : web/static/ (index.html + app.js + style.css, vanilla JS)
# Default port  : 8788 (override via CLI arg or TELUA_WEB_PORT)
# Default host  : 127.0.0.1 (override via -public/--public, --host, or TELUA_WEB_HOST)
# PID / log file: .telua_web.pid / logs/telua_web.log (in the toolkit root)
#
# Usage (source, never execute):
#   source "$(dirname "${BASH_SOURCE[0]}")/src/telua_web.sh"
#
# Contract with the sourcing (host) script:
#   - The host must define, BEFORE sourcing this file:
#       SCRIPT_DIR, MASTER_SCRIPT_DIR
#   - The host must provide the logging helpers (log_info/log_success/
#     log_warn/log_error), e.g. by sourcing src/telua_log.sh first.
#   - Functions here only define behavior; they have no CLI entry point and
#     no side effects at source time, so sourcing is always safe.
#   - Guarded by TELUA_WEB_SOURCED so double-sourcing is a no-op and never
#     redefines an already-loaded copy.

# Guard: skip re-definition when already sourced (idempotent).
if [ "${TELUA_WEB_SOURCED:-}" = "1" ]; then
    return 0 2>/dev/null || true
fi
TELUA_WEB_SOURCED=1

# --- Web UI constants ---
WEB_DIR_NAME="web"
WEB_SERVER_PY="telua_web.py"
WEB_DEFAULT_PORT="${TELUA_WEB_PORT:-8788}"
WEB_DEFAULT_HOST="${TELUA_WEB_HOST:-127.0.0.1}"
WEB_PID_FILE=".telua_web.pid"
WEB_LOG_FILE="logs/telua_web.log"

# Resolve the toolkit root (dir containing web/), preferring MASTER_SCRIPT_DIR
# so softlinked workspaces all reuse the same master web UI.
_web_toolkit_root() {
    if [ -n "${MASTER_SCRIPT_DIR:-}" ] && [ -d "$MASTER_SCRIPT_DIR/$WEB_DIR_NAME" ]; then
        echo "$MASTER_SCRIPT_DIR"
        return 0
    fi
    if [ -n "${SCRIPT_DIR:-}" ] && [ -d "$SCRIPT_DIR/$WEB_DIR_NAME" ]; then
        echo "$SCRIPT_DIR"
        return 0
    fi
    # Fallback: parent of this src/ directory
    echo "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
}

# Locate the Flask server script. Returns empty string when missing.
_web_server_script() {
    local root
    root="$(_web_toolkit_root)"
    if [ -f "$root/$WEB_DIR_NAME/$WEB_SERVER_PY" ]; then
        echo "$root/$WEB_DIR_NAME/$WEB_SERVER_PY"
    fi
}

# Locate a usable python binary (python3 preferred, WindowsApps stubs skipped).
_web_get_python_cmd() {
    local py path_to_py
    for py in python3 python py; do
        path_to_py="$(command -v "$py" 2>/dev/null || true)"
        [ -z "$path_to_py" ] && continue
        case "$path_to_py" in
            *WindowsApps*) continue ;;
        esac
        if "$py" --version >/dev/null 2>&1; then
            echo "$py"
            return 0
        fi
    done
    echo ""
}

# Ensure Flask, cryptography & openpyxl are importable; auto-install via pip
# when missing (opt-out via TELUA_WEB_SKIP_PIP=1). Returns 0 when Flask is available.
_web_ensure_flask() {
    local py_cmd="$1"
    if ! "$py_cmd" -c "import cryptography" >/dev/null 2>&1 && [ "${TELUA_WEB_SKIP_PIP:-0}" != "1" ]; then
        "$py_cmd" -m pip install cryptography >/dev/null 2>&1 \
            || "$py_cmd" -m pip install --user cryptography >/dev/null 2>&1 || true
    fi
    # openpyxl: required by BI Studio for Excel (.xlsx/.xls) parsing (CSV works without it)
    if ! "$py_cmd" -c "import openpyxl" >/dev/null 2>&1 && [ "${TELUA_WEB_SKIP_PIP:-0}" != "1" ]; then
        "$py_cmd" -m pip install openpyxl >/dev/null 2>&1 \
            || "$py_cmd" -m pip install --user openpyxl >/dev/null 2>&1 \
            || "$py_cmd" -m pip install --user openpyxl -i https://pypi.org/simple >/dev/null 2>&1 || true
    fi
    if "$py_cmd" -c "import flask" >/dev/null 2>&1; then
        return 0
    fi
    if [ "${TELUA_WEB_SKIP_PIP:-0}" = "1" ]; then
        log_warn "Flask is missing and auto-install is disabled (TELUA_WEB_SKIP_PIP=1)."
        return 1
    fi
    log_warn "Flask is not installed. Installing via pip (one-time setup)..."
    if "$py_cmd" -m pip install flask >/dev/null 2>&1 \
        || "$py_cmd" -m pip install --user flask >/dev/null 2>&1; then
        log_success "Flask installed successfully."
        return 0
    fi
    log_error "Failed to install Flask automatically."
    log_error "Please run manually: $py_cmd -m pip install flask"
    return 1
}

# Read the stored server PID (or discover running telua_web.py process if pid file is stale).
_web_server_pid() {
    local root
    root="$(_web_toolkit_root)"
    local pid_file="$root/$WEB_PID_FILE"
    local pid=""
    if [ -f "$pid_file" ]; then
        pid="$(cat "$pid_file" 2>/dev/null | tr -d '[:space:]')"
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            echo "$pid"
            return 0
        fi
        rm -f "$pid_file" 2>/dev/null || true
    fi
    if command -v pgrep >/dev/null 2>&1; then
        pid="$(pgrep -f "telua_web\.py" 2>/dev/null | head -n1 | tr -d '[:space:]')"
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            echo "$pid" > "$pid_file" 2>/dev/null || true
            echo "$pid"
            return 0
        fi
    fi
    echo ""
}

# Extract the bound port from the server log (fallback: default port).
_web_server_port() {
    local root
    root="$(_web_toolkit_root)"
    local port
    port="$(grep -oE 'http://[^ ]+:[0-9]+' "$root/$WEB_LOG_FILE" 2>/dev/null \
        | head -n1 | grep -oE '[0-9]+$')"
    echo "${port:-$WEB_DEFAULT_PORT}"
}

# Best-effort launch of the default browser (Linux / Windows / macOS).
_web_open_browser() {
    local url="$1"
    (
        sleep 1 2>/dev/null || true
        if command -v xdg-open >/dev/null 2>&1; then
            xdg-open "$url" >/dev/null 2>&1
        elif command -v open >/dev/null 2>&1; then
            open "$url" >/dev/null 2>&1
        elif command -v explorer.exe >/dev/null 2>&1; then
            explorer.exe "$url" >/dev/null 2>&1
        elif command -v cmd.exe >/dev/null 2>&1; then
            cmd.exe /c start "" "$url" >/dev/null 2>&1
        fi
    ) &
}

# Best-effort primary LAN IPv4 address for display when binding 0.0.0.0.
_web_lan_ip() {
    local ip=""
    if command -v hostname >/dev/null 2>&1; then
        ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
    fi
    if [ -z "$ip" ] && command -v ip >/dev/null 2>&1; then
        ip="$(ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}')"
    fi
    echo "$ip"
}

# Action: start (launch the Flask web UI server in the background)
web_cmd_start() {
    local port="$WEB_DEFAULT_PORT"
    local host="$WEB_DEFAULT_HOST"
    local root server_py py_cmd pid

    while [ $# -gt 0 ]; do
        case "$1" in
            -public|--public|--lan)
                host="0.0.0.0"
                shift
                ;;
            --host)
                if [ -n "${2:-}" ]; then
                    host="$2"
                    shift 2
                else
                    log_error "--host requires an IP/hostname value."
                    return 1
                fi
                ;;
            --host=*)
                host="${1#--host=}"
                shift
                ;;
            *[!0-9]*|"")
                log_warn "Ignoring unrecognized option '$1' (use [port] [-public])."
                shift
                ;;
            *)
                port="$1"
                shift
                ;;
        esac
    done

    root="$(_web_toolkit_root)"
    server_py="$(_web_server_script)"
    if [ -z "$server_py" ]; then
        log_error "Web UI server not found: $root/$WEB_DIR_NAME/$WEB_SERVER_PY"
        log_error "The 'web/' directory is missing from the toolkit installation."
        return 1
    fi

    # Auto-create personal overlay configs from .example if missing (never overwrites existing)
    if declare -F ensure_personal_configs >/dev/null 2>&1; then
        ensure_personal_configs "$root"
    else
        local rel
        for rel in "config/overlay/apk_overlays.config" "config/overlay/const_my_cli.config"; do
            if [ ! -f "$root/$rel" ] && [ -f "$root/$rel.example" ]; then
                cp "$root/$rel.example" "$root/$rel" 2>/dev/null && \
                    log_info "Created default overlay config: $rel (from $rel.example)" || true
            fi
        done
    fi


    # Already running? Just report and exit.
    pid="$(_web_server_pid)"
    if [ -n "$pid" ]; then
        local running_port
        running_port="$(_web_server_port)"
        log_warn "Web UI is already running (PID: $pid, port: $running_port)."
        log_info "Open: http://localhost:$running_port  (use 'telua web stop' or 'telua web restart' to change bind/port)"
        return 0
    fi

    py_cmd="$(_web_get_python_cmd)"
    if [ -z "$py_cmd" ]; then
        log_error "Python 3 is required to run the Web UI server."
        return 1
    fi
    if ! _web_ensure_flask "$py_cmd"; then
        return 1
    fi

    log_info "Starting Telua Web UI (Flask) on $host:$port..."
    log_info "Server script : $server_py"
    log_info "Toolkit root  : $root"
    log_info "Log file      : $root/$WEB_LOG_FILE"

    (
        cd "$root" || exit 1
        mkdir -p "$(dirname "$WEB_LOG_FILE")"
        PYTHONUNBUFFERED=1 nohup "$py_cmd" -u "$server_py" --host "$host" --port "$port" \
            > "$WEB_LOG_FILE" 2>&1 &
        echo $! > "$WEB_PID_FILE"
    )

    # Wait briefly for the server to accept connections (health probe).
    local elapsed=0 max_wait=15
    while [ "$elapsed" -lt "$max_wait" ]; do
        if command -v curl >/dev/null 2>&1; then
            if curl -sf "http://127.0.0.1:$port/api/ping" >/dev/null 2>&1; then
                break
            fi
        else
            sleep 2
            break
        fi
        sleep 1
        elapsed=$((elapsed + 1))
    done

    pid="$(_web_server_pid)"
    if [ -z "$pid" ]; then
        log_error "Web UI server failed to start. Last log lines:"
        tail -n 15 "$root/$WEB_LOG_FILE" 2>/dev/null || true
        return 1
    fi

    echo ""
    log_success "Telua Web UI is running!"
    printf "  \033[1;37m%-14s\033[0m \033[1;32m%s\033[0m\n" "URL:" "http://localhost:$port"
    if [ "$host" = "0.0.0.0" ] || [ "$host" = "::" ]; then
        local lan_ip
        lan_ip="$(_web_lan_ip)"
        printf "  \033[1;37m%-14s\033[0m \033[1;33m%s\033[0m\n" "Bind:" "$host (all interfaces / LAN)"
        printf "  \033[1;37m%-14s\033[0m \033[1;36m%s\033[0m\n" "LAN URL:" "http://${lan_ip:-<host-ip>}:$port"
    else
        printf "  \033[1;37m%-14s\033[0m %s\n" "Bind:" "$host (local only; use '-public' for LAN)"
    fi
    printf "  \033[1;37m%-14s\033[0m %s\n" "PID:" "$pid"
    printf "  \033[1;37m%-14s\033[0m %s\n" "Toolkit root:" "$root"
    printf "  \033[1;37m%-14s\033[0m %s\n" "Stop server:" "telua web stop"
    echo ""

    _web_open_browser "http://localhost:$port"
    return 0
}

# Helper: returns 0 if TCP port is currently in use (listening), 1 if free.
_web_port_in_use() {
    local p="$1"
    if command -v ss >/dev/null 2>&1; then
        ss -ltn 2>/dev/null | grep -qE ":${p}[[:space:]]"
        return $?
    elif command -v lsof >/dev/null 2>&1; then
        lsof -iTCP:"$p" -sTCP:LISTEN -t >/dev/null 2>&1
        return $?
    elif command -v fuser >/dev/null 2>&1; then
        fuser "${p}/tcp" >/dev/null 2>&1
        return $?
    fi
    return 1
}

# Action: stop (terminate the background server gracefully, then ensure port is freed)
web_cmd_stop() {
    local pid port arg_port=""
    for a in "$@"; do
        case "$a" in
            *[!0-9]*|"") ;;
            *) arg_port="$a" ;;
        esac
    done
    pid="$(_web_server_pid)"
    port="${arg_port:-$(_web_server_port)}"

    if [ -n "$pid" ]; then
        log_info "Stopping Telua Web UI (PID: $pid, port: $port)..."
        kill "$pid" 2>/dev/null || true
    fi
    if command -v pkill >/dev/null 2>&1; then
        pkill -f "telua_web\.py" 2>/dev/null || true
    fi

    # Wait up to 9s for graceful shutdown (allows ChromaDB sync drain to finish cleanly)
    local waited=0
    while [ "$waited" -lt 18 ]; do
        local still_alive=0
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            still_alive=1
        elif command -v pgrep >/dev/null 2>&1 && pgrep -f "telua_web\.py" >/dev/null 2>&1; then
            still_alive=1
        fi
        if [ "$still_alive" -eq 0 ]; then
            break
        fi
        sleep 0.5
        waited=$((waited + 1))
    done

    # Escalate to SIGKILL only if still alive after graceful drain window
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        log_warn "Telua Web UI (PID: $pid) did not exit after graceful drain — forcing SIGKILL..."
        kill -9 "$pid" 2>/dev/null || true
    fi
    if command -v pkill >/dev/null 2>&1 && pgrep -f "telua_web\.py" >/dev/null 2>&1; then
        pkill -9 -f "telua_web\.py" 2>/dev/null || true
    fi

    # Wait for TCP port to be released; if still held by a stray child process, free it cleanly
    local pwait=0
    while _web_port_in_use "$port" && [ "$pwait" -lt 10 ]; do
        if [ "$pwait" -eq 2 ] || [ "$pwait" -eq 6 ]; then
            if command -v fuser >/dev/null 2>&1; then
                fuser -k -9 "${port}/tcp" >/dev/null 2>&1 || true
            elif command -v lsof >/dev/null 2>&1; then
                local lpid
                lpid="$(lsof -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null | head -n1)"
                [ -n "$lpid" ] && kill -9 "$lpid" 2>/dev/null || true
            fi
        fi
        sleep 0.5
        pwait=$((pwait + 1))
    done

    rm -f "$(_web_toolkit_root)/$WEB_PID_FILE" 2>/dev/null || true
    if [ -z "$pid" ] && [ "$waited" -eq 0 ] && [ "$pwait" -eq 0 ]; then
        log_info "Web UI server is not running."
    else
        log_success "Web UI server stopped (port $port freed)."
    fi
    return 0
}

# Action: status (show server state + health probe)
web_cmd_status() {
    local root pid port
    root="$(_web_toolkit_root)"
    pid="$(_web_server_pid)"

    echo ""
    echo -e "\033[1;36m================================================================================\033[0m"
    echo -e "\033[1;32m  TELUA WEB UI - SERVER STATUS\033[0m"
    echo -e "\033[1;36m================================================================================\033[0m"
    printf "  \033[1;37m%-14s\033[0m %s\n" "Toolkit root:" "$root"
    printf "  \033[1;37m%-14s\033[0m %s\n" "Server script:" "$root/$WEB_DIR_NAME/$WEB_SERVER_PY"

    if [ -n "$pid" ]; then
        port="$(_web_server_port)"
        printf "  \033[1;37m%-14s\033[0m \033[1;32mRUNNING (PID: %s)\033[0m\n" "State:" "$pid"
        printf "  \033[1;37m%-14s\033[0m \033[1;36mhttp://localhost:%s\033[0m\n" "URL:" "$port"
        if grep -q "LAN access" "$root/$WEB_LOG_FILE" 2>/dev/null; then
            local lan_ip
            lan_ip="$(_web_lan_ip)"
            printf "  \033[1;37m%-14s\033[0m \033[1;33m0.0.0.0 (all interfaces / LAN)\033[0m\n" "Bind:"
            printf "  \033[1;37m%-14s\033[0m \033[1;36mhttp://%s:%s\033[0m\n" "LAN URL:" "${lan_ip:-<host-ip>}" "$port"
        else
            printf "  \033[1;37m%-14s\033[0m %s\n" "Bind:" "127.0.0.1 (local only)"
        fi
        if command -v curl >/dev/null 2>&1; then
            if curl -sf "http://127.0.0.1:$port/api/ping" >/dev/null 2>&1; then
                printf "  \033[1;37m%-14s\033[0m \033[1;32mhealthy (/api/ping OK)\033[0m\n" "Health:"
            else
                printf "  \033[1;37m%-14s\033[0m \033[1;33mno response on /api/ping\033[0m\n" "Health:"
            fi
        fi
    else
        printf "  \033[1;37m%-14s\033[0m \033[1;31mSTOPPED\033[0m\n" "State:"
        printf "  \033[1;37m%-14s\033[0m Run: \033[1;33mtelua web start\033[0m\n" "Start:"
    fi
    echo -e "\033[1;36m================================================================================\033[0m"
    echo ""
    return 0
}

# Action: restart (stop + start, forwarding port/args to stop so target port is freed cleanly)
web_cmd_restart() {
    web_cmd_stop "$@"
    sleep 1
    web_cmd_start "$@"
}


# Action: log (tail the server log)
web_cmd_log() {
    local root
    root="$(_web_toolkit_root)"
    local log_file="$root/$WEB_LOG_FILE"
    if [ ! -f "$log_file" ]; then
        log_warn "No log file found at $log_file (server never started?)."
        return 0
    fi
    log_info "Tailing $log_file (Ctrl+C to exit)..."
    tail -n 40 -f "$log_file"
}

# Help for 'telua web'
show_web_help() {
    echo ""
    echo -e "\033[1;36m================================================================================\033[0m"
    echo -e "\033[1;32m  TELUA WEB — Config Manager Web UI (Flask)\033[0m"
    echo -e "\033[1;36m================================================================================\033[0m"
    echo -e "  Usage: \033[1;33mtelua web <action> [port] [-public]\033[0m"
    echo ""
    echo -e "\033[1;33mAVAILABLE ACTIONS:\033[0m"
    printf "  \033[1;36m%-28s\033[0m %s\n" "start [port] [-public]" "Launch the Web UI server (default: 127.0.0.1:$WEB_DEFAULT_PORT; -public binds 0.0.0.0)"
    printf "  \033[1;36m%-28s\033[0m %s\n" "stop" "Stop the background Web UI server"
    printf "  \033[1;36m%-28s\033[0m %s\n" "status" "Show server state (PID, port, bind, URL, health)"
    printf "  \033[1;36m%-28s\033[0m %s\n" "restart [port] [-public]" "Restart the Web UI server (pass -public for all interfaces)"
    printf "  \033[1;36m%-28s\033[0m %s\n" "log" "Tail the server log file"
    printf "  \033[1;36m%-28s\033[0m %s\n" "help" "Show this help message"
    echo ""
    echo -e "\033[1;33mWHAT YOU CAN DO IN THE UI:\033[0m"
    echo -e "  \033[0;90m-\033[0m Browse & edit every \033[1;37m*.config\033[0m / \033[1;37m*.json\033[0m file (apk.config, const_*.config, ...)"
    echo -e "  \033[0;90m-\033[0m Syntax validation before save (bash -n / JSON) + automatic \033[1;37m.bak\033[0m backups"
    echo -e "  \033[0;90m-\033[0m Switch \033[1;37mACTIVE_PROJECT\033[0m profile (same as \033[1;33mtelua -p <name>\033[0m)"
    echo -e "  \033[0;90m-\033[0m Live status: toolkit version, ADB devices, system RAM"
    echo -e "  \033[0;90m-\033[0m Run \033[1;37mbuild_apk.sh --info\033[0m diagnostics from the browser"
    echo ""
    echo -e "\033[1;36m--------------------------------------------------------------------------------\033[0m"
    echo -e "  \033[0;90mServer engine :\033[0m $WEB_DIR_NAME/$WEB_SERVER_PY (Flask backend)"
    echo -e "  \033[0;90mFrontend      :\033[0m $WEB_DIR_NAME/static/ (vanilla JS, no build step)"
    echo -e "  \033[0;90mEnv overrides :\033[0m TELUA_WEB_PORT=8788  TELUA_WEB_HOST=0.0.0.0  TELUA_WEB_SKIP_PIP=1"
    echo -e "\033[1;36m================================================================================\033[0m"
    echo ""
}

# Main command handler for 'telua web <action>'
handle_web_command() {
    local action="${1:-}"
    shift 2>/dev/null || true

    case "$action" in
        start|serve|run|up)
            web_cmd_start "$@"
            ;;
        stop|down|kill)
            web_cmd_stop
            ;;
        status)
            web_cmd_status
            ;;
        restart|reload)
            web_cmd_restart "$@"
            ;;
        log|logs)
            web_cmd_log
            ;;
        help|--help|-h|"")
            show_web_help
            ;;
        *)
            log_error "Unknown web action '$action'!"
            show_web_help
            exit 1
            ;;
    esac
}
