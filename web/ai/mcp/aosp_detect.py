"""AOSP version, API level, and Git branch detection from filesystem paths."""

import logging
import re
from pathlib import Path
from typing import Optional

_log = logging.getLogger("telua.ai.mcp.aosp_detect")


def detect_aosp_version_from_path(dir_path: Optional[Path]) -> dict:
    """
    Detect AOSP version, API level, and branch from an AOSP tree or repository path.
    Looks for build/make/core/version_defaults.mk, git tags, or directory naming heuristics.
    """
    res = {
        "project": "aosp_aaos",
        "aosp_version": "",
        "api_level": None,
        "branch": "",
    }
    if not dir_path:
        return res

    # 1. Search for version_defaults.mk in ancestors or self if directory exists
    if dir_path.is_dir():
        curr = dir_path.resolve()
        for _ in range(6):
            ver_file = curr / "build" / "make" / "core" / "version_defaults.mk"
            if not ver_file.is_file():
                ver_file = curr / "build" / "core" / "version_defaults.mk"
            if ver_file.is_file():
                try:
                    txt = ver_file.read_text(encoding="utf-8", errors="ignore")
                    m_ver = re.search(r"PLATFORM_VERSION\s*(?::=|=)\s*([0-9\.]+)", txt)
                    m_sdk = re.search(r"PLATFORM_SDK_VERSION\s*(?::=|=)\s*([0-9]+)", txt)
                    if m_ver:
                        v_str = m_ver.group(1).split(".")[0]
                        res["aosp_version"] = f"a{v_str}"
                    if m_sdk:
                        res["api_level"] = int(m_sdk.group(1))
                    break
                except Exception as _exc:
                    _log.debug("detect_aosp_version_from_path ignored error: %s", _exc, exc_info=True)
            if curr.parent == curr:
                break
            curr = curr.parent

        # Check git branch or tag if git repo
        git_dir = dir_path / ".git"
        if git_dir.exists():
            try:
                head_f = git_dir / "HEAD" if git_dir.is_dir() else None
                if head_f and head_f.is_file():
                    head_content = head_f.read_text(encoding="utf-8").strip()
                    if "refs/heads/" in head_content:
                        res["branch"] = head_content.split("refs/heads/")[-1].strip()
            except Exception as _exc:
                _log.debug("detect_aosp_version_from_path ignored error: %s", _exc, exc_info=True)

    # 2. Check path string heuristics if not detected (e.g. 'aosp_a16', 'android-14', 'a12')
    if not res["aosp_version"]:
        full_str = str(dir_path).lower().replace("\\", "/")
        m_a = re.search(r"(?:android[-_]?|aosp[-_]?|a)(\d{2})\b", full_str)
        if m_a:
            v_num = int(m_a.group(1))
            res["aosp_version"] = f"a{v_num}"
            api_map = {11: 30, 12: 31, 13: 33, 14: 34, 15: 35, 16: 36, 17: 37}
            res["api_level"] = api_map.get(v_num)

    return res
