# Spec: demo AI

## 1. Problem Statement & Goals (What & Why)
- **Problem Statement**: Developers need a robust, production-ready reference demo system service (`DemoService.java`) that exposes an AIDL interface with thread-safe client callback registration and asynchronous dispatching.
- **Goals**: Implement `DemoService` adhering to AOSP standards, utilizing `RemoteCallbackList` for robust client lifecycle and death tracking (`IBinder.DeathRecipient`), coupled with a worker Handler thread to prevent deadlocks and ANRs in the system server.
- **In-Scope**:
  - `IDemoService.aidl` interface and callback AIDL definition (`IDemoCallback.aidl`).
  - `DemoService.java` implementation handling client binding, registration, and dispatching via `RemoteCallbackList`.
  - Comprehensive unit test suite (`DemoServiceTest.java`) verifying registration, concurrent callback execution, and crash resilience without modifying production code.
- **Out-of-Scope**:
  - Full UI application integration or Car App Activity wrapper.
  - Persistent database storage of client states.

## 2. Functional Requirements
- **FR-1**: The service must provide an AIDL interface (`IDemoService`) allowing clients to register and unregister callbacks (`IDemoCallback`).
- **FR-2**: The service must automatically remove dead client callbacks upon client process termination using `RemoteCallbackList` and `IBinder.DeathRecipient` semantics.
- **FR-3**: Callback notifications must be dispatched asynchronously via a dedicated worker Handler thread to prevent blocking binder threads or causing system server ANRs.

## 3. Non-Functional Requirements & Constraints
- **Thread Safety**: All state modifications and callback iterations must be fully thread-safe.
- **Memory Management**: Zero memory leaks via proper unregistration and cleanup of binder references.
- **AOSP Compliance**: Strict adherence to Android System Server and ServiceManager conventions.

## 4. Acceptance Criteria
- [ ] **AC-1**: Given a client binds to `DemoService`, when `registerCallback()` is invoked, then the callback is successfully registered in `RemoteCallbackList`.
- [ ] **AC-2**: Given multiple clients registered, when an event is triggered, then callbacks are dispatched asynchronously on the worker Handler thread.
- [ ] **AC-3**: Given a registered client process crashes unexpectedly, when its death recipient fires, then `RemoteCallbackList` automatically unregisters the dead client without throwing exceptions or leaking references.
- [ ] **AC-4**: Unit test suite (`DemoServiceTest.java`) executes successfully and passes all test assertions against the service implementation.

## 5. Edge Cases & Failure Modes
- **Concurrent Registration/Unregistration**: Handled safely by `RemoteCallbackList` internal synchronization.
- **Client Crash during Dispatch**: Prevented by `RemoteCallbackList` broadcast iterator safety and `IBinder.DeathRecipient`.
- **Null / Re-registration**: Duplicate registrations handled gracefully according to `RemoteCallbackList` spec.

## 6. Open Questions / Clarifications
- None. All requirements clarified and approved.
