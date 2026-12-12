"""Explicit local OAuth login; credentials never enter tool responses."""

import hashlib
import hmac
import json
import logging
import os
import secrets
import stat
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import parse_qs, urlsplit

from google.auth.transport.requests import Request
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

SCOPE = "https://www.googleapis.com/auth/tagmanager.readonly"
SCOPES = [SCOPE]
# Public endpoint, not a password.
TOKEN_URI = "https://oauth2.googleapis.com/token"  # nosec B105
# The OAuth callback handler logs URLs with authorization codes at INFO.
logging.getLogger("google_auth_oauthlib.flow").setLevel(logging.WARNING)
_LOCK = threading.RLock()
_LOGIN_TIMEOUT = 120
_ATTEMPT = None
_CALLBACK_PATH = "/oauth-callback"
_AUTH_RESULT = {"authenticated": True, "method": "oauth", "scope": SCOPE}


class AuthError(RuntimeError):
    pass


class GoogleTokenRequest(Request):
    """Never forward credential-bearing refresh requests to another destination."""

    def __call__(self, url, method="GET", body=None, headers=None, **kwargs):
        if url != TOKEN_URI or method != "POST":
            raise AuthError("Unsupported Google token request.")
        kwargs.update(timeout=30, allow_redirects=False)
        return super().__call__(url, method=method, body=body, headers=headers, **kwargs)


class DesktopFlow(InstalledAppFlow):
    def fetch_token(self, **kwargs):
        kwargs.update(timeout=30, allow_redirects=False)
        return super().fetch_token(**kwargs)


def credentials_file() -> Path:
    value = os.environ.get("FLIN_GTM_CREDENTIALS_FILE", "")
    if not value:
        raise AuthError(
            "Enter your OAuth client ID and client secret in the extension settings, "
            "or configure FLIN_GTM_CREDENTIALS_FILE with your Google Desktop OAuth JSON."
        )
    return Path(value).expanduser()


def config() -> dict:
    client_id = os.environ.get("FLIN_GTM_CLIENT_ID", "").strip()
    client_secret = os.environ.get("FLIN_GTM_CLIENT_SECRET", "").strip()
    if client_id or client_secret:
        if not client_id or not client_secret:
            raise AuthError("Enter both OAuth client ID and client secret in the extension settings.")
        data = {"installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": TOKEN_URI,
        }}
    else:
        try:
            data = json.loads(credentials_file().read_text())
        except (OSError, ValueError):
            raise AuthError("Cannot read Google credentials JSON. Check the configured file.") from None
    if not isinstance(data, dict):
        raise AuthError("Google credentials must be a JSON object.")
    if data.get("type") == "service_account":
        # Restrict token destinations even for locally supplied credential files.
        if (data.get("token_uri") != TOKEN_URI
                or data.get("universe_domain", "googleapis.com") != "googleapis.com"):
            raise AuthError("Unsupported service account token endpoint.")
    else:
        installed = data.get("installed", {})
        if (not isinstance(installed, dict)
                or not isinstance(installed.get("client_id"), str)
                or not installed["client_id"]
                or not isinstance(installed.get("client_secret"), str)
                or not installed["client_secret"]):
            raise AuthError(
                "Use a Google OAuth client of type Desktop app (installed), not Web app."
            )
        if (
            installed.get("auth_uri") != "https://accounts.google.com/o/oauth2/auth"
            or installed.get("token_uri") != TOKEN_URI
        ):
            raise AuthError("Unsupported Google OAuth endpoints.")
    return data


def token_file(data: dict) -> Path:
    identity = data["installed"]["client_id"]
    key = hashlib.sha256(identity.encode()).hexdigest()[:20]
    root = Path.home() / "Library/Application Support/flin-gtm-mcp"
    if os.name != "posix" or not sys.platform.startswith("darwin"):
        root = Path.home() / ".config/flin-gtm-mcp"
    return root / f"token-{key}.json"


def private_token_directory(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise AuthError("Token directory must be a real directory owned by the current user.")
    path.parent.chmod(0o700)


def read_token(path: Path) -> dict:
    private_token_directory(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise AuthError("Token cache must be a private, regular file owned by the current user.")
        os.fchmod(source.fileno(), 0o600)
        return json.load(source)


def save_token(path: Path, creds: Credentials) -> None:
    private_token_directory(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".token-")
    try:
        with os.fdopen(fd, "w") as output:
            output.write(creds.to_json())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class OAuthCallback(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(2)
        super().setup()

    def log_message(self, *_args):
        # Callback URLs hold authorization codes and must not be logged.
        pass

    def do_GET(self):
        attempt = self.server.attempt
        if (self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"
                or not self.path.startswith(f"{_CALLBACK_PATH}?")):
            self.respond(404, "Not found.")
            return
        if time.monotonic() >= attempt.deadline:
            self.respond(410, "Login expired. Return to flin GTM and try again.")
            return
        query = urlsplit(self.path).query
        values = parse_qs(query, max_num_fields=30) if query.count("&") < 30 else {}
        state = values.get("state", [""])
        if (len(state) != 1 or not state[0].isascii()
                or not hmac.compare_digest(state[0], attempt.state)):
            self.respond(400, "Invalid login attempt.")
            return
        if values.get("error"):
            attempt.account_denied = True
            self.respond(400, "Google sign-in was not completed. Return to flin GTM.")
            return
        codes = values.get("code", [])
        if len(codes) != 1:
            self.respond(400, "Missing authorization code.")
            return
        # The OAuth library also validates the state before exchanging the code.
        # Present HTTPS only to its parser; the actual redirect stays on HTTP loopback.
        attempt.response = f"https://127.0.0.1:{self.server.server_port}{self.path}"
        self.respond(200, "Google response received. Return to flin GTM and check login status.")

    def respond(self, status, message):
        body = message.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class CallbackServer(HTTPServer):
    def server_bind(self):
        # HTTPServer resolves the local hostname even when binding a literal IP.
        # This is a fixed IPv4 loopback listener, so no DNS lookup is needed.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, _request, _address):
        # Never emit callback exceptions or HTTP request details.
        pass


class LoginAttempt:
    def __init__(self, data):
        self.data = data
        self.id = secrets.token_hex(16)
        self.phase = "pending"
        self.response = None
        self.account_denied = False
        self.done = threading.Event()
        self.deadline = time.monotonic() + _LOGIN_TIMEOUT
        self.flow = DesktopFlow.from_client_config(
            data, scopes=SCOPES, autogenerate_code_verifier=True,
        )
        self.server = CallbackServer(("127.0.0.1", 0), OAuthCallback)
        try:
            self.server.attempt = self
            self.flow.redirect_uri = f"http://127.0.0.1:{self.server.server_port}{_CALLBACK_PATH}"
            self.url, self.state = self.flow.authorization_url(
                access_type="offline", prompt="consent select_account",
                include_granted_scopes="false",
            )
        except Exception:
            self.server.server_close()
            raise

    def run(self):
        phase = "failed"
        try:
            with self.server as server:
                while not self.response and not self.account_denied:
                    remaining = self.deadline - time.monotonic()
                    if remaining <= 0:
                        phase = "expired"
                        break
                    server.timeout = min(remaining, 1)
                    server.handle_request()
            if self.response:
                self.flow.fetch_token(authorization_response=self.response)
                creds = self.flow.credentials
                if not creds or not creds.has_scopes(SCOPES):
                    raise AuthError("Read-only Google access was not granted.")
                if set(creds.granted_scopes or creds.scopes or []) != set(SCOPES):
                    raise AuthError("Unexpected OAuth scopes. Reconnect read-only.")
                with _LOCK:
                    save_token(token_file(self.data), creds)
                phase = "complete"
        except Exception:  # noqa: BLE001 -- never expose credential-bearing exceptions
            phase = "failed"
        finally:
            with _LOCK:
                self.phase = phase
                self.response = None
                self.flow = None
                self.data = None
                self.url = None
                self.state = None
                self.done.set()


def _start_login():
    global _ATTEMPT
    with _LOCK:
        data = config()
        if data.get("type") == "service_account":
            credentials()  # Validate before reporting success.
            return None
        if _ATTEMPT and _ATTEMPT.phase == "pending":
            raise AuthError("A Google login is already in progress. Wait for the current attempt to finish or expire.")
        try:
            attempt = LoginAttempt(data)
            worker = threading.Thread(target=attempt.run, daemon=True)
            try:
                worker.start()
            except RuntimeError:
                attempt.server.server_close()
                raise
            _ATTEMPT = attempt
            return attempt
        except Exception:  # noqa: BLE001 -- credential-bearing exception boundary
            raise AuthError("Could not start Google login. Retry with the configured Desktop client.") from None


def begin_login() -> dict:
    """Return the account-selection link immediately; never launch a browser."""
    with _LOCK:
        attempt = _start_login()
        if attempt is None:
            return {"authenticated": True, "method": "service_account", "scope": SCOPE}
        return {
            "authenticated": False,
            "login_id": attempt.id,
            "login_status": "pending",
            "authorization_url": attempt.url,
            "expires_in_seconds": _LOGIN_TIMEOUT,
            "next_step": "Open this link on the same computer and choose the Google account "
                         "with GTM access. After consent, call google_login_status with this login_id.",
        }


def login_status(login_id: str) -> dict:
    """Inspect this process's last attempt without reading or refreshing stored tokens."""
    with _LOCK:
        phase = _ATTEMPT.phase if _ATTEMPT and _ATTEMPT.id == login_id else "unknown"
        return {"login_status": phase, "authenticated": phase == "complete"}


def login(*, show_url) -> dict:
    """CLI: emit the link before waiting for consent, without opening a browser."""
    with _LOCK:
        attempt = _start_login()
        if attempt is None:
            return {"authenticated": True, "method": "service_account", "scope": SCOPE}
        url = attempt.url
    show_url(url)
    attempt.done.wait()
    if attempt.phase != "complete":
        raise AuthError("Google login failed or timed out. Retry login and complete browser consent.")
    return _AUTH_RESULT.copy()


def credentials():
    with _LOCK:
        data = config()
        if data.get("type") == "service_account":
            try:
                return service_account.Credentials.from_service_account_info(data, scopes=SCOPES)
            except Exception:  # noqa: BLE001 -- auth boundary must never expose credential-bearing exceptions
                raise AuthError("Invalid service account credentials.") from None
        path = token_file(data)
        try:
            stored = read_token(path)
            if set(stored.get("scopes", [])) != set(SCOPES):
                raise AuthError("Stored scopes are not read-only. Run login again.")
            if stored.get("client_id") != data["installed"]["client_id"]:
                raise AuthError("OAuth client mismatch. Run login again.")
            # Never trust token endpoint or client secret from the token cache.
            stored.update(
                token_uri=TOKEN_URI,
                client_secret=data["installed"].get("client_secret"),
                universe_domain="googleapis.com",
            )
            creds = Credentials.from_authorized_user_info(stored, scopes=SCOPES)
            if not creds.valid:
                if not creds.refresh_token:
                    raise AuthError("Google login required. Run flin-gtm-mcp login.")
                request = GoogleTokenRequest()
                try:
                    creds.refresh(request)
                finally:
                    request.session.close()
                if set(creds.granted_scopes or creds.scopes or []) != set(SCOPES):
                    raise AuthError("Unexpected OAuth scopes. Revoke this app and reconnect read-only.")
                save_token(path, creds)
            return creds
        except AuthError:
            raise
        except Exception:  # noqa: BLE001 -- auth boundary must never expose credential-bearing exceptions
            raise AuthError(
                "Google login missing or expired. Run flin-gtm-mcp login again."
            ) from None


def status() -> dict:
    try:
        credentials()
        return {"authenticated": True, "scope": SCOPE}
    except AuthError as exc:
        return {"authenticated": False, "message": str(exc), "scope": SCOPE}


def connection_status() -> dict:
    """Local inspection only: no token refresh, browser, API call or filesystem writes."""
    from . import __version__

    result = {
        "server_version": __version__,
        "configuration_status": "incomplete",
        "auth_status": "unauthenticated",
        "live_access": "not_checked",
        "next_step": "Enter both OAuth client ID and client secret in the extension settings; "
                     "for legacy configuration, check the credentials JSON file.",
    }
    try:
        data = config()
        if data.get("type") == "service_account":
            # Parse the key locally; constructing credentials does not obtain an access token.
            service_account.Credentials.from_service_account_info(data, scopes=SCOPES)
            result.update(configuration_status="configured", auth_status="unknown",
                          next_step="Call gtm_list_accounts to check live Google access.")
            return result
    except Exception:  # noqa: BLE001 -- never expose credential-bearing parser errors
        return result
    result["configuration_status"] = "configured"
    try:
        # Merely inspect presence: read_token/credentials would chmod, create dirs or refresh.
        token_file(data).lstat()
    except FileNotFoundError:
        result["next_step"] = "Request gtm_authenticate, open the returned link on this computer, then " \
                              "call gtm_list_accounts to check live access."
        return result
    except OSError:
        result.update(auth_status="unknown",
                      next_step="Check local token cache access, then request gtm_authenticate.")
        return result
    result.update(auth_status="unknown",
                  next_step="Local login data is present but unverified. Call gtm_list_accounts "
                            "to check live access; reconnect with gtm_authenticate if required.")
    return result
