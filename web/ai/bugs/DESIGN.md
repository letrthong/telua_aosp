# Option 1 Design: On-Device Repro (`ShellCommand`) + `dumpsys` Before/After + `logcat` Diff

> **Scope:** `web/ai/bugs/` (Bugs & Logcat Triage tab)  
> **Goal:** Turn the Bugs tab into a developer-grade, closed-loop Android/AAOS debugging & integration-verification engine where both engineers and the AI Agent can deterministically **reproduce → diff (`logcat` + `dumpsys`) → fix → deploy (`tel b -n`) → re-verify PASS/FAIL** on a real DUT.

---

## 1. Why Option 1 First?

`atest` (JUnit/Mockito/Robolectric) validates isolated logic fast, but misses real **Service / APK** integration bugs:
- Thread concurrency / race conditions / deadlocks (`HandlerThread`, `synchronized`, Binder callbacks).
- Cross-layer state sync (`App ↔ Service ↔ CarService ↔ VHAL/Audio/Power HAL`).
- Resource / state leaks (unreleased `WakeLock`, stuck audio focus, leaked Binder listeners/callbacks).

Combining **`ShellCommand` (or `dumpsys activity service` for regular APK Services)** + **`adb logcat`** + **`dumpsys` Before vs After diff** mirrors how a senior AOSP developer actually debugs on device, while producing deterministic, machine-verifiable PASS/FAIL evidence.

### 1.1 Where Option 1 Fits in the Android / AAOS Test Pyramid (`UTS` · `Integration` · `VTS` · `CTS`)

| Test Layer | Runner / Tools | Scope | Strengths | Blind Spots |
|---|---|---|---|---|
| **UT / UTS** *(Unit Test Suite)* | `atest <ModuleTest>` (JUnit, Mockito, Robolectric, GTest) | Single class / method logic (host or device) | Very fast (seconds), high branch coverage | Relies on mocks — misses real Binder IPC, SELinux, concurrency timing, and HAL/state leaks |
| **On-Device Integration & Repro** *(This Design — 3-Tier)* | `repro_runner.py` (`cmd car_service`, `am instrument`, `ShellCommand`/`dump` + `logcat -T` + `dumpsys` diff) | Deployed OEM Service / APK on real DUT | Catches real concurrency, Binder/Parcelable, SELinux, VHAL sync & state leaks with deterministic PASS/FAIL | Requires a connected DUT / emulator (`userdebug`/`eng` for Tier 3) |
| **VTS** *(Vendor Test Suite)* | `vts-tradefed` / `atest VtsHal...` | Framework ↔ Vendor HAL / VHAL / AIDL / Kernel contract (Treble) | Verifies HAL/AIDL interface compliance | Does not test OEM app/service business logic |
| **CTS** *(Compatibility Test Suite)* | `cts-tradefed` / `atest Cts...` (e.g. `CtsCarTestCases`) | Google mandatory Android/AAOS CDD compatibility (GMS/GAS cert) | Enforces standard public API & OS behavior | Heavy runtime; does not cover proprietary OEM services or internal bug repros |

**Takeaway:** Option 1 fills the exact gap between **UTS** (fast mocked logic) and **VTS/CTS** (heavy platform compliance) — giving developers and the AI Agent a fast, repeatable **OEM Service/APK integration & bug-verification layer** on real hardware.

---

## 2. Closed-Loop Workflow (Developer & AI Agent)

```
┌──────────────────────────┐     ┌──────────────────────────┐     ┌──────────────────────────┐
│ 1. Deterministic Repro   │ ──► │ 2. Evidence & Root Cause │ ──► │ 3. Fix & Fast Deploy     │
│  • adb logcat -c         │     │  • logcat Drain diff     │     │  • Approve & Write diff  │
│  • dumpsys BEFORE        │     │  • dumpsys BEFORE/AFTER  │     │  • tel b -n -y (DUT)     │
│  • ShellCommand trigger  │     │  • VectorDB code lookup  │     │  • tel t (atest)         │
│  • dumpsys AFTER + log   │     └──────────────────────────┘     └────────────┬─────────────┘
└──────────────────────────┘                                                   │
             ▲                                                                 ▼
             │                         ┌───────────────────────────────────────────────────┐
             └──── FAIL (retry ≤ 3) ───│ 4. Automated Re-Verify (Stage 05)                 │
                                       │  • Re-run exact Repro Command from Stage 01       │
                                       │  • Assert expect_patterns & forbid_patterns       │
                                       │  • Diff dumpsys BEFORE/AFTER (no state leak)      │
                                       │  • PASS → Export Sphinx .rst / work_experience    │
                                       └───────────────────────────────────────────────────┘
```

---

## 3. 3-Tier Trigger Strategy (Zero-Touch First)

Prefer the least-invasive trigger tier so production APKs stay clean for Gerrit review:

| Tier | Mechanism | Best For | Production APK Impact |
|---|---|---|---|
| **Tier 1 — Zero-Touch OS/AAOS** | `cmd car_service inject-vhal-event`, `inject-key`, `am broadcast`, `cmd audio`, `cmd power` | Bugs reproducible via VHAL, key events, power state, or broadcast | **0 lines changed** |
| **Tier 2 — Sidecar `am instrument` (Binder/AIDL Test APK)** | Separate `android_test` APK binding directly to the real service on DUT (`CountDownLatch(1)` for sequential/concurrent calls + real callback asserts) | Binder IPC, Parcelable, SELinux permission, multi-client concurrency, async callbacks | **0 debug code in production APK** (clean Gerrit review + CI-reusable) |
| **Tier 3 — `ShellCommand` / `Service.dump()` (Fault Injection)** | Guarded `Build.IS_DEBUGGABLE` hook inside the service | Internal-only states unreachable externally (simulated HAL timeout, forced reconnect, rare state-machine transitions) | Guarded debug hook only on `userdebug`/`eng` |

### 3.1 Trigger Command Examples
1. **Tier 1 — AAOS Built-in Triggers**:
   ```bash
   adb shell cmd car_service inject-vhal-event <propId> <value>
   adb shell cmd car_service inject-key <keycode>
   adb shell am broadcast -a <ACTION> --es key val
   ```
2. **Tier 2 — Sidecar Instrumentation Test APK (real Binder/AIDL + concurrency)**:
   ```bash
   adb shell am instrument -w -e class <pkg>.<TestClass>#<testMethod> <test_pkg>/androidx.test.runner.AndroidJUnitRunner
   ```
3. **Tier 3 — System Service (`ServiceManager`) / Regular APK `Service.dump()`**:
   ```bash
   adb shell cmd <service> <action> [args...]
   adb shell dumpsys activity service <pkg>/<ServiceClass> <action> [args...]
   ```
4. **2-Event Sequential / Concurrent Repro**:
   ```bash
   adb shell "cmd <svc> event-a && sleep 0.2 && cmd <svc> event-b"
   adb shell "cmd <svc> event-a & cmd <svc> event-b & wait"
   ```

### 3.2 Android-Side `ShellCommand` / `Service.dump()` Reference Template (AI-Scaffoldable)
When a target Service/APK does not yet expose a trigger command, the AI Agent can scaffold a guarded debug hook (via **Approve & Write**), deploy with `tel b -n`, run repro/verify, and optionally revert or keep it under `Build.IS_DEBUGGABLE`:

- **For System Service (`BasicShellCommandHandler` / `ShellCommand`)**:
  ```java
  // Guarded: ONLY active on userdebug/eng + SHELL/ROOT caller
  private boolean isDebugShellAllowed() {
      int uid = Binder.getCallingUid();
      return Build.IS_DEBUGGABLE && (uid == Process.SHELL_UID || uid == Process.ROOT_UID);
  }
  // Subcommands:
  //   cmd <svc> trigger <eventName> [arg]
  //   cmd <svc> seq <eventA> <eventB> [delayMs]     -> sequential 2-event repro
  //   cmd <svc> race <eventA> <eventB>              -> CountDownLatch(1) 2-thread concurrent repro
  //   cmd <svc> state                               -> print concise current state for PASS/FAIL assert
  ```
- **For Regular APK `Service` (`Service.dump(FileDescriptor, PrintWriter, String[] args)`)**:
  ```java
  @Override
  protected void dump(FileDescriptor fd, PrintWriter pw, String[] args) {
      if (args != null && args.length > 0 && "trigger".equals(args[0])) {
          if (!Build.IS_DEBUGGABLE) { pw.println("ERROR: debuggable build required"); return; }
          // Dispatch eventA / seq / race on service handler and print synchronous result
          pw.println("OK: triggered " + Arrays.toString(args));
          return;
      }
      // Normal state dump (used for dumpsys BEFORE vs AFTER diff)
      dumpInternalState(pw);
  }
  ```
  Invoked via: `adb shell dumpsys activity service <pkg>/<ServiceClass> trigger <eventA>` (works on any APK Service without `ServiceManager.addService` or SELinux policy edits).

---

## 4. Architecture in `web/ai/bugs/`

### 4.0 Module Status

| Module | Status | Responsibility |
|---|---|---|
| `logcat_diff.py` | ✅ Implemented | `pull_adb_logcat_snippet`, OK-vs-FAIL Drain-style diff (`analyze_logcat_diff`) |
| `dumpsys_compare.py` | ✅ Implemented | `capture_adb_dumpsys`, `run_adb_step_cmd`, `extract_dumpsys_section`, `diff_dumpsys` (normalize + counter-delta leak), `run_3step_dumpsys_compare`, `load_dumpsys_presets` |
| `workflow.py` | ✅ Implemented | 5-stage bug workspace (`meta.json`, stage artifacts, AI tools) |
| `routes.py` | ✅ Implemented | `/api/bugs/*` incl. `/compare-logcat`, `/compare-dumpsys`, `/dumpsys/{presets,capture,run-step}` |
| `repro_runner.py` | ⏳ Planned (Phase 1) | Multi-signal repro: dumpsys + `logcat -T` + PID + expect/forbid → PASS/FAIL |

**Dumpsys Compare UI (implemented):** Bugs tab → **⚖️ Dumpsys Compare** modal: Preset (from `config/cli/const_dumpsys.config` + optional git-ignored `config/overlay/cli/const_dumpsys.config`) → 📸 Capture BEFORE → action on DUT → 📸 Capture AFTER → diff. Step 2 ADB trigger + ⚡ Auto 1→2→3 are in a collapsed *Optional* section; Step 2 presets come from `const_car.config` and `const_multi_cli.config` / `const_my_cli.config`, filtered through `validate_step_cmd()` (host-only groups such as `remount-reboot`, `net-up`, `unittest`, `logcat-start` are excluded).

> **Single source of truth:** users add new dump targets only in `const_dumpsys.config` (`DUMP_GROUP_LIST` + `DUMP_CMD_<NAME>`); both `telua dump` and the Web UI pick them up. `| grep ...` suffixes are stripped for the Web diff so raw indentation is preserved.

### 4.1 New Module: `web/ai/bugs/repro_runner.py` (Phase 1)
- **`run_bug_repro(repro_cmd, serial="", dumpsys_target="", dumpsys_section="", wait_s=3.0, expect_patterns=None, forbid_patterns=None, timeout_s=30)`**:
  1. **Host-side security**: never run `shell=True` on the host PC; pass `["adb", *(["-s", serial] if serial else []), "shell", remote_cmd]` and validate `remote_cmd` by **reusing `validate_step_cmd()` from `dumpsys_compare.py`** (single allowlist for the whole Bugs tab).
  2. **Non-destructive logcat window**: capture DUT timestamp `ts = adb shell date +"%m-%d %H:%M:%S.000"` before firing (uses `adb logcat -d -T "$ts"` instead of `logcat -c` so live Logcat tabs are not wiped; falls back to `logcat -c` only if timestamp fails).
  3. If `dumpsys_target` is set, capture `dumpsys_before` via `capture_adb_dumpsys()`. If `process_name` is set, record `pid_before = adb shell pidof <process_name>`.
  4. Execute `repro_cmd` (capture `stdout`, `stderr`, `exit_code`, `elapsed_ms`).
  5. **Poll-until-match** (every `0.3s` up to `wait_s` instead of a fixed blind sleep): read `adb logcat -d -T "$ts"` (capped in memory); exit early as soon as all `expect_patterns` match or any `forbid_patterns` fire, then capture `dumpsys_after`.
  6. **Reuse `diff_dumpsys()` from `dumpsys_compare.py`** (do not re-implement): section extraction, volatile-token normalization, unified diff, counter-delta `leak_warnings`. Also compare `pid_after` vs `pid_before` — a changed PID means the Service/APK **crashed and was silently restarted** → `FAIL` even if logcat looks clean.
  7. Evaluate **PASS / FAIL Assertions**:
     - `forbid_patterns` (default: `FATAL EXCEPTION`, `ANR in`, `DeadObjectException`, `avc: denied`) → any hit marks `FAIL`.
     - `expect_patterns` (user/AI-defined regexes on `stdout` / `logcat` / `dumpsys_after`) → all must match for `PASS`.
  8. Return structured JSON `{ok, verdict: "PASS"|"FAIL", exit_code, elapsed_ms, stdout, logcat_summary, dumpsys_diff, leak_warnings, pid_before, pid_after, matched_expect, matched_forbid}`.

### 4.1.1 Multi-Signal Verdict Matrix

A single signal misses many bugs; `repro_runner.py` combines them:

| Signal | Source | Catches | FAIL condition |
|---|---|---|---|
| Silent state leak | `diff_dumpsys` (+ section) | Leaked WakeLock, stuck audio focus, orphan Binder listener, stuck state machine — **zero log errors** | Unexpected `+` lines or `leak_warnings` not empty |
| Hidden system error | `logcat -T` + `forbid_patterns` | `FATAL EXCEPTION`, `ANR in`, `DeadObjectException`, `avc: denied`, `Watchdog` | Any forbid match |
| Missing transition | `expect_patterns` | TX without RX, VHAL event without `onChangeEvent` | Any expect pattern not matched within `wait_s` |
| Silent crash-restart | `pidof` before/after | Service crashed and was auto-restarted by `am` / `init` | `pid_before != pid_after` |
| Retry storm / frequency anomaly | `analyze_logcat_diff` count ratio | Reconnect loops, repeated timeouts | Same signature count rises sharply vs OK baseline |
| Race amplification | Tier 2 / Tier 3 `race` / `seq` | Timing bugs reproduced deterministically | Any of the above during concurrent trigger |
| Slow drift (Option 2) | Counter deltas over N cycles | FD / memory / Binder ref slow leak | Monotonic increase across cycles |

### 4.2 Extensions to Existing Files
- **`web/ai/bugs/workflow.py`**:
  - Persist optional fields in bug `meta.json`: `repro_cmd`, `dumpsys_target`, `expect_patterns`, `forbid_patterns`, `last_repro_result`.
  - Add AI Agent tool `_tool_bug_run_repro` (registered in `agent_tools.py` & `tools/schemas.py`) so the AI Agent can run Stage 01 repro and Stage 05 re-verify directly.
- **`web/ai/bugs/routes.py`**:
  - `POST /api/bugs/<slug>/run-repro` — executes `run_bug_repro()`, optionally saves summary into Stage 01 (`evidence`) or Stage 05 (`verify`).
  - `POST /api/bugs/<slug>/compare-dumpsys` — standalone in-memory diff of two pasted/captured `dumpsys` snapshots (Before vs After).
- **`web/static/js/tab_bugs.js` & `web/static/index.html`**:
  - Stage 01 (**Evidence**): inputs for **Repro Command**, **Dumpsys Target** (e.g. `car_service`, `audio`, `activity service ...`), **Expect / Forbid Regex**, and **▶ Run Repro & Capture** button.
  - Stage 05 (**Verify & Docs**): **▶ Re-run Repro & Verify** button showing PASS/FAIL badge + side-by-side `dumpsys` Before/After diff + `logcat` FAIL-vs-OK diff.

---

## 5. Mandatory Safety & Security Guardrails

1. **Android-side Build Guard**: Any custom `ShellCommand` / `Service.dump()` debug trigger in AOSP code **must** be gated behind `Build.IS_DEBUGGABLE` (`userdebug`/`eng`) and `Binder.getCallingUid() == Process.SHELL_UID || Process.ROOT_UID`. Never ship debug triggers on `user` builds.
2. **Host-side Command Guard**: Reuse `validate_step_cmd()` (`dumpsys_compare.py`) + strict timeout (`30s` default) in `repro_runner.py`. The `cmd ` prefix is broad, so the guard **must also deny destructive subcommands** (e.g. `cmd package uninstall|clear|disable`, `cmd settings put|delete`, `cmd wifi`/`cmd connectivity` toggles, `cmd user remove`, `cmd role`) — see Known Gaps §6.1.
3. **AI Auto-Fix Cap**: Limit autonomous `fix → deploy → re-verify` loops to **max 2–3 iterations**; require user **Approve & Write** on code diffs before pushing to DUT.
4. **Zero Raw Log Bloat**: Keep captured `logcat` / `dumpsys` snapshots in memory and only persist compact diff summaries in bug artifacts.

---

## 6. Test Plan (Before & After Implementation)

- **`tests/test_bugs_dumpsys_compare.py`** (✅ exists, offline): target/step allowlist, section extraction, normalization, counter-delta leak, 3-step call order with `shell=False`, routes, presets from real `config/cli/*.config` + overlay.
- **`tests/test_bugs_repro_diff.py`** (Phase 1, offline with mocked `subprocess.run`):
  - `run_bug_repro` runs in exact order: `date` (DUT timestamp) → `pidof` + `dumpsys BEFORE` → `repro_cmd` → poll `logcat -d -T <ts>` → `pidof` + `dumpsys AFTER`. **`logcat -c` is used only as fallback when the DUT timestamp cannot be read.**
  - `expect_patterns` / `forbid_patterns` produce accurate verdicts (`FATAL EXCEPTION` forces `FAIL` even when `exit_code == 0`).
  - PID change forces `FAIL` (silent crash-restart).
  - Blocked/destructive commands are rejected before execution.
- Regression check: `tests/test_bugs_tab.py` + `tests/test_config_paths_sync.py`.

### 6.1 Known Detector Gaps (verified by probing — fix with regression tests)

| # | Module / Function | Gap (reproduced) | Required fix |
|---|---|---|---|
| G1 | `dumpsys_compare.detect_counter_deltas` | Counters without an inline `Label:` prefix collapse into one key (`count`), last value wins → `Listeners: count 1→5` with `Clients: count=3` reports **no leak** | Key counters by nearest parent header (e.g. `Listeners > count`) or by occurrence index |
| G2 | `dumpsys_compare.extract_dumpsys_section` | Flat sections (header and body at the same indent) return **only the header line** | Fallback: if block has only the header, read until next blank line / divider (`****`, `---`, `===`) / next header-like line |
| G3 | `logcat_diff.analyze_logcat_diff` | Set-based diff ignores frequency: `retry connect` ×1 (OK) vs ×50 (FAIL) reports **0 findings** | Add "frequency anomaly" section when FAIL count ≥ N× OK count (e.g. ≥5× and ≥10) |
| G4 | `dumpsys_compare.validate_step_cmd` | `cmd ` prefix allows destructive subcommands (`cmd package uninstall`, `cmd settings put`) | Add subcommand denylist (§5, item 2) |
| G5 | `logcat_diff.pull_adb_logcat_snippet` | No `-s <serial>` → fails with `more than one device`; inconsistent with dumpsys tool | Accept `serial` param, reuse `_build_adb_prefix()` |
| G6 | Auto 1→2→3 (`run_3step_dumpsys_compare`) | Single signal (dumpsys only) | Superseded by `repro_runner.py` multi-signal verdict (§4.1.1) |

---

## 7. Future Roadmap (Options 2–5)

**Order:** fix Known Gaps G1–G5 → Phase 1 `repro_runner.py` (closes G6) → Options below.

- **Option 2 — HIL Power Relay Stress Loop**: Chain `telua_web_power_controls.py` (`ACC OFF → sleep → ACC ON → wait ADB`) + `run_bug_repro()` for 50–100 overnight cycles to catch intermittent suspend/resume bugs.
- **Option 3 — ANR & Native Tombstone Auto-Triage**: Pull latest `/data/anr/` or `/data/tombstones/`, detect lock-inversion cycles, and correlate frames with VectorDB.
- **Option 4 — Auto Regression Hunter**: Combine `run_bug_repro()` PASS/FAIL verdict with recent Gerrit CLs / `git bisect` to pinpoint the regressing commit.
- **Option 5 — 1-Click Distill to `telua_work_experience`**: Export verified Stage 05 bugs into a concise Markdown lesson-learned doc (Symptom + Repro Command + Logcat/Dumpsys Diff + Root Cause + Fix) for VectorDB reuse.
