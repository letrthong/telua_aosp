5-Layer Deep Review Protocol & Checklist
========================================

Reviewing code from a small diff hunk alone often hides deadlocks, caller regressions, or spec violations.
Every CL review in this project follows the **5-Layer Deep Review Protocol**:

.. mermaid::

   graph LR
       L1["1. Full File Context<br/>(Before & After, Locks, Lifecycle)"] --> L2["2. Cross-File Impact<br/>(Callers, Callees, AIDL)"]
       L2 --> L3["3. Spec & Skill Baseline<br/>(Docs, Vector DB, Java/C++ Skills)"]
       L3 --> L4["4. Git History Check<br/>(Prevent Re-introducing Old Bugs)"]
       L4 --> L5["5. Tests & Questions<br/>(Unit Tests, Explicit Assumptions)"]

Severity Classification
-----------------------

.. list-table:: Review Finding Severity Levels
   :widths: 18 22 60
   :header-rows: 1

   * - Severity
     - Recommended Score
     - Criteria
   * - **CRITICAL / BLOCKER**
     - ``CR-2`` / ``CR-1``
     - Crash, NPE, deadlock, memory/Binder leak, security/SELinux hole, or broken public/AIDL contract.
   * - **MAJOR**
     - ``CR-1``
     - Logic bug on edge cases, missing error handling, regression of an earlier bugfix, or missing unit test for core logic.
   * - **MINOR**
     - ``CR+1`` (with comments)
     - Readability, naming, minor performance improvement, or logging clarity.
   * - **NIT / QUESTION**
     - ``CR+1`` / ``CR+2``
     - Style suggestion or clarifying question for the CL author.

Engineering Checklist
---------------------

- **Thread-Safety & Locking**: Verify lock ordering (avoid nested lock inversion), check ``synchronized`` / ``std::mutex`` scope, and ensure callbacks are not invoked while holding internal locks.
- **Lifecycle & Resource Cleanup**: Ensure listeners, ``BroadcastReceiver``, ``IBinder.DeathRecipient``, file descriptors, and native handles are unregistered/closed on teardown.
- **Nullability & Defensive Bounds**: Validate external IPC/AIDL inputs, array indices, and nullable returns.
- **Backward Compatibility**: Confirm AIDL/HAL signatures, config keys, and persisted state formats do not break existing callers.
- **Testability**: Verify unit tests cover both happy path and failure/edge cases.
