"""Provider center: metadata, encrypted keys, sign-in status and live tests."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

from . import compat

compat.install_upstream_fixes()

from .config import DATA_DIR, ROOT, TMP_DIR, default_provider, load_settings  # noqa: E402
from .vault import mask, vault  # noqa: E402

from openskydive.config import Config  # type: ignore  # noqa: E402
from openskydive.providers import ProviderError, get_provider  # type: ignore  # noqa: E402
from openskydive.providers.base import Frame, Message, StreamTiming, ToolSpec  # type: ignore  # noqa: E402
from openskydive.providers.openai_compatible import OpenAICompatibleProvider  # type: ignore  # noqa: E402
from openskydive.providers.chatgpt import login_status as codex_login_status, trusted_executable  # type: ignore  # noqa: E402

NVIDIA_BASE = "https://integrate.api.nvidia.com/v1"
OPENCODE_BASE = "https://opencode.ai/inference/openai/v1"  # 1.0.36 (old Zen address no longer used)
OPENCODE_MODELS_URL = "https://opencode.ai/inference/v1/models"  # model list (OpenCode Console docs)


@dataclass
class ProviderMeta:
    id: str
    name: str
    kind: str  # api-key | oauth-cli | local | demo
    vendor: str
    tagline: str
    env_var: str = ""
    base_url: str = ""
    models: list[str] = field(default_factory=list)
    default_model: str = ""
    accent: str = "#6ee7ff"
    badge: str = ""
    sign_in_command: str = ""
    docs: str = ""

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "kind": self.kind, "vendor": self.vendor,
            "tagline": self.tagline, "models": self.models, "default_model": self.default_model,
            "accent": self.accent, "badge": self.badge, "docs": self.docs,
            "needs_key": self.kind == "api-key", "sign_in_command": self.sign_in_command,
            "base_url": self.base_url, "env_var": self.env_var,
            "takes_key": bool(self.kind == "api-key" or self.env_var),
            "editable_base": self.kind in ("api-key", "local"),
        }


PROVIDERS: list[ProviderMeta] = [
    ProviderMeta(
        id="chatgpt", name="OpenAI · ChatGPT sign-in (OAuth)", kind="oauth-cli", vendor="chatgpt",
        tagline="Use your ChatGPT sign-in through the official Codex CLI. No API key needed.",
        models=["", "gpt-5.1-codex", "gpt-5.1-codex-mini", "gpt-6", "gpt-5.1"],
        accent="#19c37d", badge="Sign in with ChatGPT", sign_in_command="codex login",
        docs="https://developers.openai.com/codex/auth",
    ),
    ProviderMeta(
        id="claudecode", name="Anthropic · Claude sign-in (OAuth)", kind="oauth-cli", vendor="claudecode",
        tagline="Use your Claude Pro/Max sign-in through the official Claude Code CLI.",
        models=["", "sonnet", "opus", "haiku"], accent="#e8a27b", badge="Sign in with Claude",
        sign_in_command="claude auth login", docs="https://docs.claude.com/en/docs/claude-code",
    ),
    ProviderMeta(
        id="gemini-cli", name="Google · Gemini sign-in (OAuth)", kind="oauth-cli", vendor="gemini-cli",
        tagline="Use your Google AI Pro/Ultra sign-in through the official Gemini CLI.",
        models=["", "gemini-2.5-pro", "gemini-2.5-flash"], accent="#8b9cff",
        badge="Sign in with Google", sign_in_command="gemini",
        docs="https://github.com/google-gemini/gemini-cli",
    ),
    ProviderMeta(
        id="nvidia", name="NVIDIA NIM", kind="api-key", vendor="nvidia",
        tagline="Frontier open models hosted on NVIDIA's accelerated NIM endpoints.",
        env_var="NVIDIA_API_KEY", base_url=NVIDIA_BASE,
        models=[
            "meta/llama-3.3-70b-instruct", "meta/llama-4-maverick-17b-128e-instruct",
            "qwen/qwen2.5-vl-72b-instruct", "qwen/qwen3-235b-a22b",
            "openai/gpt-oss-120b", "nvidia/llama-3.1-nemotron-ultra-253b-v1",
            "google/gemma-3-27b-it", "microsoft/phi-4-multimodal-instruct",
            "mistralai/mistral-small-3.2-24b-instruct-2506",
        ],
        default_model="meta/llama-3.3-70b-instruct", accent="#76b900", badge="API key in Vault",
        docs="https://build.nvidia.com",
    ),
    ProviderMeta(
        id="openai", name="OpenAI · API key", kind="api-key", vendor="openai",
        tagline="GPT models through the OpenAI Responses API.",
        env_var="OPENAI_API_KEY", base_url="https://api.openai.com/v1",
        models=["gpt-6-luna", "gpt-6", "gpt-5.1", "gpt-4.1", "gpt-4o-mini"],
        default_model="gpt-6-luna", accent="#10a37f", badge="API key in Vault",
    ),
    ProviderMeta(
        id="anthropic", name="Anthropic · API key", kind="api-key", vendor="anthropic",
        tagline="Claude models directly through the Anthropic API.",
        env_var="ANTHROPIC_API_KEY", base_url="https://api.anthropic.com/v1",
        models=["claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5"],
        default_model="claude-sonnet-5-5", accent="#d97757", badge="API key in Vault",
    ),
    ProviderMeta(
        id="gemini", name="Google · Gemini API key", kind="api-key", vendor="gemini",
        tagline="Gemini models with vision through Google AI Studio keys.",
        env_var="GEMINI_API_KEY", base_url="https://generativelanguage.googleapis.com/v1beta",
        models=["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-4-hydrogen"],
        default_model="gemini-3.5-flash", accent="#4285f4", badge="API key in Vault",
    ),
    ProviderMeta(
        id="opencode", name="OpenCode Console (fast)", kind="api-key", vendor="opencode",
        tagline="One OpenCode key for the AI model, fast cloud speech and the fast checker. Pay as you go.",
        env_var="OPENCODE_API_KEY", base_url=OPENCODE_BASE,
        models=["gpt-6-luna", "claude-haiku-5-5", "gpt-5.6-luna", "gemini-3.5-flash-lite",
                "claude-sonnet-5-5", "gpt-6.1-sol", "qwen3.8-omni-flash", "nemotron-3.5-super-vl"],
        default_model="gpt-6-luna", accent="#f97316", badge="API key in Vault",
        docs="https://opencode.ai/docs/console",
    ),
    ProviderMeta(
        id="openrouter", name="OpenRouter", kind="api-key", vendor="openrouter",
        tagline="One key for hundreds of models across providers.",
        env_var="OPENROUTER_API_KEY", base_url="https://openrouter.ai/api/v1",
        models=[
            "google/gemini-2.5-flash", "anthropic/claude-sonnet-4.5", "openai/gpt-5.1",
            "qwen/qwen2.5-vl-72b-instruct", "meta-llama/llama-3.3-70b-instruct",
        ],
        default_model="google/gemini-2.5-flash", accent="#a78bfa", badge="API key in Vault",
    ),
    ProviderMeta(
        id="deepseek", name="DeepSeek", kind="api-key", vendor="deepseek",
        tagline="DeepSeek chat and reasoning models.",
        env_var="DEEPSEEK_API_KEY", base_url="https://api.deepseek.com",
        models=["deepseek-chat", "deepseek-reasoner"], default_model="deepseek-chat",
        accent="#4d6bfe", badge="API key in Vault",
    ),
    ProviderMeta(
        id="vercel", name="Vercel AI Gateway", kind="api-key", vendor="vercel",
        tagline="Unified gateway with observability and failover.",
        env_var="AI_GATEWAY_API_KEY", base_url="https://ai-gateway.vercel.sh/v1",
        models=["openai/gpt-5.1", "anthropic/claude-sonnet-4.5", "google/gemini-2.5-flash"],
        default_model="openai/gpt-5.1", accent="#f4f4f5", badge="API key in Vault",
    ),
    ProviderMeta(
        id="lmstudio", name="LM Studio", kind="local", vendor="lmstudio",
        tagline="Runs on this PC. Your screen and prompts never leave the machine.",
        base_url="http://localhost:1234/v1", models=[], accent="#38bdf8", badge="Local · private",
    ),
    ProviderMeta(
        id="ollama", name="Ollama", kind="local", vendor="ollama",
        tagline="Local open models served by Ollama.",
        base_url="http://localhost:11434/v1", models=[], accent="#e2e8f0", badge="Local · private",
    ),
    ProviderMeta(
        id="vllm", name="vLLM server", kind="local", vendor="vllm",
        tagline="Your own high-throughput OpenAI-compatible server.",
        env_var="VLLM_API_KEY", base_url="http://localhost:8000/v1", models=[], accent="#f472b6",
        badge="Self-hosted",
    ),
    ProviderMeta(
        id="custom", name="Custom endpoint", kind="api-key", vendor="openai-compatible",
        tagline="Any OpenAI-compatible API. Point it at your own base URL.",
        env_var="OPENAI_COMPATIBLE_API_KEY", base_url="", models=[], accent="#facc15",
        badge="Bring your own endpoint",
    ),
    ProviderMeta(
        id="demo", name="Sandbox demo", kind="demo", vendor="fake",
        tagline="Scripted offline planner for previewing the interface (Plan mode only).",
        models=[""], accent="#94a3b8", badge="No AI calls",
    ),
]
PROVIDER_BY_ID = {p.id: p for p in PROVIDERS}

API_KEY_IDS = [p.id for p in PROVIDERS if p.kind == "api-key"]
OAUTH_IDS = ["chatgpt", "claudecode", "gemini-cli"]
_LOCAL_IDS = ["lmstudio", "ollama", "vllm", "custom"]

_status_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_models_cache: dict[str, tuple[float, list[str]]] = {}
_models_fail_cache: dict[str, tuple[float, str]] = {}
_bins_cache: dict[str, str | None] = {}


# ------------------------------------------------------------------ config / bins
# Provider ids whose upstream vendor name differs from our id (used for base URLs).
_UPSTREAM_VENDOR = {"openai": "openai", "anthropic": "anthropic", "gemini": "gemini",
                    "openrouter": "openrouter", "deepseek": "deepseek", "vercel": "vercel"}


def base_for(pid: str) -> str:
    """Base URL for a provider: the user's own value first, then the built-in default."""
    meta = PROVIDER_BY_ID.get(pid)
    s = load_settings()
    own = ""
    if pid == "custom":
        own = str(s.get("custom_base_url") or "").strip()
    if not own:
        overrides = s.get("provider_base_urls") or {}
        if isinstance(overrides, dict):
            own = str(overrides.get(pid) or "").strip()
    if own and pid == "opencode" and "opencode.ai/zen" in own:
        own = ""  # 1.0.36: an old saved Zen address is replaced by the Console address
    if own:
        return own.rstrip("/")
    return (meta.base_url if meta else "").rstrip("/")


def engine_config() -> Config:
    s = load_settings()
    cfg = Config()
    for _pid, _vendor in _UPSTREAM_VENDOR.items():
        _own = base_for(_pid)
        if _own:
            cfg.base_urls[_vendor] = _own
    cfg.data_dir = str(DATA_DIR / "engine")
    cfg.max_turns = int(s.get("max_turns", 12))
    cfg.max_seconds = float(s.get("max_seconds", 180))
    cfg.max_tokens = int(s.get("max_tokens", 700))
    cfg.fps = float(s.get("fps", 3.0))
    cfg.max_edge = int(s.get("max_edge", 1280))
    cfg.jpeg_quality = int(s.get("jpeg_quality", 72))
    cfg.coordinate_space = "auto"
    cfg.codex_effort = "low"
    cfg.log_sessions = False
    cfg.confirmations = bool(s.get("confirm_risky", True))
    return cfg


def _node_exe() -> str | None:
    return shutil.which("node")


def find_codex_exe() -> str | None:
    if "codex" in _bins_cache:
        return _bins_cache["codex"]
    found: str | None = None
    home = Path.home()
    base = home / "AppData" / "Roaming" / "npm" / "node_modules" / "@openai" / "codex"
    candidates: list[Path] = []
    if base.is_dir():
        candidates += sorted(base.rglob("codex.exe"))
        candidates += [base / "bin" / "codex.exe"]
    for c in candidates:
        try:
            hit = trusted_executable(c)
        except Exception:
            hit = None
        if hit:
            found = hit
            break
    if not found:
        try:
            cfg = Config()
            from openskydive.providers.chatgpt import find_codex  # type: ignore

            found = find_codex(cfg)
        except Exception:
            found = None
    _bins_cache["codex"] = found
    return found


def find_claude_exe() -> str | None:
    if "claude" in _bins_cache:
        return _bins_cache["claude"]
    found: str | None = None
    home = Path.home()
    base = home / "AppData" / "Roaming" / "npm" / "node_modules" / "@anthropic-ai" / "claude-code"
    candidates = [base / "bin" / "claude.exe"]
    if base.is_dir():
        candidates += sorted(base.rglob("claude.exe"))
    for c in candidates:
        try:
            hit = trusted_executable(c)
        except Exception:
            hit = None
        if hit:
            found = hit
            break
    if found:
        os.environ["OPENSKYDIVE_CLAUDE_BIN"] = found
    _bins_cache["claude"] = found
    return found


def find_gemini_bundle() -> tuple[str | None, str | None]:
    """(node executable, gemini.js bundle) for @google/gemini-cli."""
    node = _node_exe()
    bundles = [
        Path.home() / "AppData" / "Roaming" / "npm" / "node_modules" / "@google" / "gemini-cli" / "bundle" / "gemini.js",
    ]
    try:
        npm_root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, timeout=10)
        if npm_root.returncode == 0:
            bundles.insert(0, Path(npm_root.stdout.strip()) / "@google" / "gemini-cli" / "bundle" / "gemini.js")
    except Exception:
        pass
    for b in bundles:
        if b.is_file() and node:
            return node, str(b)
    return node, None


def claude_gateway_issue() -> str | None:
    """Detect the local gateway problem that makes Claude CLI calls hang/fail."""
    settings = Path.home() / ".claude" / "settings.json"
    if not settings.is_file():
        return None
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
    except Exception:
        return None
    env = data.get("env") if isinstance(data, dict) else None
    if not isinstance(env, dict):
        return None
    base = str(env.get("ANTHROPIC_BASE_URL") or "").rstrip("/")
    if not base or base == "https://api.anthropic.com":
        return None
    try:
        parts = urllib.parse.urlsplit(base)
        host = parts.hostname or "127.0.0.1"
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if host in {"127.0.0.1", "localhost", "::1"}:
            with socket.create_connection((host, port), timeout=0.35):
                return None
        return f"Claude Code is routed to a custom gateway ({host}:{port}) in ~/.claude/settings.json."
    except Exception:
        return f"Claude Code is routed to a local gateway ({base}) that is not running. Re-authenticate Claude or clear the gateway from ~/.claude/settings.json."


# ------------------------------------------------------------------ simple HTTP list
def _http_json(url: str, headers: dict[str, str] | None = None, timeout: float = 6.0) -> Any:
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "Jarvis/1.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _key_for(pid: str) -> str | None:
    meta = PROVIDER_BY_ID[pid]
    if meta.env_var:
        return os.environ.get(meta.env_var) or None
    return None


def _env_has(meta: ProviderMeta) -> bool:
    return bool(meta.env_var and os.environ.get(meta.env_var))


def _parse_model_ids(pid: str, payload: Any) -> list[str]:
    out: list[str] = []
    if isinstance(payload, dict):
        items = payload.get("data") or payload.get("models") or []
    elif isinstance(payload, list):
        items = payload
    else:
        items = []
    for it in items:
        if isinstance(it, str):
            out.append(it)
        elif isinstance(it, dict):
            mid = it.get("id") or it.get("name") or it.get("model") or ""
            if isinstance(mid, str) and mid:
                out.append(mid.removeprefix("models/"))
    # de-dup, keep order, drop obvious embedding/audio-only models for local lists
    seen: set[str] = set()
    cleaned: list[str] = []
    for m in out:
        if m and m not in seen and not re.search(r"embed|whisper|tts|audio-only|moderation", m, re.I):
            seen.add(m)
            cleaned.append(m)
    return cleaned[:120]


def fetch_models(pid: str, *, timeout: float = 5.0) -> tuple[list[str], str | None]:
    """Return (models, error). Never raises."""
    now = time.time()
    if pid in _models_cache and now - _models_cache[pid][0] < 25:
        return _models_cache[pid][1], None
    if pid in _models_fail_cache and now - _models_fail_cache[pid][0] < 6:
        return [], _models_fail_cache[pid][1]
    meta = PROVIDER_BY_ID.get(pid)
    if not meta:
        return [], "unknown provider"
    models: list[str] = []
    error: str | None = None
    try:
        if pid == "chatgpt":
            models = list(meta.models)
        elif pid == "claudecode":
            models = list(meta.models)
        elif pid == "gemini-cli":
            models = list(meta.models)
        elif pid == "demo":
            models = [""]
        elif pid in ("lmstudio", "vllm"):
            payload = _http_json(base_for(pid) + "/models", headers=({"Authorization": f"Bearer {_key_for(pid)}"} if _key_for(pid) else None), timeout=timeout)
            models = _parse_model_ids(pid, payload)
            if not models:
                error = "No models loaded on the local server."
        elif pid == "ollama":
            payload = _http_json(base_for(pid).removesuffix("/v1") + "/api/tags", timeout=timeout)
            models = _parse_model_ids(pid, payload)
            if not models:
                error = "No Ollama models installed."
        elif pid == "custom":
            base = base_for("custom")
            if not base:
                return [], "Add a base URL first."
            h = {"Authorization": f"Bearer {_key_for('custom')}"} if _key_for("custom") else {}
            payload = _http_json(base + "/models", headers=h, timeout=timeout)
            models = _parse_model_ids(pid, payload)
        elif pid in ("nvidia", "openrouter", "deepseek", "vercel", "openai"):
            key = _key_for(pid)
            if key:
                payload = _http_json(base_for(pid) + "/models", headers={"Authorization": f"Bearer {key}"}, timeout=timeout)
                models = _parse_model_ids(pid, payload)
            if not models:
                models = list(meta.models)
        elif pid == "opencode":
            key = _key_for(pid)
            own = base_for(pid)
            url = OPENCODE_MODELS_URL if own.rstrip("/") == OPENCODE_BASE else own + "/models"
            payload = _http_json(url, headers=({"Authorization": f"Bearer {key}"} if key else None), timeout=timeout)
            items = payload.get("data") if isinstance(payload, dict) else payload
            for it in items or []:
                if isinstance(it, dict):
                    mid, typ = str(it.get("id") or ""), str(it.get("type") or "")
                    if mid and typ in ("", "chat", "text", "language", "model"):
                        models.append(mid)
            if not models:
                models = list(meta.models)
        elif pid == "anthropic":
            key = _key_for(pid)
            if key:
                payload = _http_json(
                    base_for(pid) + "/models?limit=100",
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=timeout,
                )
                models = _parse_model_ids(pid, payload)
            if not models:
                models = list(meta.models)
        elif pid == "gemini":
            key = _key_for(pid)
            if key:
                payload = _http_json(base_for(pid) + "/models?key=" + urllib.parse.quote(key), timeout=timeout)
                models = _parse_model_ids(pid, payload)
            if not models:
                models = list(meta.models)
        if models:
            _models_cache[pid] = (now, models)
            _models_fail_cache.pop(pid, None)
        elif error:
            _models_fail_cache[pid] = (now, error)
    except urllib.error.HTTPError as exc:
        error = f"HTTP {exc.code}"
        models = list(meta.models)
        _models_fail_cache[pid] = (now, error)
    except Exception as exc:
        error = f"{type(exc).__name__}: {str(exc)[:120]}"
        models = list(meta.models)
        _models_fail_cache[pid] = (now, error)
    return models, error


# ------------------------------------------------------------------ CLI sign-in status
def _codex_status() -> dict[str, Any]:
    exe = find_codex_exe()
    if not exe:
        return {"state": "not_installed", "label": "Codex CLI not found", "detail": "Install with: npm install -g @openai/codex", "can_login": False}
    try:
        st = codex_login_status(exe)
    except Exception as exc:
        st = "unknown"
        return {"state": "error", "label": "Status check failed", "detail": str(exc)[:160], "can_login": True}
    labels = {"chatgpt": "Signed in with ChatGPT", "api-key": "Signed in with an API key", "signed-out": "Not signed in", "unknown": "Sign-in state unknown"}
    return {
        "state": "connected" if st in ("chatgpt", "api-key") else "signed_out",
        "label": labels.get(st, st), "detail": "Official Codex CLI · sign-in stays managed by OpenAI.", "can_login": True, "auth": st,
    }


_CODEX_OK_AT = 0.0


def _codex_status_fast() -> dict[str, Any]:
    """Same as _codex_status, but a good answer is reused for 5 minutes.
    The check starts a helper program and costs about 1-2 s on every task."""
    global _CODEX_OK_AT
    if time.time() - _CODEX_OK_AT < 300:
        return {"state": "connected"}
    st = _codex_status()
    if st.get("state") == "connected":
        _CODEX_OK_AT = time.time()
    return st


def _claude_status() -> dict[str, Any]:
    exe = find_claude_exe()
    if not exe:
        return {"state": "not_installed", "label": "Claude Code CLI not found", "detail": "Install with: npm install -g @anthropic-ai/claude-code", "can_login": False}
    logged = False
    method = ""
    try:
        r = subprocess.run([exe, "auth", "status", "--json"], capture_output=True, text=True, timeout=10)
        blob = (r.stdout or "") + "\n" + (r.stderr or "")
        m = re.search(r"\{.*\}", blob, re.S)
        data = json.loads(m.group(0)) if m else {}
        logged = bool(data.get("loggedIn"))
        method = str(data.get("authMethod") or "")
    except Exception:
        pass
    issue = claude_gateway_issue()
    if not logged:
        return {"state": "signed_out", "label": "Not signed in", "detail": "Sign in with your Claude account to use your plan.", "can_login": True}
    if issue:
        return {"state": "warning", "label": "Signed in, but gateway unreachable", "detail": issue, "can_login": True, "issue": issue, "auth": method}
    return {"state": "connected", "label": "Signed in with Claude", "detail": f"Official Claude Code CLI · {method or 'oauth'}.", "can_login": True, "auth": method}


def _gemini_cli_status() -> dict[str, Any]:
    node, bundle = find_gemini_bundle()
    if not bundle or not node:
        return {"state": "not_installed", "label": "Gemini CLI not found", "detail": "Install with: npm install -g @google/gemini-cli", "can_login": False}
    creds = Path.home() / ".gemini" / "oauth_creds.json"
    if creds.is_file():
        try:
            data = json.loads(creds.read_text(encoding="utf-8"))
            if isinstance(data, dict) and (data.get("refresh_token") or data.get("access_token")):
                return {"state": "connected", "label": "Signed in with Google", "detail": "Official Gemini CLI OAuth session on this PC.", "can_login": True, "auth": "oauth"}
        except Exception:
            pass
    if _key_for("gemini"):
        return {"state": "connected", "label": "Using Gemini API key from Vault", "detail": "The Gemini CLI will use GEMINI_API_KEY from the vault.", "can_login": True, "auth": "api_key"}
    return {"state": "signed_out", "label": "Not signed in", "detail": "Sign in with Google AI Pro/Ultra, or add a Gemini API key to the Vault.", "can_login": True}


def provider_status(pid: str, *, refresh: bool = False) -> dict[str, Any]:
    now = time.time()
    if not refresh and pid in _status_cache and now - _status_cache[pid][0] < 8:
        return dict(_status_cache[pid][1])
    meta = PROVIDER_BY_ID.get(pid)
    if not meta:
        return {"state": "error", "label": "Unknown provider", "detail": ""}
    st: dict[str, Any]
    if pid == "chatgpt":
        st = _codex_status()
    elif pid == "claudecode":
        st = _claude_status()
    elif pid == "gemini-cli":
        st = _gemini_cli_status()
    elif pid == "demo":
        st = {"state": "ready", "label": "Always available", "detail": "Scripted preview planner; never controls your PC.", "can_login": False}
    elif meta.kind == "local":
        base = base_for(pid)
        if not base:
            st = {"state": "needs_config", "label": "Base URL needed", "detail": "Open settings and add an OpenAI-compatible base URL.", "can_login": False}
        else:
            try:
                models, err = fetch_models(pid, timeout=0.9)
                if models and not err:
                    st = {"state": "connected", "label": f"Reachable · {len(models)} model{'s' if len(models) != 1 else ''}", "detail": base, "can_login": False, "models": models[:8]}
                elif err and (err.startswith("No ") or err.startswith("HTTP ")):
                    st = {"state": "offline", "label": "Server reachable — no models", "detail": f"{base} · {err}", "can_login": False}
                else:
                    st = {"state": "offline", "label": "Not reachable", "detail": f"{base} · start the server, or {err or 'no response'}", "can_login": False}
            except Exception as exc:
                st = {"state": "offline", "label": "Not reachable", "detail": f"{base} · {type(exc).__name__}", "can_login": False}
    else:
        # API key providers
        if vault.has(pid):
            st = {"state": "connected", "label": f"Key secured in Vault · {vault.describe(pid)['hint']}", "detail": "Encrypted with Windows DPAPI.", "can_login": False, "source": "vault"}
        elif _env_has(meta):
            st = {"state": "connected", "label": f"Key found in {meta.env_var}", "detail": "Environment variable on this PC.", "can_login": False, "source": "env"}
        else:
            st = {"state": "needs_key", "label": "API key needed", "detail": f"Add {meta.env_var} in the Vault. Never paste keys into chat.", "can_login": False}
    st["checked_at"] = now
    _status_cache[pid] = (now, st)
    return dict(st)


def invalidate_status(pid: str | None = None) -> None:
    if pid:
        _status_cache.pop(pid, None)
        _models_cache.pop(pid, None)
        _models_fail_cache.pop(pid, None)
    else:
        _status_cache.clear()
        _models_fail_cache.clear()


def list_providers(refresh: bool = False) -> list[dict[str, Any]]:
    out = []
    for meta in PROVIDERS:
        d = meta.public()
        st = provider_status(meta.id, refresh=refresh)
        d["status"] = st
        if st.get("models") and meta.kind == "local":
            d["models"] = st["models"]
        elif meta.kind == "local" and st.get("state") == "connected" and not d["models"]:
            try:
                ms, _ = fetch_models(meta.id, timeout=2.0)
                if ms:
                    d["models"] = ms[:80]
            except Exception:
                pass
        out.append(d)
    return out


def provider_summary(pid: str) -> dict[str, Any]:
    meta = PROVIDER_BY_ID.get(pid)
    if not meta:
        return {}
    d = meta.public()
    d["status"] = provider_status(pid)
    return d


# ------------------------------------------------------------------ Gemini CLI bridge
class GeminiCliProvider:
    """Text/vision planner backed by the official Gemini CLI in headless mode.

    The CLI owns OAuth (Google account) or API-key auth. We run it read-only
    (``--approval-mode plan``) and feed it the OpenSkydive prompt over stdin.
    """
    supports_images = True
    supports_audio_in = False

    def __init__(self, model: str = "", config: Any = None) -> None:
        self.model = "" if model in ("", "default") else model
        self.name = f"gemini-cli:{self.model}" if self.model else "gemini-cli"
        self.coordinate_space = "norm1000"
        self.timing = StreamTiming()
        self._config = config

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        node, bundle = find_gemini_bundle()
        if not node or not bundle:
            raise ProviderError("Gemini CLI is not installed. Run: npm install -g @google/gemini-cli")
        st = _gemini_cli_status()
        if st.get("state") != "connected":
            raise ProviderError("Gemini CLI is not signed in. Open Provider Center → Google Gemini plan → Sign in, or add a Gemini API key to the Vault.")
        self.timing = StreamTiming()
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        text = "\n\n".join(m.content for m in messages if m.role != "system")
        with tempfile.TemporaryDirectory(prefix="skydive-gemini-") as tmp:
            files: list[str] = []
            for i, f in enumerate(images):
                p = Path(tmp) / f"screenshot_{i + 1}.jpg"
                p.write_bytes(f.jpeg)
                files.append(str(p))
            image_note = ""
            if files:
                image_note = (
                    "\n\nScreenshots taken just now (use your read_file tool to look at them before planning):\n"
                    + "\n".join(f"- {p}" for p in files)
                )
            prompt = (
                "You are acting as the planner inside Jarvis. Follow the system instructions exactly. "
                "Do not use any tools other than read_file on the screenshot paths listed below. "
                "Reply with OpenSkydive command lines only.\n\n"
                f"=== SYSTEM INSTRUCTIONS ===\n{system}\n\n=== CONTEXT ===\n{text}{image_note}\n"
            )
            argv = [node, bundle, "-o", "json", "--approval-mode", "plan"]
            if self.model:
                argv += ["-m", self.model]
            argv += ["-p", "Use the instructions from stdin and the screenshot files it lists."]
            env = dict(os.environ)
            env.setdefault("NO_COLOR", "1")
            cwd = str(TMP_DIR / "gemini-run")
            Path(cwd).mkdir(parents=True, exist_ok=True)
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=cwd, env=env,
            )
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), timeout=150)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise ProviderError("Gemini CLI did not answer in 150 seconds.")
            out = stdout.decode("utf-8", errors="replace").strip()
            err = stderr.decode("utf-8", errors="replace").strip()
            data: Any = None
            try:
                data = json.loads(out)
            except Exception:
                m = re.search(r"\{.*\}", out, re.S)
                if m:
                    try:
                        data = json.loads(m.group(0))
                    except Exception:
                        data = None
            if isinstance(data, dict):
                if isinstance(data.get("error"), dict):
                    raise ProviderError("Gemini CLI: " + str(data["error"].get("message") or "request failed")[:300])
                answer = data.get("response") or data.get("result") or data.get("text") or data.get("content") or ""
                if isinstance(answer, dict):
                    answer = answer.get("text") or ""
                if not answer:
                    answer = out
            else:
                answer = out
            if not answer.strip():
                raise ProviderError("Gemini CLI returned no answer. " + (err[:240] if err else "Sign in may have expired."))
            self.timing.mark_token()
            yield str(answer)
            self.timing.mark_done()


# ------------------------------------------------------------------ building providers
def build_provider(provider_id: str | None = None, model: str | None = None):
    """Create an upstream-compatible provider using settings and the vault."""
    s = load_settings()
    pid = (provider_id or s.get("provider") or default_provider()).strip()
    if not pid:
        raise ProviderError("No AI provider is chosen yet. Open Provider Center, choose one, then sign in or add your own API key.")
    if model is None:
        model = str(s.get("model") or "") if pid == s.get("provider") else ""
    model = (model or "").strip()
    meta = PROVIDER_BY_ID.get(pid)
    if not meta:
        raise ValueError(f"Unknown provider {pid!r}.")
    cfg = engine_config()

    if pid == "chatgpt":
        exe = find_codex_exe()
        if not exe:
            raise ProviderError("Codex CLI is not installed. Install it with: npm install -g @openai/codex, then sign in from Provider Center.")
        st = _codex_status_fast()
        if st.get("state") != "connected":
            raise ProviderError("Not signed in to ChatGPT. Open Provider Center → OpenAI · ChatGPT plan → Sign in with ChatGPT.")
        cfg.codex_bin = exe
        return get_provider("chatgpt:" + model, cfg)

    if pid == "claudecode":
        exe = find_claude_exe()
        if not exe:
            raise ProviderError("Claude Code CLI is not installed. Install it with: npm install -g @anthropic-ai/claude-code")
        issue = claude_gateway_issue()
        if issue:
            raise ProviderError(issue + " Open Provider Center → Claude plan → Re-authenticate.")
        os.environ["OPENSKYDIVE_CLAUDE_BIN"] = exe
        return get_provider("claudecode:" + model, cfg)

    if pid == "gemini-cli":
        return GeminiCliProvider(model, cfg)

    if pid == "demo":
        # "fake:demo" is the upstream first-run script (no Mac-only app names).
        return get_provider("fake:demo", cfg)

    if pid == "nvidia":
        key = _key_for("nvidia")
        if not key:
            raise ProviderError("NVIDIA NIM needs an API key. Open Provider Center → NVIDIA NIM → Save key to Vault (never paste it in chat).")
        return OpenAICompatibleProvider(model or meta.default_model, key, base_for("nvidia") or NVIDIA_BASE, vendor="nvidia")

    if pid == "opencode":
        key = _key_for("opencode")
        if not key:
            raise ProviderError("OpenCode needs an API key. Open Provider Center → OpenCode → Save key to Vault (never paste it in chat).")
        base = base_for("opencode") or OPENCODE_BASE
        return OpenAICompatibleProvider(model or meta.default_model, key, base, vendor="opencode")

    if pid in ("openai", "anthropic", "gemini", "openrouter", "deepseek", "vercel"):
        if not _key_for(pid):
            raise ProviderError(f"{meta.name} needs an API key. Open Provider Center → {meta.name} → Save key to Vault (never paste it in chat).")
        return get_provider(f"{pid}:{model or meta.default_model}", cfg)

    if pid == "lmstudio":
        return OpenAICompatibleProvider(model, _key_for("lmstudio"), base_for("lmstudio"), vendor="lmstudio")

    if pid == "ollama":
        return OpenAICompatibleProvider(model, _key_for("ollama"), base_for("ollama"), vendor="ollama", think_off=True)

    if pid == "vllm":
        return OpenAICompatibleProvider(model, _key_for("vllm"), base_for("vllm"), vendor="vllm")

    if pid == "custom":
        base = base_for("custom")
        if not base or not base.startswith(("http://", "https://")):
            raise ProviderError("Add your OpenAI-compatible base URL in Provider Center → Custom endpoint.")
        return OpenAICompatibleProvider(model, _key_for("custom"), base, vendor="openai-compatible")

    raise ValueError(f"Unsupported provider {pid!r}.")


# ------------------------------------------------------------------ connection tests
async def test_provider(pid: str, model: str | None = None) -> dict[str, Any]:
    """A real, cheap round-trip that proves the provider is usable right now."""
    meta = PROVIDER_BY_ID.get(pid)
    if not meta:
        return {"ok": False, "message": "Unknown provider."}
    t0 = time.time()
    try:
        if pid == "demo":
            return {"ok": True, "message": "Demo planner is always ready.", "latency_ms": 0}
        if pid in ("chatgpt", "claudecode", "gemini-cli"):
            st = provider_status(pid, refresh=True)
            if st.get("state") in ("warning", "signed_out", "not_installed", "error"):
                return {"ok": False, "message": st.get("detail") or st.get("label") or "Not signed in.", "latency_ms": 0}
            provider = build_provider(pid, model or "")
            msgs = [
                Message("system", "You are a connection test. Reply using exactly one OpenSkydive command line: say \"Connection OK\". No other text."),
                Message("user", "Send the test reply."),
            ]
            out = ""
            async def run():
                nonlocal out
                async for chunk in provider.stream(msgs, images=(), max_tokens=40):
                    out += chunk
            await asyncio.wait_for(run(), 75)
            if out.strip():
                return {"ok": True, "message": "Live reply received: " + " ".join(out.strip().split())[:110], "latency_ms": round((time.time() - t0) * 1000)}
            return {"ok": False, "message": "Provider returned an empty reply."}
        if meta.kind == "api-key" and pid != "custom":
            if not _key_for(pid):
                return {"ok": False, "message": f"No API key saved for {meta.name} yet. Save your key in the Vault first."}
            # 1.0.37: a real request, the same way a task talks to the provider (text, then one tiny picture).
            return await live_check(pid, model, t0)
        if pid == "custom":
            if not base_for("custom"):
                return {"ok": False, "message": "Add a base URL first."}
            return await live_check(pid, model, t0)
        if meta.kind == "local":
            models, err = await asyncio.to_thread(fetch_models, pid, timeout=8.0)
            # fetch_models falls back to presets; check reachability directly here
            hdr = {"Authorization": f"Bearer {_key_for(pid)}"} if _key_for(pid) else None
            if pid == "ollama":
                payload = await asyncio.to_thread(_http_json, base_for(pid).removesuffix("/v1") + "/api/tags", None, 5.0)
            else:
                payload = await asyncio.to_thread(_http_json, base_for(pid) + "/models", hdr, 5.0)
            ms = _parse_model_ids(pid, payload)
            if ms:
                return {"ok": True, "message": f"Server reachable · {len(ms)} model(s): {', '.join(ms[:4])}", "latency_ms": round((time.time() - t0) * 1000), "models": ms[:40]}
            return {"ok": False, "message": "Server reachable but no models are loaded."}
        return {"ok": False, "message": "Nothing to test."}
    except ProviderError as exc:
        return {"ok": False, "message": str(exc)[:400], "latency_ms": round((time.time() - t0) * 1000)}
    except asyncio.TimeoutError:
        return {"ok": False, "message": "The live test timed out. The provider may be slow, offline, or waiting for sign-in.", "latency_ms": round((time.time() - t0) * 1000)}
    except Exception as exc:
        return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:350]}", "latency_ms": round((time.time() - t0) * 1000)}


# ------------------------------------------------------------------ 1.0.37 live key check
def explain_error(exc: BaseException, pid: str = "") -> str:
    """Plain-English reason for a provider failure (never contains the key)."""
    raw = redact_secrets(str(exc) or type(exc).__name__)
    m = re.search(r"\bHTTP (\d{3})\b", raw) or re.search(r"\b(40[0-9]|42[0-9]|50[0-9])\b", raw)
    code = int(m.group(1)) if m else 0
    detail = raw[:220]
    if code == 401:
        return "Key NOT accepted (HTTP 401): the key is wrong, expired, or belongs to another service. Make a new key on the provider's website and save it again."
    if code == 402:
        return "No credit (HTTP 402): the key works but the account has no balance. Add credit on the provider's website."
    if code == 403:
        return "Key not allowed (HTTP 403): this key or account may not use this model or address. Check the account's plan or choose another model. " + detail
    if code == 404:
        return "Not found (HTTP 404): the base URL or the model name is wrong. Press Reset to use the built-in address and pick a model from the list. " + detail
    if code == 429:
        return "Limit reached (HTTP 429): too many requests or no free quota left. Wait a minute or add credit."
    if code == 400:
        return "Request refused (HTTP 400): the model name may be wrong, or the model cannot take this kind of request. " + detail
    if 500 <= code < 600:
        return f"The provider's server had a problem (HTTP {code}). Try again in a minute."
    low = raw.lower()
    if any(w in low for w in ("connecterror", "name or service", "getaddrinfo", "timed out", "timeout", "connection")):
        return "Could not reach the provider. Check the internet connection and the base URL. " + detail
    return detail


def _test_picture():
    """A small picture with a big red square, to check that the model can read screenshots."""
    import io as _io
    from PIL import Image, ImageDraw  # type: ignore

    im = Image.new("RGB", (160, 120), "white")
    ImageDraw.Draw(im).rectangle([30, 20, 130, 100], fill=(220, 20, 20))
    buf = _io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    from openskydive.types import Frame as _Frame  # type: ignore

    return _Frame(jpeg=buf.getvalue(), width=160, height=120, t=0.0)


async def live_check(pid: str, model: str | None, t0: float) -> dict[str, Any]:
    """Prove key + address + model with one tiny text request, then check screenshot reading."""
    meta = PROVIDER_BY_ID[pid]
    try:
        provider = build_provider(pid, (model or "").strip() or None)
    except Exception as exc:
        return {"ok": False, "message": explain_error(exc, pid), "latency_ms": 0}
    used = getattr(provider, "model", "") or (model or meta.default_model)

    async def ask(system: str, user: str, images) -> str:
        out = ""
        async for chunk in provider.stream([Message("system", system), Message("user", user)], images=images, max_tokens=40):
            out += chunk
        return out.strip()

    try:
        t1 = time.time()
        txt = await asyncio.wait_for(ask("Connection test. Reply with the single word OK.", "Reply now.", ()), 45)
        text_ms = round((time.time() - t1) * 1000)
    except asyncio.TimeoutError:
        return {"ok": False, "message": f"No answer from {meta.name} in 35 seconds. The provider may be slow or offline.", "latency_ms": round((time.time() - t0) * 1000)}
    except Exception as exc:
        return {"ok": False, "message": explain_error(exc, pid), "latency_ms": round((time.time() - t0) * 1000)}
    if not txt:
        return {"ok": False, "message": f"{meta.name} accepted the key but sent an empty reply for model {used!r}. Try another model.", "latency_ms": text_ms}
    vision, vision_note = None, ""
    try:
        t2 = time.time()
        ans = await asyncio.wait_for(ask("Picture test. Answer with one colour word only.",
                                         "What colour is the big square in the picture?", (_test_picture(),)), 35)
        vis_ms = round((time.time() - t2) * 1000)
        vision = "red" in ans.lower()
        vision_note = (f"reads screenshots: yes ({vis_ms} ms)" if vision else
                       "reads screenshots: NOT SURE (it did not see the red test square). Jarvis needs a model that can see pictures.")
    except Exception as exc:
        vision = False
        vision_note = "reads screenshots: NO. " + explain_error(exc, pid) + " Jarvis needs a model that can see pictures; choose another model."
    models, _err = await asyncio.to_thread(fetch_models, pid, timeout=10.0)
    src = "Vault" if vault.has(pid) else (meta.env_var or "settings")
    msg = f"Key accepted ({src}) · model {used} replied in {text_ms} ms · {vision_note}"
    return {"ok": True, "vision": vision, "message": msg, "latency_ms": round((time.time() - t0) * 1000), "models": (models or [])[:40]}


# ------------------------------------------------------------------ sign-in launchers
def _launch_console(title: str, command: str, cwd: str | None = None) -> bool:
    """Open a visible console window the user controls for official CLI login."""
    safe_title = re.sub(r"[^A-Za-z0-9 _.-]", "", title)[:60] or "Jarvis Sign In"
    cwd = cwd or str(ROOT)
    try:
        # ``start`` is a cmd built-in; the title is separate from the command.
        subprocess.Popen(
            f'start "{safe_title}" /D "{cwd}" cmd /k "{command}"',
            shell=True, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
        return True
    except Exception:
        return False


def login_provider(pid: str) -> dict[str, Any]:
    meta = PROVIDER_BY_ID.get(pid)
    if not meta or meta.kind != "oauth-cli":
        return {"ok": False, "message": "This provider does not use a sign-in window."}
    if pid == "chatgpt":
        exe = find_codex_exe()
        if not exe:
            return {"ok": False, "message": "Install Codex CLI first: npm install -g @openai/codex"}
        ok = _launch_console("Jarvis - ChatGPT Sign In", f'"{exe}" login')
        return {"ok": ok, "message": "A console opened. Choose 'Sign in with ChatGPT' and finish in your browser. This window updates when you return." if ok else "Could not open the sign-in console."}
    if pid == "claudecode":
        exe = find_claude_exe()
        if not exe:
            return {"ok": False, "message": "Install Claude Code first: npm install -g @anthropic-ai/claude-code"}
        ok = _launch_console("Jarvis - Claude Sign In", f'"{exe}" auth login')
        return {"ok": ok, "message": "A console opened. Finish Claude sign-in in your browser. Note: a custom ANTHROPIC_BASE_URL in ~/.claude/settings.json may override your plan." if ok else "Could not open the sign-in console."}
    if pid == "gemini-cli":
        node, bundle = find_gemini_bundle()
        if not node or not bundle:
            return {"ok": False, "message": "Install Gemini CLI first: npm install -g @google/gemini-cli"}
        ok = _launch_console("Jarvis - Google Sign In", f'"{node}" "{bundle}"', cwd=str(TMP_DIR))
        return {"ok": ok, "message": "A console opened. Choose 'Login with Google', finish in the browser, then return — status refreshes automatically." if ok else "Could not open the sign-in console."}
    return {"ok": False, "message": "Unsupported sign-in provider."}


# ------------------------------------------------------------------ secret guard
_SECRET_PATTERNS = [
    re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bnvapi-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}"),
    re.compile(r"\bxai-[A-Za-z0-9]{16,}"),
    re.compile(r"\bhf_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\b(?:sk|pk)_(?:live|test)_[A-Za-z0-9]{16,}"),
    re.compile(r"(?i)\b(?:api[_ -]?key|access[_ -]?token|secret[_ -]?key)\s*[:=]\s*[A-Za-z0-9_\-]{16,}"),
]


def looks_like_secret(text: str) -> bool:
    return any(p.search(text or "") for p in _SECRET_PATTERNS)


def redact_secrets(text: str) -> str:
    out = text or ""
    for p in _SECRET_PATTERNS:
        out = p.sub("••••••••", out)
    return out
