"""Sphinx staging build, preview HTTP server lifecycle, and browser helpers for Telua Docs tab."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional


def get_root() -> Path:
    """Dynamically get ROOT from telua_web if loaded, else fallback to toolkit root."""
    import sys
    if "telua_web" in sys.modules:
        tw = sys.modules["telua_web"]
        if hasattr(tw, "ROOT"):
            return tw.ROOT
    return Path(__file__).resolve().parent.parent


def open_browser(url: str):
    import webbrowser
    try:
        webbrowser.open(url)
    except Exception:
        pass


_DOCS_SERVER_PROC = None
_DOCS_SERVER_DIR = None
_DOCS_SERVER_PORT = None


def _build_sphinx_docs_py(target_dir: Path):
    """Compile Sphinx documentation into target_dir/_build/html with staging, merge, and fallbacks."""
    import sys
    root = get_root()
    out_html = target_dir / "_build" / "html"
    staging_dir = target_dir / "_build" / ".staging"
    merge_script = root / "sphinx" / "scripts" / "merge_docs.py"

    if staging_dir.is_dir():
        shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)

    for item in target_dir.iterdir():
        if item.name not in ("_build", ".git"):
            dest = staging_dir / item.name
            if item.is_dir():
                shutil.copytree(item, dest, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dest)

    # Fallback conf.py if missing in staging
    if not (staging_dir / "conf.py").is_file():
        for candidate in [
            root / "sphinx" / "templates" / "basic" / "conf.py",
            root / "sphinx" / "templates" / "architecture" / "conf.py",
            root / "sphinx" / "conf.py",
        ]:
            if candidate.is_file():
                shutil.copy2(candidate, staging_dir / "conf.py")
                break

    # Fallback _static if missing in staging
    if not (staging_dir / "_static").is_dir():
        for candidate in [
            root / "sphinx" / "templates" / "basic" / "_static",
            root / "sphinx" / "templates" / "architecture" / "_static",
        ]:
            if candidate.is_dir():
                shutil.copytree(candidate, staging_dir / "_static", dirs_exist_ok=True)
                break

    # Fallback asset directory if missing in staging
    if not (staging_dir / "asset").is_dir():
        for candidate in [
            root / "sphinx" / "templates" / "basic" / "asset",
            root / "sphinx" / "templates" / "architecture" / "asset",
        ]:
            if candidate.is_dir():
                shutil.copytree(candidate, staging_dir / "asset", dirs_exist_ok=True)
                break

    # Ensure PlantUML support in staging (auto-upgrades legacy conf.py; source untouched)
    inject_script = root / "sphinx" / "scripts" / "inject_plantuml.py"
    if inject_script.is_file():
        subprocess.run([sys.executable, str(inject_script), str(staging_dir)], capture_output=True, timeout=30)

    if (staging_dir / "metadata.json").is_file() and merge_script.is_file():
        subprocess.run([sys.executable, str(merge_script), str(staging_dir)], capture_output=True, timeout=30)

    cmd = [sys.executable, "-m", "sphinx", "-E", "-a", "-b", "html", str(staging_dir), str(out_html)]
    proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=60)
    return (proc.returncode == 0, proc.returncode, proc.stdout, proc.stderr, target_dir, out_html)


def _kill_docs_server(target_dir: Optional[Path] = None, port: int = 8789):
    """Terminate only the tracked docs preview server subprocess started by Telua.

    Avoids running `fuser -k` / `taskkill` by port or `kill -9` on unverified PID files
    so unrelated user processes or Telua itself can never be killed.
    """
    global _DOCS_SERVER_PROC
    import telua_web
    proc = _DOCS_SERVER_PROC or getattr(telua_web, "_DOCS_SERVER_PROC", None)
    if proc is not None:
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
        except Exception:
            pass
        _DOCS_SERVER_PROC = None
        telua_web._DOCS_SERVER_PROC = None

    if target_dir is not None:
        pid_file = target_dir / ".telua_docs.pid"
        if pid_file.is_file():
            try:
                pid_file.unlink(missing_ok=True)
            except OSError:
                pass
