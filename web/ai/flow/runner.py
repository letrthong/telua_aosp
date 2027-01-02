"""Real Build / Deploy / Unit Test Runner (Stage 06) for Spec-Kit features."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Dict, Optional, Tuple

from . import storage as _st

_RUN_LOCK = threading.Lock()
_ACTIVE_RUN_PROC: Optional[subprocess.Popen] = None
_ACTIVE_RUN_META: Dict[str, str] = {}


def run_feature_verification_cmd(slug: str, action: str) -> Tuple[bool, dict, str]:
    """Run real `tel b`, `tel b -n`, or `tel t` for Stage 06 with single-run lock."""
    global _ACTIVE_RUN_PROC, _ACTIVE_RUN_META
    cmd_map = {
        "build": "tel b --start-deploy false -y",
        "deploy": "tel b -n",
        "test": "tel t",
    }
    act = str(action or "").strip().lower()
    if act not in cmd_map:
        return False, {}, "Invalid action (expected 'build', 'deploy', or 'test')."

    data, err = _st.get_feature(slug)
    if err or not data:
        return False, {}, err

    with _RUN_LOCK:
        if _ACTIVE_RUN_PROC is not None and _ACTIVE_RUN_PROC.poll() is None:
            return False, {}, "Another verification command is already running. Click Stop first."

        shell_cmd = cmd_map[act]
        root = _st._repo_root()
        build_script = str(root / "build_apk.sh").replace("\\", "/")
        run_cwd = str(root)
        try:
            from ..agent_tools import _get_aosp_build_info, _resolve_aosp_source_dir
            info = _get_aosp_build_info()
            candidates = [
                _resolve_aosp_source_dir(info),
                str(info.get("aosp_root_dir") or "").strip(),
            ]
            try:
                from telua_web_code import get_code_roots
                for r in get_code_roots():
                    if r.get("id") == "project" and r.get("exists") and r.get("path"):
                        candidates.append(str(r["path"]).strip())
            except Exception:
                pass
            for cand in candidates:
                if cand and Path(cand).is_dir():
                    run_cwd = cand
                    break
        except Exception:
            pass
        wrapped_cmd = (
            f"tel() {{ bash {shlex.quote(build_script)} \"$@\"; }}\n"
            f"telua() {{ bash {shlex.quote(build_script)} \"$@\"; }}\n"
            f"cd {shlex.quote(run_cwd)} || exit 1\n"
            f"{shell_cmd}\n"
        )
        bash_bin = shutil.which("bash") or "bash"
        try:
            popen_kwargs = {
                "cwd": run_cwd,
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
            }
            if os.name != "nt":
                popen_kwargs["start_new_session"] = True
            proc = subprocess.Popen([bash_bin, "-c", wrapped_cmd], **popen_kwargs)
            from ..ai_executors import register_subprocess, unregister_subprocess
            register_subprocess(proc)
            _ACTIVE_RUN_PROC = proc
            _ACTIVE_RUN_META = {"slug": slug, "action": act, "cmd": shell_cmd, "cwd": run_cwd}
        except Exception as exc:
            return False, {}, f"Failed to launch `{shell_cmd}`: {exc}"

    def _kill_tree(p: subprocess.Popen) -> None:
        try:
            if os.name != "nt" and hasattr(os, "killpg"):
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
        except Exception:
            try:
                p.kill()
            except Exception:
                pass

    tail_buf: "deque[str]" = deque(maxlen=1500)
    start_t = time.monotonic()
    last_activity = [start_t]

    def _reader() -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                last_activity[0] = time.monotonic()
                tail_buf.append(line)
        except Exception:
            pass

    t_read = threading.Thread(target=_reader, daemon=True)
    t_read.start()

    idle_timeout_s = 300.0
    max_total_s = 7200.0
    timeout_reason = ""
    try:
        while proc.poll() is None:
            now_t = time.monotonic()
            if (now_t - last_activity[0]) >= idle_timeout_s:
                timeout_reason = f"no output for {int(idle_timeout_s)}s (idle timeout)"
                break
            if (now_t - start_t) >= max_total_s:
                timeout_reason = f"exceeded max runtime ({int(max_total_s // 60)}m)"
                break
            time.sleep(0.15)

        if timeout_reason:
            _kill_tree(proc)
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass
            t_read.join(timeout=1.0)
            out = "".join(tail_buf) + f"\n[TIMEOUT] Command terminated ({timeout_reason})."
            rc = -1
        else:
            t_read.join(timeout=0.6)
            if t_read.is_alive():
                _kill_tree(proc)
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except Exception:
                    pass
                t_read.join(timeout=0.5)
            else:
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except Exception:
                    pass
            out = "".join(tail_buf)
            rc = proc.returncode if proc.returncode is not None else -1
    finally:
        unregister_subprocess(proc)
        with _RUN_LOCK:
            _ACTIVE_RUN_PROC = None
            _ACTIVE_RUN_META = {}

    clean_out = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", out or "").strip()
    tail = clean_out[-4000:]
    passed = rc == 0
    now = _st._now_iso()
    entry = (
        f"\n## [{now}] `{shell_cmd}` — {'PASS ✅' if passed else f'FAIL ❌ (exit {rc})'}\n\n"
        f"```text\n{tail or '(no output)'}\n```\n"
    )
    prev_verify = data["artifacts"].get("verify") or "# Verification Report\n"
    new_verify = (prev_verify.rstrip() + "\n" + entry).strip() + "\n"
    _st.save_feature_artifact(
        slug,
        "verify",
        content=new_verify,
        stage_state="done" if passed else "failed",
        stage_name="verify",
    )
    return True, {
        "action": act,
        "cmd": shell_cmd,
        "cwd": run_cwd,
        "exit_code": rc,
        "passed": passed,
        "output": tail,
    }, ""


def stop_active_verification_cmd() -> Tuple[bool, str]:
    global _ACTIVE_RUN_PROC
    with _RUN_LOCK:
        if _ACTIVE_RUN_PROC is None or _ACTIVE_RUN_PROC.poll() is not None:
            return False, "No verification command is currently running."
        try:
            if os.name != "nt" and hasattr(os, "killpg"):
                os.killpg(_ACTIVE_RUN_PROC.pid, signal.SIGTERM)
            else:
                _ACTIVE_RUN_PROC.terminate()
        except Exception:
            try:
                _ACTIVE_RUN_PROC.terminate()
            except Exception:
                pass
        return True, "Termination signal sent to running command."
