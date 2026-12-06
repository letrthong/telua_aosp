# Telua Spec-Kit Integration Design (`Flow` Tab Replacement)

> **Status**: Draft Design (Pending Review)  
> **Target Module**: Tab **Flow** (`web/static/index.html` `#view-flow`, `web/static/js/tab_flow.js`, `web/ai/telua_web_flow.py`)  
> **Reference**: [GitHub Spec Kit](https://github.com/github/spec-kit) — Spec-Driven Development (SDD)

---

## 1. Objective & Scope

Replace **100% of the simulated frontend demo** currently in the **Flow** tab (`Random Live`, `Run Demo`, `Run Retry`, `setTimeout` animations, hardcoded logs) with a **real Spec-Kit (Spec-Driven Development) workflow engine** deeply integrated with Telua's existing live tools:

- **IBM RTC** (requirement & comment ingestion)
- **Confluence & VectorDB & MCP Skills** (architecture specs & coding guidelines)
- **AI Agent & Visual Code** (structured spec/plan/task generation & surgical code edits)
- **AOSP Runner & Logcat** (`tel b`, `tel deploy`, `tel t`, crash/ANR verification + real compile/test retry loop)
- **Sphinx Docs & Tasks** (export `.rst` reports and sync actionable checklists)

---

## 2. What Will Be Removed (Demo Cleanup)

| File | Demo Code to Remove |
| :--- | :--- |
| `web/static/js/tab_flow.js` | `FLOW_STAGES` hardcoded `demoLogs`, `startFlowRandomLive()`, `toggleFlowRandomLive()`, `stopFlowRandomLive()`, `runFlowDemo()`, `stepFlowOnce()`, `resetFlowDemo()`, `_sleep()` |
| `web/static/index.html` (`#view-flow`) | Demo buttons (`#btn-flow-random`, `#btn-flow-run-ok`, `#btn-flow-run-retry`, `#btn-flow-step`, `#btn-flow-reset`) and fake `#flow-demo-log` |
| `web/static/style.css` | Any unused demo-only animation classes (keep clean pipeline stage card & arrow styles) |

---

## 3. Core Architecture: Spec-Kit++ for Telua

```mermaid
flowchart LR
    C["01 Constitution<br/>Project Rules & Skills"] --> S["02 Specify & Clarify<br/>RTC / CL / Prompt -> spec.md"]
    S --> P["03 Plan<br/>AST + Docs -> plan.md"]
    P --> T["04 Tasks<br/>Checklist -> tasks.md"]
    T --> I["05 Implement<br/>AI Agent + Visual Code"]
    I --> V["06 Build & Verify<br/>tel b / deploy / tel t"]
    V -->|Pass| R["07 Review & Report<br/>Sphinx .rst / RTC Sync"]
    V -->|Fail: Auto-Fix Loop| I
```

### Stage-by-Stage Breakdown

| Stage | Spec-Kit Artifact | Real Telua Integration | Human Gate |
| :--- | :--- | :--- | :--- |
| **01 📜 Constitution** | `constitution.md` | Project-wide non-negotiable rules (architecture, coding style, locking, unit-test safety). Auto-combines with **VectorDB** & **MCP Skills**. | Edit once per project |
| **02 📋 Specify & Clarify** | `<slug>/spec.md` | Auto-pulls from **IBM RTC** (`rtc_get_work_item` + `rtc_get_comments`), **Gerrit CL**, **Task**, or free-form prompt. AI lists explicit **Clarification Questions** for ambiguities before planning. | Approve Spec & answer questions |
| **03 📐 Plan** | `<slug>/plan.md` | AI inspects real target files (`grep_search`, AST `read_file`), **Confluence** (Multi-Project Filter), and **Sphinx Docs** to produce technical blueprint + Mermaid sequence/impact diagram + exact file list. | Approve Blueprint |
| **04 ☑️ Tasks** | `<slug>/tasks.md` | Breaks `plan.md` into ordered, atomic `[ ]` checklist items (dependencies first, tests last). Optional 1-click sync into **Tasks → Current Tasks**. | Review / reorder checklist |
| **05 💻 Implement** | Real source files + `tasks.md` updates | AI executes checklist items one by one (or selected item) using `read_file` / `edit_file` / `write_file`, strictly following `constitution.md` + `spec.md` + `plan.md`. Opens modified files in **Visual Code**. | Inspect diff in Visual Code |
| **06 🔨 Build & Verify** | `<slug>/verify.md` | Runs real **`tel b`** (compile), optional **`tel deploy` + Logcat** check, and **`tel t`** (unit tests) with live streamed output. On compile/test failure, 1-click **🔁 Send Error to AI** loops back to Stage 05. | Verify green build & tests |
| **07 📝 Review & Report** | Sphinx `.rst` + RTC/Task update | Generates verified **Sphinx `.rst`** report (Requirement vs. Implementation table + Mermaid diagrams) into `Active_Docs_Dir` and optionally posts summary comment to **IBM RTC** (if `allow_comment` is enabled). | Final sign-off |

---

## 4. Storage Layout (Version-Controlled & Private-Safe)

```text
<SPECKIT_ROOT>/                      # Default: config/overlay/speckit/ (or <Active_Docs_Dir>/specs/)
├── constitution.md                  # Global/project non-negotiable engineering rules
└── <feature-slug>/                  # e.g. rtc_10042_fix_state_reset/
    ├── meta.json                    # {slug, title, source_type, rtc_id, gerrit_cl, stage_states, created_at, updated_at}
    ├── spec.md                      # Stage 02: Functional specification & Clarifications
    ├── plan.md                      # Stage 03: Technical architecture, files & Mermaid diagrams
    ├── tasks.md                     # Stage 04: Ordered markdown checklist (- [ ] T1: ...)
    └── verify.md                    # Stage 06: Build / Logcat / Unit Test execution log & verdict
```

- Every artifact is plain Markdown (human-readable, diffable, reload-safe, survives LLM model switches).
- `meta.json` stores exact stage states (`idle` | `draft` | `approved` | `running` | `done` | `failed`) so reloading the browser never loses progress.

---

## 5. Backend API Design (`web/ai/telua_web_flow.py`)

Register a dedicated Flask Blueprint `flow_bp` in `telua_web.py`:

| Method & Route | Purpose |
| :--- | :--- |
| `GET /api/flow/constitution` | Read `constitution.md` (auto-seeds a clean AOSP/engineering starter template if missing) |
| `POST /api/flow/constitution` | Save updated `constitution.md` |
| `GET /api/flow/features` | List all Spec-Kit feature workspaces with stage progress summary |
| `POST /api/flow/features` | Create new feature workspace from: `rtc_id` (auto-fetches title/desc from IBM RTC), `task_id`, `gerrit_cl`, or custom `title` + `brief` |
| `GET /api/flow/features/<slug>` | Return `meta.json` + contents of `spec.md`, `plan.md`, `tasks.md`, `verify.md` |
| `POST /api/flow/features/<slug>/artifact` | Save edits to a specific artifact (`spec` / `plan` / `tasks` / `verify`) and/or update stage state (`draft` / `approved` / `done`) |
| `POST /api/flow/features/<slug>/tasks/toggle` | Toggle a specific `- [ ]` / `- [x]` checkbox line in `tasks.md` |
| `POST /api/flow/features/<slug>/run` | Execute real verification command (`build` → `tel b --start-deploy false -y`, `deploy` → `tel b -n`, `test` → `tel t`) in active project dir and append summary to `verify.md` |
| `DELETE /api/flow/features/<slug>` | Delete a feature workspace |

### New AI Agent Tools (`web/ai/agent_tools.py`)

So the AI Agent can natively read and write Spec-Kit files during `Specify`, `Plan`, `Tasks`, and `Implement`:

1. `speckit_read_context(slug)` — Returns `constitution.md` + `spec.md` + `plan.md` + `tasks.md` in one structured call.
2. `speckit_write_artifact(slug, stage, content)` — Writes `spec.md`, `plan.md`, `tasks.md`, or `verify.md` directly into the feature workspace and updates `meta.json`.
3. `speckit_check_task(slug, task_index, done=True)` — Marks checklist items `[x]` in `tasks.md` as the AI completes them.

---

## 6. Frontend UI Design (`#view-flow` + `tab_flow.js`)

### Top Toolbar
- **Feature Selector** (`<select id="flow-feature-select">`): switch between active features (persisted in `localStorage`).
- **`➕ New Feature`** button → opens clean modal allowing 4 input sources:
  - **🎫 From IBM RTC ID** (e.g. `10042` — auto-fetches title & requirements)
  - **📋 From Current Task** (dropdown of active tasks)
  - **🔗 From Gerrit CL** (e.g. `123456`)
  - **✍️ Custom Feature** (title + short brief)
- **`📜 Constitution`** button → quick drawer/modal to view or edit `constitution.md`.
- **`🗑 Delete`** & **`⟳ Refresh`** buttons.

### Pipeline Stage Bar (Horizontal 7-Node Stepper)
- Clicking any stage switches the active workspace view below.
- Real color-coded badges: `Idle`, `Draft`, `✓ Approved`, `⏳ Running`, `✗ Failed`, `✓ Done`.
- Active **Retry Loop** banner lights up automatically when Stage 06 (`Build & Verify`) fails, with a 1-click **`🔁 Auto-Fix with AI (Back to Implement)`** button.

### Main Split Workspace (60% Artifact Editor / 40% Action & Console Panel)
- **Left Pane (Artifact Editor & Preview)**:
  - Toggle **Edit** / **Preview** (renders Markdown + Mermaid diagrams + interactive checkboxes for `tasks.md`).
  - Action buttons: **`🤖 Generate / Refine with AI`**, **`❓ Clarify Ambiguities`** (on Stage 02), **`💾 Save`**, **`✅ Approve & Next Stage`**.
- **Right Pane (Execution & Live AI/Build Output)**:
  - For Stages 01–05: Shows stage checklist, linked RTC/Gerrit metadata, quick prompt box to send instructions to **AI Agent** with full Spec-Kit context injected automatically.
  - For Stage 06 (`Build & Verify`): Live buttons **`🔨 Run Build (tel b)`**, **`🚀 Deploy (tel b -n)`**, **`🧪 Run Unit Tests (tel t)`** + real-time console output + **`🔁 Send Error to AI`** button on failure.
  - For Stage 07 (`Review & Report`): **`📄 Export to Sphinx Docs (.rst)`** + **`🎫 Post Summary to RTC`** (respecting `allow_comment`).

---

## 7. Phased Implementation Plan

### Phase 1 — Core Engine & Demo Removal (MVP)
- Remove all demo code from `tab_flow.js` and `#view-flow`.
- Create `web/ai/telua_web_flow.py` (`constitution`, `features` CRUD, `artifact` read/write, `tasks/toggle`).
- Register `speckit_read_context`, `speckit_write_artifact`, `speckit_check_task` in `agent_tools.py`.
- Build the new `#view-flow` UI: Feature switcher, New Feature modal (RTC / Task / CL / Custom), 7-stage stepper, Markdown editor/preview, and **`🤖 Generate with AI`** handoff for Stages 02–05.

### Phase 2 — Real Build/Test Execution & Auto-Fix Loop
- Wire Stage 06 (`Build & Verify`) to execute real `tel b`, `tel b -n`, `tel t` commands and stream logs into the Flow console.
- Implement **`🔁 Send Error to AI`** (extracts compiler/test error lines + active `spec.md`/`plan.md` → sends to AI Agent to patch code).

### Phase 3 — Docs & External Sync Integration
- Wire Stage 04 (`Tasks`) 1-click sync into **Tasks → Current Tasks**.
- Wire Stage 07 (`Review & Report`) to export Sphinx `.rst` into `Active_Docs_Dir` and optionally post comment to **IBM RTC**.
- Add unit tests in `tests/test_ai_modules.py` covering Spec-Kit storage, API routes, task checkbox toggling, and AI tools.

---

## 8. Open Decisions to Confirm Before Coding

1. **Storage Location**: Should Spec-Kit folders live under:
   - **(A) Recommended**: `config/overlay/speckit/` (private, git-ignored by default so internal RTC specs never leak into `telua_aosp` git commits), **OR**
   - **(B)**: `<Active_Docs_Dir>/specs/` (directly visible inside the Docs tab Tree View)?
2. **AI Execution Mode**: When clicking **`🤖 Generate with AI`** inside a Flow stage, should it:
   - **(A) Recommended**: Run right inside the **AI Agent** chat (auto-writing the artifact via `speckit_write_artifact` and letting you see all tool calls live), **OR**
   - **(B)**: Run as a background API call inside the Flow tab?
3. **Scope**: Start with **Phase 1 + Phase 2** together right away, or **Phase 1** first to test the Spec → Plan → Tasks → Implement flow?

---

## 9. Deep Integration Map: `Flow` ↔ `AI Agent` ↔ `Telua Docs` ↔ `Visual Code`

```mermaid
flowchart TB
    FLOW["🌊 Tab Flow (Spec-Kit Engine)<br/>constitution / spec / plan / tasks / verify"]
    AI["🤖 Tab AI Agent<br/>LLM + Tools + Pop-out Window"]
    DOCS["📚 Tab Telua Docs<br/>Sphinx .rst + Tree View + Full View PDF"]
    VSC["🧩 Tab Visual Code<br/>Editor + AST Structure + Git Blame + tel b/t"]

    FLOW <-->|"1. Prompt + active_slug context<br/>speckit_read_context / speckit_write_artifact"| AI
    FLOW <-->|"2. Read Active_Docs_Dir specs<br/>Export .rst + Open in Docs Tree"| DOCS
    FLOW <-->|"3. Click file path -> vscodeOpenFile()<br/>Review modified files & diff"| VSC
    AI <-->|"Existing live bridges:<br/>/api/code/ai-context & write_file"| VSC
    AI <-->|"Existing live bridges:<br/>Active_Docs_Dir & Mermaid validator"| DOCS
```

### 9.1 Integration with **AI Agent** (`web/static/js/ai/` + `web/ai/agent_tools.py`)
- **Flow → AI Agent (1-click Stage Execution)**:
  - Each stage has **`🤖 Generate with AI`** (and Stage 02 has **`❓ Clarify`**; Stage 06 has **`🔁 Auto-Fix Error`**).
  - Clicking it composes a focused prompt containing the feature `slug`, stage goal, and linked RTC/CL metadata, then sends it to the **AI Agent** tab (or active Pop-out AI window) using the same pattern as `askAIReviewToRst()` in `tab_tasks.js`.
- **Active Spec-Kit Context Bridge (`/api/flow/active-context`)**:
  - Mirrors `/api/code/ai-context` used by Visual Code: whenever you select a feature in Flow, the backend tracks `active_slug`. Even during normal chat in **AI Agent**, the AI can call `speckit_read_context()` to stay aligned with your `constitution.md`, `spec.md`, and `plan.md`.
- **AI Agent → Flow (Direct Artifact Writing)**:
  - AI calls `speckit_write_artifact(slug, stage, content)` and `speckit_check_task(slug, task_idx, done=True)`.
  - Returning to the **Flow** tab auto-refreshes the stage status badges, Markdown preview, and task checklist.

### 9.2 Integration with **Telua Docs** (`web/static/js/tab_docs.js` + `web/telua_web_docs.py`)
- **Docs → Flow (Spec Baseline)**:
  - During `02 Specify` and `03 Plan`, Flow passes `aiGetActiveDocsDir()` so the AI reads existing Sphinx `.rst` architecture docs in your selected **Docs Root Directory** before designing the plan.
- **Flow → Docs (1-click Export & Preview)**:
  - On `03 Plan` and `07 Review & Report`, a **`📚 Export to Docs (.rst)`** button converts/generates a Sphinx `.rst` document (passing `_validate_rst_mermaid_blocks()` to guarantee valid `.. mermaid::` syntax) into `<Active_Docs_Dir>/specs/<slug>.rst` (or `review/<MM-YY>/...`), updates `toctree`, switches to **Docs** (`switchTab("docs")`), refreshes **Tree View** (`loadDocsTree()`), and opens the file immediately — ready for **Full View → Print / PDF** with the `🤖 Reviewed by AI Agent` header.

### 9.3 Integration with **Visual Code** (`web/static/js/tab_vscode.js` + `web/telua_web_code.py`)
- **Clickable Source File Links in `plan.md` & `tasks.md`**:
  - Any repository file path inside `plan.md` / `tasks.md` (e.g. `` `src/.../CoreService.java` ``) renders as a clickable chip in Flow Preview → clicking it calls `switchTab("vscode")` + `vscodeOpenFile("project", path)` to jump directly to that file in **Visual Code**.
- **Stage 05 (`Implement`) Diff & Inspection Handoff**:
  - Flow lists all files touched for the current feature with **`🧩 Open in Visual Code`** buttons so you can review edits, inspect the **📐 Structure** panel, run **Format & Save**, or check **📌 Git Blame** before running Stage 06 (`tel b` / `tel t`).
- **Spec-Aware Coding in Visual Code**:
  - Because `active_slug` is synced on the backend, clicking **`🤖 Ask AI`** from **Visual Code** lets the AI see BOTH your currently open file/selection AND the active Spec-Kit `constitution.md` + `spec.md` + `plan.md` (zero spec drift!).

---

## 10. Upstream `github/spec-kit` Clone & Sync Policy

Because `github/spec-kit` is primarily a set of Markdown templates and SDD prompt conventions (not a heavy runtime binary), Telua should use a **Hybrid Local-First + Optional Upstream Sync** model:

1. **Offline-First Built-in Fallback**:
   - Telua bundles clean default templates for `constitution.md`, `spec.md`, `plan.md`, and `tasks.md`, so the **Flow** tab works **100% offline** even behind corporate firewalls without internet access.
2. **Optional Shallow Clone (`--depth 1`)**:
   - Target path (git-ignored): `config/overlay/speckit/upstream/` (cloned from `https://github.com/github/spec-kit.git` with `git clone --depth 1`).
   - Only read-only template files (`templates/*.md`) are referenced as prompt/template inspiration for AI Agent.
   - Syncing upstream **NEVER overwrites** your project's `constitution.md` or any `<feature-slug>/*.md` artifacts.
3. **Recommended Sync Cadence**:
   - **Default**: **Manual button** (`⟳ Sync Spec-Kit`) + optional **Weekly (7 days / 168h)** auto-check (or scheduled via Telua Scheduler).
   - Syncing more frequently (e.g. hourly/daily) is unnecessary because upstream templates evolve slowly and weekly/manual sync avoids network flakiness and unexpected template churn.

---

## 11. User Lifecycle: Start New Requirement, Handle Requirement Changes, Config & Tab Branding

### 11.1 Tab Branding & Reference Link
- **Tab header title**: `🌊 Flow · Spec-Kit` with a clickable reference badge **`GitHub Spec-Kit ↗`** linking to `https://github.com/github/spec-kit` and a compact **`📘 Guide`** button explaining the 7-stage SDD workflow.

### 11.2 How to Start a New Requirement
1. Open the **Flow** tab → click **`➕ New Feature`**.
2. Pick one input source:
   - **🎫 IBM RTC Ticket ID** (auto-fetches title, description, comments into initial brief)
   - **📋 Current Task** (dropdown of active tasks)
   - **🔗 Gerrit CL** (auto-fetches CL subject, commit message & linked RTC)
   - **✍️ Custom Prompt** (enter feature title + brief)
3. Click **Create** → creates `config/overlay/speckit/<slug>/`, sets it as `active_slug`, and lands on **Stage 02 (`Specify`)**.
4. Click **`🤖 Generate Spec`** (or type `/speckit.specify` in AI Agent) → AI writes `spec.md` + explicit clarification questions → review & click **`✅ Approve & Next`**.

### 11.3 How to Handle Requirement Changes Mid-Flight
1. Go back to **Stage 02 (`Specify`)**:
   - Either edit `spec.md` directly and click **`💾 Save`**, **OR** click **`🔄 Re-sync from RTC`** if the IBM RTC ticket description/comments were updated.
2. **Automatic Outdated Detection**:
   - `meta.json` stores `spec_hash` recorded when `plan.md` and `tasks.md` were generated.
   - Whenever `spec.md` changes, downstream stages (`03 Plan`, `04 Tasks`, `05 Implement`) automatically show a **`⚠ Outdated`** badge.
3. Click **`🔁 Update Plan for Spec Changes`** → AI reads the updated `spec.md` alongside existing `plan.md`/`tasks.md`, updates only the impacted sections, and **preserves already-completed `[x]` tasks** that are unaffected.

### 11.4 Spec-Kit Configuration (`config/overlay/speckit/config.json`)
Accessible via a compact **`⚙ Config`** button on the Flow tab header (no extra API keys needed — reuses existing LLM, RTC, Gerrit, Confluence, VectorDB):
- `upstream_url`: `https://github.com/github/spec-kit.git`
- `auto_sync_days`: `7` (weekly check; `0` = manual only)
- `auto_inject_to_ai`: `true` (automatically exposes active feature context to AI Agent & Visual Code `Ask AI`)
- `docs_export_subdir`: `specs` (target folder inside `Active_Docs_Dir` when exporting `.rst`)

---

## 12. Syncing Spec-Kit Markdown (`.md`) to Telua Docs Sphinx (`.rst`)

To avoid two-way Markdown ↔ reStructuredText merge conflicts, Telua uses a **Single Source of Truth + Zero-Token Deterministic Sync** pipeline:

1. **Source of Truth**: `config/overlay/speckit/<slug>/{spec,plan,tasks,verify}.md`.
2. **Deterministic Python Converter (`POST /api/flow/features/<slug>/export-rst`)**:
   - Runs locally in < 50ms (0 LLM tokens) and compiles the feature's Markdown artifacts into `<Active_Docs_Dir>/<docs_export_subdir>/<slug>.rst` (default: `specs/<slug>.rst`):
     - Headings (`#`, `##`, `###`) → RST underlined headings (`===`, `---`, `~~~`)
     - Fenced `mermaid` blocks → `.. mermaid::` (validated via `_validate_rst_mermaid_blocks()`)
     - Fenced language code blocks → `.. code-block:: <lang>`
     - Markdown tables (`| col |`) → `.. list-table::`
     - Task checklists (`- [x]` / `- [ ]`) → `- ✅` / `- ☐`
     - Inline code & links → RST `` ``code`` `` and `` `label <url>`_ ``
   - Automatically registers `<slug>` in `<Active_Docs_Dir>/specs/index.rst` and ensures `specs/index` is linked in `<Active_Docs_Dir>/index.rst` (`.. toctree::`).
3. **Out-of-Sync Indicator**:
   - `meta.json` stores `exported_rst_path` and `exported_rst_at`. Whenever any `.md` artifact is updated after `exported_rst_at`, the Flow toolbar shows **`🔄 Re-Sync to Docs (.rst)`**.
4. **One-Click Jump to Docs Tab**:
   - Clicking **`📚 Sync & Open in Docs`** exports `.rst`, switches to the **Docs** tab, refreshes **🌲 Tree View**, and opens the file immediately (ready for **Full View → multi-page Print / PDF** with the `🤖 Reviewed by AI Agent` header).

---

## 13. Impact on MCP, VectorDB & Runtime Safety Guardrails

### 13.1 MCP & VectorDB — Minimal Changes Needed
- **MCP (`AI Config → MCP & Knowledge`)**: **No new MCP sub-tab required.** Spec-Kit lives in its own **🌊 Flow · Spec-Kit** tab with a dedicated **`⚙ Config`** modal, and reuses existing MCP tools (`get_telua_skill`, `search_confluence`, `rtc_get_work_item`, `gerrit_get_change_detail`).
- **VectorDB (ChromaDB / Weaviate)**: **No schema or shard migration required.**
  - Each feature's `meta.json` stores `project` and `aosp_version` (defaulting to the active selection) so Stage 02 (`Specify`) and Stage 03 (`Plan`) query the **exact right VectorDB shard** via `search_knowledge(project=..., aosp_version=...)`.
  - Approved `.rst` exports under `<Active_Docs_Dir>/specs/` are automatically picked up by the existing Docs Knowledge Source on the next VectorDB sync (draft `.md` files are NOT indexed, preventing noisy RAG chunks).

### 13.2 Runtime Safety Guardrails (Stage 06 Build & Verify)
- **Single-Run Lock + `⏹ Stop` Button**: Prevent concurrent `tel b` / `tel t` executions inside the Flow tab and allow canceling a running build cleanly.
- **Retry Cap**: Cap AI Auto-Fix retry suggestions at **max 3 attempts per error** to avoid infinite token loops on environment/toolchain failures.
