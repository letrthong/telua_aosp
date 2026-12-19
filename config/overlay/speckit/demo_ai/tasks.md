# Implementation Tasks: demo AI

## Phase 1 — Core Interfaces & Data Model
- [x] **T1**: Define callback interface and synchronization contract in `src/com/example/demo/DemoService.java` (depends on: none)

## Phase 2 — Business Logic & Integration
- [x] **T2**: Implement thread-safe synchronous callback dispatching using intrinsic locks (`synchronized`) in `src/com/example/demo/DemoService.java` (depends on: T1)

## Phase 3 — Unit Tests & Verification
- [x] **T3**: Add unit tests in `src/com/example/demo/DemoServiceTest.java` covering synchronized callback delivery and edge cases (depends on: T2)
- [x] **T4**: Run verification and ensure zero regressions (depends on: T3)
- [ ] **T5**: Refactor `DemoService.java` to incorporate `RemoteCallbackList<IDemoCallback>` with worker HandlerThread async dispatch and automatic death cleanup in accordance with updated spec and plan (depends on: T1)
- [ ] **T6**: Update `DemoServiceTest.java` to verify `RemoteCallbackList` registration, async handler dispatch, and client death cleanup without modifying production code (depends on: T5)
