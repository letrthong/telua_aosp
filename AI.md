
# AI & LLM Agent Quick Reference (`AI.md`)

This document is specifically crafted for **AI Assistants, Autonomous Coding Agents, and LLMs** (e.g., Gemini, Claude, Cursor, Copilot, Antigravity) operating in this repository or in client AOSP workspaces.

When assisting a developer, **ALWAYS prefer using `telua` (or `./build_apk.sh`) commands** instead of manually typing long ADB or AOSP compilation commands.

---

## 1. System Overview & Golden Rules

- **Root Script**: `build_apk.sh` (aliased globally to `telua` via `./build_apk.sh --install`).
- **Target OS**: Linux (Ubuntu 20.04/22.04 LTS).
- **Domain**: AOSP & Android Automotive OS (AAOS) build orchestration, device deployment, and hardware diagnostics.

> [!IMPORTANT]
> **Defensive Rules for AI Agents:**
> 1. **Non-Interactive CI/Agent Execution**: When executing `--repo-reset`, ALWAYS pass the `-y` or `--yes` flag to bypass the interactive `[y/N]` prompt (e.g., `telua --repo-sync --repo-reset -y`).
> 2. **Config Protection**: Never commit or display sensitive decrypted config files (`dec_apk.config`, `dec_*.config`).
> 3. **Line Endings**: Always maintain Linux `LF` line endings for all script and config files.
> 4. **Executable Permissions (Git Mode 100755)**: When modifying or adding scripts from Windows/cross-platform hosts, ALWAYS enforce executable permissions in Git using `git update-index --chmod=+x build_apk.sh config_crypto.py config_overlay.py` so the files run immediately upon checkout on Linux without requiring manual `chmod`.

---

## 2. Directory & Configuration Structure

```
.
├── build_apk.sh              # Core orchestration engine & CLI entrypoint (aliases: telua, tel)
├── src/                      # 19 modular Bash domain scripts (telua_android.sh, telua_car.sh, ...)
├── python/                   # Python automation & static analysis scripts
│   ├── clean_java.py         # Google/AOSP Java Style auto-fixer
│   ├── unused_methods_report.py # 6-in-1 static Java analyzer
│   ├── config_overlay.py     # Smart overlay merger (merges config/overlay/apk_overlays.config)
│   └── config_crypto.py      # Private overlay encryption/decryption (Fernet AES)
├── web/                      # Config Manager, BI Studio, Hardware Power & AI Agent Web UI
│   ├── telua_web.py          # Flask application entrypoint & REST routing
│   ├── telua_web_bi.py       # Business Intelligence & multi-tab workbook engine
│   ├── telua_web_power_controls.py # Dual-output hardware relay control (Main Power + ACC)
│   ├── telua_web_aosp_jobs.py # Async AOSP `tel b` / `tel t` job runner + SSE live stream + AI auto-callback
│   ├── telua_web_docs.py     # Sphinx Docs blueprint facade + 4 modules (`telua_web_docs_{paths,convert,templates,preview}.py`)
│   ├── telua_web_logcat.py   # Realtime ADB Logcat SSE streaming, ring-buffer snapshot, event watcher & 2-way AI control
│   ├── ai/                   # AI Agent, Spec-Kit Flow, Bugs Triage & Hybrid RAG subsystem
│   │   ├── telua_web_ai.py   # Flask `ai_bp` core (hooks, token usage/pricing, provider config, guardrails & route registration)
│   │   ├── routes/           # Modular REST & SSE route handlers registered on `ai_bp`
│   │   │   ├── chat.py       # `/api/ai/chat`, SSE stream, `/compact`, `/session/new`, headless agent, `/inline-complete`, `/rename-suggest`
│   │   │   ├── mcp_ops.py    # MCP config import, `/mcp/sync*`, bundle export/import, `/chroma/train|query`, approval, HTTP `/mcp`
│   │   │   ├── mcp_sources.py # `/chroma/status`, `/mcp/config`, `/mcp/sources/*`, GitHub token, git-sync, `/vectordb/*`
│   │   │   └── integrations.py # Notify, Email/Outlook, MS Teams/Calendar, Gerrit, RTC, Trello, Confluence endpoints
│   │   ├── agent_tools.py    # Tool registry (`TOOL_EXECUTORS`), path guardrails, search cache/timeout guard & facade
│   │   ├── tools/            # Modular AI Agent tool implementations & schemas
│   │   │   ├── schemas.py    # `TOOL_SCHEMAS` (OpenAI / Anthropic JSON tool definitions)
│   │   │   ├── file_ops.py   # `run_tel`, `read_file`, staging writes, `grep_search`
│   │   │   ├── knowledge.py  # `search_knowledge` (with top-3 Code Graph enrichment), `query_code_graph` (`_CHAT_CTX` scope + `mermaid_kind`), `save_training_knowledge`, `get/list_telua_skills`
│   │   │   ├── aosp_jobs.py  # `trigger_aosp_job`, `read_aosp_job_log`, `list_tel_commands`
│   │   │   ├── logcat_tools.py # `read_logcat`, `watch_logcat`, `control_logcat` (2-way Tab Logcat sync)
│   │   │   ├── rst_docs.py   # Sphinx / reST / Mermaid validation, auto toctree & templates
│   │   │   ├── devops.py     # Git history/diff, GitHub issue & fix-branch tools
│   │   │   └── tasks_schedules.py # BI Studio, Visual Code, Tasks & Schedules tools
│   │   ├── telua_mcp_skill.py # MCP config/state/sync-status facade, hash checkpointing & job entrypoints
│   │   ├── mcp/              # Modular MCP sync & AOSP source-discovery subsystem
│   │   │   ├── sync_engine.py # `_run_sync_pipeline` (walker / reader / writer / parallel embedding / BM25s trigger)
│   │   │   ├── disk_and_purge.py # `get_vectordb_disk_usage`, `purge_removed_sources`, `prune_unused_vectordb_shards`, `serialize_mcp_source`
│   │   │   ├── aosp_discovery.py # `discover_aosp_subfolders`, `_estimate_indexable_dir_size`
│   │   │   ├── folder_tree.py # `_adaptive_split_folder_tree`, `list_source_subfolders`
│   │   │   ├── aosp_detect.py # `detect_aosp_version_from_path` (AOSP version / API level / branch)
│   │   │   └── scheduler.py  # Startup & periodic background sync scheduler
│   │   ├── db/               # Pluggable VectorDB, Hybrid Search & Code Graph layer (see `web/ai/db/DESIGN.md`)
│   │   │   ├── __init__.py   # Backend registry, atomic config save (`_CFG_LOCK` + `os.replace`) & wipe guards
│   │   │   ├── base.py       # Abstract `VectorDB` interface & shard key helpers
│   │   │   ├── chroma/store.py # Sharded ChromaDB, parallel Vector+BM25s RRF, safe `.corrupt-*` HNSW quarantine recovery, strict `delete_by_source`
│   │   │   ├── bm25_index.py # Per-shard BM25s index, off-lock disk load, async query rebuild, `merge_bm25_shard_hits` & `merge_hybrid_rrf`
│   │   │   ├── code_graph.py # Thin facade for 11-module SQLite Code Graph (Schema v12): `code_graph_{common,schema,scanner,extract,treesitter,mermaid,indexer,query,render,sync}.py` (2-pass per-class Java/Kotlin/C++ field scoping, C++ paired-header resolution, polymorphic callers)
│   │   │   ├── reranker.py   # Second-stage reranker (`heuristic` default / optional `cross_encoder` / `off`, env `TELUA_RERANK`)
│   │   │   ├── embeddings.py # Thread-local ONNX (`all-MiniLM-L6-v2` / `bge-m3`, `_BGE_POOL_GEN` cancel guard) & API embeddings
│   │   │   ├── weaviate/     # Optional Weaviate backend (HTTP 200 per-object/GraphQL error checks & `"key"` status)
│   │   │   ├── utils.py      # Query param resolution, chunk header stripping & metadata filter helpers
│   │   │   └── DESIGN.md     # Full DB & Code Graph architecture and data-safety design document
│   │   ├── mcp_code_tools.py # 5 HTTP MCP code-navigation tools (`read_file_chunk`, `find_references`, `git_history`, `list_symbols_in_file`, `search_by_error`)
│   │   ├── hash_store.py / sync_cleanup.py / sync_embed_window.py / mcp_git_sync.py / mcp_sync_snapshot.py
│   │   ├── ai_agent_session.py # Session tool cache, loop breaker & New Session reset
│   │   ├── telua_web_flow.py # Spec-Kit Flow `flow_bp` facade & `/api/flow/*` routes
│   │   ├── flow/             # Modular Spec-Kit Flow subsystem (`storage.py`, `templates.py`, `rst_export.py`, `runner.py`, `tools.py`) — atomic writes, HTTP 409 `expected_mtime` guard, confined `.rst` export & MCP handoff
│   │   ├── telua_web_bugs.py # Bugs & Logcat Triage `bugs_bp` facade & constants
│   │   ├── bugs/             # Modular Bugs & Logcat Triage subsystem (see `web/ai/bugs/DESIGN.md`)
│   │   │   ├── logcat_diff.py # ADB logcat pull & OK-vs-FAIL Drain-style diff engine
│   │   │   ├── dumpsys_compare.py # 3-step `Before → Action → After` dumpsys capture, diff & counter delta engine
│   │   │   ├── workflow.py   # 5-stage triage CRUD, Sphinx `.rst` export & AI bug tools
│   │   │   └── routes.py     # `/api/bugs/*` Flask routes registered on `bugs_bp`
│   │   ├── ai_gerrit.py      # Remote Gerrit HTTPS client with plain multi-line .diff/.txt disk cache & pagination
│   │   ├── code_structure_engine.py # Lexical brace-depth & AST chunker (Java/C++/Python/config + tiny-method coalescing)
│   │   └── ai_log.py         # Auto-reopen rotating debug logger (`logs/telua_ai_debug.log`, 5 MB x 3, git-ignored)
│   └── static/               # Web frontend UI (HTML, CSS, vanilla JS tabs)
├── logs/                     # Runtime debug logs (`telua_ai_debug.log`, `telua_web.log` — git-ignored)
├── ai_agent/data/            # Persistent sharded ChromaDB/BM25s (`shards/`) & Gerrit disk cache (`gerrit_cache/`, git-ignored)
├── repos/                    # External cloned MCP skills repositories (git-ignored, e.g. claude-code-java)
├── requirements.txt          # Python dependencies (cryptography, flask, sphinx, chromadb)
├── sphinx/                   # Sphinx Doc-as-Code modular template & build scripts
├── config/                   # Declarative global constant cheatsheets & project configs
│   ├── apk.config            # Project-specific active profile & lunch target
│   ├── ai_agent/             # Shared AI config (tracked): ai_providers(.template).json, mcp_skills_config.json
│   ├── target_power_state.json # Persistent hardware relay status & event log
│   ├── const_car.config      # AAOS car & audio key injection & test harness
│   ├── const_dumpsys.config  # System diagnostics & AAOS dumpsys targets
│   ├── const_security.config # Security, SELinux & permission diagnostics
│   ├── const_clean_java.config # Java cleaner & google-java-format settings
│   ├── const_multi_cli.config# Multi-command sequential pipelines / macros
│   ├── const_docker.config   # Docker & systemd service cheatsheet
│   ├── const_git.config      # Git & Google Repo cheatsheet
│   ├── const_network.config  # Linux ports & socket inspection cheatsheet
│   └── overlay/              # Personal / private configs (git-ignored plaintext, AES-encryptable)
│       ├── apk_overlays.config.example # Personal/private override template
│       ├── cli/const_my_cli.config.example # Personal pipeline template (telua my <action>)
│       ├── apk_overlays.config         # Local confidential project overrides (git-ignored)
│       ├── cli/const_my_cli.config     # Local personal pipeline macros (git-ignored)
│       ├── ai_agent/                   # Personal AI config & runtime state (git-ignored): const_ai.config,
│       │                               #   ai_providers.json (API keys), ai_guardrails.json, ai_token_usage.json,
│       │                               #   mcp_skills_private.json, mcp_skills_state.json, mcp_skills_hashes.json
│       └── enc_*.config                # Encrypted private overlay backups (tel enc / tel dec)
└── AI.md                     # This file (AI reference)
```

---

## 3. Intent-to-Command Mapping for AI Agents

When the user asks you to perform a task, map their intent to the corresponding `telua` command:

| User Intent | Recommended Command | Notes |
|---|---|---|
| **View General Help & Commands** | `telua` or `telua -h` | Displays primary subcommands, build options, and config paths |
| **Build & Deploy APK (Full Reboot)** | `cd <Target_Path> && tel b -y` (or `telua build`) | **Must `cd` into the target project directory first** (e.g. `AOSP_ROOT_DIR/<SOURCE_PATH>` or Target Path folder) before running `tel b` |
| **Switch Profile & Build** | `cd <Target_Path> && tel b -p <profile> -y` | Updates `ACTIVE_PROJECT` in `apk.config` and runs build from the project directory |
| **Fast Build & Deploy (No Reboot)** | `cd <Target_Path> && tel b --no-reboot -y` | Uses `stop && start` runtime framework restart |
| **Compile APK Only (No Push)** | `cd <Target_Path> && tel b --start-deploy false -y` | Skips ADB remount and device transfer |
| **Check Environment & Device Status** | `telua info` (or `telua --info`) | Verifies lunch target, module name, paths, and connected DUT |
| **Sync Source Code via Repo** | `telua --repo-sync` | Runs `repo sync` + executes post-sync hook |
| **Sync with Clean Reset** | `telua --repo-sync --repo-reset -y` | Hard resets dirty repos before sync (AI must pass `-y`) |
| **Run Unit Tests** | `cd <Target_Path> && tel t` (or `telua test` / `telua --test-mode true`) | **Must `cd` into the target project directory first** before running `tel t` |
| **Find & Replace Text Across Files** | `telua replace <old> <new> [path]` | Fast literal string replacement across directory or single file |
| **Clean Java Source Files** | `telua java [clean\|diff\|all\|path]` (alias: `telua clean-java`) | Strips trailing whitespace, expands tabs, normalizes `if (x)`, K&R braces & Google Java Style |
| **Report Unused Java Methods & Style** | `telua java report [diff\|all\|path]` (alias: `telua clean-java report`) | 6-in-1 read-only report: unused methods, unused params, whitespace, `google-java-format`, unused imports & unused private fields |
| **Link Java AI Skills** | `telua java skill` | Links `.skill/java/` knowledge base (`telua_skill` + `claude-code-java`) into workspace |
| **Config Manager & AI Web UI** | `telua web [start\|stop\|status\|restart\|log]` | Launches Flask Web UI with AI Agent, BI Studio & Power Switch |
| **Launch AI Autonomous Coding Agent** | `telua web start` → navigate to `http://<host>:5000` → **🤖 AI Agent** | Interactive agent loop with line-chunked file I/O, auto-coding & vector search |
| **Sync MCP Skills to ChromaDB** | Web UI → `⚙ Config` → `🔄 Sync to ChromaDB` (or `POST /api/ai/mcp/sync`) | RAM-aware adaptive parallel sync (`4G–320G+`), `as_completed()` 50-chunk commits, skips `assets/prebuilts/testdata` |
| **Bugs & Logcat Triage** | Web UI → **🐛 Bugs** (`POST /api/bugs/compare-logcat`) | 5-stage triage (`Evidence → Verify & Docs`) + in-memory 1-file / OK-vs-FAIL Drain-style diff + Sphinx `.rst` export |
| **AI Gerrit Code Review** | Web UI → **📋 Tasks → Review Tasks → 🤖 AI Review** | Remote Gerrit `.diff`/`.txt` cache + `start_line`/`max_lines` pagination + IBM RTC + VectorDB big-picture `.rst` |
| **Control Bench Relay Power** | Web UI → **⚡ Hardware Power** (or `POST /api/power/set`) | Toggles Main Power / ACC Ignition and logs power state |
| **Private Config Encryption** | `telua crypto [status\|enc\|dec]` (or `tel enc` / `tel dec`) | Checks, encrypts, or decrypts private configs in `config/overlay/` |
| **Sphinx Doc-as-Code Manager** | `telua docs [init -t <tpl>\|sync\|build\|clean\|start\|check]` | Initializes template (`basic`, `architecture`, `minimal`, `api`), syncs metadata & builds HTML |
| **Security & SELinux Diagnostics** | `telua sec [action]` | Controls SELinux (status, perm, enforce), dumps AVC denials & privapp |
| **Install Global CLI Alias & Completion** | `./build_apk.sh --install` | Adds `alias telua=...`, `alias tel=...`, and Tab Auto-completion into `~/.bashrc` |
| **Update Toolkit to Latest Main** | `telua update` | Pulls latest main commit with auto-recovery |

---

## 4. Android Automotive (AAOS) Car & Diagnostics
 
All commands execute directly on the target device via ADB shell (auto-checks device connectivity; immediately halts with `[ERROR] device offline: ...` if device is disconnected or offline):

### 4.1 AAOS Car & Audio Control (`telua car <action>` / `telua audio <action>`)
```bash
telua car                 # View interactive car & audio command list (alias: telua audio)
telua car vol-up          # Increase volume (AAOS CarInputService inject-key 24)
telua car vol-down        # Decrease volume (AAOS CarInputService inject-key 25)
telua car vol-mute        # Mute volume (AAOS CarInputService inject-key 164)
telua car ks              # Launch KitchenSink test application (device-offline verified)
telua car ks-stop         # Force-stop KitchenSink test application
telua car status          # List all registered CarService services (dumpsys car_service --list)
```

### 4.2 Dumpsys Diagnostics (`telua dump <target>`)
```bash
telua dump                # View interactive diagnostic target list
telua dump audio          # Dump standard Android AudioService
telua dump car-service    # Dump AAOS CarService state
telua dump car-audio      # Dump AAOS CarAudioService zones & context state
telua dump media          # Dump active MediaSession playback state
telua dump battery        # Dump battery charging status
telua dump activity       # Dump foreground Activity & window stack
```

### 4.3 Security & SELinux Diagnostics (`telua sec <action>` / `telua security <action>`)
```bash
telua sec                 # View interactive security command list (alias: telua security)
telua sec host            # Audit Linux host security, OS, limits, /tmp & developer hygiene
telua sec status          # Inspect target device SELinux mode, build type, secure & verity props
telua sec perm            # Set SELinux to Permissive mode (setenforce 0)
telua sec enforce         # Set SELinux to Enforcing mode (setenforce 1)
telua sec avc             # Dump SELinux AVC audit denials from logcat & dmesg
telua sec privapp         # Dump priv-app permissions & whitelist violations
telua sec appops          # Query AppOps restrictions and granted operations
telua sec keystore        # Dump Android Keystore service status
telua sec policy          # Dump DevicePolicyManager (DPM) state
telua sec root            # Restart adbd daemon with root privileges
telua sec remount         # Remount system partition as read-write
telua sec disable-verity  # Disable dm-verity partition verification
```

### 4.4 Java Code Hygiene (`telua clean-java`)
AI agents refactoring Java code should use this command to sanitize whitespace before committing:
```bash
telua clean-java          # Default: Cleans only Git modified/added .java files
telua clean-java all      # Recursively cleans all .java files across workspace
telua clean-java <path>   # Cleans a specific .java file or target directory
```

### 4.4b Unused Method, Parameter, Whitespace & Google-Java-Format Report (`telua clean-java report`)
Before deleting "dead" code or committing Java changes, verify with the 4-in-1 read-only report:
- **[1] Unused methods**: Searches usages across the file's module `src/` tree, ignoring strings/comments; skips constructors, `@Override`, interface/abstract methods, `main()`, `Object` overrides, and JUnit test code (`@Test`, `@RunWith`, `test/`/`androidTest/`).
- **[2] Unused parameters**: Lists parameters unused in their method body; fix with the `int /*paramName*/` comment-out idiom.
- **[3] Whitespace violations**: Read-only preview of what `telua clean-java` would fix (trailing whitespace, leading tabs, `if(x)` $\rightarrow$ `if (x)`, blank line runs, CRLF).
- **[4] google-java-format violations**: Read-only Google/AOSP Java Style check (`google-java-format` JAR/prebuilt + built-in Google Java Style analyzer).
```bash
telua clean-java report                       # Report all .java files under the CURRENT directory (default, read-only)
telua clean-java report diff                  # Report Git-modified .java files only
telua clean-java report all                   # Report all .java files in workspace
telua clean-java report <file.java>           # Report one specific file
```
The report is always saved to `./unused_java_report.txt` (override with `--out FILE` when calling the python helper directly).

### 4.5 Tab Auto-completion Engine (`src/telua_completion.sh`)
Supports both `telua` and short alias `tel` on Bash & Zsh:
```bash
./build_apk.sh --install  # Automatically installs both aliases & completion into ~/.bashrc
tel <Tab><Tab>            # Subcommands: build, b, test, t, car, dump, clean-java, docs, run, replace...
tel b -p <Tab><Tab>       # Profiles from apk.config: oem_service, car_audio, vehicle_service
tel docs init -t <Tab><Tab> # Sphinx templates: basic, architecture, minimal, api
tel car <Tab><Tab>        # Car actions: vol-up, vol-down, vol-mute, ks, ks-stop, status
tel dump <Tab><Tab>       # Dumpsys targets: audio, car-service, car-audio, media, battery...
tel docs <Tab><Tab>       # Docs actions: start, serve, sync, metadata, build, check, clean, init
tel run <Tab><Tab>        # Pipelines: audio-cycle, dev-prep, remount-reboot...
```

### 4.6 Sphinx Doc-as-Code Manager (`telua docs <action>` / `telua doc`)
```bash
telua docs init           # Initialize documentation project from template into ./docs (idempotent)
telua docs sync           # Validate formatting & auto-sync folders/sections into metadata.json
telua docs check          # Validate section file paths & image directives
telua docs build          # Merge sections & compile HTML into _build/html
telua docs start [8080]   # Auto-build (if needed), open default browser & start HTTP server
telua docs serve [8080]   # Alias for 'start'
telua docs clean          # Remove _build directory
```

### 4.7 Autonomous AI Agent, Tool Calling & Token Guardrails (`web/ai/`)

The toolkit provides an integrated tool-calling AI agent available in the Web UI (`tel web start` → **🤖 AI Agent**). It allows models (Anthropic Claude, OpenAI, local Ollama, or internal LiteLLM gateways) to analyze code, retrieve engineering skills, and perform autonomous coding directly in the workspace.

#### 4.7.1 Available Agent Tools (`TOOL_SCHEMAS`)

| Tool Name | Parameters | Purpose & Defensive Guardrails |
|---|---|---|
| `read_file` | `path` (str), `start_line` (int, def 1), `end_line` (int, def start+150) | Reads files in numbered chunks (`0001 \| line`). Prevents context explosion by capping reads to max 150 lines per turn. |
| `write_file` | `path` (str), `content` (str) | Writes or creates files in the repository. Path traversal outside repository root is strictly forbidden. |
| `edit_file` | `path` (str), `target` (str), `replacement` (str) | Surgically replaces an exact snippet inside an existing file without rewriting whole files. |
| `list_files` | `path` (str) | Lists directories and files (annotated with `[D]` or `[F]`). |
| `get_file_git_history` | `filepath` (str), `limit` (int, def 10, max 30) | Returns commit history (`hash \| date \| author \| subject`) of a specific file for regression analysis. |
| `get_commit_diff` | `commit_hash` (str), `filepath` (str, optional) | Inspects `git show --stat -p <hash>`. Output is automatically truncated at guardrail limit to prevent token blowup. |
| `run_tel` | `cmd` (str) | Runs shell/tel commands (e.g. `tel build`, `tel dump car-service`). Destructive commands (`rm -rf /`, `mkfs`, force pushes) are blocked. |
| `search_knowledge` | `query` (str), `n_results` (int, def 4) | Queries local persistent ChromaDB/BM25s hybrid vector store (`ai_agent/data`) with automatic top-3 Code Graph caller/callee enrichment. |
| `query_code_graph` | `symbol` (str), `direction` (`both`\|`callers`\|`callees`), `depth` (1..3), `mermaid_kind` (`""`\|`class`\|`sequence`\|`flowchart`\|`all`) | Queries SQLite Code Graph (definitions, callers, callees, inheritance/AIDL, `USES_TYPE`, polymorphic callers) and optionally appends ground-truth Mermaid diagrams. |
| `trigger_aosp_job` / `read_aosp_job_log` / `list_tel_commands` | `command`, `job_id`, `tail`, `category` | Starts async `tel b`/`tel t` jobs with Tab AOSP live SSE log streaming + AI completion callback, reads job logs, and discovers available `tel` CLI commands. |
| `read_logcat` / `watch_logcat` / `control_logcat` | `action`, `filter`, `pattern`, `tail` | 2-way synced ADB Logcat ring-buffer reader (with spam collapse), pattern watcher, and start/stop/clear/filter controller. |
| `save_training_knowledge` | `content` (str), `topic` (str), `source` (str) | Persists verified debugging solutions or architectural patterns permanently to disk. |
| `list_telua_skills` | `source` (str, optional), `category` (str, optional) | Lists pre-indexed MCP skills across `telua_skill` (Java_Android), `claude-code-java`, and custom sources. |
| `get_telua_skill` | `name` or `rel_path` (str) | Fetches the full markdown documentation and code examples of a specific skill. |
| `gerrit_list_changes` | `query` (str, def `status:open owner:self`), `limit` (int) | Queries Gerrit CLs via HTTPS REST API (use `status:open reviewer:self -owner:self` for team CLs awaiting review). |
| `gerrit_get_change_detail` | `change_id` (str) | Inspects CL metadata, commit message, auto-detected linked `RTC-...` IDs, changed files, Code-Review/Verified labels, and inline/unresolved comments. |
| `gerrit_get_change_diff` | `change_id` (str), `file_path` (str, opt), `context_lines` (int, def 8) | Fetches unified Before/After code diff directly from Gerrit over HTTPS (works without local checkout). |
| `gerrit_get_file_content` | `file_path` (str), `change_id` or `project`+`branch`, `parent` (bool), `start_line`/`end_line` | Fetches full file content (up to 250 lines/call) directly from Gerrit at CL patchset, parent, or repo branch — no local checkout needed. |
| `rtc_list_work_items` / `rtc_get_work_item` | `query`, `work_item_id`, `project_area`, `limit` | Queries IBM RTC (EWM) OSLC-CM work items (auto-filtered by UserID when `only_my_items=true`) and reads full details + recent comments. |
| `rtc_get_comments` / `rtc_add_comment` | `work_item_id`, `comment` | Fetches discussion comments from an IBM RTC ticket or posts a new comment (guarded by `allow_comment`, disabled by default). |
| `trello_list_cards` / `trello_create_card` | `board_id`, `list_id`, `name`, `desc` | Lists open Trello cards or creates a card (guarded by `allow_write`, disabled by default). |
| `sync_rtc_tasks` / `sync_trello_tasks` / `sync_gerrit_tasks` / `sync_all_external_tasks` | `query`, `limit` | Pulls work items/cards/CLs into **Tasks** (deduplicated; zero-LLM scheduled sync supported). |
| `speckit_list_features` / `speckit_read_context` | `slug` (str, opt), `stage` (str, opt) | Lists Spec-Kit features or reads `constitution.md`, `spec.md`, `plan.md`, `tasks.md` with exact on-disk artifact & AOSP workspace paths (also exposed on MCP for external AI handoff). |
| `speckit_write_artifact` | `slug` (str, opt), `stage` (`constitution`\|`spec`\|`plan`\|`tasks`\|`verify`), `content` (str), `append` (bool, opt) | Atomically writes/appends Spec-Kit Markdown artifacts into `config/overlay/speckit/<slug>/` and updates stage state & `spec_hash`. |
| `speckit_check_task` | `slug` (str, opt), `task_index` (int), `done` (bool) | Checks/unchecks a specific `- [ ]` item in `tasks.md` as implementation progresses. |
| `search_confluence` | `query` (str), `limit` (int, def 10), `cql` (str, opt) | Live CQL search on internal Confluence wiki (automatically applies Multi-Project OR filters from config). |
| `get_confluence_page` | `page_id` (str) | Reads a Confluence page converted to clean markdown. |
| `read_emails` / `send_email` | `provider` (`gmail`\|`outlook`), `query`, `limit` | Reads/searches emails or creates drafts/sends via Gmail IMAP/SMTP or Outlook Graph API / Desktop COM. |
| `read_teams_messages` / `send_teams_message` | `chat_id`, `message` | Reads or replies to MS Teams chats via Graph API or pushes alerts via Incoming Webhook. |
| `read_calendar_events` | `days` (int) | Fetches upcoming Outlook / MS Teams meetings via Microsoft Graph Calendar API. |

#### 4.7.2 Target Path (File / Folder) Auto-Coding Bar
In the Web UI header:
* Set `📁 Target Path (File / Folder)` to a relative workspace path (e.g. `src/com/android/car/` or `src/CarService.java`).
* Click **📖 Read / Scan**: The agent reads the file or scans directory structure.
* Click **⚡ Auto-Code**: Prompts the agent to consult relevant MCP skills, read target files, refactor or implement code with `write_file` / `edit_file`, and run compilation checks.

#### 4.7.3 Token Shield & Infinite Loop Protection (Guardrails)
To prevent runaway token costs and infinite agent loops:
1. **Loop Breaker Shield:** If the Agent attempts to invoke the exact same tool with identical arguments 2 or more times in a single turn, the loop breaker automatically intercepts the call with a synthesis directive, halting the loop.
2. **Max Iterations Cap:** Each user turn is strictly capped at a configurable number of tool turns (default 5 steps).
3. **Chunked Line Reading:** Enforces reading in ranges (default 150 lines) so 3,000+ line files do not consume 30,000+ tokens in one turn.
4. **Monthly Token Usage Tracking & Retention:**
   - Logs prompt tokens, completion tokens, total tokens, and request counts per month in `config/overlay/ai_agent/ai_token_usage.json`.
   - Automatically retains the current month and up to 5 previous months (2–6 months history).
   - Displayed in the UI via metric summary cards and a historical monthly breakdown table.

#### 4.7.4 Public vs Private Knowledge Isolation & Embedding Architecture
* **Configured Knowledge Sources (Recommended Repositories):**
  - **`telua_skill`** — https://github.com/letrthong/telua_skill (`repos/telua_skill/Java_Android`): AAOS / Android rules, Vehicle HAL, Power HAL, CarAudioService, AIDL/Binder & architecture templates.
  - **`claude-code-java`** — https://github.com/decebals/claude-code-java (`repos/claude-code-java`): Java concurrency, Spring Boot, JPA performance, Clean Code, Security & SOLID skills.
  - **`telua_work_experience`** — https://github.com/letrthong/telua_work_experience (`project: work_experience`): Lessons learned, debugging playbooks & real-world troubleshooting experience.
* **Public vs Private Isolation:**
  - Public sources are tracked in `config/ai_agent/mcp_skills_config.json` for team collaboration.
  - Private sources are isolated in `config/overlay/ai_agent/mcp_skills_private.json` (`.gitignore`), preventing NDA/proprietary leakage.
  - Web UI allows toggling visibility directly with a single click.
* **Source-as-Code Vector DB, Auto-Split Sharding & Adaptive Subfolder Splitting:**
  - `ai_agent/data/shards/` is kept in `.gitignore` to prevent binary repository bloat and Git merge conflicts.
  - **3-Layer Incremental Skip**: Git Fast-Path (unchanged clean `HEAD`) → per-subfolder `(mtime, size)` snapshot (`mcp_skills_snapshots.json`) → MD5 hash (`mcp_skills_hashes_*.json`).
  - **Auto-Split Sharding (`__p1..__pN`, default `> 30 MB`)**: large sources (e.g. 300 MB `frameworks/base`) automatically split into isolated part shards (`<project>__<version>__p1..__pN`) and sync part-by-part:
    - Finished parts **preserve their hashes** on incremental sync / resume (only truly empty parts with 0 chunks on disk are re-indexed).
    - During active sync, `ChromaVectorDB.query()` uses a **non-blocking 0.25s lock skip** on the single busy writing part so all other finished parts answer immediately in `< 1s`.
    - Single-source **Regenerate** (`POST /api/ai/mcp/sources/<key>/reindex`) purges in the background (returns `202` immediately), updates `IS_SYNC` → `READY` live, and scopes post-sync BM25s warmup to ONLY the regenerated shard(s).
  - **Adaptive Subfolder Splitting (`📂` button on each source card / `GET /api/ai/mcp/sources/<key>/folders?target_mb=0`)**:
    - Single-pass tree scan (`_adaptive_split_folder_tree`) with auto-relative target `clamp(total_bytes / 6, 15 MB .. 60 MB)` (or `Top-level only` / `~20 / 40 / 60 MB`).
    - Automatically unwraps single-child wrapper chains (e.g. `services/core/java/com/android/server/{wm,am,audio}`) so users can inspect per-folder status/size and split selected folders into independent Knowledge Sources without rigid 30 MB cuts.
  - **Per-Source Sync Date & Rotating Debug Logs (`logs/`, git-ignored)**:
    - Each Knowledge Source tracks `last_synced_at` (updated only when that source actually writes chunks).
    - `logs/telua_ai_debug.log` (5 MB × 3 rotating via `web/ai/ai_log.py`) records `[API 500]` tracebacks, `[Slow API]` (`>= 2s`), `[Telua Purge]`, `[Telua Sync]` (`START / EVICT_HASHES / SOURCE_ENTER / SOURCE_PLAN / PART_ENQUEUE / PART_DONE / PROGRESS / LOOP_WARNING / STALL_WARNING / DONE`), and `[Telua BM25s]`.
    - `logs/telua_web.log` captures unbuffered (`python -u`) Flask server stdout/stderr (`tel web log`).
* **Symmetric Read & Write Embedding Model (`all-MiniLM-L6-v2`):**
  - Uses the default local ONNX embedding model (384 dimensions, ~80 MB) on CPU (~5 ms inference).
  - Cost is $0 and runs 100% offline without API tokens.
  - Write (`sync_skills_to_chroma`) and Read (`_tool_search_knowledge`) share the exact same embedding model, guaranteeing mathematical vector space consistency.
* **Second-Stage Reranker (`web/ai/db/reranker.py`, Web UI: `⚙ Config → 🗄️ VectorDB → 🎯 Reranker`, `POST /api/ai/vectordb/reranker`):**
  - **Disabled by default (`enabled: false` / `off`)** — pure RRF order preserved unless explicitly enabled in `config/overlay/ai_agent/ai_vectordb.json` (or overridden via env `TELUA_RERANK=heuristic|cross_encoder|off`). Switching requires no DB wipe or re-index.
  - Pipeline when enabled: `Vector hits + BM25s hits → merge_hybrid_rrf (wide pool = pool_multiplier × top-N, default 3×, max 60) → rerank_hits → top-N`. Applies to `hybrid` mode only (`keyword` / `vector` modes are unchanged).
  - `heuristic` (zero dependencies, <1 ms): blends 35% normalized RRF score with 65% code-aware features — query-token coverage (camelCase / snake_case split), exact / partial `symbol_name` match, exact `rel_path` stem/dir match, and chunk-type prior (`method_symbol` > `text_range` > `class_context`).
  - `cross_encoder`: optional `sentence_transformers.CrossEncoder` (`reranker.model` / `TELUA_RERANK_MODEL`, default `BAAI/bge-reranker-v2-m3`), lazy-loaded; silently falls back to `heuristic` if unavailable.
  - Each reranked hit gets `rerank_score` and `reranker` (`heuristic` | `cross_encoder`); never drops hits other than truncating to top-N, and any internal error returns the original RRF order.
  - Chunking is already structure-aware (`CodeStructureEngine.chunk_code_for_vector_db` for source files, `chunk_config_for_vector_db` for `.bp/.xml/.rc/.mk/.te`): one chunk per method/symbol with class + file header context, so the reranker relies on `symbol_name`, `chunk_type` and `rel_path` metadata — keep those fields when changing the chunkers.
  - Tests: `tests/test_reranker.py` (unit) — run `python -m unittest tests.test_reranker`.

#### 4.7.5 Gerrit Review Workflow (5-Layer Deep Review), GitHub PAT, Confluence Cache & MS Teams / Outlook Sync
* **Gerrit Code Review — 5-Layer Deep Review Protocol (`web/ai/ai_gerrit.py`, config: `config/overlay/ai_agent/ai_gerrit.json`):**
  - Never judge logic from a diff hunk alone (a locally "clean" diff can still cause deadlocks, caller regressions, or spec violations). Always execute the **5-Layer Deep Review**:
    1. **Full File Context (Before & After):** Call `gerrit_get_change_detail` → `gerrit_get_change_diff` → `gerrit_get_file_content` (both current patchset and `parent=True`, or local `read_file`) to inspect full class state, locks/mutexes, lifecycle, and error paths.
    2. **Cross-File Impact & Callers:** Use `grep_search` (on local AOSP source) or `gerrit_get_file_content(project, branch)` to inspect callers, callees, AIDL/interface contracts, and shared state affected by the change.
    3. **Spec, Docs & Skill Baseline:** Query Vector DB (`search_knowledge`) and MCP skills (`get_telua_skill`, e.g. `Java_Android`) to cross-check against Sphinx architecture docs, coding conventions, and known project pitfalls.
    4. **Git History / Regression Check:** When local repo is available, use `get_file_git_history` / `get_commit_diff` on modified lines to verify the CL does not accidentally revert or break a prior bugfix/workaround.
    5. **Test Coverage & Unverified Assumptions:** Check whether unit tests cover the new/changed paths; explicitly list any runtime/hardware assumptions or questions the CL author must confirm instead of guessing.
  - **`allow_review_docs` flag (default `True`):** When enabled, the agent creates or overwrites Sphinx `.rst` review reports (using **`.. mermaid::`** for `sequenceDiagram`, `graph TD`/`LR`, `classDiagram`, `pie`, `xychart-beta` matching `sphinx/templates/review/review/cl_sample.rst`; `_validate_rst_mermaid_blocks()` blocks unquoted Mermaid labels and fabricated `.. code-block:: text/tex` ASCII diagrams) inside `review/<MM-YY>/` of **`Active_Docs_Dir`** and auto-links `review/index.rst` + root `index.rst`. Whenever a Gerrit CL references `RTC-<id>`, the agent calls `rtc_get_work_item` to verify code compliance against the original IBM RTC requirement and includes a **Requirement Verification (IBM RTC)** section.
  - **Review Tasks Tracking (`Tasks → 🔍 Review Tasks`):** Maps Gerrit votes accurately (`0` → `Pending (0)`, `+1` → `Reviewing (+1)`, `-1/-2` → `Changes Req (-1/-2)`, `+2` → `Approved (+2)`, `MERGED` → `Merged`) and displays branch chips (`🌿`).
* **Flow · Spec-Kit (Spec-Driven Development Engine, `web/ai/telua_web_flow.py`, storage: `config/overlay/speckit/`):**
  - 7-stage SDD pipeline (`01 Constitution` → `02 Specify & Clarify` → `03 Plan` → `04 Tasks` → `05 Implement` → `06 Build & Verify` → `07 Review & Docs`) with optional shallow clone (`--depth 1`) of `github/spec-kit` into `config/overlay/speckit/upstream/`.
  - Supports creating features from IBM RTC, Current Tasks, Gerrit CL, or Custom briefs; detects mid-flight requirement changes via `spec_hash` (`⚠ Outdated`); scales to 100+ features via Full-Text Search, Status/Project filters, `⭐ Pin`, and `📦 Archive`; runs real `tel b` / `tel b -n` / `tel t` with a 3-retry AI Auto-Fix guard; and deterministically exports Markdown artifacts to Sphinx `.rst` (`<Active_Docs_Dir>/specs/<slug>.rst`) with zero LLM tokens.
* **Bugs & Logcat Triage (`web/ai/telua_web_bugs.py`, `web/ai/bugs/`):**
  - 5-stage triage (`01 Evidence` → `02 Triage` → `03 Root Cause` → `04 Fix & Test` → `05 Verify & Docs`), in-memory 1-file / OK-vs-FAIL Drain-style logcat diff (`bugs/logcat_diff.py`), and Sphinx `.rst` export (`bugs/workflow.py`).
  - **Recommended Android On-Device Repro & Sync Integration Pattern (`ShellCommand` + `adb logcat`)**:
    - For built/deployed Android services where `atest` mocks cannot catch concurrency/IPC/HAL sync bugs, combine `adb logcat -c` + deterministic triggers via **`adb shell cmd <service> <action>`** (`ShellCommand` for `ServiceManager` services) or **`adb shell dumpsys activity service <pkg>/<ServiceClass> <args>`** (`Service.dump()` for regular APK services), plus AAOS triggers (`adb shell cmd car_service inject-vhal-event / inject-key`).
    - Supports sequential 2-event repro (`cmd <svc> event-a && sleep 0.2 && cmd <svc> event-b`) and concurrent race-condition repro (`cmd <svc> event-a & cmd <svc> event-b & wait`), feeding captured OK vs FAIL logcats straight into **🐛 Bugs → Compare Logcat**.
    - **Security Guard**: always restrict debug trigger commands to `Build.IS_DEBUGGABLE` (`userdebug`/`eng`) and `SHELL_UID`/`ROOT_UID` so they are never exposed on `user` builds.
* **IBM RTC (`web/ai/ai_rtc.py`) & Trello (`web/ai/ai_trello.py`):**
  - IBM RTC supports `jazz_form` (with Basic fallback), `basic`, `cookie`, and `bearer` auth, `verify_ssl` (default `True`), `only_my_items` (default `True`, cached in browser `localStorage`, pinned & highlighted at the top of **Current Tasks**), comment fetching (`rtc_get_comments`), and guarded comment posting (`allow_comment`, default `False`).
  - Trello supports board/list sync into **Current Tasks** and Read-Only guard (`allow_write`, default `False`).
* **Confluence Wiki Cache & Multi-Project Filters (`web/ai/ai_confluence.py`, config: `config/overlay/ai_agent/ai_confluence.json`):**
  - Supports multiple OR-combined `project_filters` (Space Key, Root Page ID/URL `ancestor`, Title/Prefix, Label) for both live `search_confluence` and `⬇ Sync Cache`.
  - Local markdown cache at `ai_agent/data/confluence_cache/` with configurable `cache_ttl_hours` (default `168` = 7 days, max `720` = 30 days).
  - `POST /api/ai/confluence/sync` automatically prunes expired cache files (> TTL) before refreshing; `POST /api/ai/confluence/cache/clear` clears all cached pages.
* **MS Teams & Outlook 2-Way Graph Token Sync (`web/ai/ai_teams.py`, `web/ai/ai_email.py`):**
  - MS Teams supports `connection_mode`: `webhook` | `graph_api` | `both`.
  - Saving a Microsoft Graph `access_token` in either Outlook (`ai_email.json`) or MS Teams (`ai_teams.json`) automatically syncs 2-way when `reuse_outlook_token` is enabled.

---

## 5. Sequential Macro Pipelines (`telua run <group>`)

Execute multi-command sequences with automatic fail-fast safety (stops immediately if any step returns non-zero):

```bash
telua run                 # List all registered pipeline groups and their steps
telua run dev-prep        # Sequence: adb root -> adb remount -> enable debug log tags
telua run audio-cycle     # Sequence: stop KS -> sleep -> start KS -> test vol up/down
telua run remount-reboot  # Sequence: adb root -> adb remount -> adb reboot
telua run audio-dump      # Sequence: dumpsys audio -> car_audio -> media_session
```

*Note: `telua multi <group>` is an alias for `telua run <group>`.*

---

## 6. Developer Cheatsheets

Quick lookup commands for common developer questions:
```bash
telua docker              # Display Docker container & systemd management commands
telua git                 # Display Git status, commit, branch & log cheatsheet
telua network             # Display Linux open ports, ss, netstat & lsof commands
```

---

## 7. Fast Search & Replace Utilities

AI agents should use these built-in helpers when investigating or refactoring codebases:
```bash
./build_apk.sh --find-file "<pattern>" [path]   # Find files matching pattern (e.g. "*.bp")
./build_apk.sh --find-dir "<pattern>" [path]    # Find directories matching pattern
./build_apk.sh --find-text "<text>" [path]      # Grep text string inside files
telua replace "<old_text>" "<new_text>" [path]  # Fast literal text replacement across files/dir
./build_apk.sh --git-diff                       # Show diff of the last git commit
./build_apk.sh --git-amend                      # Amend staged changes to the last commit
```

---

## 8. Configuration File Handling

1. **Active Configuration (`apk.config`)**:
   - `ACTIVE_PROJECT`: Project profile identifier (e.g., `"oem_service"`, `"car_audio"`).
   - `MODULE_NAME`: Module identifier compiled by `m <MODULE_NAME>`.
   - `CONFIG_TARGET_PRODUCT` & `CONFIG_TARGET_BUILD_VARIANT`: Target lunch combination.
   - `APK_DEPLOY_PATH`: Target destination on device (e.g., `/system/priv-app/OemService`).
   - `DEBUG_LOG_TAGS`: List of tags enabled with `persist.log.tag.<TAG>=DEBUG`.

2. **Private Overlay Secrets Protection (`tel crypto` / `python/config_crypto.py`)**:
   - Check status: `tel crypto` (or `tel crypto status`)
   - Encrypt: `tel enc <password>` -> `config/overlay/enc_apk_overlays.config`, `config/overlay/enc_const_my_cli.config`
   - Decrypt: `tel dec <password>` -> `config/overlay/apk_overlays.config`, `config/overlay/const_my_cli.config`

---

## 9. Error Troubleshooting for AI Agents

| Error / Exit Code | Cause | Recommended AI Action |
|---|---|---|
| `Could not find the 'android' root directory` | Working directory is outside AOSP tree | Check ancestor directories; ensure script/link is inside an `android/` tree |
| `Cannot find 'build/envsetup.sh'` | CWD does not match Qualcomm `android/qssi` tree | Check `$AOSP_TOP_REL_PATH` in `apk.config` |
| `Device is running a 'user' build` | Target device has secure production build | Inform the user that `userdebug` or `eng` image is required |
| `Fast restart failed ... did not come back` | System crash during `stop && start` | Fall back to full device reboot: run without `--no-reboot` |
| `Exit code 1` in pipeline | A step in `telua run` failed | Inspect failing step output; verify ADB connectivity |

### Bug-Location Quick Map (Where to Look First)

| Symptom / Area | Primary File(s) | Related Test(s) |
|---|---|---|
| **Chat / SSE streaming / compact / inline-complete** | `web/ai/routes/chat.py`, `web/ai/llm_providers.py`, `web/ai/ai_agent_session.py` | `tests/test_ai_modules.py`, `tests/test_telua_web_code.py` |
| **VectorDB search ranking / hybrid RRF / rerank** | `web/ai/db/chroma/store.py`, `web/ai/db/bm25_index.py`, `web/ai/db/reranker.py`, `web/ai/tools/knowledge.py` | `tests/test_reranker.py`, `tests/integration/test_search_quality_benchmark.py`, `tests/integration/test_rerank_noise_benchmark.py` |
| **DB sync stuck, deleted files, stale BM25, RAM** | `web/ai/mcp/sync_engine.py`, `web/ai/sync_cleanup.py`, `web/ai/hash_store.py`, `web/ai/telua_mcp_skill.py` | `tests/test_sync_cleanup.py`, `tests/test_sync_delete_retry.py`, `tests/test_bm25_stale_snapshot.py`, `tests/test_bm25_paged_sync.py` |
| **Disk usage, shard prune, source purge/folders** | `web/ai/mcp/disk_and_purge.py`, `web/ai/mcp/folder_tree.py`, `web/ai/mcp/aosp_discovery.py` | `tests/test_ai_modules.py` |
| **Tool schema mismatch / file/grep/git/Sphinx tools** | `web/ai/agent_tools.py`, `web/ai/tools/schemas.py`, `file_ops.py`, `rst_docs.py`, `devops.py`, `tasks_schedules.py` | `tests/test_config_paths_sync.py`, `tests/test_telua_devops.py`, `tests/test_telua_web_docs.py` |
| **API 404/500 on MCP / Gerrit / Confluence / Teams / Email** | `web/ai/routes/mcp_ops.py`, `web/ai/routes/mcp_sources.py`, `web/ai/routes/integrations.py` | `tests/test_config_paths_sync.py`, `tests/test_ai_integrations.py` |
| **Spec-Kit Flow (CRUD, 409 conflict, templates, RST export, MCP handoff)** | `web/ai/telua_web_flow.py`, `web/ai/flow/{storage,templates,rst_export,runner,tools}.py`, `web/static/js/tab_flow.js` | `tests/test_telua_web_flow.py` |
| **Code Graph (false callers, C++ headers, Mermaid, tree-sitter)** | `web/ai/db/code_graph_{extract,treesitter,query,mermaid,indexer,schema}.py` | `tests/test_code_graph.py`, `tests/test_code_graph_samples.py`, `tests/test_search_stack_on_samples.py` |
| **Async AOSP build/test jobs & Logcat 2-way sync** | `web/telua_web_aosp_jobs.py`, `web/telua_web_logcat.py`, `web/ai/tools/{aosp_jobs,logcat_tools}.py` | `tests/test_aosp_jobs.py` |
| **Missing / rotated debug logs** | `web/ai/ai_log.py` (`logs/telua_ai_debug.log`, `logs/telua_web.log`) | `tests/test_ai_log.py` |
