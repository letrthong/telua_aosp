"""AI Agent tools to trigger async AOSP tab jobs (tel b / tel t) with live UI streaming and completion callback."""

from typing import Any, Dict


def _import_aosp_jobs():
    try:
        from ... import telua_web_aosp_jobs as mod
        return mod
    except ImportError:
        import telua_web_aosp_jobs as mod
        return mod


def _format_job_summary(summary: Dict[str, Any]) -> str:
    if not summary.get("ok"):
        return f"[ERROR] {summary.get('error', 'Unknown job error')}"
    lines = [
        f"=== AOSP Job: {summary['job_id']} ===",
        f"Command: {summary['command']}",
        f"Status: {summary['status']} | Exit code: {summary['exit_code']} | Elapsed: {summary['elapsed_s']}s | Lines: {summary['line_count']}",
    ]
    if summary.get("log_file"):
        lines.append(f"Log file: {summary['log_file']}")
    errs = summary.get("error_lines") or []
    if errs:
        lines.append(f"\n--- Key Error Lines ({len(errs)}) ---")
        lines.extend(errs[-25:])
    matched = summary.get("matched_lines") or []
    if matched:
        lines.append(f"\n--- Grep Matches ({len(matched)}) ---")
        lines.extend(matched[-60:])
    else:
        tail = summary.get("tail_lines") or []
        if tail:
            lines.append(f"\n--- Tail Output ({len(tail)} lines) ---")
            lines.extend(tail[-80:])
    return "\n".join(lines)


def _tool_trigger_aosp_job(args: dict) -> str:
    """Trigger `tel b` / `tel t` (or any safe `tel ...` command) in the AOSP tab with live log streaming.

    When `wait=False` (default for long builds/tests), returns immediately with `job_id` so the AI Agent
    can continue other work; when the job finishes, the AOSP tab streams the log and automatically fires
    a completion callback back to the AI Agent with exit_code + error lines + tail log.
    """
    mod = _import_aosp_jobs()
    cmd = str(args.get("command") or "").strip()
    cwd = str(args.get("cwd") or "").strip()
    wait = bool(args.get("wait", False))
    callback_note = str(args.get("callback_note") or "").strip()
    try:
        timeout_s = max(5.0, min(float(args.get("timeout_s", 120)), 600.0))
    except (TypeError, ValueError):
        timeout_s = 120.0

    job, err = mod.start_aosp_job(
        command=cmd,
        cwd=cwd,
        triggered_by="ai_agent",
        callback_requested=(not wait),
        callback_note=callback_note,
    )
    if err or not job:
        return f"[ERROR] Failed to trigger AOSP job: {err}"

    jid = job["job_id"]
    if wait:
        completed, summary = mod.wait_for_aosp_job(jid, timeout_s=timeout_s)
        if completed:
            return _format_job_summary(summary)
        return (
            f"⏳ AOSP job `{jid}` (`{job['command']}`) is still running after {int(timeout_s)}s.\n"
            f"Live output is streaming in the AOSP tab (log: {job.get('log_file')}).\n"
            "You can continue other work and call `read_aosp_job_log` later."
        )

    return (
        f"🚀 Triggered AOSP job `{jid}` (`{job['command']}`) in background.\n"
        f"- Live log is now streaming in the **AOSP tab** (cwd: `{job['cwd']}`).\n"
        f"- Log file: `{job.get('log_file')}`\n"
        "- Callback: ENABLED — when the build/test finishes, you will automatically receive a callback with `exit_code`, error lines, and tail output. "
        "You can continue doing other work now."
    )


def _tool_read_aosp_job_log(args: dict) -> str:
    """Read status, error lines, and tail/grep log of an AOSP background job."""
    mod = _import_aosp_jobs()
    jid = str(args.get("job_id") or "").strip() or (mod.get_latest_job_id() or "")
    if not jid:
        return "No AOSP jobs have been run yet in this session."
    try:
        tail = max(10, min(int(args.get("tail", 120)), 400))
    except (TypeError, ValueError):
        tail = 120
    grep = str(args.get("grep") or "").strip()
    summary = mod.extract_job_log_summary(jid, tail=tail, grep=grep)
    return _format_job_summary(summary)
