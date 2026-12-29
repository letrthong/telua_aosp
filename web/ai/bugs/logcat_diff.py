"""Logcat ADB pull & OK-vs-FAIL Drain-style diff analyzer extracted from telua_web_bugs.py."""

import re
import subprocess
from typing import Dict, List, Tuple

# Frequency anomaly (retry storm / loop): FAIL count must be >= both thresholds vs OK baseline
_FREQ_MIN_FAIL_COUNT = 10
_FREQ_MIN_RATIO = 5


def _bugs_facade():
    """Late import of telua_web_bugs so unittest mock.patch on telua_web_bugs always applies."""
    from .. import telua_web_bugs as bm
    return bm


def pull_adb_logcat_snippet(lines_limit: int = 120, serial: str = "") -> Tuple[str, str]:
    """Best-effort capture of recent Android logcat Error/Warning/Fatal lines via adb (optional `-s serial`)."""
    from .dumpsys_compare import _build_adb_prefix
    try:
        res = subprocess.run(
            [*_build_adb_prefix(serial), "logcat", "-d", "-v", "time", "-t", str(max(20, min(500, int(lines_limit))))],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
        )
        if res.returncode != 0:
            err_msg = (res.stderr or res.stdout or "adb logcat failed").strip()
            return "", err_msg[:300]
        return (res.stdout or "").strip(), ""
    except FileNotFoundError:
        return "", "adb binary not found in PATH."
    except subprocess.TimeoutExpired:
        return "", "adb logcat timed out after 10s."
    except Exception as exc:
        return "", str(exc)


def _normalize_log_signature(tag: str, msg: str) -> str:
    s = str(msg or "").strip()
    # Strip volatile tokens: hex addresses, object hashes, UUIDs, timestamps, raw numbers
    s = re.sub(r"0x[0-9a-fA-F]+", "<HEX>", s)
    s = re.sub(r"@[0-9a-fA-F]{4,}", "@<OBJ>", s)
    s = re.sub(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "<UUID>", s)
    s = re.sub(r"\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b", "<TIME>", s)
    s = re.sub(r"\b\d+\b", "<N>", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > 160:
        s = s[:160] + "…"
    return f"{tag}: {s}" if tag else s


def analyze_logcat_diff(
    ok_text: str,
    fail_text: str,
    tags: str = "",
    keywords: str = "",
    min_level: str = "I",
    max_items: int = 30,
) -> dict:
    """In-memory Differential Logcat Analysis (OK vs FAIL) with tag/keyword/level filtering.

    Produces a compact Markdown summary (~1-4 KB) of:
      1) New errors/warnings appearing ONLY in FAIL
      2) Expected events present in OK but MISSING in FAIL (break-point clues)
      3) Other new events appearing ONLY in FAIL
    """
    _bm = _bugs_facade()
    _ERROR_HINT_RE = _bm._ERROR_HINT_RE
    _LOGCAT_THREADTIME_RE = _bm._LOGCAT_THREADTIME_RE
    _LOG_LEVEL_RANK = _bm._LOG_LEVEL_RANK
    _normalize_log_signature = _bm._normalize_log_signature
    tag_list = [t.strip().lower() for t in re.split(r"[,;\s]+", str(tags or "")) if t.strip()]
    kw_list = [k.strip().lower() for k in re.split(r"[,;]+", str(keywords or "")) if k.strip()]
    min_lv = str(min_level or "I").strip().upper()[:1]
    min_rank = _LOG_LEVEL_RANK.get(min_lv, 2)
    cap = max(5, min(80, int(max_items or 30)))

    def _parse(text: str):
        total = 0
        kept = 0
        ordered_sigs: List[str] = []
        sig_info: Dict[str, dict] = {}
        for raw_ln in str(text or "").splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            total += 1
            m = _LOGCAT_THREADTIME_RE.match(ln)
            if m:
                lv, tag, msg = m.group(1), m.group(2).strip(), m.group(3).strip()
            else:
                lv, tag, msg = "I", "", ln

            is_err = (lv in ("E", "F", "A")) or bool(_ERROR_HINT_RE.search(ln))
            rank = _LOG_LEVEL_RANK.get(lv, 2)
            if rank < min_rank and not is_err:
                continue
            if tag_list:
                t_low = tag.lower()
                if not any(t in t_low for t in tag_list):
                    continue
            if kw_list:
                ln_low = ln.lower()
                if not any(k in ln_low for k in kw_list):
                    continue

            kept += 1
            sig = _normalize_log_signature(tag, msg)
            if sig not in sig_info:
                ordered_sigs.append(sig)
                sig_info[sig] = {"count": 1, "level": lv, "is_err": is_err, "sample": ln[:220]}
            else:
                sig_info[sig]["count"] += 1
                if is_err:
                    sig_info[sig]["is_err"] = True
        return total, kept, ordered_sigs, sig_info

    ok_total, ok_kept, ok_order, ok_map = _parse(ok_text)
    fail_total, fail_kept, fail_order, fail_map = _parse(fail_text)

    only_fail_errors = []
    only_fail_other = []
    for sig in fail_order:
        if sig in ok_map:
            continue
        info = fail_map[sig]
        entry = {"sig": sig, "count": info["count"], "level": info["level"], "sample": info["sample"]}
        if info["is_err"] or info["level"] in ("W", "E", "F", "A"):
            only_fail_errors.append(entry)
        else:
            only_fail_other.append(entry)

    missing_in_fail = []
    for sig in ok_order:
        if sig in fail_map:
            continue
        info = ok_map[sig]
        missing_in_fail.append({"sig": sig, "count": info["count"], "level": info["level"], "sample": info["sample"]})

    # Frequency anomalies: same signature in both, but FAIL count spikes vs OK (retry storm / reconnect loop)
    freq_anomalies = []
    for sig in fail_order:
        if sig not in ok_map:
            continue
        oc = ok_map[sig]["count"]
        fc = fail_map[sig]["count"]
        if fc >= _FREQ_MIN_FAIL_COUNT and fc >= _FREQ_MIN_RATIO * oc:
            freq_anomalies.append({
                "sig": sig,
                "ok_count": oc,
                "fail_count": fc,
                "ratio": round(fc / max(oc, 1), 1),
                "level": fail_map[sig]["level"],
                "sample": fail_map[sig]["sample"],
            })
    freq_anomalies.sort(key=lambda e: -e["fail_count"])

    filter_desc = f"min_level={min_lv}"
    if tag_list:
        filter_desc += f", tags={','.join(tag_list)}"
    if kw_list:
        filter_desc += f", keywords={','.join(kw_list)}"

    md = [
        "### ⚖️ Differential Logcat Summary (OK vs FAIL)",
        f"- **Filter:** `{filter_desc}`",
        f"- **Lines scanned:** OK `{ok_kept}/{ok_total}` kept · FAIL `{fail_kept}/{fail_total}` kept",
        f"- **Findings:** `{len(only_fail_errors)}` error/warn-only in FAIL · `{len(missing_in_fail)}` expected events missing in FAIL · `{len(freq_anomalies)}` frequency anomalies",
        "",
        "#### 🔴 1. New Errors / Warnings (Only in FAIL)",
    ]
    if only_fail_errors:
        for e in only_fail_errors[:cap]:
            md.append(f"- `[{e['level']}]` (×{e['count']}) `{e['sample']}`")
    else:
        md.append("- _(None detected under current filter)_")

    md.append("")
    md.append("#### 🟡 2. Missing Events (Present in OK, Disappeared in FAIL)")
    if missing_in_fail:
        for e in missing_in_fail[:cap]:
            md.append(f"- `[{e['level']}]` (×{e['count']}) `{e['sample']}`")
    else:
        md.append("- _(None detected under current filter)_")

    if freq_anomalies:
        md.append("")
        md.append("#### 🟠 Frequency Anomalies (Retry Storm / Loop — count spike vs OK)")
        for e in freq_anomalies[:cap]:
            md.append(f"- `[{e['level']}]` OK ×{e['ok_count']} → FAIL ×{e['fail_count']} (×{e['ratio']}) `{e['sample']}`")

    if only_fail_other:
        md.append("")
        md.append("#### 🔵 3. Other New Events (Only in FAIL)")
        for e in only_fail_other[: max(5, cap // 2)]:
            md.append(f"- `[{e['level']}]` (×{e['count']}) `{e['sample']}`")

    return {
        "ok_lines_total": ok_total,
        "ok_lines_kept": ok_kept,
        "fail_lines_total": fail_total,
        "fail_lines_kept": fail_kept,
        "new_error_count": len(only_fail_errors),
        "missing_event_count": len(missing_in_fail),
        "frequency_anomaly_count": len(freq_anomalies),
        "only_fail_errors": only_fail_errors[:cap],
        "missing_in_fail": missing_in_fail[:cap],
        "frequency_anomalies": freq_anomalies[:cap],
        "markdown": "\n".join(md) + "\n",
    }

