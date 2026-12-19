CL #123456: Sample Gerrit Deep Review Report
============================================

Quick Verification & References
-------------------------------

.. list-table:: CL Metadata & Direct Links
   :widths: 24 76
   :header-rows: 1

   * - Field
     - Value
   * - **Gerrit CL**
     - `CL #123456 <https://gerrit.example.com/c/platform/packages/services/Core/+/123456>`_
   * - **IBM RTC Work Item**
     - `RTC 10042 <https://rtc.company.com/ccm/resource/itemName/com.ibm.team.workitem.WorkItem/10042>`_
   * - **Repository / Branch**
     - ``platform/packages/services/Core`` (``main``)
   * - **Author / Reviewer**
     - ``alice`` / ``Telua AI + Reviewer``
   * - **Changed Files**
     - - ``service/src/com/example/core/CoreService.java`` (L142–L188)
       - ``tests/unit/src/com/example/core/CoreServiceTest.java`` (L55–L92)
   * - **Verdict**
     - ``CR-1`` (1 Major finding + 1 Minor suggestion)

Requirement Verification (IBM RTC)
----------------------------------

- **IBM RTC Work Item**: `RTC 10042 <https://rtc.company.com/ccm/resource/itemName/com.ibm.team.workitem.WorkItem/10042>`_
- **Title**: [Platform] Prevent state reset during priority transition
- **Requirement Summary**: Guard state mutation during active transition, preserve previous config index, and add unit test coverage.

.. list-table:: Requirement vs. Implementation Check
   :widths: 42 16 42
   :header-rows: 1

   * - RTC Requirement
     - Status
     - Code Verification
   * - Guard state mutation during active transition
     - **PASS**
     - ``CoreService.java:L164`` checks ``isTransitionActive(zoneId)``
   * - Thread-safe access under service lock
     - **MISSING**
     - Guard check runs outside ``synchronized (mImplLock)``

Executive Summary (Before -> After)
-----------------------------------

- **Intent**: Prevent state index reset when switching active zones during a priority transition.
- **Before**: ``applyZoneState()`` mutated ``mZoneStates`` without verifying whether a priority transition was active.
- **After**: Adds a guard check ``isTransitionActive(zoneId)`` before persisting the state index.

Flow Diagram (Before vs After)
------------------------------

.. mermaid::

   sequenceDiagram
       autonumber
       actor User
       participant Client as Client App
       participant CS as CoreService
       participant HAL as SystemControl HAL

       User->>Client: Trigger Priority Event
       Client->>CS: requestPrioritySession(TRANSIENT)
       CS->>HAL: applyTransitionPolicy()
       CS->>CS: applyZoneState(zoneId, groupId)
       alt isTransitionActive(zoneId) == true
           CS-->>CS: Skip persisting transient state (Fixed)
       else Normal operation
           CS->>HAL: setGroupState(zoneId, groupId, index)
       end

Cross-File Impact Analysis
--------------------------

.. mermaid::

   graph LR
       CS["CoreService.java<br/>applyZoneState()"] --> StateMgr["ZoneStateGroup.java<br/>setCurrentIndex()"]
       CS --> Policy["PriorityPolicy.java<br/>isTransitionActive()"]
       Binder["ICoreService.aidl<br/>setGroupState()"] --> CS

Detailed Review Findings
------------------------

.. list-table:: Code Review Findings
   :widths: 12 28 30 30
   :header-rows: 1

   * - Severity
     - File & Line
     - Issue Description
     - Suggested Fix
   * - **MAJOR**
     - ``CoreService.java:L164``
     - ``isTransitionActive(zoneId)`` is called outside ``mImplLock``, creating a TOCTOU race if the transition ends concurrently on the binder thread.
     - Acquire ``synchronized (mImplLock)`` before checking ``isTransitionActive(zoneId)`` and updating ``mZoneStates``.
   * - **MINOR**
     - ``CoreService.java:L172``
     - Debug log prints raw state index without ``zoneId`` / ``groupId``, making multi-zone logcat triage harder.
     - Include ``zoneId`` and ``groupId`` in ``Slogf.d(TAG, ...)``.

Git History & Regression Check
------------------------------

- Checked prior commits touching ``CoreService.java:L150-L185``: no previous workaround is reverted by this change.

Unit Test Coverage
------------------

- ``CoreServiceTest.java`` covers the happy path (transition active -> skip persist), **missing** a concurrent test case when transition ends mid-call.

Unverified Assumptions & Questions for Author
---------------------------------------------

1. Does this behavior also apply to secondary zones, or only ``PRIMARY_ZONE``?
2. Has multi-zone transition + key press been verified on target hardware with ``tel logcat``?

Findings Breakdown
------------------

.. mermaid::

   pie showData
       title Review Findings by Severity
       "Major (Locking Race)" : 1
       "Minor (Logging)" : 1

----

*Reviewed at: 10:15 19/12/2026*
