"""3-Step Dumpsys Compare engine for Bugs & Logcat Triage.

Supports the closed-loop 3-step state inspection flow:
  Step 1: Capture (or paste) `dumpsys <target>` BEFORE
  Step 2: Run an optional ADB trigger command (or perform manual action on DUT)
  Step 3: Capture (or paste) `dumpsys <target>` AFTER and run `diff_dumpsys()`
          with optional section filtering, volatile-token normalization, and
          counter-delta state-leak detection.
"""

from __future__ import annotations

import difflib
import re
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

_SHELL_META_RE = re.compile(r"[;|&`$><\r\n]")

_ALLOWED_STEP_PREFIXES = (
    "cmd ",
    "dumpsys ",
    "am broadcast ",
    "am start-service ",
    "am start ",
    "am force-stop ",
    "am instrument ",
    "input ",
    "sleep ",
    "wait",
)

_BLOCKED_STEP_RE = re.compile(
    r"(?:`|\$\(|>>?|<|\b(?:rm|dd|mkfs|reboot|flash|fastboot|format|chmod|chown|setenforce|su|curl|wget|nc|netcat|killall|pkill|mount|umount)\b)",
    re.IGNORECASE,
)

# `cmd <service>` is broad: deny subcommands that mutate packages, settings, users, or connectivity on the DUT.
_DANGEROUS_CMD_SUB_RE = re.compile(
    r"^cmd\s+(?:"
    r"package\s+(?:uninstall|clear|disable|disable-user|disable-until-used|suspend|hide|install|install-existing|reset-permissions|revoke|set-installer)\b"
    r"|settings\s+(?:put|delete|reset)\b"
    r"|user\s+(?:remove|create|switch)\b"
    r"|role\b|device_policy\b|account\b|lock_settings\b"
    r"|wifi\s+(?:set-wifi-enabled|forget-network|connect-network)\b"
    r"|connectivity\s+airplane-mode\b"
    r"|appops\s+(?:set|reset)\b"
    r"|overlay\s+(?:enable|disable)\b"
    r")",
    re.IGNORECASE,
)

# Header-like line used to terminate a flat (non-indented) dumpsys section.
_FLAT_HEADER_RE = re.compile(
    r"^(?:DUMP OF SERVICE\b.*|[-=*]{3,}.*|\*[^*].*\*|[A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-9_]*)+)$"
)

# Volatile patterns stripped when normalize=True so dumpsys diffs stay focused on real state changes
_VOLATILE_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?\b"), "<TIMESTAMP>"),
    (re.compile(r"\b\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?\b"), "<TIMESTAMP>"),
    (re.compile(r"\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b"), "<TIME>"),
    # Android Duration / uptime format e.g. +1d2h3m4s5ms, +450ms, 12m34s567ms
    (re.compile(r"(?<!\w)[+-]?(?:\d+d)?(?:\d+h)?(?:\d+m(?!s))?(?:\d+s)?\d+ms\b"), "<DUR>"),
    (re.compile(r"(?<!\w)[+-]?\d+[dhms](?:\d+[dhms])+\b"), "<DUR>"),
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "<HEX>"),
    (re.compile(r"@[0-9a-fA-F]{4,}\b"), "@<OBJ>"),
    (
        re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
        "<UUID>",
    ),
    (
        re.compile(
            r"\b(uptime|elapsedRealtime|lastUpdated|lastUpdateTime|timestamp|now|timeMs|durationMs)\s*([=:])\s*-?\d+\b",
            re.IGNORECASE,
        ),
        r"\1\2<N>",
    ),
    (re.compile(r"\b(pid)\s*([=:])\s*\d+\b", re.IGNORECASE), r"\1\2<PID>"),
]

# Counter patterns for automatic state-leak detection (e.g. Wake Locks: size=2, listeners=3)
_COUNTER_KEY_RE = re.compile(
    r"(?:([A-Za-z][A-Za-z0-9 _.-]{0,40}?)\s*:\s*)?"
    r"\b(size|count|listeners|callbacks|clients|active|pending|sessions|requests|receivers|observers|wakelocks)\s*([=:])\s*(\d+)\b",
    re.IGNORECASE,
)

_LEAK_SENSITIVE_KEYS = {
    "size",
    "count",
    "listeners",
    "callbacks",
    "clients",
    "pending",
    "receivers",
    "observers",
    "wakelocks",
}


def validate_dumpsys_target(target: str) -> Tuple[List[str], str]:
    """Validate and tokenize a `dumpsys` target (e.g. `car_service`, `activity service com.pkg/.Svc`)."""
    raw = str(target or "").strip()
    if not raw:
        return [], "Dumpsys target is required (e.g. car_service, audio, power, activity service ...)."
    if len(raw) > 200:
        return [], "Dumpsys target is too long (max 200 chars)."
    if _SHELL_META_RE.search(raw):
        return [], "Dumpsys target contains disallowed shell metacharacters."
    try:
        tokens = shlex.split(raw)
    except ValueError as exc:
        return [], f"Invalid dumpsys target syntax: {exc}"
    if not tokens:
        return [], "Dumpsys target is required."
    if tokens[0] == "dumpsys":
        tokens = tokens[1:]
    if not tokens:
        return [], "Dumpsys target is required after 'dumpsys'."
    return tokens, ""


def validate_step_cmd(remote_cmd: str) -> Tuple[str, str]:
    """Validate an ADB shell trigger command for Step 2 against a strict allowlist."""
    cmd = str(remote_cmd or "").strip()
    if not cmd:
        return "", ""
    if len(cmd) > 500:
        return "", "Step 2 command is too long (max 500 chars)."
    if "\n" in cmd or "\r" in cmd:
        return "", "Step 2 command must be a single line."
    if cmd.startswith("adb shell "):
        cmd = cmd[len("adb shell ") :].strip()
    if _BLOCKED_STEP_RE.search(cmd):
        return "", "Step 2 command contains a blocked/destructive token."

    # Split chained subcommands (&&, ;, &) and validate each against allowlist
    parts = [p.strip() for p in re.split(r"&&|[;&]", cmd) if p.strip()]
    if not parts:
        return "", ""
    for part in parts:
        if "|" in part:
            return "", f"Pipes are not allowed in Step 2 trigger command: '{part}'."
        if not any(part == pref or part.startswith(pref) for pref in _ALLOWED_STEP_PREFIXES):
            return (
                "",
                f"Subcommand '{part}' is not in the Step 2 allowlist "
                "(allowed: cmd, dumpsys, am broadcast/start/start-service/force-stop/instrument, input, sleep, wait).",
            )
        if part.startswith("wait") and part != "wait":
            return "", f"Invalid subcommand '{part}' (only bare 'wait' is allowed)."
        if _DANGEROUS_CMD_SUB_RE.match(part):
            return "", f"Destructive subcommand blocked in Step 2: '{part}'."
    return cmd, ""


def _build_adb_prefix(serial: str = "") -> List[str]:
    s = str(serial or "").strip()
    if s and not _SHELL_META_RE.search(s):
        return ["adb", "-s", s]
    return ["adb"]


def capture_adb_dumpsys(target: str, serial: str = "", timeout_s: int = 15) -> Tuple[str, str]:
    """Capture `adb [-s serial] shell dumpsys <target>` safely with shell=False."""
    tokens, err = validate_dumpsys_target(target)
    if err:
        return "", err
    cmd = [*_build_adb_prefix(serial), "shell", "dumpsys", *tokens]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=max(3, min(60, int(timeout_s or 15))),
            shell=False,
        )
        if res.returncode != 0:
            msg = (res.stderr or res.stdout or f"adb dumpsys exited with {res.returncode}").strip()
            return "", msg[:400]
        return res.stdout or "", ""
    except FileNotFoundError:
        return "", "adb binary not found in PATH."
    except subprocess.TimeoutExpired:
        return "", f"adb shell dumpsys {' '.join(tokens)} timed out after {timeout_s}s."
    except Exception as exc:
        return "", str(exc)


def run_adb_step_cmd(
    remote_cmd: str,
    serial: str = "",
    wait_s: float = 1.0,
    timeout_s: int = 30,
) -> Dict[str, Any]:
    """Execute a validated Step 2 trigger command via `adb shell` (shell=False on host)."""
    cleaned, err = validate_step_cmd(remote_cmd)
    if err:
        return {"ok": False, "exit_code": -1, "stdout": "", "stderr": "", "elapsed_ms": 0, "error": err}
    if not cleaned:
        return {"ok": True, "exit_code": 0, "stdout": "(No Step 2 command — manual action)", "stderr": "", "elapsed_ms": 0, "error": ""}

    cmd = [*_build_adb_prefix(serial), "shell", cleaned]
    t0 = time.monotonic()
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=max(3, min(90, int(timeout_s or 30))),
            shell=False,
        )
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        wait_clamped = max(0.0, min(15.0, float(wait_s or 0.0)))
        if res.returncode == 0 and wait_clamped > 0:
            time.sleep(wait_clamped)
        return {
            "ok": res.returncode == 0,
            "exit_code": res.returncode,
            "stdout": (res.stdout or "").strip()[:4000],
            "stderr": (res.stderr or "").strip()[:2000],
            "elapsed_ms": elapsed_ms,
            "error": "" if res.returncode == 0 else ((res.stderr or res.stdout or f"exit {res.returncode}").strip()[:400]),
        }
    except FileNotFoundError:
        return {"ok": False, "exit_code": -1, "stdout": "", "stderr": "", "elapsed_ms": 0, "error": "adb binary not found in PATH."}
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": "",
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
            "error": f"Step 2 command timed out after {timeout_s}s.",
        }
    except Exception as exc:
        return {"ok": False, "exit_code": -1, "stdout": "", "stderr": "", "elapsed_ms": 0, "error": str(exc)}


def extract_dumpsys_section(text: str, section: str) -> Tuple[str, bool]:
    """Extract section block(s) matching `section` (case-insensitive substring) by indentation."""
    sec = str(section or "").strip()
    if not sec:
        return str(text or ""), True

    lines = str(text or "").splitlines()
    needle = sec.lower()
    blocks: List[List[str]] = []
    i = 0
    n = len(lines)

    while i < n:
        ln = lines[i]
        if needle in ln.lower():
            base_indent = len(ln) - len(ln.lstrip(" \t"))
            block = [ln]
            i += 1
            while i < n:
                nxt = lines[i]
                stripped = nxt.strip()
                if not stripped:
                    block.append(nxt)
                    i += 1
                    continue
                nxt_indent = len(nxt) - len(nxt.lstrip(" \t"))
                # Stop when we return to the same or shallower indentation level (new sibling section),
                # unless it's a decorative divider line directly under the header.
                if nxt_indent <= base_indent and not set(stripped).issubset({"-", "="}):
                    break
                block.append(nxt)
                i += 1
            # Trim trailing blank lines in the block
            while block and not block[-1].strip():
                block.pop()
            # Flat section fallback: header and body share the same indent (e.g. plain `CarAudioService` header).
            # Read following lines until a blank line or the next header-like line.
            if len(block) == 1:
                while i < n:
                    nxt = lines[i]
                    stripped = nxt.strip()
                    if not stripped or _FLAT_HEADER_RE.match(stripped):
                        break
                    block.append(nxt)
                    i += 1
            blocks.append(block)
        else:
            i += 1

    if not blocks:
        return "", False
    return "\n".join("\n".join(b) for b in blocks), True


def normalize_dumpsys_line(line: str) -> str:
    """Normalize volatile tokens (timestamps, durations, hex addrs, PIDs) in a dumpsys line."""
    s = str(line or "")
    for pat, repl in _VOLATILE_PATTERNS:
        s = pat.sub(repl, s)
    return s


def _line_indent(line: str) -> int:
    expanded = str(line or "").expandtabs(4)
    return len(expanded) - len(expanded.lstrip(" "))


def _scan_counters(txt: str) -> Dict[str, Tuple[str, int]]:
    """Map unique counter labels -> (raw_key, value).

    Labels are scoped by inline prefix (`Wake Locks: size=1`), the line's own head
    (`Foo.WakeLocks: ref count=1`), or the nearest less-indented parent header
    (`Listeners:` -> `  count=1`). Repeated labels get an occurrence suffix (`#2`)
    so values never overwrite each other.
    """
    counts: Dict[str, Tuple[str, int]] = {}
    seen: Dict[str, int] = {}
    stack: List[Tuple[int, str]] = []
    for ln in str(txt or "").splitlines():
        stripped = ln.strip()
        if not stripped:
            continue
        indent = _line_indent(ln)
        while stack and stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1] if stack else ""
        own_head = stripped.split(":", 1)[0].strip() if ":" in stripped else ""

        for m in _COUNTER_KEY_RE.finditer(stripped):
            prefix = (m.group(1) or "").strip()
            key = m.group(2).strip()
            val = int(m.group(4))
            scope = prefix
            if not scope and own_head and own_head.lower() != key.lower():
                scope = own_head
            if not scope:
                scope = parent
            scope = scope[:60]
            base_label = f"{scope}: {key}" if scope else key
            seen[base_label] = seen.get(base_label, 0) + 1
            label = base_label if seen[base_label] == 1 else f"{base_label} #{seen[base_label]}"
            counts[label] = (key.lower(), val)

        head_name = (own_head or stripped).rstrip(":").strip()[:60]
        stack.append((indent, head_name))
    return counts


def detect_counter_deltas(before_text: str, after_text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Detect numeric counter changes (`size=N`, `listeners=N`, etc.) between BEFORE and AFTER."""
    b_map = _scan_counters(before_text)
    a_map = _scan_counters(after_text)
    deltas: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    all_keys = list(dict.fromkeys([*b_map.keys(), *a_map.keys()]))
    for label in all_keys:
        raw_key = (b_map.get(label) or a_map.get(label) or ("", 0))[0]
        bv = b_map.get(label, (raw_key, 0))[1]
        av = a_map.get(label, (raw_key, 0))[1]
        if bv == av:
            continue
        delta = av - bv
        is_leak = delta > 0 and raw_key in _LEAK_SENSITIVE_KEYS
        entry = {
            "label": label,
            "before": bv,
            "after": av,
            "delta": delta,
            "leak_warning": is_leak,
        }
        deltas.append(entry)
        if is_leak:
            warnings.append(entry)
    return deltas, warnings


def diff_dumpsys(
    before_text: str,
    after_text: str,
    section: str = "",
    normalize: bool = True,
    max_diff_lines: int = 160,
    target: str = "",
) -> Dict[str, Any]:
    """Compare two `dumpsys` snapshots (BEFORE vs AFTER) with section filtering & normalization."""
    sec = str(section or "").strip()
    b_raw, b_found = extract_dumpsys_section(before_text, sec)
    a_raw, a_found = extract_dumpsys_section(after_text, sec)

    b_lines_raw = b_raw.splitlines()
    a_lines_raw = a_raw.splitlines()

    if normalize:
        b_cmp = [normalize_dumpsys_line(ln) for ln in b_lines_raw]
        a_cmp = [normalize_dumpsys_line(ln) for ln in a_lines_raw]
    else:
        b_cmp = b_lines_raw
        a_cmp = a_lines_raw

    raw_diff = list(
        difflib.unified_diff(
            b_cmp,
            a_cmp,
            fromfile="dumpsys_BEFORE",
            tofile="dumpsys_AFTER",
            lineterm="",
            n=2,
        )
    )

    cap = max(20, min(600, int(max_diff_lines or 160)))
    truncated = len(raw_diff) > cap
    shown_diff = raw_diff[:cap]

    added_count = sum(1 for ln in raw_diff if ln.startswith("+") and not ln.startswith("+++"))
    removed_count = sum(1 for ln in raw_diff if ln.startswith("-") and not ln.startswith("---"))
    identical = (added_count == 0 and removed_count == 0)

    counter_deltas, leak_warnings = detect_counter_deltas(b_raw, a_raw)

    # Build compact Markdown summary for evidence.md / verify.md
    hdr_target = f" (`{target}`)" if target else ""
    hdr_sec = f" · section: `{sec}`" if sec else ""
    md_lines = [
        f"### ⚖️ Dumpsys Diff (BEFORE vs AFTER){hdr_target}{hdr_sec}",
        f"- **Lines:** BEFORE `{len(b_lines_raw)}` → AFTER `{len(a_lines_raw)}` · "
        f"**Changes:** `+{added_count}` / `-{removed_count}` · "
        f"**Normalize:** `{'ON' if normalize else 'OFF'}`",
    ]
    if sec and (not b_found or not a_found):
        md_lines.append(
            f"- ⚠️ **Section filter note:** `{sec}` found in BEFORE=`{b_found}`, AFTER=`{a_found}`."
        )
    if leak_warnings:
        md_lines.append("- ⚠️ **Potential State/Resource Leak (`after > before`):**")
        for w in leak_warnings[:10]:
            md_lines.append(f"  - `{w['label']}`: `{w['before']}` → `{w['after']}` (`+{w['delta']}`)")
    elif counter_deltas:
        md_lines.append("- **Counter Deltas:**")
        for c in counter_deltas[:10]:
            sign = "+" if c["delta"] > 0 else ""
            md_lines.append(f"  - `{c['label']}`: `{c['before']}` → `{c['after']}` (`{sign}{c['delta']}`)")

    if identical:
        md_lines.append("- ✅ **No state difference detected** (BEFORE and AFTER match).")
    else:
        md_lines.append("")
        md_lines.append("```diff")
        md_lines.extend(shown_diff)
        if truncated:
            md_lines.append(f"... ({len(raw_diff) - cap} more diff line(s) truncated)")
        md_lines.append("```")

    return {
        "ok": True,
        "target": target,
        "section": sec,
        "section_found_before": b_found,
        "section_found_after": a_found,
        "normalize": bool(normalize),
        "before_lines": len(b_lines_raw),
        "after_lines": len(a_lines_raw),
        "added_count": added_count,
        "removed_count": removed_count,
        "identical": identical,
        "truncated": truncated,
        "diff_lines": shown_diff,
        "unified_diff": "\n".join(shown_diff),
        "counter_deltas": counter_deltas,
        "leak_warnings": leak_warnings,
        "markdown": "\n".join(md_lines),
    }


def run_3step_dumpsys_compare(
    target: str,
    step_cmd: str = "",
    serial: str = "",
    section: str = "",
    normalize: bool = True,
    wait_s: float = 1.5,
    max_diff_lines: int = 160,
) -> Dict[str, Any]:
    """Run full 3-step flow: Step 1 dump BEFORE -> Step 2 run trigger -> Step 3 dump AFTER & compare."""
    # Validate Step 2 command upfront before touching DUT
    if str(step_cmd or "").strip():
        _, cmd_err = validate_step_cmd(step_cmd)
        if cmd_err:
            return {"ok": False, "error": cmd_err, "stage_failed": "step2_validate"}

    # Step 1: Dump BEFORE
    before_text, err1 = capture_adb_dumpsys(target, serial=serial)
    if err1:
        return {"ok": False, "error": f"Step 1 (BEFORE) failed: {err1}", "stage_failed": "step1_before"}

    # Step 2: Run trigger (or wait if empty)
    if str(step_cmd or "").strip():
        step_res = run_adb_step_cmd(step_cmd, serial=serial, wait_s=wait_s)
    else:
        wait_clamped = max(0.0, min(15.0, float(wait_s or 0.0)))
        if wait_clamped > 0:
            time.sleep(wait_clamped)
        step_res = {"ok": True, "exit_code": 0, "stdout": "(No Step 2 command)", "stderr": "", "elapsed_ms": 0, "error": ""}

    # Step 3: Dump AFTER & Compare
    after_text, err3 = capture_adb_dumpsys(target, serial=serial)
    if err3:
        return {
            "ok": False,
            "error": f"Step 3 (AFTER) failed: {err3}",
            "stage_failed": "step3_after",
            "before_text": before_text,
            "step_result": step_res,
        }

    diff_res = diff_dumpsys(
        before_text=before_text,
        after_text=after_text,
        section=section,
        normalize=normalize,
        max_diff_lines=max_diff_lines,
        target=target,
    )
    return {
        "ok": True,
        "target": target,
        "section": section,
        "before_text": before_text,
        "after_text": after_text,
        "step_result": step_res,
        "diff": diff_res,
    }


def _parse_bash_arrays_and_vars(text: str) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
    """Lightweight read-only parser for Bash `VAR="val"` and `ARR=( "item" ... )` in Telua config files."""
    vars_map: Dict[str, str] = {}
    arrays_map: Dict[str, List[str]] = {}
    lines = str(text or "").splitlines()
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i].strip()
        if not ln or ln.startswith("#"):
            i += 1
            continue
        # Array start: NAME=(
        m_arr = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*\((.*)$", ln)
        if m_arr:
            name = m_arr.group(1)
            rest = m_arr.group(2).strip()
            items: List[str] = []
            if ")" in rest:
                inner = rest.split(")", 1)[0]
                items.extend(re.findall(r'"([^"]*)"', inner))
                arrays_map[name] = items
                i += 1
                continue
            i += 1
            while i < n:
                sub = lines[i].strip()
                if sub.startswith(")"):
                    break
                if sub and not sub.startswith("#"):
                    # Capture quoted string on this line
                    m_q = re.match(r'^"((?:\\.|[^"\\])*)"', sub)
                    if m_q:
                        items.append(m_q.group(1).replace('\\"', '"'))
                i += 1
            arrays_map[name] = items
            i += 1
            continue
        # Simple scalar variable: VAR="value"
        m_var = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*"((?:\\.|[^"\\])*)"', ln)
        if m_var:
            vars_map[m_var.group(1)] = m_var.group(2).replace('\\"', '"')
        i += 1
    return vars_map, arrays_map


def _clean_dumpsys_cmd_to_target(raw_cmd: str) -> str:
    """Convert `adb shell dumpsys foo --bar | grep ...` -> `foo --bar`."""
    s = str(raw_cmd or "").strip()
    if "|" in s:
        s = s.split("|", 1)[0].strip()
    s = re.sub(r"^adb\s+shell\s+", "", s).strip()
    s = re.sub(r"^dumpsys\s+", "", s).strip()
    return s


def load_dumpsys_presets(repo_root: Path) -> Dict[str, Any]:
    """Read `const_dumpsys.config`, `const_car.config`, `const_multi_cli.config` (+ optional overlays)
    as safe read-only presets for the 3-Step Dumpsys Compare UI.
    """
    root = Path(repo_root)
    dumpsys_targets: List[Dict[str, str]] = []
    seen_targets: Dict[str, int] = {}

    # 1. Step 1 & 3 Dumpsys targets from config/cli/const_dumpsys.config (+ optional overlay)
    dump_files = [
        ("const_dumpsys.config", root / "config" / "cli" / "const_dumpsys.config"),
        ("overlay/const_dumpsys.config", root / "config" / "overlay" / "cli" / "const_dumpsys.config"),
    ]
    for src_name, fp in dump_files:
        if not fp.is_file():
            continue
        try:
            _, arrays = _parse_bash_arrays_and_vars(fp.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        for entry in arrays.get("DUMP_GROUP_LIST", []):
            parts = [p.strip() for p in entry.split("::")]
            if not parts or not parts[0]:
                continue
            gid = parts[0]
            desc = parts[1] if len(parts) > 1 else gid
            cmd_var = "DUMP_CMD_" + re.sub(r"[^A-Za-z0-9]+", "_", gid).upper()
            cmds = arrays.get(cmd_var, [])
            if not cmds:
                continue
            target_str = _clean_dumpsys_cmd_to_target(cmds[0])
            _, err = validate_dumpsys_target(target_str)
            if err:
                continue
            item = {"id": gid, "label": f"{gid} — {desc}", "target": target_str, "source": src_name}
            if gid in seen_targets:
                dumpsys_targets[seen_targets[gid]] = item
            else:
                seen_targets[gid] = len(dumpsys_targets)
                dumpsys_targets.append(item)

    # 2. Step 2 triggers from const_car.config (single ADB triggers) + const_multi_cli.config (+ overlay my_cli)
    step2_presets: List[Dict[str, str]] = []
    seen_steps: Dict[str, int] = {}

    car_fp = root / "config" / "cli" / "const_car.config"
    if car_fp.is_file():
        try:
            vmap, arrays = _parse_bash_arrays_and_vars(car_fp.read_text(encoding="utf-8", errors="replace"))
            for entry in arrays.get("CAR_CLI_LIST", []):
                parts = [p.strip() for p in entry.split("::")]
                if len(parts) < 3:
                    continue
                act, desc, raw_cmd = parts[0], parts[1], parts[2]
                if act in ("up", "down", "mute"):
                    continue  # skip short aliases to keep dropdown concise
                # Expand $VAR references
                cmd_expanded = re.sub(r"\$([A-Za-z_][A-Za-z0-9_]*)", lambda m: vmap.get(m.group(1), m.group(0)), raw_cmd)
                cleaned, err = validate_step_cmd(cmd_expanded)
                if err or not cleaned:
                    continue
                pid = f"car:{act}"
                seen_steps[pid] = len(step2_presets)
                step2_presets.append({
                    "id": pid,
                    "label": f"[car] {act} — {desc}",
                    "cmd": cleaned,
                    "source": "const_car.config",
                })
        except Exception:
            pass

    multi_files = [
        ("const_multi_cli.config", "MULTI_GROUP_LIST", "MULTI_CMD_", root / "config" / "cli" / "const_multi_cli.config"),
        ("overlay/const_my_cli.config", "MY_GROUP_LIST", "MY_CMD_", root / "config" / "overlay" / "cli" / "const_my_cli.config"),
    ]
    for src_name, list_key, cmd_prefix, fp in multi_files:
        if not fp.is_file():
            continue
        try:
            _, arrays = _parse_bash_arrays_and_vars(fp.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        for entry in arrays.get(list_key, []):
            parts = [p.strip() for p in entry.split("::")]
            if not parts or not parts[0]:
                continue
            gid = parts[0]
            desc = parts[1] if len(parts) > 1 else gid
            cmd_var = cmd_prefix + re.sub(r"[^A-Za-z0-9]+", "_", gid).upper()
            raw_steps = arrays.get(cmd_var, [])
            if not raw_steps:
                continue
            chain: List[str] = []
            valid_group = True
            for st in raw_steps:
                st_s = st.strip()
                if not st_s or st_s == "adb wait-for-device":
                    continue
                if st_s.startswith("adb shell "):
                    st_s = st_s[len("adb shell ") :].strip()
                elif st_s.startswith("sleep "):
                    pass
                else:
                    # Non-ADB host command (e.g. adb reboot, sudo, nohup, cd ...) -> skip group
                    valid_group = False
                    break
                chain.append(st_s)
            if not valid_group or not chain:
                continue
            joined = " && ".join(chain)
            cleaned, err = validate_step_cmd(joined)
            if err or not cleaned:
                continue
            pid = f"multi:{gid}"
            tag = "my" if "my_cli" in src_name else "multi"
            item = {"id": pid, "label": f"[{tag}] {gid} — {desc}", "cmd": cleaned, "source": src_name}
            if pid in seen_steps:
                step2_presets[seen_steps[pid]] = item
            else:
                seen_steps[pid] = len(step2_presets)
                step2_presets.append(item)

    return {
        "ok": True,
        "dumpsys_targets": dumpsys_targets,
        "step2_presets": step2_presets,
    }
