# Project Engineering Constitution (Spec-Kit)

> Non-negotiable engineering principles enforced across all Specs, Plans, Tasks, and Implementations.

## 1. Architecture & Code Quality
- **Mandatory Telua Skills & Clean Code (VectorDB + MCP):** Before designing (`plan`) or writing code (`implement`), ALWAYS query VectorDB (`search_knowledge`, where `telua_skill` is indexed) and `get_telua_skill` to enforce Clean Code rules (max method/class line limits, modularity, naming, locking/thread-safety, error handling) and cite the applied rules.
- Follow existing module boundaries, AIDL/HAL contracts, and thread-safety/locking conventions.
- Always inspect surrounding class context (lifecycle, locks, error paths) before editing code.
- Prefer small, surgical, reviewable diffs over broad unrelated rewrites.

## 2. Spec-Driven Workflow Discipline
- Never jump straight into code before requirements and edge cases are documented in `spec.md`.
- Explicitly list open ambiguities under **Clarification Questions** rather than guessing.
- When requirements change mid-flight, update `spec.md` first, then re-align `plan.md` and `tasks.md`.

## 3. Unit Testing & Safety
- When writing or expanding Unit Tests, **never modify production source code** just to make tests pass.
- Verify code changes with real build (`tel b`) and unit tests (`tel t`) **only during Stage 06 (Build & Verify)** or when explicitly requested — NEVER run `tel b` / `tel t` during document stages (`constitution`, `specify`, `clarify`, `plan`, `tasks`).
- Never commit secrets, credentials, or internal host URLs into shared repository files.

## 4. Documentation & Traceability
- Keep Mermaid diagrams valid for Sphinx (`.. mermaid::`, quote labels containing `()` or `&`).
- Link every feature/fix back to its source ticket (IBM RTC / Gerrit CL / Task ID).
