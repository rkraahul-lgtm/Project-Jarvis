"""Encrypted local vault for provider API keys.

Secrets are encrypted with Windows DPAPI (CryptProtectData) and bound to the
current Windows user account. Plaintext keys never leave this module: APIs
only ever see a masked hint (last four characters) and audit entries.

The vault intentionally has no "reveal key" endpoint. To rotate a key, write a
new one. To use a key, the server injects it into its own process environment
right before a provider is created.
"""
from __future__ import annotations

import base64
import sys
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from .config import AUDIT_FILE, VAULT_FILE

try:  # Windows only, installed in the workspace venv
    import win32crypt  # type: ignore
except Exception:  # pragma: no cover - only on non-Windows dev boxes
    win32crypt = None

_ENTROPY = b"ProjectJarvis.Vault.v1"
_DESC = "Jarvis API key vault"
_lock = threading.RLock()


class VaultError(RuntimeError):
    pass


# 1.0.47: on a Mac, keys are locked with a random master key that lives in the
# macOS Keychain (the Mac's own password safe), the same idea as Windows DPAPI.
_MAC = sys.platform == "darwin"
_KC_SERVICE = "Jarvis Vault"


def _mac_master() -> bytes:
    import os as _os
    import subprocess

    r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", _KC_SERVICE, "-a", "master", "-w"],
                       capture_output=True, text=True, timeout=10)
    if r.returncode == 0 and r.stdout.strip():
        return base64.b64decode(r.stdout.strip())
    key = _os.urandom(32)
    w = subprocess.run(["/usr/bin/security", "add-generic-password", "-U", "-s", _KC_SERVICE, "-a", "master",
                        "-w", base64.b64encode(key).decode("ascii")], capture_output=True, text=True, timeout=10)
    if w.returncode != 0:
        raise VaultError("The Mac Keychain refused to store the vault key.")
    return key


def _protect(value: str) -> str:
    if _MAC:
        import os as _os
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce = _os.urandom(12)
        ct = AESGCM(_mac_master()).encrypt(nonce, value.encode("utf-8"), _ENTROPY)
        return "mac1:" + base64.b64encode(nonce + ct).decode("ascii")
    if win32crypt is None:
        raise VaultError("Windows DPAPI is unavailable; the vault cannot encrypt secrets on this system.")
    blob = win32crypt.CryptProtectData(value.encode("utf-8"), _DESC, _ENTROPY, None, None, 0)
    return base64.b64encode(blob).decode("ascii")


def _unprotect(blob_b64: str) -> str:
    if blob_b64.startswith("mac1:"):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        raw = base64.b64decode(blob_b64[5:].encode("ascii"))
        return AESGCM(_mac_master()).decrypt(raw[:12], raw[12:], _ENTROPY).decode("utf-8")
    if win32crypt is None:
        raise VaultError("Windows DPAPI is unavailable.")
    raw = base64.b64decode(blob_b64.encode("ascii"))
    _desc, data = win32crypt.CryptUnprotectData(raw, _ENTROPY, None, None, 0)
    return data.decode("utf-8")


def mask(value: str) -> str:
    v = (value or "").strip()
    if len(v) <= 4:
        return "••••"
    return "••••••••" + v[-4:]


def audit(event: str, key_id: str, detail: str = "") -> None:
    """Append a metadata-only audit line. Never receives secret values."""
    entry = {"ts": time.time(), "event": event, "key": key_id, "detail": detail[:160]}
    try:
        with _lock, AUDIT_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


class Vault:
    def __init__(self, path: Path = VAULT_FILE) -> None:
        self.path = Path(path)
        self._entries: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------ persistence
    def load(self) -> None:
        with _lock:
            self._entries = {}
            if not self.path.is_file():
                return
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise VaultError("The vault file could not be read.") from exc
            entries = data.get("entries", {}) if isinstance(data, dict) else {}
            if isinstance(entries, dict):
                for k, v in entries.items():
                    if isinstance(v, dict) and isinstance(v.get("blob"), str):
                        self._entries[str(k)] = v
        self.apply_to_env()

    def _save(self) -> None:
        with _lock:
            payload = {"version": 1, "scheme": "windows-dpapi", "entries": self._entries}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except Exception:
                pass
            tmp.replace(self.path)

    # --------------------------------------------------------------- operations
    def set(self, key_id: str, value: str, *, label: str = "", env_var: str = "") -> dict[str, Any]:
        key_id = self._check_id(key_id)
        value = (value or "").strip()
        if len(value) < 6:
            raise VaultError("That key looks too short. Check it and try again.")
        if any(ch.isspace() for ch in value):
            raise VaultError("API keys cannot contain spaces or line breaks.")
        blob = _protect(value)
        with _lock:
            now = time.time()
            self._entries[key_id] = {
                "blob": blob,
                "hint": mask(value),
                "label": label or key_id,
                "env_var": env_var,
                "updated": now,
            }
            self._save()
        if env_var:
            os.environ[env_var] = value
        audit("key_saved", key_id, f"hint={mask(value)}")
        return self.describe(key_id)

    def get(self, key_id: str) -> str | None:
        with _lock:
            ent = self._entries.get(key_id)
        if not ent:
            return None
        try:
            return _unprotect(ent["blob"])
        except Exception as exc:
            raise VaultError(f"Could not decrypt the vault entry for {key_id}. Add the key again.") from exc

    def delete(self, key_id: str) -> bool:
        key_id = self._check_id(key_id)
        with _lock:
            ent = self._entries.pop(key_id, None)
            if not ent:
                return False
            self._save()
        if ent.get("env_var"):
            os.environ.pop(ent["env_var"], None)
        audit("key_deleted", key_id)
        return True

    def clear(self) -> None:
        with _lock:
            self._entries = {}
            self._save()
        audit("vault_cleared", "*")

    def describe(self, key_id: str) -> dict[str, Any] | None:
        with _lock:
            ent = self._entries.get(key_id)
        if not ent:
            return None
        return {
            "id": key_id,
            "label": ent.get("label") or key_id,
            "hint": ent.get("hint") or "••••",
            "env_var": ent.get("env_var") or "",
            "updated": ent.get("updated"),
            "source": "vault",
        }

    def list(self) -> list[dict[str, Any]]:
        with _lock:
            ids = list(self._entries.keys())
        return [d for d in (self.describe(i) for i in ids) if d]

    def has(self, key_id: str) -> bool:
        with _lock:
            return key_id in self._entries

    def apply_to_env(self) -> None:
        """Inject decrypted keys into this server process only."""
        envs: list[tuple[str, str]] = []
        with _lock:
            items = list(self._entries.items())
        for key_id, ent in items:
            env = ent.get("env_var")
            if not env:
                continue
            try:
                value = _unprotect(ent["blob"])
            except Exception:
                audit("key_decrypt_failed", key_id)
                continue
            envs.append((env, value))
        for env, value in envs:
            os.environ[env] = value

    def audit_tail(self, limit: int = 40) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            lines = AUDIT_FILE.read_text(encoding="utf-8").splitlines()[-limit:]
            for line in lines:
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
        except Exception:
            pass
        return list(reversed(out))

    @staticmethod
    def _check_id(key_id: str) -> str:
        key_id = (key_id or "").strip().lower()
        if not key_id or len(key_id) > 48 or not all(c.isalnum() or c in "-_" for c in key_id):
            raise VaultError("Invalid vault entry name.")
        return key_id


vault = Vault()
