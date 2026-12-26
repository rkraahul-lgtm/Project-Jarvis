"""Optional Gmail sign-in (Google OAuth), used only to SAVE DRAFTS (1.0.50).

The user makes a "Desktop app" OAuth client in their own Google Cloud project and picks its
JSON file once. Sign-in happens in the user's browser; this app never sees the password. The
client and token are kept in the encrypted vault. There is no code here that sends mail.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, HTTPServer

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRAFTS_URL = "https://gmail.googleapis.com/gmail/v1/users/me/drafts"
SCOPE = "https://www.googleapis.com/auth/gmail.compose"
_CLIENT, _TOKEN = "gmail_client", "gmail_token"
_lock = threading.Lock()
_access: dict = {}


class GmailError(RuntimeError):
    pass


def _vault():
    from .vault import vault

    return vault


def _load(key: str) -> dict:
    raw = _vault().get(key)
    return json.loads(raw) if raw else {}


def _store(key: str, value: dict, label: str) -> None:
    _vault().set(key, json.dumps(value, separators=(",", ":")), label=label)


def status() -> dict:
    v = _vault()
    on = v.has(_CLIENT) and v.has(_TOKEN)
    left = None
    if on:
        try:
            left = max(0, 7 - int((time.time() - float(_load(_TOKEN).get("at") or time.time())) // 86400))
        except Exception:
            left = None
    return {"client": v.has(_CLIENT), "connected": on, "days_left": left}


# Google pages the in-app guide may open, in the user's normal browser. Nothing else can be opened.
PAGES = {
    "project": "https://console.cloud.google.com/projectcreate",
    "enable": "https://console.cloud.google.com/apis/library/gmail.googleapis.com",
    "details": "https://console.cloud.google.com/auth/overview",
    "audience": "https://console.cloud.google.com/auth/audience",
    "client": "https://console.cloud.google.com/auth/clients",
}


def open_page(name: str) -> None:
    if name not in PAGES:
        raise GmailError("Unknown page.")
    webbrowser.open(PAGES[name])


def save_client(data) -> None:
    info = data.get("installed") if isinstance(data, dict) else None
    if not isinstance(info, dict) or not str(info.get("client_id", "")).endswith(".apps.googleusercontent.com"):
        raise GmailError("This is not the right file. Pick the JSON file of a 'Desktop app' OAuth client.")
    _store(_CLIENT, {"id": str(info["client_id"]), "secret": str(info.get("client_secret") or "")}, "Gmail sign-in client")


def disconnect() -> None:
    _access.clear()
    _vault().delete(_TOKEN)


def _post(url: str, *, form: dict | None = None, body: dict | None = None, token: str = "") -> dict:
    data = urllib.parse.urlencode(form).encode() if form is not None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded" if form is not None else "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        import certifi

        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=20, context=ctx if url.startswith("https") else None) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            err = json.loads(exc.read() or b"{}").get("error")
        except Exception:
            err = ""
        if isinstance(err, dict):
            err = err.get("message") or err.get("status")
        raise GmailError(f"Google said: {str(err or 'error')[:200]} (HTTP {exc.code})") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise GmailError(f"Could not reach Google: {type(exc).__name__}") from None


def connect(timeout: float = 180.0, open_browser=webbrowser.open) -> None:
    """Open Google's page and wait for the answer on this computer only (127.0.0.1)."""
    client = _load(_CLIENT)
    if not client:
        raise GmailError("Pick the Google client file first.")
    if not _lock.acquire(blocking=False):
        raise GmailError("Gmail sign-in is already open in your browser.")
    server = None
    try:
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(64)
        got: dict = {}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                ok = secrets.compare_digest(q.get("state", [""])[0], state)
                if ok:
                    got.update(code=q.get("code", [""])[0], error=q.get("error", [""])[0])
                self.send_response(200 if ok else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"You can close this tab and go back to Jarvis." if ok else b"Not accepted.")

            def log_message(self, *a) -> None:  # never print the code
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        server.timeout = 1.0
        redirect = f"http://127.0.0.1:{server.server_port}"
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        open_browser(AUTH_URL + "?" + urllib.parse.urlencode({
            "client_id": client["id"], "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
            "access_type": "offline", "prompt": "consent"}))
        end = time.monotonic() + timeout
        while not got and time.monotonic() < end:
            server.handle_request()
        if not got:
            raise GmailError("Sign-in was not finished in 3 minutes. Try again.")
        if got.get("error") or not got.get("code"):
            raise GmailError(f"Google sign-in stopped: {got.get('error') or 'no code'}")
        tok = _post(TOKEN_URL, form={
            "client_id": client["id"], "client_secret": client["secret"], "code": got["code"],
            "code_verifier": verifier, "grant_type": "authorization_code", "redirect_uri": redirect})
        if SCOPE not in str(tok.get("scope", "")).split():
            raise GmailError("The draft permission was not ticked on Google's page. Try again and tick it.")
        if not tok.get("refresh_token"):
            raise GmailError("Google did not give a lasting sign-in. Try again.")
        _store(_TOKEN, {"refresh": tok["refresh_token"], "at": int(time.time())}, "Gmail sign-in")
        _access.clear()
    finally:
        if server is not None:
            server.server_close()
        _lock.release()


def _access_token() -> str:
    if _access.get("until", 0) > time.time():
        return _access["token"]
    client, tok = _load(_CLIENT), _load(_TOKEN)
    if not client or not tok:
        raise GmailError("Gmail is not connected.")
    try:
        r = _post(TOKEN_URL, form={"client_id": client["id"], "client_secret": client["secret"],
                                   "refresh_token": tok["refresh"], "grant_type": "refresh_token"})
    except GmailError as exc:
        if "invalid_grant" in str(exc):
            disconnect()
            raise GmailError("The Gmail sign-in has ended. Press the mail button and sign in again.") from None
        raise
    _access.update(token=r["access_token"], until=time.time() + int(r.get("expires_in", 3600)) - 120)
    return _access["token"]


def create_draft(to: str, subject: str, body: str) -> str:
    """Save a draft. It is never sent."""
    m = EmailMessage()
    if to:
        m["To"] = " ".join(to.split())
    m["Subject"] = " ".join((subject or "").split())
    m.set_content(body or "")
    raw = base64.urlsafe_b64encode(m.as_bytes()).decode()
    return str(_post(DRAFTS_URL, body={"message": {"raw": raw}}, token=_access_token()).get("id") or "")


def compose_link(to: str, subject: str, body: str) -> str:
    """Gmail's own filled-in compose window. Works without any sign-in setup."""
    return "https://mail.google.com/mail/?" + urllib.parse.urlencode(
        {"view": "cm", "fs": "1", "to": to or "", "su": subject or "", "body": body or ""}, quote_via=urllib.parse.quote)
