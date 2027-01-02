"""Spec-Kit Design & Stage Templates (Custom Overlay > Upstream Spec-Kit > Built-in)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

from . import storage as _st

TEMPLATE_STAGES = ("spec", "plan", "tasks")

DEFAULT_STAGE_TEMPLATES = {
    "spec": (
        "# Spec: <Feature Title>\n\n"
        "## 1. Problem Statement & Goals (What & Why)\n"
        "- Describe the problem, user impact, and desired outcome.\n"
        "- Explicitly list **In-Scope** and **Out-of-Scope** items.\n\n"
        "## 2. Functional Requirements\n"
        "- **FR-1**: ...\n"
        "- **FR-2**: ...\n\n"
        "## 3. Non-Functional Requirements & Constraints\n"
        "- Performance / latency / memory limits\n"
        "- Concurrency, lifecycle, permissions, and backward compatibility\n\n"
        "## 4. Acceptance Criteria\n"
        "- [ ] **AC-1**: Given ..., when ..., then ...\n"
        "- [ ] **AC-2**: ...\n\n"
        "## 5. Edge Cases & Failure Modes\n"
        "- Null/invalid inputs, timeouts, disconnect/reconnect, race conditions\n\n"
        "## 6. Open Questions / Clarifications\n"
        "- List any remaining ambiguities before moving to Design (`plan.md`).\n"
    ),
    "plan": (
        "# Design Plan: <Feature Title>\n\n"
        "# Part A — High-Level Design (HLD)\n\n"
        "## 1. Architecture Idea & Design Options (Alternatives & Trade-offs)\n"
        "- **Core Idea & Separation of Concerns (SoC):** concise summary of how this feature fits existing modules/services.\n\n"
        "### 1.1 Candidate Design Options\n"
        "| Option | Approach Summary | Pros | Cons / Risks | Complexity / Impact |\n"
        "|---|---|---|---|---|\n"
        "| **Option A (Recommended)** | _Approach description_ | _Key benefits_ | _Trade-offs_ | _Low / Med / High_ |\n"
        "| **Option B** | _Alternative approach_ | _Key benefits_ | _Trade-offs_ | _Low / Med / High_ |\n\n"
        "### 1.2 Chosen Approach & Rationale\n"
        "- **Selected Option:** Option A (confirmed with user)\n"
        "- **Why:** concise justification covering latency, coupling, thread-safety, backward compatibility, and maintainability.\n\n"
        "## 2. Requirement & End-to-End Flowchart (Mermaid)\n"
        "<!-- Show the complete requirement flow: trigger/input -> validation/decision branches -> main processing -> success / error / fallback outcomes. -->\n"
        "```mermaid\n"
        "flowchart TD\n"
        "    Start[\"Trigger / Requirement Input\"] --> Validate{\"Validate Input & Preconditions\"}\n"
        "    Validate -->|\"Invalid\"| Err[\"Handle Error / Return Status\"]\n"
        "    Validate -->|\"Valid\"| Core[\"Core Processing / State Update\"]\n"
        "    Core --> Check{\"Success?\"}\n"
        "    Check -->|\"Yes\"| Done[\"Notify Callers / Persist State\"]\n"
        "    Check -->|\"No\"| Fallback[\"Retry / Fallback & Log\"]\n"
        "```\n\n"
        "## 3. Detailed Component Diagram (Mermaid)\n"
        "<!-- Make this as detailed as possible: group components into subgraphs (Client/App, Binder/Service, Core Manager/Helper, HAL/Storage), include exact class names, interfaces/AIDL, callbacks, and data/control arrows. -->\n"
        "```mermaid\n"
        "flowchart LR\n"
        "    subgraph ClientLayer[\"Client / Caller Layer\"]\n"
        "        App[\"Caller / Activity / Test\"]\n"
        "    end\n"
        "    subgraph ServiceLayer[\"Service / IPC Layer\"]\n"
        "        Svc[\"TargetService (Binder/AIDL)\"]\n"
        "        Cb[\"ICallback / Listener\"]\n"
        "    end\n"
        "    subgraph CoreLayer[\"Core Logic & State Layer\"]\n"
        "        Mgr[\"CoreManager / Controller\"]\n"
        "        Helper[\"Helper / Repository / StateStore\"]\n"
        "    end\n"
        "    subgraph HalLayer[\"HAL / System / External Layer\"]\n"
        "        Hal[\"VHAL / SystemService / DB\"]\n"
        "    end\n"
        "    App -->|\"API call\"| Svc\n"
        "    Svc -->|\"Dispatch\"| Mgr\n"
        "    Mgr -->|\"Read / Write\"| Helper\n"
        "    Mgr -->|\"Hardware / System IPC\"| Hal\n"
        "    Mgr -.->|\"Async event\"| Cb\n"
        "    Cb -.->|\"Notify\"| App\n"
        "```\n\n"
        "# Part B — Low-Level Design (LLD)\n\n"
        "## 4. Class Diagram (Mermaid)\n"
        "<!-- Show key classes, interfaces, fields, public/private methods, and relationships (inheritance <|.. / <--, composition *--, aggregation o--, dependency -->). -->\n"
        "```mermaid\n"
        "classDiagram\n"
        "    class ITargetCallback {\n"
        "        <<interface>>\n"
        "        +onEvent(int status)\n"
        "    }\n"
        "    class TargetService {\n"
        "        -CoreManager mManager\n"
        "        +handleRequest(Request req) Result\n"
        "        +registerCallback(ITargetCallback cb)\n"
        "    }\n"
        "    class CoreManager {\n"
        "        -StateStore mStore\n"
        "        +process(Request req) Result\n"
        "        -validate(Request req) boolean\n"
        "    }\n"
        "    class StateStore {\n"
        "        -Map~String, Object~ mCache\n"
        "        +get(String key) Object\n"
        "        +put(String key, Object val)\n"
        "    }\n"
        "    TargetService *-- CoreManager : owns\n"
        "    CoreManager *-- StateStore : uses\n"
        "    TargetService --> ITargetCallback : notifies\n"
        "```\n\n"
        "## 5. Sequence Diagrams (Mermaid — Add Multiple Flows as Needed)\n"
        "<!-- Add as many sequence diagrams as needed to cover every key scenario: Happy Path, Error/Timeout, Concurrency/Binder Death, Reconnect, Init/Shutdown, etc. -->\n\n"
        "### 5.1 Primary / Happy-Path Sequence\n"
        "```mermaid\n"
        "sequenceDiagram\n"
        "    participant Client\n"
        "    participant Service\n"
        "    participant Manager\n"
        "    participant HAL\n"
        "    Client->>Service: request(params)\n"
        "    Service->>Manager: handleRequest(params)\n"
        "    Manager->>HAL: execute()\n"
        "    HAL-->>Manager: result\n"
        "    Manager-->>Service: status OK\n"
        "    Service-->>Client: response\n"
        "```\n\n"
        "### 5.2 Error / Edge-Case / Concurrency Sequence (Add 5.3, 5.4... if needed)\n"
        "```mermaid\n"
        "sequenceDiagram\n"
        "    participant Client\n"
        "    participant Service\n"
        "    participant Manager\n"
        "    Client->>Service: request(params)\n"
        "    Service->>Manager: handleRequest(params)\n"
        "    Note over Manager: Timeout / Invalid state / Lock contention\n"
        "    Manager-->>Service: error / fallback\n"
        "    Service-->>Client: error status\n"
        "```\n\n"
        "## 6. Transport Mechanism, APIs & Payload Contracts\n"
        "- **Delivery / Transport Mechanism:** exact IPC/transport channel (e.g., AIDL/Binder `oneway` vs two-way, Socket, Broadcast, HAL property, Message Queue, REST), sync vs async, timeout, retry & backpressure policy.\n"
        "- **Payload / Data Schema:** exact fields, types, units, size limits, serialization format, and correlation/request ID.\n"
        "- **API & Interface Changes:** new or modified methods, AIDL/Binder/REST interfaces, config keys, or state schemas.\n\n"
        "## 7. Impacted Files & Symbols\n"
        "- `path/to/FileA.java` (`ClassName.methodName`): purpose of change\n"
        "- `path/to/FileB.cpp` (`functionName`): purpose of change\n\n"
        "## 8. Threading, Locking & Lifecycle\n"
        "- Thread model, lock ordering, re-entrancy guards, startup/shutdown & binder death handling.\n\n"
        "## 9. Error Handling, Backward Compatibility & Risks\n"
        "- Fallback behavior, logging/metrics, migration notes, and rollback plan.\n\n"
        "## 10. Verification & Test Strategy\n"
        "### 10.1 Automated Tests (Unit / Integration / Instrumented)\n"
        "- Target test files & cases covering Happy Path, boundary/error, timeout, and concurrency scenarios.\n"
        "- Payload & delivery assertions: how automated tests verify data sent to the receiver (e.g., mock/spy verification, `ArgumentCaptor` payload checks, fake callback ACK).\n"
        "- Exact build & test commands (`tel b`, `tel t`, `atest <TestClass>`).\n\n"
        "### 10.2 Manual E2E Verification & Delivery Proof (Sender -> Receiver)\n"
        "- **Trigger:** exact steps or CLI/ADB command to initiate the action or send data.\n"
        "- **Correlated TX/RX Log Verification:** exact log tags and expected log patterns (e.g., `adb logcat -s <SenderTag> <ReceiverTag>` with matching request/correlation ID on both sender TX and receiver RX).\n"
        "- **State / ACK / Dumpsys Verification:** how to confirm the receiver actually applied the data beyond logs (e.g., `adb shell dumpsys <service>`, ACK callback return value, persisted state/property/UI counter).\n"
        "- **Failure / Negative Case:** how to simulate receiver unavailable/timeout/invalid payload and verify expected error handling.\n"
    ),
    "tasks": (
        "# Implementation Tasks: <Feature Title>\n\n"
        "## Phase 1 — Core Interfaces & Data Model\n"
        "- [ ] **T1**: Update interface/model in `path/to/InterfaceFile` (depends on: none)\n\n"
        "## Phase 2 — Business Logic & Integration\n"
        "- [ ] **T2**: Implement core logic, locking & structured TX/RX logs/dumpsys observability in `path/to/ServiceFile` (depends on: T1)\n"
        "- [ ] **T3**: Wire caller/handler updates in `path/to/CallerFile` (depends on: T2)\n\n"
        "## Phase 3 — Unit Tests & Verification\n"
        "- [ ] **T4**: Add/update automated unit/integration tests in `path/to/ServiceFileTest` verifying payload delivery, ACK, edge cases & errors (depends on: T2, T3)\n"
        "- [ ] **T5**: Run automated build/test (`tel b`, `tel t`) and manual E2E verification (`logcat` TX/RX + `dumpsys`/state check) confirming zero regressions (depends on: T4)\n"
    ),
}


def _templates_dir() -> Path:
    d = _st._speckit_dir() / "templates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _find_upstream_template(stage: str) -> Tuple[Optional[Path], str]:
    upstream = _st._speckit_dir() / "upstream"
    if not upstream.is_dir():
        return None, ""
    for p in sorted(upstream.rglob("*.md")):
        if ".git" in p.parts:
            continue
        low = p.name.lower()
        if stage in low and ("template" in low or "templates" in p.as_posix().lower()):
            try:
                return p, p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                return None, ""
    return None, ""


def get_effective_stage_template(stage: str) -> dict:
    st = str(stage or "").strip().lower()
    st = {"specify": "spec"}.get(st, st)
    if st not in TEMPLATE_STAGES:
        st = "plan"
    custom_path = _st._speckit_dir() / "templates" / f"{st}_template.md"
    if custom_path.is_file():
        return {
            "stage": st,
            "content": custom_path.read_text(encoding="utf-8", errors="replace"),
            "is_custom": True,
            "source": f"Custom (config/overlay/speckit/templates/{st}_template.md)",
        }
    up_path, up_txt = _find_upstream_template(st)
    if up_path and up_txt.strip():
        rel = up_path.relative_to(_st._speckit_dir() / "upstream").as_posix()
        return {
            "stage": st,
            "content": up_txt,
            "is_custom": False,
            "source": f"Upstream (github/spec-kit: {rel})",
        }
    return {
        "stage": st,
        "content": DEFAULT_STAGE_TEMPLATES[st],
        "is_custom": False,
        "source": "Built-in Default",
    }


def get_stage_templates() -> dict:
    with _st._FLOW_LOCK:
        return {st: get_effective_stage_template(st) for st in TEMPLATE_STAGES}


def save_stage_template(stage: str, content: str) -> Tuple[Optional[dict], str]:
    st = str(stage or "").strip().lower()
    st = {"specify": "spec"}.get(st, st)
    if st not in TEMPLATE_STAGES:
        return None, f"Invalid template stage '{stage}' (expected spec, plan, or tasks)."
    txt = str(content or "")
    if not txt.strip():
        return None, "Template content cannot be empty."
    with _st._FLOW_LOCK:
        p = _templates_dir() / f"{st}_template.md"
        p.write_text(txt, encoding="utf-8")
        return get_effective_stage_template(st), ""


def reset_stage_template(stage: str) -> Tuple[Optional[dict], str]:
    st = str(stage or "").strip().lower()
    st = {"specify": "spec"}.get(st, st)
    if st not in TEMPLATE_STAGES:
        return None, f"Invalid template stage '{stage}' (expected spec, plan, or tasks)."
    with _st._FLOW_LOCK:
        p = _st._speckit_dir() / "templates" / f"{st}_template.md"
        if p.is_file():
            try:
                p.unlink()
            except Exception as exc:
                return None, f"Failed to reset template: {exc}"
        return get_effective_stage_template(st), ""
