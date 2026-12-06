# Project Engineering Constitution (Spec-Kit)

> Non-negotiable engineering principles enforced across all Specs, Plans, Tasks, and Implementations.

## 1. Architecture & Code Quality
- Follow existing module boundaries, AIDL/HAL contracts, and thread-safety/locking conventions.
- Always inspect surrounding class context (lifecycle, locks, error paths) before editing code.
- Prefer small, surgical, reviewable diffs over broad unrelated rewrites.

## 2. Spec-Driven Workflow Discipline
- Never jump straight into code before requirements and edge cases are documented in `spec.md`.
- Explicitly list open ambiguities under **Clarification Questions** rather than guessing.
- When requirements change mid-flight, update `spec.md` first, then re-align `plan.md` and `tasks.md`.

## 3. Unit Testing & Safety
- When writing or expanding Unit Tests, **never modify production source code** just to make tests pass.
- Verify changes with real build (`tel b`) and unit tests (`tel t`) before marking a feature Done.
- Never commit secrets, credentials, or internal host URLs into shared repository files.

## 4. Documentation & Traceability
- Keep Mermaid diagrams valid for Sphinx (`.. mermaid::`, quote labels containing `()` or `&`).
- Link every feature/fix back to its source ticket (IBM RTC / Gerrit CL / Task ID).
