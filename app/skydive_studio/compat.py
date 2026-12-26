"""Upstream compatibility setup.

Jarvis uses the full OpenSkydive Python engine exported in
``upstream/open-skydive-main``.  This module puts that source first on
``sys.path`` and applies the small Windows fixes we found while testing.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .config import ROOT, UPSTREAM_SRC

# In the packaged app openskydive is bundled into the EXE by PyInstaller; in
# development we put the exported upstream source first on sys.path.
if UPSTREAM_SRC.is_dir() and str(UPSTREAM_SRC) not in sys.path:
    sys.path.insert(0, str(UPSTREAM_SRC))

_patched = False

_WINDOWS_ENV_KEYS = (
    "SystemRoot", "SYSTEMROOT", "windir", "WINDIR", "ComSpec", "COMSPEC", "PATHEXT",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "HOMEDRIVE", "HOMEPATH",
    "ProgramData", "ProgramFiles", "ProgramFiles(x86)", "CommonProgramFiles",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS", "SESSIONNAME", "USERNAME",
    "USERDOMAIN", "COMPUTERNAME", "PUBLIC",
)


def install_upstream_fixes() -> None:
    """Patch known Windows issues in upstream providers.

    * Claude Code is a Bun-compiled executable.  Upstream's trimmed ``child_env``
      omits ``SystemRoot``, which Bun requires on Windows for TLS/network calls.
      The upstream code was written for macOS and never supplied these keys.
    """
    global _patched
    if _patched:
        return
    try:
        import openskydive.providers.claude_code as cc  # type: ignore

        original = cc.child_env

        def windows_child_env(env=None):
            out = original(env)
            src = os.environ if env is None else env
            for name in _WINDOWS_ENV_KEYS:
                if name in src and name not in out:
                    out[name] = src[name]
            return out

        cc.child_env = windows_child_env
    except Exception:
        pass
    _patched = True
