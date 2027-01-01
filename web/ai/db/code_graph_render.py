"""Markdown formatter for Telua Code Graph query responses."""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def format_code_graph_markdown(
    sym: str,
    shard_keys: List[str],
    definitions: List[Dict[str, Any]],
    callers: List[Dict[str, Any]],
    callees: List[Dict[str, Any]],
    impls: List[Dict[str, Any]],
    type_usages: List[Dict[str, Any]],
    warnings: Optional[List[str]] = None,
) -> str:
    """Format concise Markdown summary for AI Agent and MCP clients."""
    md = [f"### Code Graph: `{sym}` (shards: {', '.join(shard_keys)})"]
    warn_list = [str(w).strip() for w in (warnings or []) if str(w).strip()]
    if warn_list:
        md.append("**⚠️ Warnings (partial / failed shards):**")
        for w in warn_list[:10]:
            md.append(f"- `{w}`")
    if definitions:
        md.append("**Definitions:**")
        for d in definitions[:10]:
            md.append(f"- `{d['kind']}` `{d['qname']}` — `{d['file']}:{d['line']}`")
    if callers:
        md.append(f"**Callers ({len(callers)}):**")
        for c in callers[:15]:
            md.append(f"- [hop {c['hop']}] `{c['caller']}` -> `{c['callee']}` (`{c['file']}:{c['line']}`)")
    if callees:
        md.append(f"**Callees ({len(callees)}):**")
        for c in callees[:15]:
            md.append(f"- [hop {c['hop']}] `{c['caller']}` -> `{c['callee']}` (`{c['file']}:{c['line']}`)")
    if impls:
        md.append(f"**Inheritance / AIDL ({len(impls)}):**")
        for im in impls[:10]:
            md.append(f"- `{im['sub']}` --({im['kind']})--> `{im['base']}` (`{im['file']}:{im['line']}`)")
    if type_usages:
        md.append(f"**Type Usage ({len(type_usages)}):**")
        for tu in type_usages[:15]:
            md.append(f"- `{tu['sub']}` uses `{tu['base']}` (`{tu['file']}:{tu['line']}`)")
    if not (definitions or callers or callees or impls or type_usages):
        if warn_list:
            md.append("- _(No results returned — one or more shards failed above)_")
        else:
            md.append("- _(No matching symbols or edges found)_")
    return "\n".join(md)
