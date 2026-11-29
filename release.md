# Telua AOSP Toolkit — Release Notes

- **Version:** `v2.11.0`
- **Release Date:** `2026-11-29`
- **Author & Maintainer:** Thong Le (`<letrthong@gmail.com>`)
- **License:** Apache License 2.0
- **Contribution History:**
  - Architecture & Domain Design: Thong Le (`<letrthong@gmail.com>`)
  - Implementation & Refactoring: Gemini 3.8 Pro & Gemini 4 Neon (Medium) — Google DeepMind

---

## Project Overview

**`telua_aosp` (`tel` / `telua`)** is an all-in-one developer workbench for **AOSP / Android Automotive (AAOS) / Embedded (QSSI, QNX, Yocto)** engineering:
- **Codebase Scale:** ~99,178 lines of source code (`102,846` lines including configs and documentation) across Python, JavaScript, CSS, Shell, and HTML.
- **Human-First Architecture:** All 13 Web Control Center tabs and CLI workflows operate **100% manually** even without AI; enabling the AI Agent (30 tools) layers intelligent automation directly on top.

### Autonomous AI Agent Capabilities
- **Code & Architecture:** read, search (`grep_search`, AST/outline perception), edit, and write source files with interactive diff approval (`write_file`, `edit_file`), plus automatic Git fix-branch creation (`create_git_fix_branch`), Git history/diff inspection, and GitHub issue filing.
- **Documentation Auto-Update:** read and update Sphinx / Markdown / RST documentation directly inside the active Docs workspace (`read_file`, `write_file`, `edit_file`), keeping architecture docs in sync with code changes.
- **Build, Deploy & Test Automation:** execute AOSP/AAOS builds, fast deploys, unit tests, `dumpsys`, `logcat`, and device diagnostics via `run_tel` and `get_aosp_project_info`.
- **Email, Chat, Calendar & Code Review:** summarize and draft/send emails (Gmail & Corporate Outlook), read/notify MS Teams & 2-way Telegram, inspect upcoming meetings, and analyze Gerrit CLs & `[UNRESOLVED]` review comments.
- **Tasks, BI & Self-Learning Knowledge:** manage `Today / 1–2w Sprint / 3M Roadmap` tasks, analyze BI Studio datasets and draw charts, run scheduled recurring workflows, and retrieve/save versioned A12–A16 knowledge in sharded ChromaDB.

---

## Highlights in `v2.11.0` (2026-11-29)

### 1. Enterprise & Personal AI Agent Integrations (30 Tools)
- **📧 Email (`⚙ Config → 📧 Email` with 2 sub-tabs):**
  - **Gmail (IMAP / SMTP):** connects via a 16-character Google App Password (no Google Cloud API key required), with a built-in step-by-step guide, Test Connection, Preview Inbox, Read-Only default, and Safe Mode.
  - **Corporate Outlook (Microsoft 365):** supports both **Microsoft Graph API** (Linux/Windows over HTTPS 443) and **Windows Outlook Desktop COM** (zero token setup), with **Draft-Only Mode** and **Safe Mode** enabled by default.
- **🔔 Messaging & Meetings Calendar:**
  - **Telegram:** added **`🔍 Get Chat ID`** button (queries `getUpdates`, auto-fills Chat ID, displays raw JSON, enabled only when a Bot Token is present).
  - **Microsoft Teams:** added **💬 MS Teams** sub-tab under `🔔 Notify`, supporting both **Workflows / Incoming Webhooks** and **Microsoft Graph API** (can reuse the Outlook Graph Token), plus `read_teams_messages` and `send_teams_message` tools.
  - **📅 Meetings Calendar in Tasks Tab:** displays upcoming Teams/Outlook meetings (Today / 7 / 14 days) with **`🎥 Join`** link, 1-click **`➕ To Task`**, and `read_calendar_events` tool.
- **📦 MCP & Knowledge (GitHub Private & Gerrit HTTPS):**
  - **GitHub Private Repos (PAT):** private token stored in `config/overlay/github_token.json` (git-ignored), per-source **`⬇ Clone` / `🔄 Pull`** buttons, authenticated via temporary `http.extraHeader` (never persisted to `.git/config` or logs).
  - **Gerrit HTTPS:** HTTP Credentials authentication (`/a/accounts/self`), optional **Verify SSL** toggle for internal corporate CAs, automatic HTTPS Git auth on Clone/Pull, plus `gerrit_list_changes` and `gerrit_get_change_detail` tools (changed files, CR/Verified labels, and `[UNRESOLVED]` review comments).
  - **Export / Import ZIP Bundle:** strict integrity validation of `manifest.json`, required archive files, per-file JSON schema, and item counts.
- **📊 BI Studio ↔ AI Agent:**
  - Added **`🤖 AI Analyze`** checkbox + **`→ AI Agent`** shortcut on the BI Studio toolbar (preserving 100% of manual chart configurations).
  - Added `bi_get_active_data` and `bi_add_chart` tools so the AI Agent can analyze active filtered datasets and append new charts to the dashboard.

### 2. Web UI, Themes & Usability
- **7 Eye-Friendly Themes:**
  - Added **`💻 VS Code (Dark Modern)`** and set it as the **default** first-visit theme.
  - Added **`☕ Warm Cream (Cozy Winter)`** for a soft, warm light palette.
  - Softened **Light (Warm Paper)**, **Ocean (Muted Slate Blue)**, and **Amethyst (Muted Twilight Purple)** to reduce glare.
- **Adaptive 3D Buttons & Tabs:** unified subtle 3D styling with theme-adaptive outer rims (light rim on dark themes, dark rim on Light / Warm Cream) across the top navigation tabs and AI Agent action buttons.
- **Tasks & Schedule Polish:**
  - Promoted **`📋 Tasks`** to the first tab (before `🤖 AI Agent`).
  - Standardized timestamps to **`dd/mm hh:mm:ss`** across Schedule, Task cards, Task details, and comments.
  - Injected live local date & time into the AI Agent system prompt and chat context (fixing hallucinated `due_date` values on AI-created tasks).

### 3. CLI, Security & Code Hygiene
- **CLI Web LAN Mode:** `tel web start -public` / `tel web restart -public` binds `0.0.0.0` and displays the **LAN URL** (defaults to `127.0.0.1` without `-public`), with Bash tab-completion.
- **NDA & Enterprise Safety:** all credentials (PAT, App Password, Graph Token, Gerrit HTTP Password, Bot Token) are isolated in `config/overlay/` (git-ignored); Read-Only, Draft-Only, Safe Mode redaction, and edit-diff approval are enabled by default.
- **Unified License Headers:** standardized `Copyright (C) 2026 Thong Le`, `Author & Maintainer`, and `Contribution History` headers across all `.py`, `.sh`, and `.js` source files.

---

## Quick Start / Upgrade

```bash
# Restart Web Control Center (localhost only: 127.0.0.1:8788)
tel web restart

# Or expose on all interfaces (LAN)
tel web restart -public
```
*(After restarting, press `Ctrl + Shift + R` in your browser to load the latest UI and themes.)*
