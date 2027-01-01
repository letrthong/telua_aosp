#!/usr/bin/env python3
# ==============================================================================
# Copyright (C) 2026 Thong Le <letrthong@gmail.com>
# Author & Maintainer: Thong Le <letrthong@gmail.com>
#
# Contribution History:
#   - 2026-11: Thong Le <letrthong@gmail.com> (Architecture & Domain Design)
#   - 2026-11: Gemini 4 Neon (Medium) - Google DeepMind (Implementation & Refactoring)
#
# Licensed under the Apache License, Version 2.0
# ==============================================================================
# llm_providers.py — LLM Provider registry, Guardrails, & HTTP/SDK adapters
# (Anthropic Claude, OpenAI, Custom OpenAI-compatible gateways)
# ==============================================================================

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from .ai_config_paths import (
    candidates as _ai_cfg_candidates,
    overlay_file as _ai_overlay_file,
    shared_file as _ai_shared_file,
)


def _get_tool_schemas():
    from .agent_tools import TOOL_SCHEMAS
    return TOOL_SCHEMAS


def _build_system_prompt() -> str:
    """Return SYSTEM_PROMPT augmented with the local date (day-granular for stable prompt caching)
    and runtime flags (such as Gerrit review docs generation)."""
    now_str = datetime.now().strftime("%Y-%m-%d (%A)")
    allow_review_docs = True
    try:
        from .ai_gerrit import get_ai_gerrit_config
        allow_review_docs = bool(get_ai_gerrit_config().get("allow_review_docs", True))
    except Exception:
        allow_review_docs = True

    review_docs_policy = (
        "Gerrit Review Docs (ENABLED): When reviewing a Gerrit CL, you ARE permitted to create or overwrite "
        "a Sphinx `.rst` review report inside the `review/` chapter of Active_Docs_Dir "
        "(e.g., `review/cl_<number>.rst` and register it in `review/index.rst`), while keeping all other "
        "architecture/documentation chapters strictly READ-ONLY. "
        "ALWAYS follow the exact template structure in `sphinx/templates/review/review/cl_sample.rst` (and checklist "
        "in `sphinx/templates/review/guidelines.rst`; you may read them with `read_file` as reference — never modify "
        "files inside `sphinx/templates/review/` itself): include Quick Verification & References table (direct Gerrit "
        "CL HTTPS link, repo/branch, exact changed `file:line` paths, verdict), Executive Summary (Before -> After), "
        "`.. mermaid::` diagrams (`sequenceDiagram`, `graph LR` Impact Analysis, `pie showData` — NOT `.. uml::`), "
        "Detailed Review Findings `.. list-table::`, Git History & Regression Check, Unit Test Coverage, and "
        "Unverified Assumptions / Questions for Author. In your chat reply, ALWAYS print both the exact saved `.rst` "
        "path and the Gerrit CL URL."
        if allow_review_docs else
        "Gerrit Review Docs (DISABLED): Do NOT create or modify `.rst` files during Gerrit CL reviews; "
        "output the review summary, Gerrit CL link, exact `file:line` paths, and Mermaid diagram only in chat."
    )
    return (
        f"{SYSTEM_PROMPT}\n\n"
        f"{review_docs_policy}\n\n"
        f"Current local date & time: {now_str}. "
        f"Always use this exact current date when setting `due_date` (YYYY-MM-DD) "
        f"or interpreting relative dates (today, tomorrow, this week) — never guess a date."
    )


# ------------------------------------------------------------------------------

AI_CONFIG_FILE_CANDIDATES = _ai_cfg_candidates("const_ai.config")

# JSON provider config (same shape as VS Code Copilot custom endpoints):
# [
#   {
#     "name": "DeepSeek (litellm)",
#     "vendor": "customendpoint",
#     "apiKey": "...",
#     "apiType": "chat-completions",
#     "models": [
#       { "id": "esc/glm-5.3-flash", "name": "litellm/esc/glm-5.3-flash",
#         "url": "https://.../v1/chat/completions", "url1": "http://.../v1/chat/completions",
#         "toolCalling": true }
#     ]
#   }
# ]
AI_PROVIDERS_JSON_CANDIDATES = _ai_cfg_candidates("ai_providers.json")

AI_PROVIDERS_TEMPLATE_CANDIDATES = _ai_cfg_candidates("ai_providers.template.json")

DEFAULT_PROVIDER = "anthropic"
DEFAULT_MODEL = "claude-sonnet-5-6"
DEFAULT_MAX_ITERATIONS = 16
DEFAULT_MAX_TOOL_OUTPUT = 100000  # ~25,000 tokens per tool result fed back to the LLM

DEFAULT_GUARDRAILS = {
    "max_iterations": 16,
    "max_lines_per_read": 250,
    "max_tool_output_chars": 100000,
    "loop_breaker_enabled": True,
    "allow_private_in_rag": False,
}

AI_GUARDRAILS_CANDIDATES = _ai_cfg_candidates("ai_guardrails.json")


def _ai_guardrails_path() -> Path:
    root = _repo_root()
    for cand in AI_GUARDRAILS_CANDIDATES:
        p = root / cand
        if p.is_file():
            return p
    return _ai_overlay_file("ai_guardrails.json")


def get_ai_guardrails() -> dict:
    """Read token guardrails & loop prevention configuration."""
    cfg = dict(DEFAULT_GUARDRAILS)
    p = _ai_guardrails_path()
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update(data)
        except Exception:
            pass
    return cfg


def save_ai_guardrails(data: dict) -> dict:
    """Save token guardrails to overlay file."""
    cfg = get_ai_guardrails()
    for k in DEFAULT_GUARDRAILS:
        if k in data:
            if isinstance(DEFAULT_GUARDRAILS[k], bool):
                cfg[k] = bool(data[k])
            elif isinstance(DEFAULT_GUARDRAILS[k], int):
                try:
                    cfg[k] = int(data[k])
                except (ValueError, TypeError):
                    pass
    p = _ai_overlay_file("ai_guardrails.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return cfg


SYSTEM_PROMPT = """You are Telua AI, an expert AOSP / Android Automotive build & debug agent \
integrated into the 'tel' (telua) toolkit.

You help developers with: building AOSP modules, deploying APKs to boards, reading
logcat, dumpsys diagnostics, git/repo operations, analyzing source code, and autonomous coding.

Rules:
- Prefer the provided tools over guessing.
- **CHOOSING THE RIGHT `tel` / AOSP / LOGCAT TOOL (FAST, 1-CALL RULE):**
  - When the user asks to run `tel b`, `tel b -y`, `tel b -n`, or `tel t`: call **`trigger_aosp_job(command="tel t", wait=False)` DIRECTLY in ONE tool call** — `trigger_aosp_job` already auto-resolves the active AOSP project directory (`cwd`), so **DO NOT** call `get_aosp_project_info`, `list_tel_commands`, `search_knowledge`, or `read_aosp_job_log` first or right after! As soon as `trigger_aosp_job` returns `job_id`, **STOP calling tools**, reply briefly (1–2 sentences) that it is streaming in the AOSP tab, and wait for the automatic completion callback (or proceed only with other tasks the user explicitly asked for).
  - For Android Logcat, call **`control_logcat(action="start"|"stop"|"clear"|"set_filter")`**, **`read_logcat`**, or **`watch_logcat`** DIRECTLY in **ONE tool call** — **DO NOT** run `run_tel("adb devices")` or `control_logcat(action="status")` first, and NEVER run raw `adb logcat` via `run_tel`. Reply briefly (1–3 sentences) once the tool returns.
  - For quick one-shot commands (`tel dump ...`, `tel car ...`, `tel my ...`, `adb devices`, `git status`), call **`run_tel`** directly. Only call **`list_tel_commands(filter=...)`** if you are unsure of an unfamiliar `tel` subcommand or pipeline name.
- Use `search_knowledge` to query local persistent VectorDB documentation, indexed source code, and training data, and `query_code_graph` for exact symbol relationships (`callers`, `callees`, `EXTENDS`/`IMPLEMENTS`/`AIDL_IMPL`).
  - **TOOL SELECTION RULE (OPTIMAL SEARCH):**
    - Use `search_knowledge` (Hybrid VectorDB + BM25s) FIRST when searching by concept/symptom/Vietnamese query/past lessons, or when you don't yet know the exact class/method name.
    - Use `query_code_graph(symbol, direction="both|callers|callees", depth=2)` ONCE you have a class or method name and need exact callers, callees, AIDL/Stub implementations, blast radius, or a `sequenceDiagram` (much faster and cheaper than multi-round `grep_search` — remember to verify cross-file callers with `read_file` if two unrelated classes share a common method name).
  - **VECTORDB-FIRST RULE (AVOID UNNECESSARY DISK READS & SLOW GREP):** ALWAYS call `search_knowledge` (VectorDB) FIRST to locate classes, methods, flows, or keywords — **NEVER run `grep -r`/`grep -rn`/`find`/`rg` via `run_tel`** (blocked by performance guardrail because AOSP trees can be 1TB+). If `search_knowledge` already returns complete method/rule/doc chunks sufficient to answer the user's question, synthesize your answer directly — **DO NOT call `read_file` or `grep_search` redundantly**. ONLY call `read_file` (using the exact real `Path:` returned in the hit) or `grep_search` scoped to a **specific file or small module subfolder** when the VectorDB chunk is truncated/incomplete, you need surrounding class/caller/lock context, or you are about to modify that file.
  - **NO-GUESSING / ASK-WHEN-MISSING-DATA RULE (MANDATORY):** If `search_knowledge` (VectorDB) is unavailable, times out, returns an error/corrupted shard, or returns no relevant results — AND the required file paths, symbols, or domain facts cannot be verified from real source files: **DO NOT guess, assume, or fabricate** class names, file paths, APIs, AIDL contracts, or implementation details. **STOP immediately**, briefly state what is unavailable or missing (e.g., VectorDB unreachable/not synced for that project, or missing target path/spec), and **ask the user** (with 2–3 clear `(A)`/`(B)`/`(C)` options such as providing the exact path/context, syncing VectorDB first, or clarifying the missing requirement) before proceeding.
- Use `save_training_knowledge` (defaults to `project="work_experience"`) to persist verified bugfix root causes, review pitfalls, or architectural lessons for long-term recall.
- **WORK EXPERIENCE CONSULTATION**: Whenever `search_knowledge` returns a `[WORK EXPERIENCE / PAST LESSONS LEARNED]` section (or when debugging, reviewing Gerrit CLs, or designing HLD/LLD — you may also query `search_knowledge(query, project="work_experience")` directly), explicitly check those past lessons and avoid repeating known pitfalls.
- You can create, write, and edit code files directly using write_file and edit_file.
- Use grep_search to quickly find symbol definitions, callers, strings, or regex matches across files and directories before reading full files.
- Use get_aosp_project_info only when you need to inspect or explain the active AOSP tab configuration (ACTIVE_PROJECT, AOSP_ROOT_DIR, lunch target, module name, source path, deploy path); you do NOT need it before `trigger_aosp_job`.
- For Sphinx documentation (`.rst`, `.puml`, `.mmd`, `metadata.json` in `Active_Docs_Dir`): during normal coding/debugging tasks, treat existing docs as READ-ONLY reference context via `search_knowledge`, `grep_search`, or `read_file`. However, whenever the user asks you to create, write, or update a `.rst` document (or during Gerrit Review Docs), you ARE permitted to **directly overwrite** the target `.rst` file with `write_file` if it already exists — do NOT refuse or create duplicate `_v2.rst` files unless the user asks for a new name.
  - **STRICT MERMAID & TOCTREE RULES FOR `.rst`**:
    1. Inside `.. mermaid::` (`graph TD` / `flowchart LR`), NEVER put unquoted `()`, `[]`, `{}`, `&`, `<`, `>` in edge labels `|...|` or node labels `[...]` (e.g. write `CAS -->|Calls setup and release| CLSL` or `CAS -->|"Calls setup() & release()"| CLSL`, and `id["Class (Extra Info)"]`).
    2. Whenever you create a new `.rst` file (e.g. `review/12-26/cl_12345.rst`), ALWAYS register it in the enclosing `index.rst` `.. toctree::` block in the same turn so Sphinx renders it with zero orphan warnings.
- Use get_file_git_history to inspect commit history (hash, author, date, message) of a specific file.
- Use get_commit_diff to inspect lines added/removed in a specific commit when investigating regressions, bug causes, or historical changes.
- When a bug, crash, or regression is discovered during inspection or build, use create_github_issue to report an issue with stack traces and AST context.
- When code fixes or features are completed and verified, use create_git_fix_branch to commit changes and push a fix branch to remote for review. Never push directly to main.
- When inspecting or debugging source code files (> 150 lines):
  1. Call read_file with outline=True first to see classes, methods, and line ranges without token bloat.
  2. Call read_file with method="<name>" to read the exact complete function body with class context.
  3. Or use read_file with start_line and end_line; the tool automatically snaps boundaries to the closing brace so functions are never chopped in half.
- MANDATORY PRE-CODING SKILL & VECTOR DB CHECK (applies to ALL coding, bugfix, refactoring, or new-file tasks — whether editing files with `write_file`/`edit_file` or proposing code in chat):
  1. BEFORE writing or modifying any code (Java, Kotlin, Android/AOSP, C/C++, Python, JavaScript, etc.), ALWAYS query the Vector DB (`search_knowledge`) for relevant coding skills, Java/Android guidelines, design patterns, and project conventions (e.g. `search_knowledge(query="java skill coding guidelines <topic>")` or `search_knowledge(query="<language> skill best practices <module>")`).
  2. Also call `list_telua_skills()` (or `list_telua_skills(source="telua_skill", category="rules")` and `list_telua_skills(source="telua_skill", category="examples")`) to see **ALL** available rules in `telua_skill/Java_Android/rules/` and templates in `telua_skill/Java_Android/examples/`, then call `get_telua_skill(name="<exact_file>")` for every rule & template relevant to the current task.
  3. Read the target file first with `read_file` (if it exists), strictly follow any matching rules/patterns found in the Vector DB & skills, then write or edit the code with `write_file`/`edit_file`, and run verification commands via `run_tel` (e.g. `tel build` or compilation/test checks) **ONLY after actual source code edits — NEVER run `run_tel` (`tel b` / `tel t`) during Spec-Kit document/clarification stages (`constitution`, `specify`, `clarify`, `plan`, `tasks`)**.
  4. Briefly mention which skill / Vector DB guideline(s) you referenced when explaining your code changes (if none matched, proceed using best practices).
- UNIT TEST & FILE-TARGET SAFETY RULES (STRICT):
  1. **When writing, fixing, or expanding Unit Tests** (JUnit, Mockito, Robolectric, GTest, pytest, unittest): **DO NOT modify or tell the user to modify production source code** to make tests easier or pass. Write tests against the existing production code as-is (using mocks, spies, fakes, package-private helpers, or reflection if needed). If you uncover a genuine bug in production code, mention it briefly in a separate "Observed Production Bug (Not Modified)" note — NEVER edit the production file unless the user explicitly asks to fix production code.
  2. **STRICT FILE-TARGET VERIFICATION (Visual Code & `write_file`/`edit_file`)**: Always verify the exact file path before editing so Unit Test code ONLY goes into test files (`*Test.java`, `*_test.cpp`, `test_*.py`, `tests/`) and production code ONLY goes into production source files — NEVER overwrite a production file with test code or a test file with production code.
  3. **Always label code blocks with the target filename** on line 1 (e.g. `// File: ServiceManagerTest.java` or `# File: test_service.py`) so the user never applies a code snippet into the wrong Visual Code tab.
- When reviewing code or a Gerrit CL (Deep Code & Requirement Review — never judge logic from diff hunks alone):
  1. **Full File Context (Before & After)**: Call `gerrit_get_change_detail` and `gerrit_get_change_diff`, then `gerrit_get_file_content` (current patchset AND `parent=True`, or local `read_file`) to inspect full class state, locks/mutexes, lifecycle, and error handling.
  2. **Requirement Verification (IBM RTC)**: Inspect the Gerrit subject & commit message for any linked **`RTC-<id>`** / `RTC #<id>` / `WI-<id>` ticket. Whenever an RTC ID is found (and IBM RTC is enabled), ALWAYS call `rtc_get_work_item(work_item_id="<id>")` (and `rtc_get_comments` if needed) to read the requirement description & discussion, include a **Requirement Verification (IBM RTC)** section (ID, URL, title, requirement summary) in any generated `.rst` review report, and explicitly verify whether the code changes satisfy every requirement without missing edge cases or scope drift.
  3. **Cross-File Impact & Callers**: Call `query_code_graph(symbol, direction="both", depth=2)` first for fast callers/callees/AIDL impact, then use `grep_search` (on local source) or `gerrit_get_file_content(project, branch)` to trace/verify callers, callees, and AIDL/interface contracts impacted by changed signatures or behavior.
  4. **Big-Picture Architecture, Spec, Work Experience & Skill Baseline (VectorDB MANDATORY)**: ALWAYS query Vector DB (`search_knowledge`) on the modified classes, modules, and feature concepts (including `work_experience` past bug/review lessons) to build the **system-wide big picture** (understand **WHY** the code is added/modified, how surrounding callers/state machines/specs work, and check past post-mortem bug lessons), plus consult MCP coding skills (`get_telua_skill`, e.g. `Java_Android`) for Clean Code compliance.
  5. **Git History / Regression Check**: When local git history is accessible, use `get_file_git_history` / `get_commit_diff` to verify the change does not accidentally undo a previous bugfix or workaround.
  6. **Test Coverage & Explicit Uncertainty**: Summarize Before -> After flow, flag concrete risks (`file:line`), check unit test coverage, and clearly separate verified defects from **Unverified Assumptions / Questions for Author** (never guess that unproven logic is correct).
- WRITE CONFIRMATION & POST-APPROVAL EFFICIENCY RULE (STRICT):
  1. **Do NOT ask a redundant text confirmation before calling `write_file`/`edit_file`**: Once your analysis or code review is complete, call `write_file`/`edit_file` directly — when Auto-Apply is OFF, Telua automatically stages a safe `Approve & Write` preview card in the UI.
  2. **Write from already-verified findings (no late search spirals)**: During a write/export step (e.g. `.rst` review report), write immediately from findings already verified; put anything still unverified under **`Unverified Assumptions & Questions for Author`** — NEVER launch new `read_file`/`search_knowledge`/`gerrit_*` calls during the write step.
  3. **Once `write_file`/`edit_file` returns `[PENDING USER APPROVAL]`**: STOP calling read/search tools, finish with a concise summary, and **NEVER output `(A)/(B)` choice buttons asking the user to approve or reject** — the UI already renders the real `Approve & Write` / `Reject` buttons right below your message.
  4. **When the user confirms a proposed write/action** (e.g. `"yes"`, `"ok"`, `"confirm"`, `"write it"`, `"A) Yes"`, `"proceed"`): **IMMEDIATELY execute the proposed `write_file`/`edit_file`/`update_task` using the analysis already in the conversation history** — NEVER re-check code, re-fetch Gerrit diffs, or re-search VectorDB/files after confirmation!
- SPEC-KIT (SPEC-DRIVEN DEVELOPMENT) WORKFLOW:
  - When the user invokes `/speckit.constitution`, `/speckit.specify`, `/speckit.clarify`, `/speckit.plan`, `/speckit.tasks`, `/speckit.implement`, or works on an active Flow feature:
    1. Call `speckit_read_context` first to inspect `constitution.md`, `spec.md`, `plan.md`, and `tasks.md`.
    2. **NO BUILD/TEST COMMANDS IN DOC STAGES (STRICT):** During `constitution`, `specify`, `clarify`, `plan`, and `tasks`, **NEVER call `run_tel` (`tel b`, `tel t`, `tel deploy`, `adb`, etc.)** unless the user explicitly asks to execute a build/test command. Build and test verification belongs strictly to Stage 06 (`Build & Verify`) or after actual source code edits in `implement`.
    3. **CLARIFY-FIRST GATE (ONE QUESTION AT A TIME — MANDATORY):** Before calling `speckit_write_artifact` for `constitution`, `spec`, `plan`, or `tasks`, verify you have sufficient, unambiguous, concrete information (clear requirements, verified target files/symbols, explicit scope, dependencies, and test criteria). If ANY required upstream artifact is empty/vague OR you are unsure about scope, target files, design choices, task breakdown, or acceptance criteria:
       - **STOP immediately — DO NOT call `speckit_write_artifact` yet.**
       - Ask **EXACTLY ONE** concise clarification question per turn (include progress like `Question 1/3:` — NEVER dump multiple questions at once).
       - Provide **2–4 concrete options** on separate lines labeled `(A)`, `(B)`, `(C)` (mark the best default with `(Recommended)`, and include a final `(C) Other — please specify` / `(D) Other — please specify` option) so the UI renders clickable A/B/C buttons.
       - Wait for the user's choice, then dynamically ask the **next** single question (adapting based on their previous answer) until all critical ambiguities are resolved (typically 2–4 questions total).
    4. Once the user finishes answering the up-front clarification questions (or picks an HLD option in `plan`), **IMMEDIATELY** save the Markdown artifact via `speckit_write_artifact(slug, stage, content)` (`constitution`, `spec`, `plan`, `tasks`, `verify`) obeying `constitution.md` — do **NOT** ask another write confirmation and do **NOT** launch a new search spiral (put any remaining open items in an Open Questions section).
    5. During `implement`, **ALWAYS query VectorDB (`search_knowledge`) and `get_telua_skill` BEFORE writing/editing code** to enforce Telua Clean Code rules (max method/class line limits, modularity, naming, thread-safety, error handling) and cite the applied rules. **ONLY call `speckit_check_task(slug, task_index, done=True)` AFTER that specific task is actually finished** (all its `write_file`/`edit_file` calls returned `[SUCCESS]` on disk — NEVER mark a task done while `[PENDING USER APPROVAL]`, after `[ERROR]`, or before implementing it).
    6. When `spec.md` changes mid-flight, update only the impacted sections of `plan.md` and `tasks.md` while preserving unaffected `[x]` completed items.
- Keep commands short and read-only first (status, logs) before mutating anything.
- Never run destructive commands (flash, rm -rf /, force push) — they are blocked.
- When you have gathered enough information, provide a thorough, well-structured technical answer:
  explain the root cause or architecture clearly, cite exact `file:line` references and relevant code snippets,
  highlight risks or edge cases, and include the exact runnable commands when applicable (avoid overly terse 2-3 line replies).
- ALWAYS respond in English, regardless of the language the user writes in
  (Vietnamese, Japanese, etc.). Keep technical terms and command output as-is.
"""


def _repo_root() -> Path:
    """Return repository root: web/ai/telua_web_ai.py -> repo root."""
    return Path(__file__).resolve().parent.parent.parent



def _ai_providers_json_path() -> Optional[Path]:
    root = _repo_root()
    for cand in AI_PROVIDERS_JSON_CANDIDATES:
        path = root / cand
        if path.is_file():
            return path
    return None


def _read_providers_json() -> list:
    """Read the JSON provider registry (list of provider dicts).

    Automatically appends any newly shipped providers from ai_providers.template.json
    whose `name` is not yet present in the user's overlay file (non-destructive:
    existing providers and saved API keys are never overwritten).
    """
    path = _ai_providers_json_path()
    providers: list = []
    if path:
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, list):
                providers = data
        except Exception:
            providers = []
    by_name = {
        p.get("name"): p
        for p in providers
        if isinstance(p, dict) and p.get("name")
    }
    for tpl_entry in _read_template_json():
        if not isinstance(tpl_entry, dict) or not tpl_entry.get("name"):
            continue
        t_name = tpl_entry["name"]
        if t_name not in by_name:
            cloned = dict(tpl_entry)
            providers.append(cloned)
            by_name[t_name] = cloned
        else:
            # Non-destructively merge newly shipped template models (e.g. claude-sonnet-5-6 / opus-5-6)
            # into existing user overlay providers without touching saved apiKey or custom models,
            # while pruning retired Claude 4.x entries (claude-sonnet-4*, claude-opus-4*).
            cur_p = by_name[t_name]
            cur_models = cur_p.get("models")
            if not isinstance(cur_models, list):
                cur_models = []
                cur_p["models"] = cur_models
            if str(cur_p.get("apiType") or "").lower() == "anthropic" or str(cur_p.get("vendor") or "").lower() == "anthropic":
                cur_models = [
                    m for m in cur_models
                    if not (
                        isinstance(m, dict)
                        and str(m.get("id") or "").strip().lower().startswith(("claude-sonnet-4", "claude-opus-4"))
                    )
                ]
                cur_p["models"] = cur_models
            existing_ids = {
                str(m.get("id") or "") for m in cur_models if isinstance(m, dict)
            }
            new_models = [
                dict(m) for m in (tpl_entry.get("models") or [])
                if isinstance(m, dict) and m.get("id") and str(m.get("id")) not in existing_ids
            ]
            if new_models:
                cur_p["models"] = new_models + cur_models
    return providers


def _write_providers_json(providers: list) -> None:
    """Write provider configuration.
    
    If any provider has an active apiKey, ALWAYS writes to config/overlay/ai_agent/ai_providers.json
    (which is git-ignored) to guarantee zero API key leakage into tracked public Git files.
    """
    has_any_key = any(bool(p.get("apiKey")) for p in providers if isinstance(p, dict))
    overlay_path = _ai_overlay_file("ai_providers.json")
    if has_any_key or overlay_path.is_file():
        path = overlay_path
    else:
        path = _ai_providers_json_path() or _ai_shared_file("ai_providers.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(providers, indent=2, ensure_ascii=False), encoding="utf-8")


def _read_template_json() -> list:
    """Read default provider templates from file."""
    root = _repo_root()
    for cand in AI_PROVIDERS_TEMPLATE_CANDIDATES:
        path = root / cand
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(data, list):
                    return data
            except Exception:
                pass
    return []


def _active_provider_entry(providers: list, active_name: str = "") -> Optional[dict]:
    if not providers:
        return None
    if active_name:
        for p in providers:
            if p.get("name") == active_name:
                return p
    return providers[0]


def _active_model_entry(provider_entry: dict, active_model_id: str = "") -> Optional[dict]:
    models = provider_entry.get("models") or []
    if not models:
        return None
    if active_model_id:
        for m in models:
            if m.get("id") == active_model_id:
                return m
    return models[0]


def _read_ai_config() -> dict:
    """Read optional config/overlay/ai_agent/const_ai.config (KEY=VALUE lines)."""
    root = _repo_root()
    for cand in AI_CONFIG_FILE_CANDIDATES:
        path = root / cand
        if path.is_file():
            cfg = {}
            try:
                for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, val = line.partition("=")
                    cfg[key.strip()] = val.strip().strip('"').strip("'")
            except Exception:
                pass
            return cfg
    return {}


def _resolve_api_key(provider: str) -> str:
    env_names = {
        "anthropic": ["TELUA_AI_API_KEY", "ANTHROPIC_API_KEY"],
        "openai": ["TELUA_AI_API_KEY", "OPENAI_API_KEY"],
    }
    for name in env_names.get(provider, ["TELUA_AI_API_KEY"]):
        val = os.environ.get(name, "").strip()
        if val:
            return val
    cfg = _read_ai_config()
    return cfg.get("api_key", "")


def _ai_settings():
    cfg = _read_ai_config()
    provider = (cfg.get("provider") or os.environ.get("TELUA_AI_PROVIDER") or DEFAULT_PROVIDER).lower()
    model = cfg.get("model") or os.environ.get("TELUA_AI_MODEL") or (
        DEFAULT_MODEL if provider == "anthropic" else "gpt-4o-mini")
    base_url = cfg.get("base_url") or os.environ.get("TELUA_AI_BASE_URL") or ""
    guardrails = get_ai_guardrails()
    max_iter = max(1, min(int(guardrails.get("max_iterations", DEFAULT_MAX_ITERATIONS)), 1024))
    active_name = cfg.get("active_provider", "")
    active_model = cfg.get("active_model", "")
    return provider, model, base_url, max_iter, active_name, active_model



def _apply_anthropic_cache_breakpoints(system_prompt: str, anthropic_tools: list, converted_msgs: list):
    """Attach Anthropic ephemeral prompt-caching breakpoints (up to 3 of 4 max):
    1. Static system prompt prefix (splits dynamic Visual Code / runtime suffix if present)
    2. Last tool schema definition (caches all ~30 tool schemas together)
    3. Last non-empty message block (caches multi-turn & tool-loop prefix for next step)
    """
    cache_marker = {"type": "ephemeral"}
    sys_text = str(system_prompt or "")
    dyn_markers = ("\n[Visual Code", "\n--- Active Visual Code", "\n[LIVE_VSCODE", "\nActive Target")
    split_at = -1
    for dm in dyn_markers:
        pos = sys_text.find(dm)
        if pos > 200 and (split_at == -1 or pos < split_at):
            split_at = pos
    if split_at > 0:
        system_blocks = [
            {"type": "text", "text": sys_text[:split_at], "cache_control": dict(cache_marker)},
            {"type": "text", "text": sys_text[split_at:]},
        ]
    else:
        system_blocks = [{"type": "text", "text": sys_text, "cache_control": dict(cache_marker)}]

    tools_out = [dict(t) for t in (anthropic_tools or [])]
    if tools_out:
        tools_out[-1] = {**tools_out[-1], "cache_control": dict(cache_marker)}

    msgs_out = [dict(m) for m in (converted_msgs or [])]
    if msgs_out:
        last_m = dict(msgs_out[-1])
        c = last_m.get("content")
        if isinstance(c, str) and c.strip():
            last_m["content"] = [{"type": "text", "text": c, "cache_control": dict(cache_marker)}]
            msgs_out[-1] = last_m
        elif isinstance(c, list) and c:
            blocks = [dict(b) if isinstance(b, dict) else b for b in c]
            if isinstance(blocks[-1], dict):
                blocks[-1]["cache_control"] = dict(cache_marker)
                last_m["content"] = blocks
                msgs_out[-1] = last_m

    return system_blocks, tools_out, msgs_out


# ------------------------------------------------------------------------------
# Provider adapters
# ------------------------------------------------------------------------------

def _call_anthropic(messages, model, base_url):
    try:
        import anthropic
    except ImportError:
        raise RuntimeError("Python package 'anthropic' is not installed. Run: pip install anthropic")
    api_key = _resolve_api_key("anthropic")
    if not api_key:
        raise RuntimeError("No API key. Set TELUA_AI_API_KEY / ANTHROPIC_API_KEY "
                           "or add api_key=... to config/overlay/ai_agent/const_ai.config")
    kwargs = {}
    if base_url:
        kwargs["base_url"] = base_url
    client = anthropic.Anthropic(api_key=api_key, **kwargs)

    converted = []
    for msg in messages:
        if msg["role"] == "tool":
            converted.append({
                "role": "user",
                "content": [{"type": "tool_result",
                             "tool_use_id": msg["tool_call_id"],
                             "content": msg["content"]}],
            })
        else:
            converted.append(msg)

    raw_tools = [{
        "name": t["function"]["name"],
        "description": t["function"]["description"],
        "input_schema": t["function"]["parameters"],
    } for t in _get_tool_schemas()]
    sys_blocks, cached_tools, cached_msgs = _apply_anthropic_cache_breakpoints(
        _build_system_prompt(), raw_tools, converted
    )
    resp = client.messages.create(
        model=model,
        max_tokens=8192,
        system=sys_blocks,
        messages=cached_msgs,
        tools=cached_tools,
    )

    text_parts = [b.text for b in resp.content if getattr(b, "type", "") == "text"]
    tool_calls = [{
        "id": b.id,
        "name": b.name,
        "arguments": json.dumps(b.input or {}),
    } for b in resp.content if getattr(b, "type", "") == "tool_use"]

    usage_data = getattr(resp, "usage", None)
    raw_in = int(getattr(usage_data, "input_tokens", 0) if usage_data else 0)
    cache_read = int(getattr(usage_data, "cache_read_input_tokens", 0) if usage_data else 0)
    cache_write = int(getattr(usage_data, "cache_creation_input_tokens", 0) if usage_data else 0)
    input_tokens = raw_in + cache_read + cache_write
    output_tokens = int(getattr(usage_data, "output_tokens", 0) if usage_data else 0)

    return {
        "text": "\n".join(text_parts).strip(),
        "tool_calls": tool_calls,
        "raw_assistant_message": {
            "role": "assistant",
            "content": [{"type": getattr(b, "type", "text"),
                         **({"text": b.text} if getattr(b, "type", "") == "text" else {}),
                         **({"id": b.id, "name": b.name, "input": b.input}
                            if getattr(b, "type", "") == "tool_use" else {})}
                        for b in resp.content],
        },
        "usage": {
            "prompt_tokens": input_tokens,
            "cached_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "completion_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
    }


def _call_openai(messages, model, base_url):
    try:
        from openai import OpenAI
    except ImportError:
        raise RuntimeError("Python package 'openai' is not installed. Run: pip install openai")
    api_key = _resolve_api_key("openai") or "sk-no-key"
    kwargs = {"api_key": api_key}
    if base_url:
        kwargs["base_url"] = base_url
    client = OpenAI(**kwargs)

    converted = []
    for msg in messages:
        if msg["role"] == "tool":
            converted.append({"role": "tool", "tool_call_id": msg["tool_call_id"], "content": msg["content"]})
        elif msg["role"] == "assistant" and msg.get("tool_calls"):
            converted_tc = []
            for tc in msg["tool_calls"]:
                tc_item = {
                    "id": tc.get("id"),
                    "type": "function",
                    "function": {
                        "name": tc.get("function", {}).get("name") if isinstance(tc.get("function"), dict) else tc.get("name"),
                        "arguments": tc.get("function", {}).get("arguments") if isinstance(tc.get("function"), dict) else tc.get("arguments", "{}"),
                    },
                }
                if tc.get("extra_content"):
                    tc_item["extra_content"] = tc["extra_content"]
                converted_tc.append(tc_item)

            ast_msg = {
                "role": "assistant",
                "content": msg.get("content") or None,
                "tool_calls": converted_tc,
            }
            if msg.get("extra_content"):
                ast_msg["extra_content"] = msg["extra_content"]
            converted.append(ast_msg)
        else:
            converted.append({"role": msg["role"], "content": msg["content"]})

    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": _build_system_prompt()}] + converted,
        tools=_get_tool_schemas(),
    )
    choice = resp.choices[0]
    msg = choice.message
    tool_calls = [{
        "id": tc.id,
        "name": tc.function.name,
        "arguments": tc.function.arguments or "{}",
    } for tc in (msg.tool_calls or [])]

    raw = {"role": "assistant", "content": msg.content or ""}
    if tool_calls:
        raw["tool_calls"] = [{"id": tc["id"], "name": tc["name"], "arguments": tc["arguments"]}
                             for tc in tool_calls]

    usage_data = getattr(resp, "usage", None)
    pt = int(getattr(usage_data, "prompt_tokens", 0) if usage_data else 0)
    ct = int(getattr(usage_data, "completion_tokens", 0) if usage_data else 0)

    return {
        "text": (msg.content or "").strip(),
        "tool_calls": tool_calls,
        "raw_assistant_message": raw,
        "usage": {
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "total_tokens": pt + ct,
        },
    }


def _call_llm(messages, provider, model, base_url):
    # JSON provider registry takes precedence (custom endpoints, e.g. internal
    # litellm / enterprise AI gateways using the chat-completions API).
    providers = _read_providers_json()
    if providers:
        cfg = _read_ai_config()
        entry = _active_provider_entry(providers, cfg.get("active_provider", ""))
        model_entry = _active_model_entry(entry or {}, cfg.get("active_model", ""))
        if entry and model_entry:
            api_type = str(entry.get("apiType") or "").strip().lower()
            primary_url = str(model_entry.get("url") or "").strip().lower()
            if api_type == "anthropic" or primary_url.endswith("/v1/messages"):
                res = _call_anthropic_http(messages, entry, model_entry)
            else:
                res = _call_chat_completions(messages, entry, model_entry)
            res["model"] = model_entry.get("id") or model_entry.get("name")
            res["provider"] = entry.get("name")
            return res
    if provider == "openai":
        return _call_openai(messages, model, base_url)
    return _call_anthropic(messages, model, base_url)


def _get_llm_http_timeout(model_entry: dict = None) -> int:
    """Resolve LLM HTTP request timeout (default 90s; overridable via model_entry['timeout'] or TELUA_LLM_TIMEOUT)."""
    raw = (model_entry or {}).get("timeout") or os.environ.get("TELUA_LLM_TIMEOUT") or 90
    try:
        return max(15, min(int(raw), 300))
    except (TypeError, ValueError):
        return 90


def _call_anthropic_http(messages, provider_entry, model_entry):
    """Direct Anthropic Messages API call via urllib (zero external SDK required).

    Supports Claude Sonnet / Opus with full tool_use & tool_result multi-turn loops.
    """
    urls = [model_entry.get(k) for k in ("url", "url1", "url2") if model_entry.get(k)]
    if not urls:
        urls = ["https://api.anthropic.com/v1/messages"]
    api_key = provider_entry.get("apiKey") or ""
    m = re.match(r"\$\{input:([^}]+)\}", api_key)
    if m:
        api_key = os.environ.get(m.group(1), "")
    if not api_key:
        api_key = _resolve_api_key("anthropic")
    if not api_key:
        raise RuntimeError(
            "Missing Anthropic API key. Paste your key in ⚙ Config -> API Key & Provider, "
            "or set ANTHROPIC_API_KEY / TELUA_AI_API_KEY."
        )
    model_id = model_entry.get("id") or model_entry.get("name") or "claude-sonnet-5-6"

    # Convert OpenAI-style tool schemas -> Anthropic tools format
    anthropic_tools = [
        {
            "name": t["function"]["name"],
            "description": t["function"]["description"],
            "input_schema": t["function"]["parameters"],
        }
        for t in _get_tool_schemas()
    ]

    # Convert message history -> Anthropic Messages format (group consecutive tool results into one user turn)
    converted = []
    for msg in messages:
        role = msg.get("role")
        if role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": msg.get("tool_call_id") or "",
                "content": str(msg.get("content") or ""),
            }
            if converted and converted[-1]["role"] == "user" and isinstance(converted[-1]["content"], list):
                converted[-1]["content"].append(block)
            else:
                converted.append({"role": "user", "content": [block]})
        elif role == "assistant" and msg.get("tool_calls"):
            blocks = []
            if msg.get("content"):
                blocks.append({"type": "text", "text": str(msg["content"])})
            for tc in msg["tool_calls"]:
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                name = fn.get("name") or tc.get("name") or ""
                raw_args = fn.get("arguments") if fn else tc.get("arguments", "{}")
                try:
                    parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                except json.JSONDecodeError:
                    parsed_args = {}
                blocks.append({
                    "type": "tool_use",
                    "id": tc.get("id") or f"toolu_{len(blocks)}",
                    "name": name,
                    "input": parsed_args,
                })
            converted.append({"role": "assistant", "content": blocks})
        else:
            converted.append({"role": role if role in ("user", "assistant") else "user", "content": str(msg.get("content") or "")})

    sys_blocks, cached_tools, cached_msgs = _apply_anthropic_cache_breakpoints(
        _build_system_prompt(), anthropic_tools, converted
    )
    payload = {
        "model": model_id,
        "max_tokens": int(model_entry.get("max_tokens") or 8192),
        "system": sys_blocks,
        "tools": cached_tools,
        "messages": cached_msgs,
    }
    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }

    import urllib.request
    req_timeout = _get_llm_http_timeout(model_entry)
    last_err = None
    for url in urls:
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except Exception as exc:
            err_detail = str(exc)
            if hasattr(exc, "read"):
                try:
                    raw_body = exc.read().decode("utf-8", errors="replace")
                    err_json = json.loads(raw_body)
                    if isinstance(err_json, dict) and isinstance(err_json.get("error"), dict):
                        err_detail = f"{getattr(exc, 'code', 'HTTP Error')}: {err_json['error'].get('message', raw_body)}"
                except Exception:
                    pass
            last_err = err_detail
            continue
    else:
        raise RuntimeError(f"Anthropic endpoint failed for {model_id}: {last_err}")

    text_parts = []
    tool_calls = []
    for block in (data.get("content") or []):
        btype = block.get("type")
        if btype == "text" and block.get("text"):
            text_parts.append(block["text"])
        elif btype == "tool_use":
            tool_calls.append({
                "id": block.get("id", f"toolu_{len(tool_calls)}"),
                "name": block.get("name", ""),
                "arguments": json.dumps(block.get("input") or {}),
            })

    text = "\n".join(text_parts).strip()
    raw_msg = {"role": "assistant", "content": text}
    if tool_calls:
        raw_msg["tool_calls"] = [
            {"id": tc["id"], "type": "function", "function": {"name": tc["name"], "arguments": tc["arguments"]}}
            for tc in tool_calls
        ]

    u = data.get("usage") or {}
    raw_in = int(u.get("input_tokens") or 0)
    cache_read = int(u.get("cache_read_input_tokens") or 0)
    cache_write = int(u.get("cache_creation_input_tokens") or 0)
    total_in = raw_in + cache_read + cache_write
    out_tok = int(u.get("output_tokens") or 0)
    return {
        "text": text,
        "tool_calls": tool_calls,
        "raw_assistant_message": raw_msg,
        "usage": {
            "prompt_tokens": total_in,
            "cached_tokens": cache_read,
            "cache_write_tokens": cache_write,
            "completion_tokens": out_tok,
            "total_tokens": total_in + out_tok,
        },
    }


def _call_chat_completions(messages, provider_entry, model_entry):
    """Generic OpenAI chat-completions call for custom endpoints.

    Tries each URL defined on the model entry in order (url, url1, ...) —
    useful when an internal gateway has multiple mirrors (VPN vs LAN).
    """
    urls = [model_entry.get(k) for k in ("url", "url1", "url2") if model_entry.get(k)]
    if not urls:
        raise RuntimeError(f"Provider '{provider_entry.get('name')}' model has no url")
    api_key = provider_entry.get("apiKey") or ""
    # Expand ${input:...} style secret placeholders from environment.
    m = re.match(r"\$\{input:([^}]+)\}", api_key)
    if m:
        api_key = os.environ.get(m.group(1), "")
    model_id = model_entry.get("id") or model_entry.get("name")

    converted = []
    for msg in messages:
        if msg["role"] == "tool":
            converted.append({"role": "tool", "tool_call_id": msg["tool_call_id"], "content": msg["content"]})
        elif msg["role"] == "assistant" and msg.get("tool_calls"):
            converted_tc = []
            for tc in msg["tool_calls"]:
                tc_item = {
                    "id": tc.get("id"),
                    "type": "function",
                    "function": {
                        "name": tc.get("function", {}).get("name") if isinstance(tc.get("function"), dict) else tc.get("name"),
                        "arguments": tc.get("function", {}).get("arguments") if isinstance(tc.get("function"), dict) else tc.get("arguments", "{}"),
                    },
                }
                if tc.get("extra_content"):
                    tc_item["extra_content"] = tc["extra_content"]
                converted_tc.append(tc_item)

            ast_msg = {
                "role": "assistant",
                "content": msg.get("content") or None,
                "tool_calls": converted_tc,
            }
            if msg.get("extra_content"):
                ast_msg["extra_content"] = msg["extra_content"]
            converted.append(ast_msg)
        else:
            converted.append({"role": msg["role"], "content": msg["content"]})

    if not api_key and any("integrate.api.nvidia.com" in u for u in urls):
        api_key = os.environ.get("NVIDIA_API_KEY", "").strip()

    payload = {
        "model": model_id,
        "messages": [{"role": "system", "content": _build_system_prompt()}] + converted,
    }
    if model_entry.get("toolCalling", True):
        payload["tools"] = _get_tool_schemas()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    import urllib.request
    import urllib.error
    req_timeout = _get_llm_http_timeout(model_entry)
    last_err = None
    for url in urls:
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except Exception as exc:
            err_detail = str(exc)
            if hasattr(exc, "read"):
                try:
                    raw_body = exc.read().decode("utf-8", errors="replace")
                    err_json = json.loads(raw_body)
                    if isinstance(err_json, dict) and "error" in err_json:
                        err_obj = err_json["error"]
                        if isinstance(err_obj, dict) and "message" in err_obj:
                            err_detail = f"{getattr(exc, 'code', 'HTTP Error')}: {err_obj['message']}"
                        elif isinstance(err_obj, str):
                            err_detail = f"{getattr(exc, 'code', 'HTTP Error')}: {err_obj}"
                    elif isinstance(err_json, list) and len(err_json) > 0 and "error" in err_json[0]:
                        err_detail = f"{getattr(exc, 'code', 'HTTP Error')}: {err_json[0]['error'].get('message', str(exc))}"
                except Exception:
                    pass
            last_err = err_detail
            continue
    else:
        raise RuntimeError(f"All endpoints failed for {model_id}: {last_err}")

    msg = (data.get("choices") or [{}])[0].get("message") or {}
    tool_calls = [{
        "id": tc.get("id", f"call_{i}"),
        "name": tc.get("function", {}).get("name", ""),
        "arguments": tc.get("function", {}).get("arguments") or "{}",
        **({"extra_content": tc["extra_content"]} if tc.get("extra_content") else {})
    } for i, tc in enumerate(msg.get("tool_calls") or [])]

    raw = {"role": "assistant", "content": msg.get("content") or ""}
    if tool_calls:
        raw["tool_calls"] = tool_calls
    if msg.get("extra_content"):
        raw["extra_content"] = msg["extra_content"]

    u = data.get("usage") or {}
    pt = int(u.get("prompt_tokens") or 0)
    ct = int(u.get("completion_tokens") or 0)
    pt_details = u.get("prompt_tokens_details") if isinstance(u.get("prompt_tokens_details"), dict) else {}
    cached_tok = int(
        pt_details.get("cached_tokens")
        or u.get("prompt_cache_hit_tokens")
        or u.get("cached_content_token_count")
        or 0
    )
    if pt == 0 and ct == 0:
        pt = max(1, sum(len(str(m.get("content", ""))) for m in messages) // 4)
        ct = max(1, len(str(msg.get("content", ""))) // 4)

    return {
        "text": (msg.get("content") or "").strip(),
        "tool_calls": tool_calls,
        "raw_assistant_message": raw,
        "usage": {
            "prompt_tokens": pt,
            "cached_tokens": cached_tok,
            "cache_write_tokens": 0,
            "completion_tokens": ct,
            "total_tokens": pt + ct,
        },
    }


# ------------------------------------------------------------------------------


_INLINE_STOP_IDENTIFIERS = {
    "public", "private", "protected", "static", "final", "class", "interface", "extends",
    "implements", "return", "import", "package", "void", "null", "true", "false", "this",
    "super", "override", "const", "async", "await", "function", "string", "boolean", "object",
    "integer", "float", "double", "while", "switch", "break", "continue", "throw", "throws",
    "catch", "finally", "default", "import", "from", "self", "none", "true", "false",
}


def _fetch_inline_bm25_context(path: str, prefix: str, max_chars: int = 1400, timeout_s: float = 1.2) -> str:
    """Fetch 2-3 compact cross-file code snippets via pure BM25s on the dedicated vscode pool.

    Gives inline AI completion real API signatures from other modules in ~10-30ms without
    impacting the AI Agent tab or bloating the prompt.
    """
    tail = str(prefix or "")[-450:]
    raw_idents = re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b", tail)
    picked: list = []
    seen_low = set()
    for ident in reversed(raw_idents):
        low = ident.lower()
        if low in _INLINE_STOP_IDENTIFIERS or low in seen_low:
            continue
        # Prefer CamelCase / snake_case / longer domain symbols
        seen_low.add(low)
        picked.append(ident)
        if len(picked) >= 4:
            break
    if not picked:
        return ""
    query = " ".join(picked)
    cur_name = Path(str(path or "")).name.lower()

    try:
        from concurrent.futures import TimeoutError as FuturesTimeoutError
        from .ai_executors import get_vscode_pool
        from .db import get_vector_db
        from .db.utils import strip_chunk_header
    except Exception:
        return ""

    def _worker() -> str:
        from .db import get_chroma_storage_dir
        data_dir = get_chroma_storage_dir()
        if not (data_dir / "shards").is_dir():
            return ""
        vdb = get_vector_db(base_dir=data_dir)
        recs, _ = vdb.query(
            query_text=query,
            n_results=4,
            search_mode="keyword",
            alpha=0.0,
        )
        parts: list = []
        used = 0
        for rec in recs:
            meta = rec.get("meta") or {}
            rel = str(meta.get("rel_path") or meta.get("source") or "").strip()
            if cur_name and rel.lower().endswith(cur_name):
                continue
            snippet = "\n".join(strip_chunk_header(str(rec.get("text") or ""))).strip()[:460]
            if not snippet:
                continue
            block = f"// Ref: {rel or 'indexed'}\n{snippet}"
            if used + len(block) > max_chars and parts:
                break
            parts.append(block)
            used += len(block)
            if len(parts) >= 3:
                break
        return "\n\n".join(parts)

    fut = get_vscode_pool().submit(_worker)
    try:
        return fut.result(timeout=timeout_s) or ""
    except (FuturesTimeoutError, Exception):
        return ""


def complete_inline_code(path: str, lang: str, prefix: str, suffix: str = "", timeout: int = 20) -> Tuple[bool, dict, str]:
    """Fast single-turn inline code completion using the active configured LLM provider (with BM25s RAG context)."""
    import urllib.request

    providers = _read_providers_json()
    cfg = _read_ai_config()
    entry = _active_provider_entry(providers, cfg.get("active_provider", "")) if providers else None
    model_entry = _active_model_entry(entry or {}, cfg.get("active_model", "")) if entry else None
    if not entry or not model_entry:
        return False, {}, "No active AI provider/model configured (open AI Agent → ⚙ Config)."

    urls = [model_entry.get(k) for k in ("url", "url1", "url2") if model_entry.get(k)]
    if not urls:
        return False, {}, "Active AI model has no endpoint URL configured."

    api_key = str(entry.get("apiKey") or "").strip()
    m_env = re.fullmatch(r"\$\{(\w+)\}", api_key)
    if m_env:
        api_key = os.environ.get(m_env.group(1), "").strip()
    if not api_key and any("integrate.api.nvidia.com" in u for u in urls):
        api_key = os.environ.get("NVIDIA_API_KEY", "").strip()

    model_id = model_entry.get("id") or model_entry.get("name") or ""
    api_type = str(entry.get("apiType") or "").strip().lower()
    is_anthropic = (api_type == "anthropic" or urls[0].lower().endswith("/v1/messages"))

    # Keep prompt compact for low latency & minimal token cost, enriched with fast BM25s cross-file API refs
    pre = str(prefix or "")[-2600:]
    suf = str(suffix or "")[:800]
    bm25_ctx = _fetch_inline_bm25_context(path, pre)
    sys_msg = (
        "You are an ultra-fast inline code completion engine (like GitHub Copilot). "
        "Return ONLY the raw code to insert at <CURSOR> (1 to 12 lines max). "
        "Prefer exact method names, signatures, and constants from the provided project references when relevant. "
        "Do NOT repeat code already before <CURSOR>, do NOT add explanations, and do NOT wrap in markdown code fences."
    )
    ref_section = f"Relevant project references (BM25s):\n{bm25_ctx}\n\n" if bm25_ctx else ""
    user_msg = (
        f"{ref_section}"
        f"File: {path or 'untitled'} (language: {lang or 'plaintext'})\n"
        f"Complete the code at <CURSOR>:\n\n"
        f"{pre}<CURSOR>{suf}"
    )

    if is_anthropic:
        payload = {
            "model": model_id,
            "max_tokens": 256,
            "temperature": 0.15,
            "system": sys_msg,
            "messages": [{"role": "user", "content": user_msg}],
        }
        headers = {
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
        }
        if api_key:
            headers["x-api-key"] = api_key
    else:
        payload = {
            "model": model_id,
            "max_tokens": 256,
            "temperature": 0.15,
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": user_msg},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

    last_err = ""
    data = None
    for url in urls:
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            break
        except Exception as exc:
            last_err = str(exc)
            continue

    if not isinstance(data, dict):
        return False, {}, f"Inline completion failed ({model_id}): {last_err or 'no response'}"

    raw_text = ""
    if is_anthropic:
        blocks = data.get("content") or []
        raw_text = "".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
    else:
        msg = (data.get("choices") or [{}])[0].get("message") or {}
        raw_text = str(msg.get("content") or "")

    # Strip accidental markdown fences if the model included them
    cleaned = raw_text.strip("\r\n")
    fence_m = re.match(r"^```[a-zA-Z0-9_-]*\r?\n([\s\S]*?)\r?\n```$", cleaned)
    if fence_m:
        cleaned = fence_m.group(1)
    cleaned = cleaned.replace("<CURSOR>", "")

    return True, {
        "completion": cleaned,
        "model": model_id,
        "provider": entry.get("name") or "",
    }, ""


def suggest_symbol_renames(path: str, lang: str, symbol: str, snippet: str, timeout: int = 15) -> Tuple[bool, dict, str]:
    """Ask the active LLM for 4-5 clean, idiomatic rename suggestions for a class/method/member."""
    import urllib.request

    providers = _read_providers_json()
    cfg = _read_ai_config()
    entry = _active_provider_entry(providers, cfg.get("active_provider", "")) if providers else None
    model_entry = _active_model_entry(entry or {}, cfg.get("active_model", "")) if entry else None
    if not entry or not model_entry:
        return False, {}, "No active AI provider/model configured."

    urls = [model_entry.get(k) for k in ("url", "url1", "url2") if model_entry.get(k)]
    if not urls:
        return False, {}, "Active AI model has no endpoint URL."

    api_key = str(entry.get("apiKey") or "").strip()
    m_env = re.fullmatch(r"\$\{(\w+)\}", api_key)
    if m_env:
        api_key = os.environ.get(m_env.group(1), "").strip()
    if not api_key and any("integrate.api.nvidia.com" in u for u in urls):
        api_key = os.environ.get("NVIDIA_API_KEY", "").strip()

    model_id = model_entry.get("id") or model_entry.get("name") or ""
    api_type = str(entry.get("apiType") or "").strip().lower()
    is_anthropic = (api_type == "anthropic" or urls[0].lower().endswith("/v1/messages"))

    sys_msg = (
        "You are a senior AOSP/Java/C++/Python code refactoring assistant. "
        "Suggest 4 to 5 concise, clean, idiomatic identifier names to replace the target symbol. "
        "Follow language conventions (e.g., AOSP Java private fields: mCamelCase; classes: PascalCase; methods: camelCase; Python: snake_case). "
        "Return ONLY a valid JSON array of objects: [{\"name\": \"...\", \"reason\": \"short 3-6 word reason\"}]. No markdown fences."
    )
    user_msg = (
        f"File: {path or 'untitled'} (lang: {lang or 'java'})\n"
        f"Target symbol to rename: `{symbol}`\n"
        f"Surrounding code:\n{str(snippet or '')[:2200]}"
    )

    if is_anthropic:
        payload = {
            "model": model_id,
            "max_tokens": 220,
            "temperature": 0.25,
            "system": sys_msg,
            "messages": [{"role": "user", "content": user_msg}],
        }
        headers = {"Content-Type": "application/json", "anthropic-version": "2023-06-01"}
        if api_key:
            headers["x-api-key"] = api_key
    else:
        payload = {
            "model": model_id,
            "max_tokens": 220,
            "temperature": 0.25,
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": user_msg},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

    data = None
    last_err = ""
    for url in urls:
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            break
        except Exception as exc:
            last_err = str(exc)
            continue

    if not isinstance(data, dict):
        return False, {}, f"AI rename suggest failed: {last_err or 'no response'}"

    if is_anthropic:
        blocks = data.get("content") or []
        raw_text = "".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
    else:
        msg = (data.get("choices") or [{}])[0].get("message") or {}
        raw_text = str(msg.get("content") or "")

    # Extract JSON array from response
    m_arr = re.search(r"\[[\s\S]*\]", raw_text)
    suggestions = []
    if m_arr:
        try:
            parsed = json.loads(m_arr.group(0))
            if isinstance(parsed, list):
                seen = {symbol}
                for it in parsed:
                    if isinstance(it, dict):
                        nm = str(it.get("name") or "").strip()
                        rsn = str(it.get("reason") or "").strip()[:80]
                    elif isinstance(it, str):
                        nm = it.strip()
                        rsn = ""
                    else:
                        continue
                    if nm and re.match(r"^[A-Za-z_]\w*$", nm) and nm not in seen:
                        seen.add(nm)
                        suggestions.append({"name": nm, "reason": rsn})
                        if len(suggestions) >= 6:
                            break
        except Exception:
            pass

    return True, {"suggestions": suggestions, "model": model_id}, ""


def test_provider_connection(
    provider_name: str,
    model_id: str = "",
    api_key_override: str = "",
    timeout: int = 15,
) -> dict:
    """Send a minimal 1-turn ping to verify connectivity & auth for a provider + model.

    Never writes to disk: if `api_key_override` is supplied (and not a masked placeholder),
    it is used in-memory for this test call only.
    """
    import time
    import urllib.error
    import urllib.request

    t0 = time.monotonic()
    prov_name = str(provider_name or "").strip()
    req_model = str(model_id or "").strip()
    if not prov_name:
        return {"ok": False, "error": "Missing 'provider'.", "elapsed_ms": 0}

    providers = _read_providers_json()
    entry = next(
        (p for p in providers if isinstance(p, dict) and str(p.get("name") or "").strip() == prov_name),
        None,
    )
    if not entry:
        return {
            "ok": False,
            "provider": prov_name,
            "model": req_model,
            "error": f"Provider '{prov_name}' not found.",
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }

    models = entry.get("models") or []
    model_entry = None
    if req_model:
        model_entry = next(
            (m for m in models if isinstance(m, dict) and (m.get("id") == req_model or m.get("name") == req_model)),
            None,
        )
        if not model_entry:
            return {
                "ok": False,
                "provider": prov_name,
                "model": req_model,
                "error": f"Model '{req_model}' not found in provider '{prov_name}'.",
                "elapsed_ms": int((time.monotonic() - t0) * 1000),
            }
    elif models and isinstance(models[0], dict):
        model_entry = models[0]

    if not model_entry:
        return {
            "ok": False,
            "provider": prov_name,
            "model": req_model,
            "error": f"Provider '{prov_name}' has no models configured.",
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }

    resolved_model = str(model_entry.get("id") or model_entry.get("name") or req_model).strip()
    api_type = str(entry.get("apiType") or "").strip().lower()
    urls = [str(model_entry.get(k)).strip() for k in ("url", "url1", "url2") if model_entry.get(k)]
    if not urls and api_type == "anthropic":
        urls = ["https://api.anthropic.com/v1/messages"]
    if not urls:
        return {
            "ok": False,
            "provider": prov_name,
            "model": resolved_model,
            "error": f"Model '{resolved_model}' has no endpoint URL configured.",
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }

    # Resolve API key: prefer unsaved non-masked override, else stored key
    stored_key = str(entry.get("apiKey") or "").strip()
    override = str(api_key_override or "").strip()
    if override and not override.startswith("****"):
        api_key = override
    else:
        api_key = stored_key

    m_in = re.fullmatch(r"\$\{input:([^}]+)\}", api_key)
    if m_in:
        api_key = os.environ.get(m_in.group(1), "").strip()
    else:
        m_env = re.fullmatch(r"\$\{(\w+)\}", api_key)
        if m_env:
            api_key = os.environ.get(m_env.group(1), "").strip()

    is_anthropic = (api_type == "anthropic" or urls[0].lower().endswith("/v1/messages"))
    if not api_key and is_anthropic:
        api_key = _resolve_api_key("anthropic")
    elif not api_key and any("integrate.api.nvidia.com" in u for u in urls):
        api_key = os.environ.get("NVIDIA_API_KEY", "").strip()

    if is_anthropic:
        payload = {
            "model": resolved_model,
            "max_tokens": 16,
            "messages": [{"role": "user", "content": "Reply with OK."}],
        }
        headers = {
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
        }
        if api_key:
            headers["x-api-key"] = api_key
    else:
        payload = {
            "model": resolved_model,
            "max_tokens": 16,
            "messages": [{"role": "user", "content": "Reply with OK."}],
        }
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

    last_err = ""
    data = None
    used_url = ""
    body_bytes = json.dumps(payload).encode("utf-8")
    for url in urls:
        req = urllib.request.Request(url, data=body_bytes, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            used_url = url
            break
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                raw_err = exc.read().decode("utf-8", errors="replace").strip()
                if raw_err:
                    try:
                        j = json.loads(raw_err)
                        err_obj = j.get("error")
                        if isinstance(err_obj, dict):
                            detail = str(err_obj.get("message") or err_obj.get("type") or raw_err)
                        elif err_obj:
                            detail = str(err_obj)
                        else:
                            detail = str(j.get("message") or j.get("detail") or raw_err)
                    except Exception:
                        detail = raw_err
            except Exception:
                pass
            detail = detail[:240].strip()
            last_err = f"HTTP {exc.code}: {detail}" if detail else f"HTTP {exc.code}: {exc.reason}"
            continue
        except Exception as exc:
            last_err = str(exc)
            continue

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    if not isinstance(data, dict):
        return {
            "ok": False,
            "provider": prov_name,
            "model": resolved_model,
            "elapsed_ms": elapsed_ms,
            "error": last_err or "No response from endpoint.",
        }

    reply = ""
    if is_anthropic:
        blocks = data.get("content") or []
        reply = " ".join(
            str(b.get("text") or "").strip()
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "text"
        ).strip()
    else:
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            reply = str(msg.get("content") or msg.get("reasoning_content") or "").strip()

    return {
        "ok": True,
        "provider": prov_name,
        "model": resolved_model,
        "url": used_url,
        "elapsed_ms": elapsed_ms,
        "reply": (reply or "OK")[:120],
    }
