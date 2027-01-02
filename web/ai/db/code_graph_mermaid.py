"""Deterministic Mermaid diagram generator (Class / Sequence / Flowchart) from Code Graph query results.

Used by AI Agent (`query_code_graph(..., mermaid_kind=...)`) and Tab Flow (`/speckit.plan`)
so diagrams reflect exact ground-truth classes, inheritance, type usage, and call chains.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Set, Tuple

_STD_NOISE_METHODS_RE = re.compile(
    r"^(?:isEmpty|empty|startsWith|endsWith|length|size|equals|equalsIgnoreCase|toString|trim|strip|"
    r"contains|indexOf|substring|charAt|split|replace|append|format|valueOf|hashCode|compareTo|"
    r"get|put|add|remove|clear|containsKey|keySet|values|entrySet|push_back|emplace_back|c_str|"
    r"data|begin|end|find|erase|insert|load|store|exchange|max|min|move|forward|swap|lock|unlock|"
    r"notify_one|notify_all)$"
)
_NOISE_CLASS_RE = re.compile(
    r"(?:Exception|Error|Throwable)$|"
    r"^(?:String|Object|System|Math|Arrays|Collections|Objects|Optional|List|Map|Set|HashMap|ArrayList|Log|ALOG[DEIWV])$"
)


def _clean_id(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", str(text or "Node"))[:96] or "N"


def _esc_lbl(text: str) -> str:
    return str(text or "").replace('"', "'").replace(";", ",")


def _esc_seq_msg(text: str) -> str:
    return re.sub(r"[:;#]", " ", str(text or ""))


def _cls_id(sym: str) -> str:
    raw = str(sym or "").strip()
    after_colon = raw.split("::")[-1] if "::" in raw else raw
    base = after_colon.split(".", 1)[0] if "." in after_colon else after_colon
    return _clean_id(base or raw)


def _is_noise_call(dst_sym: str) -> bool:
    raw = str(dst_sym or "").strip()
    if not raw:
        return True
    no_file = raw.split("::")[-1] if "::" in raw else raw
    short_name = no_file.split(".")[-1] if "." in no_file else no_file
    if re.search(r"(?:Exception|Error|Throwable)$", short_name):
        return True
    if "." in no_file:
        parts = no_file.split(".")
        recv = parts[0] or ""
        meth = parts[-1] or ""
        if re.search(r"(?:Exception|Error|Throwable)$", recv):
            return True
        if (
            (recv and (recv[0].islower() or recv[0] == "_"))
            or recv in ("std", "String", "Objects", "Math")
        ) and _STD_NOISE_METHODS_RE.match(meth):
            return True
    return False


def _seq_participant(sym: str, fallback_owner: str = "") -> str:
    raw = str(sym or "").strip()
    if not raw:
        return fallback_owner or "Unknown"
    no_file = raw.split("::")[-1] if "::" in raw else raw
    if "." in no_file:
        parts = [p for p in no_file.split(".") if p]
        if len(parts) >= 2:
            owners = parts[:-1]
            for p in reversed(owners):
                if p and p[0].isupper():
                    return p
            return owners[-1]
    if no_file and (no_file[0].islower() or no_file[0] == "_") and fallback_owner:
        return fallback_owner
    return no_file


def _render_class_diagram(res: Dict[str, Any]) -> str:
    symbol = str(res.get("symbol") or "Symbol")
    defs = res.get("definitions") or []
    members = res.get("members") or []
    callers = res.get("callers") or []
    callees = res.get("callees") or []
    impls = res.get("impls") or []
    type_usages = res.get("type_usages") or []

    methods_by_cls: Dict[str, List[str]] = {}
    seen_methods: Dict[str, Set[str]] = {}

    def _add_cls(cls_name: str) -> str:
        cid = _cls_id(cls_name)
        if cid and cid not in methods_by_cls:
            methods_by_cls[cid] = []
            seen_methods[cid] = set()
        return cid

    def _add_method(cls_name: str, m_name: str) -> None:
        cid = _add_cls(cls_name)
        clean_m = re.sub(r'[<>"{};]', "", str(m_name or ""))[:48]
        if cid and clean_m and clean_m not in seen_methods[cid]:
            seen_methods[cid].add(clean_m)
            methods_by_cls[cid].append(clean_m)

    for d in defs:
        kind = str(d.get("kind") or "")
        qname = str(d.get("qname") or "")
        name = str(d.get("name") or "")
        if kind in ("method", "function"):
            owner = qname.split(".", 1)[0] if "." in qname else symbol
            if name:
                _add_method(owner, f"{name}()")
        elif kind in ("class", "interface", "aidl") and name:
            _add_cls(name)

    for m in members:
        qname = str(m.get("qname") or "")
        name = str(m.get("name") or "")
        owner = qname.split(".", 1)[0] if "." in qname else symbol
        if name:
            _add_method(owner, f"{name}()")

    def _harvest(sym: str) -> None:
        raw = str(sym or "").strip()
        if "." in raw and "::" not in raw:
            cls, meth = raw.split(".", 1)
            if cls and meth and cls[0].isupper() and not _NOISE_CLASS_RE.search(cls):
                _add_method(cls, f"{meth}()")

    for c in callers[:20]:
        _harvest(c.get("caller", ""))
        _harvest(c.get("callee", ""))
    for c in callees[:30]:
        _harvest(c.get("caller", ""))
        _harvest(c.get("callee", ""))

    _add_cls(symbol)

    lines = ["classDiagram"]
    for cid, m_list in methods_by_cls.items():
        if m_list:
            lines.append(f"    class {cid} {{")
            for m in m_list[:14]:
                lines.append(f"        +{m}")
            lines.append("    }")
        else:
            lines.append(f"    class {cid}")

    seen_rel: Set[str] = set()
    strong_pairs: Set[str] = set()

    def _add_rel(a: str, arrow: str, b: str, label: str = "", strong: bool = True) -> None:
        ca, cb = _cls_id(a), _cls_id(b)
        if not ca or not cb or ca == cb:
            return
        if not strong:
            if _NOISE_CLASS_RE.search(ca) or _NOISE_CLASS_RE.search(cb):
                return
            if f"{ca}->{cb}" in strong_pairs or f"{cb}->{ca}" in strong_pairs:
                return
        rk = f"{ca}|{arrow}|{cb}|{label}"
        if rk in seen_rel:
            return
        seen_rel.add(rk)
        if strong:
            strong_pairs.add(f"{ca}->{cb}")
        suffix = f" : {label}" if label else ""
        lines.append(f"    {ca} {arrow} {cb}{suffix}")

    for m in impls[:16]:
        base_clean = re.sub(r"\.Stub$", "", str(m.get("base") or ""))
        kind = str(m.get("kind") or "")
        if kind == "EXTENDS":
            _add_rel(base_clean, "<|--", str(m.get("sub") or ""), "", True)
        elif kind == "AIDL_IMPL":
            _add_rel(base_clean, "<|..", str(m.get("sub") or ""), "AIDL", True)
        else:
            _add_rel(base_clean, "<|..", str(m.get("sub") or ""), "implements", True)

    for t in type_usages[:16]:
        _add_rel(str(t.get("sub") or symbol), "-->", str(t.get("base") or ""), "uses", True)

    def _is_class_like(s: str) -> bool:
        s = str(s or "").strip()
        if "::" in s:
            return True
        if "." in s:
            return bool(s.split(".", 1)[0][:1].isupper())
        return bool(s[:1].isupper())

    for c in callers[:15]:
        if _is_class_like(c.get("caller", "")) and _is_class_like(c.get("callee", "")):
            _add_rel(str(c.get("caller")), "..>", str(c.get("callee")), "calls", False)
    for c in callees[:15]:
        if _is_class_like(c.get("caller", "")) and _is_class_like(c.get("callee", "")):
            _add_rel(str(c.get("caller")), "..>", str(c.get("callee")), "calls", False)

    return "\n".join(lines)


def _render_sequence_diagrams(res: Dict[str, Any]) -> List[Tuple[str, str]]:
    symbol = str(res.get("symbol") or "Symbol")
    callers = [c for c in (res.get("callers") or []) if not _is_noise_call(c.get("callee", ""))][:20]
    callees = [c for c in (res.get("callees") or []) if not _is_noise_call(c.get("callee", ""))][:40]
    root_owner = _seq_participant(symbol, symbol)

    def _build(edges: List[Dict[str, Any]], empty_note: str) -> str:
        lines = ["sequenceDiagram", "    autonumber"]
        p_map: Dict[str, str] = {}
        p_order: List[Tuple[str, str]] = []

        def _pid(lbl: str) -> str:
            clean = str(lbl or "Unknown").strip()
            if clean not in p_map:
                pid = f"P{len(p_map)}"
                p_map[clean] = pid
                p_order.append((pid, clean))
            return p_map[clean]

        sorted_e = sorted(edges, key=lambda e: (int(e.get("hop") or 1), int(e.get("line") or 0)))
        resolved = []
        for e in sorted_e:
            sp = _seq_participant(str(e.get("caller") or ""), root_owner)
            dp = _seq_participant(str(e.get("callee") or ""), sp)
            msg = f"{str(e.get('callee') or '').split('.')[-1]}() [L{int(e.get('line') or 0)}]"
            resolved.append((sp, dp, msg))
            _pid(sp)
            _pid(dp)

        for pid, lbl in p_order:
            lines.append(f"    participant {pid} as {_esc_lbl(lbl)}")
        seen: Set[str] = set()
        for sp, dp, msg in resolved:
            s_pid, d_pid = _pid(sp), _pid(dp)
            k = f"{s_pid}->{d_pid}:{msg}"
            if k in seen:
                continue
            seen.add(k)
            lines.append(f"    {s_pid}->>{d_pid}: {_esc_seq_msg(msg)}")
        if not resolved:
            lines.append(f"    Note over {_pid(root_owner)}: {empty_note}")
        return "\n".join(lines)

    blocks: List[Tuple[str, str]] = []
    if callers:
        blocks.append((f"Sequence — Callers ({len(callers)})", _build(callers, "No callers")))
    if callees:
        blocks.append((f"Sequence — Callees ({len(callees)})", _build(callees, "No callees")))
    if not blocks:
        blocks.append(("Sequence", _build([], "No CALLS edges found")))
    return blocks


def _render_flowchart(res: Dict[str, Any]) -> str:
    symbol = str(res.get("symbol") or "Symbol")
    callers = [c for c in (res.get("callers") or []) if not _is_noise_call(c.get("callee", ""))][:15]
    callees = [c for c in (res.get("callees") or []) if not _is_noise_call(c.get("callee", ""))][:15]
    impls = (res.get("impls") or [])[:10]
    type_usages = (res.get("type_usages") or [])[:10]

    lines = ["flowchart LR"]
    seen_edge: Set[str] = set()
    defined_nodes: Set[str] = set()
    connected_nodes: Set[str] = set()

    def _node(nid: str, label: str) -> str:
        if nid in defined_nodes:
            return nid
        defined_nodes.add(nid)
        return f'{nid}["{_esc_lbl(label)}"]'

    def _qualify_local(src_lbl: str, dst_lbl: str) -> str:
        dst = str(dst_lbl or "").strip()
        if not dst or "." in dst or "::" in dst or not (dst[0].islower() or dst[0] == "_"):
            return dst
        src_clean = str(src_lbl or "").split("::")[-1]
        owner = src_clean.split(".", 1)[0] if "." in src_clean else ""
        return f"{owner}.{dst}" if (owner and owner[0].isupper()) else dst

    def _add_edge(src_lbl: str, arrow: str, dst_lbl: str) -> None:
        dst_res = _qualify_local(src_lbl, dst_lbl)
        sid, did = _clean_id(src_lbl), _clean_id(dst_res)
        if sid == did:
            return
        ek = f"{sid}|{arrow}|{did}"
        if ek in seen_edge:
            return
        seen_edge.add(ek)
        connected_nodes.add(sid)
        connected_nodes.add(did)
        lines.append(f"    {_node(sid, src_lbl)} {arrow} {_node(did, dst_res)}")

    root_id = _clean_id(symbol)
    lines.append(f"    {_node(root_id, symbol)}")
    for c in callers:
        _add_edge(str(c.get("caller") or ""), "-->|CALLS|", str(c.get("callee") or ""))
    for c in callees:
        _add_edge(str(c.get("caller") or ""), "-->|CALLS|", str(c.get("callee") or ""))
    for m in impls:
        _add_edge(str(m.get("sub") or ""), f"-.->|{m.get('kind') or 'IMPL'}|", str(m.get("base") or ""))
    for t in type_usages:
        _add_edge(str(t.get("sub") or symbol), "-.->|USES_TYPE|", str(t.get("base") or ""))

    if root_id not in connected_nodes:
        prefix = f"{symbol}."
        seen_entry: Set[str] = set()
        for c in callers + callees:
            for s in (str(c.get("caller") or ""), str(c.get("callee") or "")):
                if s.startswith(prefix) and s not in seen_entry:
                    seen_entry.add(s)
                    _add_edge(symbol, "-.->|member|", s)

    return "\n".join(lines)


def render_code_graph_mermaid(res: Dict[str, Any], kind: str = "all") -> str:
    """Render deterministic Markdown Mermaid sections from a `query_code_graph` result dict."""
    k = str(kind or "").strip().lower()
    if k not in ("class", "sequence", "flowchart", "all"):
        return ""
    sym = str(res.get("symbol") or "Symbol")
    out: List[str] = [f"\n### Mermaid Diagrams from Code Graph (AS-IS ground truth for `{sym}`)"]
    if k in ("class", "all"):
        out.append("#### Class Diagram")
        out.append("```mermaid")
        out.append(_render_class_diagram(res))
        out.append("```")
    if k in ("sequence", "all"):
        for title, src in _render_sequence_diagrams(res):
            out.append(f"#### {title}")
            out.append("```mermaid")
            out.append(src)
            out.append("```")
    if k in ("flowchart", "all"):
        out.append("#### Flowchart")
        out.append("```mermaid")
        out.append(_render_flowchart(res))
        out.append("```")
    return "\n".join(out)
