"""Path resolution, directory scanning, and tree helpers for Telua Docs tab."""

from pathlib import Path
from typing import Dict, List, Optional, Tuple


def scan_docs_files(root: Path, custom_dir: Optional[str] = None) -> Tuple[List[Dict], str]:
    """Scan root/docs, root/sphinx/templates, or a custom directory for .rst files.
    Returns (files_list, effective_dir_path).
    """
    results = []
    seen = set()
    effective_dir = ""

    if custom_dir and custom_dir.strip():
        raw_path = Path(custom_dir.strip())
        target_dir = raw_path if raw_path.is_absolute() else (root / raw_path).resolve()
        if target_dir.is_dir():
            effective_dir = target_dir.as_posix()
            for p in sorted(target_dir.rglob("*.rst")):
                if not p.is_file() or any(part in ("_build", ".staging", ".git") for part in p.parts):
                    continue
                try:
                    rel = p.relative_to(target_dir).as_posix()
                except ValueError:
                    rel = p.as_posix()
                if rel in seen:
                    continue
                seen.add(rel)

                title = _extract_rst_title(p)
                try:
                    stat = p.stat()
                    mtime = int(stat.st_mtime)
                    size = stat.st_size
                except OSError:
                    mtime = 0
                    size = 0

                results.append({
                    "name": rel,
                    "full_path": p.as_posix(),
                    "title": title or p.name,
                    "category": target_dir.name or "custom",
                    "size": size,
                    "mtime": mtime,
                })
            return results, effective_dir

    search_dirs = [
        root / "docs",
        root / "sphinx" / "templates",
        root / "sphinx",
    ]
    effective_dir = (root / "docs").as_posix() if (root / "docs").is_dir() else root.as_posix()

    for base in search_dirs:
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.rst")):
            if not p.is_file() or any(part in ("_build", ".staging", ".git") for part in p.parts):
                continue
            rel = p.relative_to(root).as_posix()
            if rel in seen:
                continue
            seen.add(rel)

            title = _extract_rst_title(p)
            try:
                stat = p.stat()
                mtime = int(stat.st_mtime)
                size = stat.st_size
            except OSError:
                mtime = 0
                size = 0

            # Determine category / template
            parts = Path(rel).parts
            category = "docs"
            if len(parts) > 2 and parts[0] == "sphinx" and parts[1] == "templates":
                category = parts[2]  # e.g. architecture, basic, api, minimal
            elif parts[0] == "docs":
                category = "project"

            results.append({
                "name": rel,
                "full_path": p.as_posix(),
                "title": title or Path(rel).name,
                "category": category,
                "size": size,
                "mtime": mtime,
            })

    return results, effective_dir


def resolve_rst_target(name: str, root: Path, custom_dir: Optional[str] = None) -> Tuple[Path, str]:
    """Resolve a .rst file name either inside custom_dir or relative to root."""
    name = name.strip().replace("\\", "/")

    # 1. If name is already an absolute path that exists
    p_name = Path(name)
    if p_name.is_absolute() and p_name.is_file():
        return p_name.resolve(), p_name.resolve().as_posix()

    # 2. If custom_dir is provided
    if custom_dir and custom_dir.strip():
        raw_base = Path(custom_dir.strip())
        target_base = raw_base if raw_base.is_absolute() else (root / raw_base).resolve()

        # Deduplicate prefix if name already starts with custom_dir
        clean_custom = custom_dir.strip().replace("\\", "/").rstrip("/")
        if name.startswith(clean_custom + "/"):
            name = name[len(clean_custom) + 1:]
        elif target_base.as_posix() != "/" and name.startswith(target_base.as_posix() + "/"):
            name = name[len(target_base.as_posix()) + 1:]

        target = (target_base / name).resolve()

        # Guard: if target does not exist, but (root / name) exists as an actual file,
        # it means the user selected a root-relative file from a different directory
        if not target.is_file() and (root / name).is_file():
            return (root / name).resolve(), name

        return target, target.as_posix()

    # 3. No custom_dir:
    # If the file exists directly under root / name
    if (root / name).is_file():
        return (root / name).resolve(), name

    # If single filename without directory, check root / docs
    if "/" not in name:
        docs_dir = root / "docs"
        if docs_dir.is_dir() or not (root / name).is_file():
            target = (docs_dir / name).resolve()
            return target, f"docs/{name}"

    target = (root / name).resolve()
    return target, name


def detect_docs_project_dir(current_file: Optional[str] = None, custom_dir: Optional[str] = None, root: Optional[Path] = None) -> Path:
    """Detect the documentation project root directory from custom_dir, current_file, or project templates."""
    if root is None:
        root = Path(__file__).resolve().parent.parent

    def _has_sphinx_markers(d: Path) -> bool:
        return d.is_dir() and any((d / m).is_file() for m in ("metadata.json", "conf.py", "index.rst"))

    # 1. Custom directory explicitly provided
    if custom_dir and custom_dir.strip():
        raw = Path(custom_dir.strip())
        base = (raw if raw.is_absolute() else (root / raw)).resolve()
        if _has_sphinx_markers(base):
            return base
        # User may have selected a repo root (e.g. /home/user/tel_doc) whose docs live in base/docs/
        if current_file and current_file.strip():
            clean_cf = current_file.replace("\\", "/").strip()
            cf_path = Path(clean_cf)
            if not cf_path.is_absolute():
                cf_path = (base / clean_cf).resolve()
            cur = cf_path if cf_path.is_dir() else cf_path.parent
            while cur and cur != cur.parent and cur != base.parent:
                if _has_sphinx_markers(cur):
                    return cur
                if cur == base:
                    break
                cur = cur.parent
        if _has_sphinx_markers(base / "docs"):
            return (base / "docs").resolve()
        return base

    # 2. Derive from active/current file path (e.g. sphinx/templates/basic/... or docs/...)
    if current_file and current_file.strip():
        clean_file = current_file.replace("\\", "/").strip()
        fpath = Path(clean_file)
        if not fpath.is_absolute():
            if (root / clean_file).is_file():
                fpath = (root / clean_file).resolve()
            else:
                for cand in [
                    root / "sphinx" / "templates" / "architecture" / clean_file,
                    root / "sphinx" / "templates" / "basic" / clean_file,
                    root / "docs" / clean_file,
                ]:
                    if cand.is_file():
                        fpath = cand.resolve()
                        break
                else:
                    fpath = (root / clean_file).resolve()
        cur = fpath if fpath.is_dir() else fpath.parent
        root_resolved = root.resolve()
        while cur and cur != cur.parent and cur != root_resolved:
            if (cur / "metadata.json").is_file() or (cur / "conf.py").is_file() or (cur / "index.rst").is_file():
                return cur
            cur = cur.parent

    # 3. Default fallback order
    if (root / "docs").is_dir():
        return (root / "docs").resolve()
    if (root / "sphinx" / "templates" / "architecture").is_dir():
        return (root / "sphinx" / "templates" / "architecture").resolve()
    if (root / "sphinx" / "templates" / "basic").is_dir():
        return (root / "sphinx" / "templates" / "basic").resolve()
    return root.resolve()


def _extract_rst_title(file_path: Path) -> Optional[str]:
    """Quickly extract top-level title from an .rst file without full parse."""
    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            lines = [line.rstrip() for line in f.readlines()[:15]]
            for i in range(len(lines) - 1):
                cur = lines[i].strip()
                nxt = lines[i + 1].strip()
                if cur and nxt and len(nxt) >= len(cur):
                    # Check if next line is underline with =, -, ~, ^, #, *
                    if all(ch == nxt[0] for ch in nxt) and nxt[0] in "=~-^#*":
                        return cur
            for line in lines:
                if line.strip() and not line.startswith("..") and not line.startswith(":"):
                    return line.strip()
    except OSError:
        pass
    return None


def _is_within_allowed_docs_roots(target: Path, root: Path, custom_dir: Optional[str] = None) -> bool:
    """Return True iff `target` resolves inside `root` or the explicitly selected `custom_dir`."""
    try:
        t_res = target.resolve()
    except OSError:
        return False
    allowed = [root.resolve()]
    if custom_dir and str(custom_dir).strip():
        raw_base = Path(str(custom_dir).strip())
        base = (raw_base if raw_base.is_absolute() else (root / raw_base)).resolve()
        if base.is_dir():
            allowed.append(base)
    for base in allowed:
        try:
            t_res.relative_to(base)
            return True
        except ValueError:
            continue
    return False


_DOCS_TREE_SKIP = {"_build", ".staging", ".git", "__pycache__", ".doctrees", "node_modules", ".venv"}


def _resolve_docs_root_dir(root: Path, custom_dir: Optional[str] = None) -> Tuple[Optional[Path], str]:
    """Resolve the active Docs Root Directory from `custom_dir` (Select Docs Root Directory) or default `docs/`."""
    if custom_dir and str(custom_dir).strip():
        raw_path = Path(str(custom_dir).strip())
        target = raw_path if raw_path.is_absolute() else (root / raw_path)
        target = target.resolve()
        if target.is_dir():
            return target, ""
        return None, f"Docs directory does not exist: {target.as_posix()}"
    default_docs = (root / "docs").resolve()
    if default_docs.is_dir():
        return default_docs, ""
    return root.resolve(), ""


def _safe_docs_subpath(base_dir: Path, rel_path: str) -> Tuple[Optional[Path], str]:
    """Validate and resolve a relative path strictly inside `base_dir` (blocks path traversal)."""
    cleaned = str(rel_path or "").strip().replace("\\", "/").lstrip("/")
    if not cleaned:
        return None, "Path cannot be empty."
    if "\x00" in cleaned:
        return None, "Invalid path."
    base_res = base_dir.resolve()
    target = (base_res / cleaned).resolve()
    try:
        target.relative_to(base_res)
    except ValueError:
        return None, "Path escapes Docs Root Directory."
    if target == base_res:
        return None, "Operation on Docs Root Directory itself is not allowed."
    return target, ""


def _build_docs_tree_nodes(base_dir: Path, cur_dir: Path, depth: int = 0, max_depth: int = 8) -> List[Dict]:
    if depth > max_depth:
        return []
    entries = []
    try:
        children = list(cur_dir.iterdir())
    except OSError:
        return []
    # Sort folders first, then files (case-insensitive)
    children.sort(key=lambda p: (0 if p.is_dir() else 1, p.name.lower()))
    for p in children:
        if p.name in _DOCS_TREE_SKIP or (p.name.startswith(".") and p.is_dir()):
            continue
        try:
            rel = p.relative_to(base_dir).as_posix()
        except ValueError:
            continue
        if p.is_dir():
            entries.append({
                "name": p.name,
                "path": rel,
                "kind": "dir",
                "children": _build_docs_tree_nodes(base_dir, p, depth + 1, max_depth),
            })
        elif p.is_file():
            entries.append({
                "name": p.name,
                "path": rel,
                "kind": "file",
                "ext": p.suffix.lower(),
            })
    return entries
