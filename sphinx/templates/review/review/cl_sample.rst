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
     - `CL #123456 <https://gerrit.example.com/c/platform/packages/apps/Car/+/123456>`_
   * - **Repository / Branch**
     - ``platform/packages/apps/Car`` (``main``)
   * - **Author / Reviewer**
     - ``alice`` / ``Telua AI + Reviewer``
   * - **Changed Files**
     - - ``service/src/com/android/car/audio/CarAudioService.java`` (L142–L188)
       - ``tests/carservice_unit_test/src/com/android/car/audio/CarAudioServiceTest.java`` (L55–L92)
   * - **Verdict**
     - ``CR-1`` (1 Major finding + 1 Minor suggestion)

Executive Summary (Before -> After)
-----------------------------------

- **Intent**: Prevent media volume reset when switching active audio zones during navigation ducking.
- **Before**: ``applyZoneVolume()`` mutated ``mZoneStates`` without verifying whether a focus ducking transition was active.
- **After**: Adds a guard check ``isDuckingActive(zoneId)`` before persisting the volume gain index.

Flow Diagram (Before vs After)
------------------------------

.. mermaid::

   sequenceDiagram
       autonumber
       actor Driver
       participant NavApp as Navigation App
       participant CAS as CarAudioService
       participant HAL as AudioControl HAL

       Driver->>NavApp: Start Turn-by-Turn Guidance
       NavApp->>CAS: requestAudioFocus(GAIN_TRANSIENT_MAY_DUCK)
       CAS->>HAL: setFadeTowardFront / applyDucking()
       CAS->>CAS: applyZoneVolume(zoneId, groupId)
       alt isDuckingActive(zoneId) == true
           CAS-->>CAS: Skip persisting ducked gain (Fixed)
       else Normal playback
           CAS->>HAL: setGroupVolume(zoneId, groupId, index)
       end

Cross-File Impact Analysis
--------------------------

.. mermaid::

   graph LR
       CAS["CarAudioService.java<br/>applyZoneVolume()"] --> VolMgr["CarAudioVolumeGroup.java<br/>setCurrentGainIndex()"]
       CAS --> Duck["CarDucking.java<br/>isDuckingActive()"]
       Binder["ICarAudio.aidl<br/>setGroupVolume()"] --> CAS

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
     - ``CarAudioService.java:L164``
     - ``isDuckingActive(zoneId)`` is called outside ``mImplLock``, creating a TOCTOU race if ducking ends concurrently on the binder thread.
     - Acquire ``synchronized (mImplLock)`` before checking ``isDuckingActive(zoneId)`` and updating ``mZoneStates``.
   * - **MINOR**
     - ``CarAudioService.java:L172``
     - Debug log prints raw gain index without ``zoneId`` / ``groupId``, making multi-zone logcat triage harder.
     - Include ``zoneId`` and ``groupId`` in ``Slogf.d(TAG, ...)``.

Git History & Regression Check
------------------------------

- Checked prior commits touching ``CarAudioService.java:L150-L185``: no previous workaround is reverted by this change.

Unit Test Coverage
------------------

- ``CarAudioServiceTest.java`` covers the happy path (ducking active -> skip persist), **missing** a concurrent test case when ducking ends mid-call.

Unverified Assumptions & Questions for Author
---------------------------------------------

1. Does this behavior also apply to secondary passenger zones, or only ``PRIMARY_AUDIO_ZONE``?
2. Has multi-zone ducking + volume key press been verified on target hardware with ``tel logcat``?

Findings Breakdown
------------------

.. mermaid::

   pie showData
       title Review Findings by Severity
       "Major (Locking Race)" : 1
       "Minor (Logging)" : 1
