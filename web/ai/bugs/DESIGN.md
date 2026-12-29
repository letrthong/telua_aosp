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

## 3. Android-Side `ShellCommand` & Trigger Patterns

### 3.1 Built-in & Custom Trigger Patterns
1. **System Service (`ServiceManager`)**:
   ```bash
   adb shell cmd <service> <action> [args...]
   ```
2. **Regular APK Service (no `addService` / no SELinux changes needed)**:
   ```bash
   adb shell dumpsys activity service <pkg>/<ServiceClass> <action> [args...]
   ```
3. **AAOS Built-in Triggers (zero APK changes)**:
   ```bash
   adb shell cmd car_service inject-vhal-event <propId> <value>
   adb shell cmd car_service inject-key <keycode>
   ```
4. **2-Event Sequential Repro (controlled delay)**:
   ```bash
   adb shell "cmd <svc> event-a && sleep 0.2 && cmd <svc> event-b"
   ```
5. **2-Event Concurrent Repro (race condition / deadlock)**:
   ```bash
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

## 4. Proposed Architecture in `web/ai/bugs/`

### 4.1 New Module: `web/ai/bugs/repro_runner.py`
- **`run_bug_repro(repro_cmd, serial="", dumpsys_target="", dumpsys_section="", wait_s=3.0, expect_patterns=None, forbid_patterns=None, timeout_s=30)`**:
  1. **Host-side security**: never run `shell=True` on the host PC; pass `["adb", *(["-s", serial] if serial else []), "shell", remote_cmd]` and validate every sub-command inside `remote_cmd` against an allowlist (`cmd `, `dumpsys `, `am broadcast `, `am start-service `, `sleep `) + `_cmd_is_blocked()`.
  2. **Non-destructive logcat window**: capture DUT timestamp `ts = adb shell date +"%m-%d %H:%M:%S.000"` before firing (uses `adb logcat -d -T "$ts"` instead of `logcat -c` so live Logcat tabs are not wiped; falls back to `logcat -c` only if timestamp fails).
  3. If `dumpsys_target` is set, capture `dumpsys_before = adb shell dumpsys <dumpsys_target>`.
  4. Execute `repro_cmd` (capture `stdout`, `stderr`, `exit_code`, `elapsed_ms`).
  5. **Poll-until-match** (every `0.3s` up to `wait_s` instead of a fixed blind sleep): read `adb logcat -d -T "$ts"` (capped in memory); exit early as soon as all `expect_patterns` match or any `forbid_patterns` fire, then capture `dumpsys_after`.
  6. Compute **`diff_dumpsys(before_text, after_text, section=dumpsys_section)`**:
     - Optionally extract only the target section (`dumpsys_section`, e.g. `Audio Focus Stack`, `Wake Locks`) to keep diffs concise (<50 lines) for AI context.
     - Normalize volatile tokens (timestamps, uptime ms, PIDs, hex pointers) reusing `_normalize_log_signature` patterns from `logcat_diff.py`.
     - Return unified diff + concise summary (`added_lines`, `removed_lines`, `changed_sections`).
  7. Evaluate **PASS / FAIL Assertions**:
     - `forbid_patterns` (default: `FATAL EXCEPTION`, `ANR in`, `DeadObjectException`, `avc: denied`) → any hit marks `FAIL`.
     - `expect_patterns` (user/AI-defined regexes on `stdout` / `logcat` / `dumpsys_after`) → all must match for `PASS`.
  8. Return structured JSON `{ok, verdict: "PASS"|"FAIL", exit_code, elapsed_ms, stdout, logcat_summary, dumpsys_diff, matched_expect, matched_forbid}`.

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
2. **Host-side Command Guard**: Reuse `_cmd_is_blocked()` + strict timeout (`30s` default) in `repro_runner.py`.
3. **AI Auto-Fix Cap**: Limit autonomous `fix → deploy → re-verify` loops to **max 2–3 iterations**; require user **Approve & Write** on code diffs before pushing to DUT.
4. **Zero Raw Log Bloat**: Keep captured `logcat` / `dumpsys` snapshots in memory and only persist compact diff summaries in bug artifacts.

---

## 6. Test Plan (Before & After Implementation)

- **`tests/test_bugs_repro_diff.py`** (new unit test suite, fully offline with mocked `subprocess.run`):
  - `diff_dumpsys` normalizes volatile timestamps/PIDs/hex addresses and accurately highlights added/removed state lines (e.g. leaked WakeLock / audio focus entry).
  - `run_bug_repro` runs `logcat -c` → `dumpsys BEFORE` → `repro_cmd` → `dumpsys AFTER` → `logcat -d` in exact order.
  - `expect_patterns` and `forbid_patterns` produce accurate `PASS` / `FAIL` verdicts (e.g. `FATAL EXCEPTION` forces `FAIL` even when `exit_code == 0`).
  - Blocked/destructive commands are rejected before execution.
- Regression check: `tests/test_bugs_tab.py` + `tests/test_config_paths_sync.py`.

---

## 7. Future Roadmap (Options 2–5)

- **Option 2 — HIL Power Relay Stress Loop**: Chain `telua_web_power_controls.py` (`ACC OFF → sleep → ACC ON → wait ADB`) + `run_bug_repro()` for 50–100 overnight cycles to catch intermittent suspend/resume bugs.
- **Option 3 — ANR & Native Tombstone Auto-Triage**: Pull latest `/data/anr/` or `/data/tombstones/`, detect lock-inversion cycles, and correlate frames with VectorDB.
- **Option 4 — Auto Regression Hunter**: Combine `run_bug_repro()` PASS/FAIL verdict with recent Gerrit CLs / `git bisect` to pinpoint the regressing commit.
- **Option 5 — 1-Click Distill to `telua_work_experience`**: Export verified Stage 05 bugs into a concise Markdown lesson-learned doc (Symptom + Repro Command + Logcat/Dumpsys Diff + Root Cause + Fix) for VectorDB reuse.
