"""AI Agent tools synced with Tab Logcat's live ring-buffer & event watcher."""


def _import_logcat():
    try:
        from ... import telua_web_logcat as mod
        return mod
    except ImportError:
        import telua_web_logcat as mod
        return mod


def _tool_read_logcat(args: dict) -> str:
    """Read filtered logcat lines from Tab Logcat's live ring-buffer (0ms) or fallback `adb logcat -d`."""
    mod = _import_logcat()
    tags = str(args.get("tags") or "").strip()
    level = str(args.get("level") or "").strip()
    grep = str(args.get("grep") or "").strip()
    device = str(args.get("device") or "").strip()
    try:
        max_lines = max(10, min(int(args.get("max_lines", 150)), 400))
    except (TypeError, ValueError):
        max_lines = 150

    res = mod.read_logcat_snapshot(
        tags=tags,
        level=level,
        grep=grep,
        max_lines=max_lines,
        device=device,
    )
    if not res.get("ok"):
        return f"[ERROR] {res.get('error', 'Failed to read logcat')}"

    lines = [
        f"=== Logcat Snapshot (source={res['source']} | streaming={res['streaming']} | matched={res['matched_count']}/{res['buffer_total']}) ==="
    ]
    crit = res.get("critical_lines") or []
    if crit:
        lines.append(f"\n--- Critical / Crash Lines ({len(crit)}) ---")
        lines.extend(crit[-20:])
    body = res.get("lines") or []
    if body:
        lines.append(f"\n--- Log Lines ({len(body)}) ---")
        lines.extend(body)
    else:
        lines.append("(No lines matched the current filter.)")
    return "\n".join(lines)


def _tool_watch_logcat(args: dict) -> str:
    """Watch the live Tab Logcat stream for a regex pattern and callback the AI Agent on match."""
    mod = _import_logcat()
    pattern = str(args.get("pattern") or "").strip()
    note = str(args.get("note") or "").strip()
    try:
        context_lines = max(5, min(int(args.get("context_lines", 25)), 80))
    except (TypeError, ValueError):
        context_lines = 25
    try:
        timeout_s = max(10.0, min(float(args.get("timeout_s", 300)), 1800.0))
    except (TypeError, ValueError):
        timeout_s = 300.0

    watch, err = mod.register_logcat_watch(
        pattern=pattern,
        context_lines=context_lines,
        timeout_s=timeout_s,
        note=note,
    )
    if err or not watch:
        return f"[ERROR] Failed to register logcat watch: {err}"

    return (
        f"👁️ Registered Logcat watch `{watch['watch_id']}` on Tab Logcat.\n"
        f"- Pattern: `{watch['pattern']}` (timeout: {watch['timeout_s']}s, context: {watch['context_lines']} lines)\n"
        f"- Tab Logcat streaming: {watch['streaming']} (will auto-start if device is connected).\n"
        "- Callback: ENABLED — you can continue other work; when a matching line appears, you will automatically receive a callback with the matched line and surrounding context."
    )


def _tool_control_logcat(args: dict) -> str:
    """Control Tab Logcat: start, stop, clear, status, set_filter, or cancel_watch."""
    import json
    mod = _import_logcat()
    res = mod.control_logcat(
        action=str(args.get("action") or ""),
        device=str(args.get("device") or ""),
        buffer=str(args.get("buffer") or ""),
        tags=str(args.get("tags") or ""),
        level=str(args.get("level") or ""),
        text=str(args.get("text") or ""),
        watch_id=str(args.get("watch_id") or ""),
    )
    if not res.get("ok"):
        return f"[ERROR] {res.get('error', 'control_logcat failed')}"
    return json.dumps(res, ensure_ascii=False, indent=2)
