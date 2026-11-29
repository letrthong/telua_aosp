#!/bin/bash
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-10: Thong Le <letrthong@gmail.com> (Bash & Zsh Auto-completion Engine)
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
# telua_completion.sh - Tab Auto-completion for 'telua' and 'tel' CLI commands.
# Supports Bash (>= 4.0) and Zsh (via bashcompinit).
#
# To activate manually:
#   source /path/to/telua_aosp/src/telua_completion.sh
# Or install automatically via:
#   telua install
# ==============================================================================

# Enable bash completion compatibility in Zsh if needed
if [ -n "${ZSH_VERSION:-}" ]; then
    autoload -U +X bashcompinit 2>/dev/null && bashcompinit 2>/dev/null || true
fi

_TELUA_COMPLETION_FILE="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)/$(basename "${BASH_SOURCE[0]}")"
_TELUA_COMPLETION_MTIME="$(stat -c %Y "$_TELUA_COMPLETION_FILE" 2>/dev/null || stat -f %m "$_TELUA_COMPLETION_FILE" 2>/dev/null || echo 0)"

_telua_completions() {
    # Auto-reload completion script if modified on disk (e.g. after 'tel update' or git pull)
    if [ -n "${_TELUA_COMPLETION_FILE:-}" ] && [ -f "$_TELUA_COMPLETION_FILE" ] && [ -z "${_TELUA_COMP_RELOADING:-}" ]; then
        local cur_mtime
        cur_mtime="$(stat -c %Y "$_TELUA_COMPLETION_FILE" 2>/dev/null || stat -f %m "$_TELUA_COMPLETION_FILE" 2>/dev/null || echo 0)"
        if [ "$cur_mtime" != "${_TELUA_COMPLETION_MTIME:-0}" ]; then
            local _TELUA_COMP_RELOADING=1
            source "$_TELUA_COMPLETION_FILE" 2>/dev/null || true
            _telua_completions "$@"
            return $?
        fi
    fi

    local cur prev words cword
    if [ -n "${ZSH_VERSION:-}" ]; then
        # Zsh compatibility layer
        words=("${COMP_WORDS[@]}")
        cword=$COMP_CWORD
        cur="${words[cword]}"
        prev="${words[cword-1]}"
    else
        # Standard Bash
        cur="${COMP_WORDS[COMP_CWORD]}"
        prev="${COMP_WORDS[COMP_CWORD-1]}"
    fi

    # 1. Primary subcommands and global options
    local subcommands="build b test t sync reset init install info update replace car dump sec security java docs doc web crypto enc dec run multi my proj git docker network help version"
    local options="-p --profile --no-reboot --start-deploy --platform --repo-sync --repo-reset -y --yes --config --softlink --test-mode --ram-monitor --find-file --find-dir --find-text --replace -h --help -v --version"

    # Context-aware completion based on the previous word
    case "$prev" in
        docs|doc|--docs|--doc)
            local docs_actions="start serve sync metadata build upgrade sync-config check clean init help"
            COMPREPLY=($(compgen -W "$docs_actions" -- "$cur"))
            return 0
            ;;
        web|--web)
            local web_actions="start stop status restart log help"
            COMPREPLY=($(compgen -W "$web_actions" -- "$cur"))
            return 0
            ;;
        start|restart)
            if [ "${COMP_WORDS[1]:-}" = "web" ] || [ "${COMP_WORDS[1]:-}" = "--web" ]; then
                COMPREPLY=($(compgen -W "-public --public" -- "$cur"))
                return 0
            fi
            ;;
        crypto|--crypto)
            local crypto_actions="status check encrypt decrypt enc dec help"
            COMPREPLY=($(compgen -W "$crypto_actions" -- "$cur"))
            return 0
            ;;
        -t|--template)
            COMPREPLY=($(compgen -W "basic architecture minimal api" -- "$cur"))
            return 0
            ;;
        -p|--profile)
            local profiles="oem_service car_audio vehicle_service"
            local root_dir
            root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." 2>/dev/null && pwd)"
            local cfg_file=""
            local check_dir="$PWD"
            while [ "$check_dir" != "/" ] && [ "$check_dir" != "." ]; do
                if [ -f "$check_dir/apk.config" ]; then
                    cfg_file="$check_dir/apk.config"
                    break
                fi
                if [ -f "$check_dir/config/apk.config" ]; then
                    cfg_file="$check_dir/config/apk.config"
                    break
                fi
                check_dir="$(dirname "$check_dir")"
            done
            if [ -z "$cfg_file" ] && [ -n "$root_dir" ]; then
                if [ -f "$root_dir/config/apk.config" ]; then
                    cfg_file="$root_dir/config/apk.config"
                elif [ -f "$root_dir/apk.config" ]; then
                    cfg_file="$root_dir/apk.config"
                fi
            fi
            # The toolkit's own config/apk.config is the pristine template, not a
            # merged project config. When completing from it (e.g. 'telua init -p
            # <TAB>' inside the toolkit repo), merge in the personal overlay
            # (config/overlay/apk_overlays.config) exactly like 'telua init' does:
            # overlay branches first, then template-only branches appended.
            local cfg_is_template=0
            if [ -n "$cfg_file" ] && [ -n "$root_dir" ] && [[ "$cfg_file" == "$root_dir"/* ]]; then
                cfg_is_template=1
            fi
            if [ "$cfg_is_template" = "1" ]; then
                local overlay_file=""
                if [ -f "$root_dir/config/overlay/apk_overlays.config" ]; then
                    overlay_file="$root_dir/config/overlay/apk_overlays.config"
                elif [ -f "$root_dir/config/apk_overlays.config" ]; then
                    overlay_file="$root_dir/config/apk_overlays.config"
                fi
                if [ -n "$overlay_file" ]; then
                    local overlay_profiles
                    overlay_profiles=$(sed -n '/^case "\$ACTIVE_PROJECT"/,/^esac/p' "$overlay_file" 2>/dev/null | grep -E '^[[:space:]]*"[^"]+"\)' | sed -E 's/^[[:space:]]*"([^"]+)"\).*/\1/' | tr '\n' ' ')
                    if [ -n "$overlay_profiles" ]; then
                        profiles="$overlay_profiles"
                    fi
                fi
            fi
            if [ -n "$cfg_file" ] && [ -f "$cfg_file" ]; then
                local dynamic_profiles
                dynamic_profiles=$(sed -n '/^case "\$ACTIVE_PROJECT"/,/^esac/p' "$cfg_file" 2>/dev/null | grep -E '^[[:space:]]*"[^"]+"\)' | sed -E 's/^[[:space:]]*"([^"]+)"\).*/\1/' | tr '\n' ' ')
                if [ -n "$dynamic_profiles" ]; then
                    if [ "$cfg_is_template" = "1" ]; then
                        # Union: overlay profiles first, then template-only profiles
                        # (mirrors the branch merge performed by config_overlay.py).
                        local p
                        for p in $dynamic_profiles; do
                            case " $profiles " in
                                *" $p "*) ;;
                                *) profiles="$profiles $p" ;;
                            esac
                        done
                    else
                        profiles="$dynamic_profiles"
                    fi
                fi
            fi
            COMPREPLY=($(compgen -W "$profiles" -- "$cur"))
            return 0
            ;;
        sec|security|--sec|--security)
            local sec_actions="host status perm enforce avc privapp appops keystore policy root unroot remount disable-verity help"
            local config_dir sec_cfg
            config_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../config" 2>/dev/null && pwd)"
            sec_cfg="$config_dir/cli/const_security.config"
            [ ! -f "$sec_cfg" ] && sec_cfg="$config_dir/const_security.config"
            if [ -f "$sec_cfg" ]; then
                local dynamic_sec
                dynamic_sec=$(grep -E '^[[:space:]]*"[^:]+::' "$sec_cfg" 2>/dev/null | sed -E 's/^[[:space:]]*"([^[:space:]]+).*/\1/' | tr '\n' ' ')
                if [ -n "$dynamic_sec" ]; then
                    sec_actions="$dynamic_sec help"
                fi
            fi
            COMPREPLY=($(compgen -W "$sec_actions" -- "$cur"))
            return 0
            ;;
        car|--car)
            local car_actions="vol-up vol-down vol-mute ks ks-stop status help"
            # Try to read dynamic actions from const_car.config if present
            local config_dir car_cfg
            config_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../config" 2>/dev/null && pwd)"
            car_cfg="$config_dir/cli/const_car.config"
            [ ! -f "$car_cfg" ] && car_cfg="$config_dir/const_car.config"
            if [ -f "$car_cfg" ]; then
                local dynamic_car
                dynamic_car=$(grep -E '^[[:space:]]*"[^:]+::' "$car_cfg" 2>/dev/null | sed -E 's/^[[:space:]]*"([^[:space:]]+).*/\1/' | tr '\n' ' ')
                if [ -n "$dynamic_car" ]; then
                    car_actions="$dynamic_car help"
                fi
            fi
            COMPREPLY=($(compgen -W "$car_actions" -- "$cur"))
            return 0
            ;;
        dump|--dump)
            local dump_targets="audio car-service car-audio media battery activity help"
            local config_dir dump_cfg
            config_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../config" 2>/dev/null && pwd)"
            dump_cfg="$config_dir/cli/const_dumpsys.config"
            [ ! -f "$dump_cfg" ] && dump_cfg="$config_dir/const_dumpsys.config"
            if [ -f "$dump_cfg" ]; then
                local dynamic_dumps
                dynamic_dumps=$(grep -E '^[[:space:]]*"[^:]+::' "$dump_cfg" 2>/dev/null | sed -E 's/^[[:space:]]*"([^[:space:]]+).*/\1/' | tr '\n' ' ')
                if [ -n "$dynamic_dumps" ]; then
                    dump_targets="$dynamic_dumps help"
                fi
            fi
            COMPREPLY=($(compgen -W "$dump_targets" -- "$cur"))
            return 0
            ;;
        run|multi|--run|--multi)
            local run_groups="audio-cycle media-mute-cycle dev-prep remount-reboot audio-dump logcat-start logcat-stop net-up unittest help"
            local config_dir multi_cfg
            config_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../config" 2>/dev/null && pwd)"
            multi_cfg="$config_dir/cli/const_multi_cli.config"
            [ ! -f "$multi_cfg" ] && multi_cfg="$config_dir/const_multi_cli.config"
            if [ -f "$multi_cfg" ]; then
                local dynamic_groups
                dynamic_groups=$(grep -E '^[[:space:]]*"[^:]+::' "$multi_cfg" 2>/dev/null | sed -E 's/^[[:space:]]*"([^[:space:]]+).*/\1/' | tr '\n' ' ')
                if [ -n "$dynamic_groups" ]; then
                    run_groups="$dynamic_groups help"
                fi
            fi
            COMPREPLY=($(compgen -W "$run_groups" -- "$cur"))
            return 0
            ;;
        java|--java|clean-java|--clean-java|cleanjava)
            local clean_options="clean diff all report skill help"
            COMPREPLY=($(compgen -W "$clean_options" -- "$cur"))
            return 0
            ;;
        report)
            COMPREPLY=($(compgen -W "diff all help" -- "$cur") $(compgen -f -- "$cur"))
            return 0
            ;;
        my|proj|--my|--proj|--project|project)
            local my_actions="hello help"
            local config_dir
            config_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../config" 2>/dev/null && pwd)"
            local my_cfg="$config_dir/overlay/const_my_cli.config"
            [ ! -f "$my_cfg" ] && my_cfg="$config_dir/const_my_cli.config"
            [ ! -f "$my_cfg" ] && my_cfg="$config_dir/const_my_cli.config.example"
            if [ -f "$my_cfg" ]; then
                local dynamic_my
                dynamic_my=$(grep -E '^[[:space:]]*"[^:]+::' "$my_cfg" 2>/dev/null | sed -E 's/^[[:space:]]*"([^[:space:]]+).*/\1/' | tr '\n' ' ')
                if [ -n "$dynamic_my" ]; then
                    my_actions="$dynamic_my help"
                fi
            fi
            COMPREPLY=($(compgen -W "$my_actions" -- "$cur"))
            return 0
            ;;
        --platform)
            COMPREPLY=($(compgen -W "android qnx" -- "$cur"))
            return 0
            ;;
        --start-deploy|--test-mode|--ram-monitor)
            COMPREPLY=($(compgen -W "true false" -- "$cur"))
            return 0
            ;;
        --config|--softlink)
            # Default filesystem completion for paths
            COMPREPLY=($(compgen -f -- "$cur"))
            return 0
            ;;
    esac

    # Top-level completion (if typing options starting with '-', complete options, else subcommands + options)
    if [[ "$cur" == -* ]]; then
        COMPREPLY=($(compgen -W "$options" -- "$cur"))
    else
        COMPREPLY=($(compgen -W "$subcommands $options" -- "$cur"))
    fi
    return 0
}

# Register completion function for telua, tel, and direct script executions
complete -F _telua_completions telua tel build_apk.sh ./build_apk.sh 2>/dev/null || true
