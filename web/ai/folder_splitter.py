"""Split a large source folder into parts that fit a size limit."""
import os
import time
from collections import deque
from typing import Dict, List, Optional


def _new_node() -> dict:
    return {"size": 0, "count": 0, "children": [], "timed_out": False}


def _scan_one(path: str, node: dict, exts: set, ignore: set, max_file_bytes: int) -> None:
    """Record the direct indexable files and subfolders of one directory."""
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                if entry.name.startswith(".") or entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if entry.name.lower() not in ignore:
                        node["children"].append(entry.path)
                elif os.path.splitext(entry.name)[1].lower() in exts:
                    size = entry.stat(follow_symlinks=False).st_size
                    if size <= max_file_bytes:
                        node["size"] += size
                        node["count"] += 1
    except OSError:
        node["timed_out"] = True  # unreadable: size is unknown


def _scan_tree(root: str, exts: set, ignore: set, max_file_bytes: int,
               deadline: Optional[float]) -> Dict[str, dict]:
    """Breadth-first scan, so upper levels are known even if time runs out."""
    nodes = {root: _new_node()}
    queue = deque([root])
    while queue:
        path = queue.popleft()
        node = nodes[path]
        if deadline is not None and time.monotonic() > deadline:
            node["timed_out"] = True
            continue
        _scan_one(path, node, exts, ignore, max_file_bytes)
        for child in node["children"]:
            nodes[child] = _new_node()
            queue.append(child)
    return nodes


def _sum_tree(nodes: Dict[str, dict]) -> None:
    """Add subtree totals; children were inserted after parents, so go backwards."""
    for path in reversed(list(nodes)):
        node = nodes[path]
        kids = [nodes[child] for child in node["children"]]
        node["total_size"] = node["size"] + sum(k["total_size"] for k in kids)
        node["total_count"] = node["count"] + sum(k["total_count"] for k in kids)
        node["incomplete"] = node["timed_out"] or any(k["incomplete"] for k in kids)


def _part(path: str, size: int, count: int, limit: int, files_only: bool, timed_out: bool) -> dict:
    return {"path": path, "size_bytes": size, "file_count": count, "files_only": files_only,
            "over_limit": size > limit, "timed_out": timed_out}


def _collect_parts(root: str, nodes: Dict[str, dict], limit: int) -> List[dict]:
    """Descend only into folders over the limit; no depth or child-count cap."""
    parts, stack = [], [root]
    while stack:
        path = stack.pop()
        node = nodes[path]
        if node["total_size"] > limit and node["children"]:
            if node["count"]:
                parts.append(_part(path, node["size"], node["count"], limit, True, node["timed_out"]))
            stack.extend(sorted(node["children"], reverse=True))
        elif node["total_count"] or node["incomplete"]:
            parts.append(_part(path, node["total_size"], node["total_count"], limit,
                               False, node["incomplete"]))
    return parts


def split_folder(root: str, limit_bytes: int, exts: set, ignore: set,
                 max_file_bytes: int, deadline: Optional[float] = None) -> List[dict]:
    """Return the parts of ``root``; ``ignore`` holds lowercase folder names."""
    root = os.path.abspath(root)
    nodes = _scan_tree(root, exts, ignore, max_file_bytes, deadline)
    _sum_tree(nodes)
    return _collect_parts(root, nodes, limit_bytes)
