"""Keep ChromaDB sync hashes inside the storage folder they describe."""

import json
import os
from pathlib import Path
from typing import Iterable, List


def load_chroma_hashes(target: Path, legacy_files: Iterable[Path]) -> dict:
    """Load hashes from `target`, moving an old config-folder file there once.

    Old files are renamed to `*.migrated` so they are never applied to another
    storage folder. If the move fails, they are left in place and read as before.
    """
    legacy = [p for p in legacy_files if p.is_file()]
    if not target.is_file() and legacy:
        if not _copy_atomic(legacy[0], target):
            return _read_json(legacy[0])
    if target.is_file():
        _retire(legacy)
    return _read_json(target)


def save_hashes(hashes: dict, target: Path) -> None:
    """Write the hash map compactly and atomically."""
    _write_atomic(target, json.dumps(hashes, separators=(",", ":")))


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_atomic(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)


def _copy_atomic(source: Path, target: Path) -> bool:
    try:
        _write_atomic(target, source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return True


def _retire(legacy: List[Path]) -> None:
    for path in legacy:
        try:
            os.replace(path, path.with_name(path.name + ".migrated"))
        except OSError:
            pass
