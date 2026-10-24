"""
dashboard/server.py — JARVIS Local HTTP Dashboard

Plain HTTP on port 8000 (no SSL warnings, no firewall issues).
Security at the application layer: AES-256-CBC with session-key-derived key.
CryptoJS is auto-downloaded once and served locally — no CDN needed after that.

Install deps:  pip install fastapi "uvicorn[standard]" cryptography
"""

import asyncio
import base64
import hashlib
import re
import secrets
import socket
import string
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from core import payload_guard
from core.payload_guard import sanitize_client_error
from core.logger import get_logger

_log = get_logger("dashboard")

_DEPS_OK = False
try:
    from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
    from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
    import uvicorn
    _DEPS_OK = True
except ImportError:
    pass

# python-multipart is required for file uploads — optional dependency
_UPLOAD_OK = False
try:
    from fastapi import UploadFile, File as FastAPIFile
    _UPLOAD_OK = True
except Exception:
    pass

BASE_DIR    = Path(__file__).resolve().parent.parent
STATIC_DIR  = Path(__file__).parent / "static"
PORT        = 8000
MAX_UPLOAD_MB = 500

_SESSION_TOKEN_TTL  = 12 * 3600       # 12 hours
_DEVICE_TOKEN_TTL   = 30 * 86400      # 30 days
_MAX_LOGIN_FAILURES = 5
_LOGIN_WINDOW_SECS  = 60.0
_LOGIN_BLOCK_SECS   = 300.0
_TICKET_TTL         = 30.0            # 30 seconds (monotonic)
_ALLOWED_TICKET_SCOPES = {"ws", "phone-audio", "download"}


def _bind_host() -> str:
    """Return '0.0.0.0' if LAN access is explicitly enabled, else '127.0.0.1'."""
    try:
        from memory.config_manager import get_dashboard_lan_enabled
        return "0.0.0.0" if get_dashboard_lan_enabled() else "127.0.0.1"
    except Exception:
        return "127.0.0.1"



def _make_uploads_dir() -> Path:
    """Return (and create) the cross-platform uploads folder."""
    for candidate in [
        Path.home() / "Downloads" / "JARVIS Uploads",
        Path.home() / "Documents" / "JARVIS Uploads",
        BASE_DIR / "uploads",
    ]:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
        except Exception:
            pass
    return BASE_DIR / "uploads"


UPLOADS_DIR = _make_uploads_dir()

def _get_gemini_key() -> str | None:
    try:
        import json as _json
        with open(BASE_DIR / "config" / "api_keys.json", "r", encoding="utf-8") as f:
            return _json.load(f).get("gemini_api_key")
    except Exception:
        return None

_KEY_CHARS = [c for c in (string.ascii_uppercase + string.digits)
              if c not in ('O', 'I', 'L', '0', '1')]

# ── AES-256-CBC ───────────────────────────────────────────────────────────────
_AES_SALT = b'JARVIS-DASHBOARD-v1'


def _derive_key(session_key: str) -> bytes:
    """SHA-256(sessionKey‖salt) → 32-byte AES-256 key (microseconds, no PBKDF2 needed)."""
    return hashlib.sha256(session_key.encode('utf-8') + _AES_SALT).digest()


def _decrypt_cbc(aes_key: bytes, enc_b64: str) -> str:
    """Decrypt base64(IV[16] ‖ ciphertext) with AES-256-CBC + PKCS7."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives import padding as sym_pad
    raw      = base64.b64decode(enc_b64)
    iv, ct   = raw[:16], raw[16:]
    dec      = Cipher(algorithms.AES(aes_key), modes.CBC(iv)).decryptor()
    padded   = dec.update(ct) + dec.finalize()
    unpadder = sym_pad.PKCS7(128).unpadder()
    return (unpadder.update(padded) + unpadder.finalize()).decode('utf-8')


# ── CryptoJS (auto-download once, served locally) ─────────────────────────────
_CRYPTOJS_CDN  = ("https://cdnjs.cloudflare.com/ajax/libs/"
                  "crypto-js/4.2.0/crypto-js.min.js")
_CRYPTOJS_FILE = STATIC_DIR / "crypto-js.min.js"


def _ensure_network_access(port: int) -> None:
    """Cross-platform, best-effort: open port in the OS firewall for LAN access.

    Only invoked when dashboard_lan_enabled is True (opt-in).
    Without the flag, this function never executes netsh or ShellExecuteW.
    """
    if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
        return

    try:
        from memory.config_manager import get_dashboard_lan_enabled
        if not get_dashboard_lan_enabled():
            return
    except Exception:
        return

    import sys, subprocess

    # ── Windows ──────────────────────────────────────────────────────────────
    if sys.platform == "win32":
        import ctypes, time

        port_rule = f"JARVIS Dashboard Port {port}"

        def _netsh_rule_exists(name: str) -> bool:
            try:
                r = subprocess.run(
                    ["netsh", "advfirewall", "firewall", "show", "rule", f"name={name}"],
                    capture_output=True, text=True, timeout=5, shell=False,
                )
                return r.returncode == 0 and "No rules match" not in r.stdout
            except Exception:
                return False

        if _netsh_rule_exists(port_rule):
            return  # already fully configured

        # Try running netsh directly via argument list (shell=False, succeeds when already admin)
        add_rule_args = [
            "netsh", "advfirewall", "firewall", "add", "rule",
            f"name={port_rule}", "protocol=TCP", "dir=in",
            f"localport={port}", "action=allow", "remoteip=LocalSubnet"
        ]
        try:
            r = subprocess.run(
                add_rule_args, capture_output=True, timeout=8, shell=False
            )
            if r.returncode == 0:
                print(f"[Dashboard] Firewall configured for port {port} (LocalSubnet).")
                return
        except Exception:
            pass

        # ShellExecuteW: native UAC elevation directly with netsh (no .bat file)
        print("[Dashboard] One-time network setup required.")
        print("[Dashboard] >>> A Windows security dialog will appear — click 'Yes' <<<")
        try:
            params = (
                f'advfirewall firewall add rule name="{port_rule}" '
                f'protocol=TCP dir=in localport={port} action=allow remoteip=LocalSubnet'
            )
            ret = ctypes.windll.shell32.ShellExecuteW(
                None,       # hwnd  (no parent window)
                "runas",    # verb  (request elevation)
                "netsh",    # file  (native netsh binary)
                params,     # params
                None,       # working dir
                0,          # SW_HIDE
            )
            if int(ret) > 32:
                time.sleep(2)
                print(f"[Dashboard] Network setup complete — port {port} is open for LocalSubnet.")
                print("[Dashboard] Refresh your phone browser to connect.")
            else:
                print("[Dashboard] Setup was not allowed.")
                print("[Dashboard] Phone connections may fail until JARVIS is run as Administrator.")
        except Exception as e:
            print(f"[Dashboard] Firewall setup error: {e}")
        return

    # ── macOS ─────────────────────────────────────────────────────────────────
    if sys.platform == "darwin":
        fw_ctl = "/usr/libexec/ApplicationFirewall/socketfilterfw"
        try:
            r = subprocess.run(
                [fw_ctl, "--getglobalstate"], capture_output=True, text=True, timeout=5,
            )
            if "disabled" in r.stdout.lower():
                return  # firewall off — nothing to do

            py = sys.executable
            listed = subprocess.run(
                [fw_ctl, "--listapps"], capture_output=True, text=True, timeout=5,
            )
            if py in listed.stdout:
                return  # already allowed

            print("[Dashboard] One-time network setup — enter your password in the macOS dialog.")
            subprocess.run(
                ["osascript", "-e",
                 f'do shell script "{fw_ctl} --add {py} && {fw_ctl} --unblockapp {py}"'
                 f' with administrator privileges'],
                timeout=60,
            )
        except Exception:
            pass  # macOS firewall is off by default — silent failure is fine
        return

    # ── Linux ─────────────────────────────────────────────────────────────────
    def _privileged(cmd: list[str]) -> bool:
        for prefix in (["pkexec"], ["sudo", "-n"]):
            try:
                r = subprocess.run(prefix + cmd, capture_output=True, timeout=30)
                if r.returncode == 0:
                    return True
            except Exception:
                pass
        return False

    try:  # ufw
        r = subprocess.run(["ufw", "status"], capture_output=True, text=True, timeout=5)
        if "active" in r.stdout.lower():
            if _privileged(["ufw", "allow", f"{port}/tcp"]):
                print(f"[Dashboard] ufw: port {port} allowed.")
            else:
                print(f"[Dashboard] Run manually:  sudo ufw allow {port}/tcp")
            return
    except FileNotFoundError:
        pass

    try:  # firewalld
        r = subprocess.run(
            ["firewall-cmd", "--state"], capture_output=True, text=True, timeout=5,
        )
        if "running" in r.stdout.lower():
            ok = (_privileged(["firewall-cmd", "--add-port", f"{port}/tcp", "--permanent"])
                  and _privileged(["firewall-cmd", "--reload"]))
            if ok:
                print(f"[Dashboard] firewalld: port {port} allowed.")
            else:
                print(f"[Dashboard] Run manually:  sudo firewall-cmd --add-port={port}/tcp --permanent && sudo firewall-cmd --reload")
            return
    except FileNotFoundError:
        pass

    try:  # iptables (not persistent but works until reboot)
        r = subprocess.run(["iptables", "-L", "INPUT", "-n"], capture_output=True, timeout=5)
        if r.returncode == 0:
            if _privileged(["iptables", "-A", "INPUT", "-p", "tcp", "--dport", str(port), "-j", "ACCEPT"]):
                print(f"[Dashboard] iptables: port {port} opened.")
            else:
                print(f"[Dashboard] Run manually:  sudo iptables -A INPUT -p tcp --dport {port} -j ACCEPT")
    except FileNotFoundError:
        pass  # no iptables means firewall is probably off — nothing to do


def _ensure_crypto_js() -> None:
    if _CRYPTOJS_FILE.exists():
        return
    try:
        import urllib.request
        print("[Dashboard] Downloading CryptoJS (one-time setup)…")
        urllib.request.urlretrieve(_CRYPTOJS_CDN, str(_CRYPTOJS_FILE))
        print("[Dashboard] CryptoJS cached — will serve locally from now on.")
    except Exception as e:
        print(f"[Dashboard] CryptoJS download failed: {e}")
        print("[Dashboard] Encryption will fall back to CDN load on client.")


_ensure_crypto_js()


# ── helpers ───────────────────────────────────────────────────────────────────

def _local_ip() -> str:
    """Return the best LAN-facing IPv4 address, no internet required."""
    # Method 1: route trick (fast, works when internet is available)
    for probe in ("8.8.8.8", "1.1.1.1", "192.168.1.1"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.5)
            s.connect((probe, 80))
            ip = s.getsockname()[0]
            s.close()
            if not ip.startswith("127."):
                return ip
        except Exception:
            pass

    # Method 2: hostname resolution (works offline on most systems)
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if not ip.startswith("127."):
            return ip
    except Exception:
        pass

    # Method 3: enumerate all interfaces (fully offline, no external deps)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except Exception:
        pass

    return "127.0.0.1"


def _ensure_certs() -> bool:
    """
    Make sure config/certs holds a TLS key pair, generating a self-signed one the
    first time the dashboard runs.

    The pair is deliberately NOT shipped in the repository. A private key that
    every user downloads is the same as having no private key at all: anyone can
    present a certificate that matches it. Generating locally gives each install
    its own key, costs about a second, and happens exactly once.

    Returns True when a usable pair exists afterwards; False leaves the caller on
    plain HTTP, which still works — the QR code simply encodes http:// instead.
    """
    certs = BASE_DIR / "config" / "certs"
    key_p = certs / "jarvis.key"
    crt_p = certs / "jarvis.crt"
    if key_p.exists() and crt_p.exists():
        return True

    try:
        import datetime
        import ipaddress
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        print("[Dashboard] cryptography not installed — serving over plain HTTP.")
        print("[Dashboard] For HTTPS run:  pip install cryptography")
        return False

    try:
        certs.mkdir(parents=True, exist_ok=True)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

        who = x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME, "JARVIS Dashboard"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "JARVIS"),
        ])

        # The SAN has to cover every address the phone might use: the LAN IP the
        # QR code encodes, plus localhost when testing on the machine itself.
        alt = [x509.DNSName("localhost"),
               x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]
        try:
            lan = _local_ip()
            if not lan.startswith("127."):
                alt.append(x509.IPAddress(ipaddress.IPv4Address(lan)))
        except Exception:
            pass          # no LAN address resolvable — localhost entries still work

        # Timezone-aware UTC: datetime.utcnow() is deprecated from Python 3.12 on,
        # and the builder normalises aware values to UTC itself.
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(who)
            .issuer_name(who)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256())
        )

        key_p.write_bytes(key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        ))
        crt_p.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

        try:
            import os as _os
            _os.chmod(key_p, 0o600)   # best effort — largely a no-op on Windows
        except Exception:
            pass

        print(f"[Dashboard] Generated a self-signed certificate for this machine: {certs}")
        return True
    except Exception as e:
        print(f"[Dashboard] Certificate generation failed ({e}) — serving over plain HTTP.")
        return False


def _read(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


# ── DashboardServer ───────────────────────────────────────────────────────────

class DashboardServer:

    def __init__(self):
        self._ip                          = _local_ip()
        self._tokens: dict[str, float]    = {}   # auth_token → expires_at
        self._token_keys: dict[str, str]  = {}   # auth_token → session_key
        self._aes_cache:  dict[str, bytes]= {}   # session_key → AES bytes
        self._clients: set[WebSocket]     = set()
        self._history: list[dict]         = []
        self._command_queue               = asyncio.Queue()
        self._wake_callback               = None
        self._connect_callback            = None
        self._pending_keys: dict[str, float] = {}
        self._device_sessions: dict[str, dict] = {}  # device_token → {"session_key": key, "expires_at": float}
        self._login_failures: dict[str, list[float]] = {}  # ip → list[failure_timestamp]
        self._blocked_ips: dict[str, float] = {}           # ip → blocked_until
        self._phone_audio_queue: asyncio.Queue    = asyncio.Queue(maxsize=25)
        self._phone_audio_clients: set[WebSocket] = set()
        self._uploads_dir                 = UPLOADS_DIR
        self._tickets: dict[str, dict]    = {}   # ticket_id -> {"token": auth_token, "scope": scope, "target": target, "expires_at": float}
        self._ticket_lock                 = threading.Lock()
        self._login_html                  = _read("login.html")
        self._app_html                    = _read("app.html")
        self.app                          = self._build_app()

    # ── rate-limiting & token management ──────────────────────────────────

    def _get_client_ip(self, req: Request) -> str:
        if req.client and req.client.host:
            return req.client.host
        forwarded = req.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return "127.0.0.1"

    def _is_ip_blocked(self, ip: str) -> bool:
        now = time.time()
        self._blocked_ips = {k: v for k, v in self._blocked_ips.items() if v > now}
        return ip in self._blocked_ips

    def _record_login_failure(self, ip: str) -> None:
        now = time.time()
        cutoff = now - _LOGIN_WINDOW_SECS
        history = [t for t in self._login_failures.get(ip, []) if t > cutoff]
        history.append(now)
        if len(history) >= _MAX_LOGIN_FAILURES:
            self._blocked_ips[ip] = now + _LOGIN_BLOCK_SECS
            self._login_failures.pop(ip, None)
        else:
            self._login_failures[ip] = history

    def _clear_login_failures(self, ip: str) -> None:
        self._login_failures.pop(ip, None)

    def _prune_expired(self) -> None:
        now = time.time()
        expired_tokens = [tok for tok, exp in self._tokens.items() if exp <= now]
        for tok in expired_tokens:
            self._tokens.pop(tok, None)
            self._token_keys.pop(tok, None)
        expired_devs = [
            dt for dt, sess in self._device_sessions.items()
            if sess.get("expires_at", 0) <= now
        ]
        for dt in expired_devs:
            self._device_sessions.pop(dt, None)

    def _is_token_valid(self, tok: str) -> bool:
        if not tok:
            return False
        now = time.time()
        exp = self._tokens.get(tok)
        if exp is None:
            return False
        if exp <= now:
            self._tokens.pop(tok, None)
            self._token_keys.pop(tok, None)
            return False
        return True

    def _add_token(self, tok: str, session_key: str, ttl: float = _SESSION_TOKEN_TTL) -> None:
        self._tokens[tok] = time.time() + ttl
        self._token_keys[tok] = session_key
        self._aes_key(session_key)
        self._prune_expired()

    def _add_device_session(self, dev_tok: str, session_key: str, ttl: float = _DEVICE_TOKEN_TTL) -> None:
        self._device_sessions[dev_tok] = {
            "session_key": session_key,
            "expires_at": time.time() + ttl,
        }
        self._prune_expired()

    def _get_device_session(self, dev_tok: str) -> dict | None:
        if not dev_tok:
            return None
        now = time.time()
        sess = self._device_sessions.get(dev_tok)
        if not sess:
            return None
        if sess.get("expires_at", 0) <= now:
            self._device_sessions.pop(dev_tok, None)
            return None
        return sess

    def _is_origin_allowed(self, origin: str | None) -> bool:
        """Validate WebSocket Origin header against configured trusted origins.

        Non-browser clients that omit the Origin header are permitted, provided
        they supply a valid authentication token. Browser clients with an Origin
        header must match one of the server's legitimate local or LAN origins.
        """
        if not origin:
            # Non-browser clients (native mobile apps, CLI, automated tests)
            # do not send an Origin header. Authentication is enforced via token.
            return True

        clean = origin.strip().rstrip("/")
        if "@" in clean:
            return False

        try:
            parsed = urlsplit(clean)
            if parsed.scheme not in ("http", "https"):
                return False

            # RFC 6454: Serialized origins never contain userinfo, path, query, or fragment
            if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
                return False

            hostname = (parsed.hostname or "").lower()
            if not hostname:
                return False

            # Port parsing is lazy in urlsplit and raises ValueError on malformed ports (e.g. 8000:8000)
            port = parsed.port
        except Exception:
            return False

        allowed_hosts = {"localhost", "127.0.0.1", "::1", "[::1]"}
        if _bind_host() == "0.0.0.0":
            if self._ip:
                allowed_hosts.add(self._ip.lower())
            cur_lan = _local_ip()
            if cur_lan:
                allowed_hosts.add(cur_lan.lower())

        if hostname not in allowed_hosts:
            return False

        allowed_ports = {PORT, PORT + 1}
        if port not in allowed_ports:
            return False

        return True

    def _create_ticket(
        self, auth_token: str, scope: str, target: str | None = None, ttl: float = _TICKET_TTL
    ) -> str:
        ticket = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self._ticket_lock:
            # Clean expired tickets in-place without replacing dictionary reference
            expired = [k for k, v in self._tickets.items() if v.get("expires_at", 0) <= now]
            for k in expired:
                self._tickets.pop(k, None)

            self._tickets[ticket] = {
                "token": auth_token,
                "scope": scope,
                "target": target,
                "expires_at": now + ttl,
            }
        return ticket

    def _consume_ticket(
        self, ticket: str, expected_scope: str, expected_target: str | None = None
    ) -> str | None:
        """Atomically validate and consume a one-time ticket.

        Returns the associated auth_token if valid and active, or None if rejected.
        Enforces:
        - Single-use atomic extraction.
        - Monotonic expiration (30s TTL).
        - Strict scope match.
        - Strict target resource match (for downloads).
        - Validity of the underlying session token (fails if session revoked/expired).
        """
        if not ticket:
            return None

        now = time.monotonic()
        with self._ticket_lock:
            # Atomic pop: retrieved and deleted in a single step (guarantees single-use)
            t_data = self._tickets.pop(ticket, None)
            if not t_data:
                return None

            # Clean other expired entries in-place while holding lock
            expired = [k for k, v in self._tickets.items() if v.get("expires_at", 0) <= now]
            for k in expired:
                self._tickets.pop(k, None)

        # Check expiration
        if t_data.get("expires_at", 0) <= now:
            return None

        # Check scope match
        if t_data.get("scope") != expected_scope:
            return None

        # Check target resource match for download scope
        if expected_scope == "download":
            if t_data.get("target") != expected_target:
                return None

        # Check associated session validity
        auth_tok = t_data.get("token")
        if not auth_tok or not self._is_token_valid(auth_tok):
            return None

        return auth_tok

    # ── one-time key management ───────────────────────────────────────────

    def new_key(self, expiry_secs: int = 600) -> str:
        now = time.time()
        self._pending_keys = {k: v for k, v in self._pending_keys.items() if v > now}
        key = ''.join(secrets.choice(_KEY_CHARS) for _ in range(6))
        self._pending_keys[key] = now + expiry_secs
        return key

    @staticmethod
    def _ssl_enabled() -> bool:
        certs = BASE_DIR / "config" / "certs"
        return (certs / "jarvis.key").exists() and (certs / "jarvis.crt").exists()

    def get_url(self) -> str:
        proto = "https" if self._ssl_enabled() else "http"
        host = self._ip if _bind_host() == "0.0.0.0" else "127.0.0.1"
        return f"{proto}://{host}:{PORT}"

    def get_manual_url(self) -> str:
        """URL for manual browser entry. When HTTPS active, points to alias port (also HTTPS)."""
        host = self._ip if _bind_host() == "0.0.0.0" else "127.0.0.1"
        if self._ssl_enabled():
            return f"{host}:{PORT + 1}"
        return f"{host}:{PORT}"

    def _aes_key(self, session_key: str) -> bytes:
        if session_key not in self._aes_cache:
            self._aes_cache[session_key] = _derive_key(session_key)
        return self._aes_cache[session_key]

    def _decrypt(self, token: str, enc_b64: str) -> str | None:
        sk = self._token_keys.get(token)
        if not sk:
            return None
        try:
            return _decrypt_cbc(self._aes_key(sk), enc_b64)
        except Exception:
            return None

    # ── callbacks ────────────────────────────────────────────────────────

    def set_wake_callback(self, fn) -> None:
        self._wake_callback = fn

    def set_connect_callback(self, fn) -> None:
        self._connect_callback = fn

    # ── broadcast ────────────────────────────────────────────────────────

    async def broadcast(self, msg: dict) -> None:
        self._history.append(msg)
        if len(self._history) > 300:
            self._history = self._history[-300:]
        dead: set[WebSocket] = set()
        for ws in list(self._clients):
            try:
                await ws.send_json(msg)
            except Exception:
                dead.add(ws)
        self._clients -= dead

    # ── FastAPI app ───────────────────────────────────────────────────────

    def _build_app(self) -> "FastAPI":
        app = FastAPI(docs_url=None, redoc_url=None)

        def _auth(req: Request) -> bool:
            tok = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
            return self._is_token_valid(tok)

        # serve CryptoJS from local cache, fallback to CDN redirect
        @app.get("/manifest.json")
        async def manifest():
            mf = STATIC_DIR / "manifest.json"
            if mf.exists():
                return FileResponse(
                    str(mf),
                    media_type="application/manifest+json",
                    headers={"Cache-Control": "public, max-age=3600"},
                )
            return JSONResponse({"error": "manifest not found"}, status_code=404)

        @app.get("/sw.js")
        async def service_worker():
            sw = STATIC_DIR / "sw.js"
            if sw.exists():
                return FileResponse(
                    str(sw),
                    media_type="application/javascript",
                    headers={
                        "Service-Worker-Allowed": "/",
                        "Cache-Control": "no-cache, no-store, must-revalidate",
                    },
                )
            return JSONResponse({"error": "service worker not found"}, status_code=404)

        @app.get("/static/crypto.js")
        async def serve_crypto():
            if _CRYPTOJS_FILE.exists():
                return FileResponse(str(_CRYPTOJS_FILE),
                                    media_type="application/javascript",
                                    headers={"Cache-Control": "public, max-age=86400"})
            from fastapi.responses import RedirectResponse
            return RedirectResponse(_CRYPTOJS_CDN)

        @app.get("/static/{file_name}")
        async def serve_static_asset(file_name: str):
            safe = Path(file_name).name
            target = (STATIC_DIR / safe).resolve()
            if not target.is_relative_to(STATIC_DIR.resolve()) or not target.exists():
                return JSONResponse({"error": "Not found"}, status_code=404)
            mt = "application/octet-stream"
            if safe.endswith(".png"):
                mt = "image/png"
            elif safe.endswith(".ico"):
                mt = "image/x-icon"
            elif safe.endswith(".js"):
                mt = "application/javascript"
            elif safe.endswith(".json"):
                mt = "application/json"
            return FileResponse(str(target), media_type=mt, headers={"Cache-Control": "public, max-age=86400"})

        @app.get("/login", response_class=HTMLResponse)
        async def login_page():
            return HTMLResponse(self._login_html)

        @app.get("/", response_class=HTMLResponse)
        async def index():
            # Auth is handled client-side via sessionStorage bearer token.
            # Server-side header auth can't work here because browser navigations
            # don't send custom headers (location.href doesn't carry Authorization).
            host = self._ip if _bind_host() == "0.0.0.0" else "127.0.0.1"
            html = (self._app_html
                    .replace("__IP__", host)
                    .replace("__PORT__", str(PORT)))
            return HTMLResponse(html)

        @app.post("/login")
        async def login(req: Request):
            ip = self._get_client_ip(req)
            if self._is_ip_blocked(ip):
                return JSONResponse(
                    {"ok": False, "error": "Too many failed attempts. Try again later."},
                    status_code=429,
                )
            raw_body = await req.body()
            schema = {
                "pin": {"type": str, "required": True, "max_chars": 64, "min_chars": 1}
            }
            ok, body, err_msg, status = payload_guard.validate_json_payload(
                raw_body, schema=schema, max_bytes=4096, allow_extra=False
            )
            if not ok or body is None:
                _log.warning(f"Rejected invalid /login payload from {ip}: {err_msg}")
                return JSONResponse(
                    {"ok": False, "error": sanitize_client_error(err_msg)},
                    status_code=status,
                )
            entered = str(body.get("pin", "")).strip().upper()
            now     = time.time()
            if entered in self._pending_keys and self._pending_keys[entered] > now:
                del self._pending_keys[entered]          # one-time use
                self._clear_login_failures(ip)
                tok = secrets.token_urlsafe(32)
                self._add_token(tok, entered)
                if self._connect_callback:
                    self._connect_callback()
                asyncio.create_task(self.broadcast(
                    {"type": "sys", "text": "Remote connection established."}
                ))
                # Bearer token in response body — no cookies needed (works on any browser/HTTP)
                return JSONResponse({"ok": True, "token": tok})
            self._record_login_failure(ip)
            return JSONResponse({"ok": False, "error": "Invalid or expired key"},
                                status_code=401)

        @app.get("/auto-login")
        async def auto_login(req: Request, key: str = ""):
            """QR code target — validates one-time key, creates session, redirects phone."""
            ip = self._get_client_ip(req)
            if self._is_ip_blocked(ip):
                return HTMLResponse("""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><title>Too Many Attempts</title>
<style>
  body{background:#07090f;color:#f87171;font-family:sans-serif;
       display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center}
  h2{color:#f87171;margin-bottom:12px}p{color:#5e6a7e;font-size:14px}
</style></head>
<body><div><h2>Too Many Attempts</h2>
<p>Too many failed login attempts. Please wait 5 minutes before trying again.</p>
</div></body></html>""", status_code=429)

            now = time.time()
            if not key or key not in self._pending_keys or self._pending_keys[key] <= now:
                self._record_login_failure(ip)
                return HTMLResponse("""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width">
<style>
  body{background:#07090f;color:#dde3ed;font-family:sans-serif;
       display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center}
  h2{color:#f87171;margin-bottom:12px}p{color:#5e6a7e;font-size:14px}
</style></head>
<body><div><h2>Link Expired</h2>
<p>Press <strong style="color:#dde3ed">Remote Control</strong> in JARVIS to get a new QR code.</p>
</div></body></html>""", status_code=401)

            del self._pending_keys[key]
            self._clear_login_failures(ip)
            tok     = secrets.token_urlsafe(32)
            dev_tok = secrets.token_urlsafe(32)
            self._add_token(tok, key)
            self._add_device_session(dev_tok, key)

            if self._connect_callback:
                self._connect_callback()
            asyncio.create_task(self.broadcast(
                {"type": "sys", "text": "Remote connection established via QR code."}
            ))

            return HTMLResponse(f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width">
<style>
  body{{background:#07090f;color:#dde3ed;font-family:sans-serif;
       display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center}}
  p{{color:#5e6a7e;font-size:14px}}
</style></head>
<body>
<script>
  const _exp = Date.now() + 7 * 86400000;
  localStorage.setItem('jarvis_token','{tok}');
  localStorage.setItem('jarvis_key','{key}');
  localStorage.setItem('jarvis_token_exp', _exp.toString());
  localStorage.setItem('jarvis_device_token','{dev_tok}');
  sessionStorage.setItem('jarvis_token','{tok}');
  sessionStorage.setItem('jarvis_key','{key}');
  setTimeout(function(){{location.replace('/')}},400);
</script>
<p>Connecting to JARVIS…</p>
</body></html>""")

        @app.post("/api/device-login")
        async def device_login_ep(req: Request):
            """Return a fresh auth token for a previously paired device token."""
            raw_body = await req.body()
            schema = {
                "device_token": {"type": str, "required": True, "max_chars": 128, "min_chars": 1}
            }
            ok, body, err_msg, status = payload_guard.validate_json_payload(
                raw_body, schema=schema, max_bytes=4096, allow_extra=False
            )
            if not ok or body is None:
                return JSONResponse({"ok": False, "error": sanitize_client_error(err_msg)}, status_code=status)
            dev_tok = (body.get("device_token") or "").strip()
            sess = self._get_device_session(dev_tok)
            if not sess:
                return JSONResponse({"ok": False}, status_code=401)
            session_key = sess["session_key"]
            tok = secrets.token_urlsafe(32)
            self._add_token(tok, session_key)
            if self._connect_callback:
                self._connect_callback()
            asyncio.create_task(self.broadcast(
                {"type": "sys", "text": "Known device reconnected automatically."}
            ))
            return JSONResponse({"ok": True, "token": tok, "key": session_key})

        @app.post("/api/ticket")
        async def create_ticket_ep(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)

            raw_body = await req.body()
            schema = {
                "scope": {"type": str, "required": True, "max_chars": 32, "min_chars": 1},
                "target": {"type": str, "required": False, "max_chars": 255},
            }
            ok, body, err_msg, status = payload_guard.validate_json_payload(
                raw_body, schema=schema, max_bytes=4096, allow_extra=False
            )
            if not ok or body is None:
                return JSONResponse({"error": sanitize_client_error(err_msg)}, status_code=status)

            scope = str(body.get("scope", "")).strip().lower()
            if scope not in _ALLOWED_TICKET_SCOPES:
                return JSONResponse(
                    {"error": "Invalid scope. Must be 'ws', 'phone-audio', or 'download'."},
                    status_code=400,
                )

            raw_target = body.get("target")
            target: str | None = None

            if scope == "download":
                if not raw_target or not isinstance(raw_target, str) or not raw_target.strip():
                    return JSONResponse(
                        {"error": "'target' filename is required for 'download' scope."},
                        status_code=400,
                    )
                target_str = raw_target.strip()
                if "/" in target_str or "\\" in target_str or ":" in target_str or "\x00" in target_str:
                    return JSONResponse({"error": "Invalid target filename."}, status_code=400)
                clean_name = Path(target_str).name
                if not clean_name or clean_name in (".", "..") or clean_name != target_str:
                    return JSONResponse({"error": "Invalid target filename."}, status_code=400)
                target = clean_name
            else:
                if raw_target is not None and str(raw_target).strip() != "":
                    return JSONResponse(
                        {"error": f"'target' is not permitted for '{scope}' scope."},
                        status_code=400,
                    )

            token = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
            ticket = self._create_ticket(auth_token=token, scope=scope, target=target, ttl=_TICKET_TTL)

            return JSONResponse(
                {"ok": True, "ticket": ticket, "expires_in": int(_TICKET_TTL)},
                headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
            )

        @app.post("/api/revoke-devices")
        async def revoke_devices(req: Request):
            """Invalidate all persistent device tokens (admin action)."""
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            count = len(self._device_sessions)
            self._device_sessions.clear()
            for ws in list(self._clients):
                try:
                    await ws.close(code=4001)
                except Exception:
                    pass
            for ws in list(self._phone_audio_clients):
                try:
                    await ws.close(code=4001)
                except Exception:
                    pass
            self._tokens.clear()
            self._token_keys.clear()
            with self._ticket_lock:
                self._tickets.clear()
            return JSONResponse(
                {"ok": True, "revoked": count},
                headers={"Cache-Control": "no-store, no-cache, must-revalidate"}
            )

        @app.post("/api/command")
        async def command(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            raw_body = await req.body()
            cmd_schema = {
                "text": {"type": str, "required": False, "max_chars": 2000},
                "enc": {"type": str, "required": False, "max_chars": 8192},
            }
            ok, body, err_msg, status = payload_guard.validate_json_payload(
                raw_body, schema=cmd_schema, max_bytes=16384, allow_extra=False
            )
            if not ok or body is None:
                return JSONResponse({"error": sanitize_client_error(err_msg)}, status_code=status)
            if not body or (not body.get("text") and not body.get("enc")):
                return JSONResponse({"error": "Command must contain 'text' or 'enc'."}, status_code=400)
            token = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
            enc   = body.get("enc", "")
            if enc:
                text = self._decrypt(token, enc)
                if text is None:
                    return JSONResponse({"error": "Decryption failed"}, status_code=400)
            else:
                text = (body.get("text") or "").strip()
            if text:
                await self._command_queue.put(text)
                if self._wake_callback:
                    self._wake_callback()
            return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

        @app.post("/api/wake")
        async def wake_ep(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            if self._wake_callback:
                self._wake_callback()
            return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

        # ── Phone mic real-time audio → Gemini Live ──────────────────────────

        @app.websocket("/ws/phone-audio")
        async def phone_audio_ws(websocket: WebSocket, ticket: str = ""):
            origin = websocket.headers.get("origin")
            if not self._is_origin_allowed(origin):
                await websocket.close(code=4003)
                return
            t = ticket.strip()
            tok = self._consume_ticket(t, expected_scope="phone-audio")
            if not tok:
                await websocket.close(code=4001)
                return
            await websocket.accept()
            self._phone_audio_clients.add(websocket)
            asyncio.create_task(self.broadcast(
                {"type": "sys", "text": "Phone microphone live."}
            ))
            try:
                while True:
                    data = await websocket.receive_bytes()
                    if not data:
                        continue
                    if len(data) > 8192:
                        _log.warning(f"Dropped oversized phone audio frame ({len(data)} bytes > 8 KB)")
                        continue
                    # Head-drop: if queue is full, evict oldest chunk to make room for freshest audio
                    if self._phone_audio_queue.full():
                        try:
                            self._phone_audio_queue.get_nowait()
                        except (asyncio.QueueEmpty, asyncio.QueueFull):
                            pass
                    try:
                        self._phone_audio_queue.put_nowait(
                            {"data": data, "mime_type": "audio/pcm"}
                        )
                    except asyncio.QueueFull:
                        pass  # drop frame rather than block
            except WebSocketDisconnect:
                pass
            finally:
                self._phone_audio_clients.discard(websocket)
                asyncio.create_task(self.broadcast(
                    {"type": "sys", "text": "Phone microphone stopped."}
                ))

        # ── File sharing ──────────────────────────────────────────────────────

        def _safe_filename(raw: str) -> str:
            name = Path(raw).name                          # strip path components
            name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip(". ")
            return name or "upload"

        if _UPLOAD_OK:
            @app.post("/api/upload")
            async def upload_file(req: Request, file: UploadFile = FastAPIFile(...)):
                if not _auth(req):
                    return JSONResponse({"error": "Unauthorized"}, status_code=401)

                safe = _safe_filename(file.filename or "upload")
                dest = self._uploads_dir / safe
                stem, suffix = Path(safe).stem, Path(safe).suffix
                counter = 1
                while dest.exists():
                    dest = self._uploads_dir / f"{stem}_{counter}{suffix}"
                    counter += 1

                size = 0
                max_bytes = MAX_UPLOAD_MB * 1024 * 1024
                try:
                    with open(dest, "wb") as fout:
                        while True:
                            chunk = await file.read(65536)
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > max_bytes:
                                fout.close()
                                dest.unlink(missing_ok=True)
                                return JSONResponse(
                                    {"error": f"File too large (max {MAX_UPLOAD_MB} MB)"},
                                    status_code=413,
                                )
                            fout.write(chunk)
                except Exception as exc:
                    try:
                        dest.unlink(missing_ok=True)
                    except Exception:
                        pass
                    return JSONResponse({"error": sanitize_client_error(exc)}, status_code=500)

                asyncio.create_task(self.broadcast({
                    "type": "file_received",
                    "name": dest.name,
                    "size": size,
                    "saved_to": str(self._uploads_dir),
                }))
                return JSONResponse({"ok": True, "name": dest.name, "size": size})
        else:
            @app.post("/api/upload")
            async def upload_unavailable(req: Request):
                return JSONResponse(
                    {"error": "File uploads require: pip install python-multipart"},
                    status_code=503,
                )

        @app.get("/api/files")
        async def list_files(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            files = []
            try:
                for f in sorted(
                    (p for p in self._uploads_dir.iterdir() if p.is_file()),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                ):
                    files.append({"name": f.name, "size": f.stat().st_size})
            except Exception:
                pass
            return JSONResponse({"files": files}, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

        @app.get("/uploads/{filename:path}")
        async def download_file(filename: str, ticket: str = ""):
            # Auth via single-use 30s ticket bound to the exact target filename
            try:
                base_dir = self._uploads_dir.resolve()
                if "/" in filename or "\\" in filename or ":" in filename or "\x00" in filename:
                    return JSONResponse({"error": "Not found"}, status_code=404)

                clean_name = Path(filename).name
                if not clean_name or clean_name in (".", "..") or clean_name != filename:
                    return JSONResponse({"error": "Not found"}, status_code=404)

                target = (base_dir / clean_name).resolve()
                if not target.is_relative_to(base_dir):
                    return JSONResponse({"error": "Not found"}, status_code=404)
            except (ValueError, OSError):
                return JSONResponse({"error": "Not found"}, status_code=404)

            t = ticket.strip()
            if not t:
                return JSONResponse({"error": "Unauthorized"}, status_code=401)

            tok = self._consume_ticket(t, expected_scope="download", expected_target=clean_name)
            if not tok:
                return JSONResponse({"error": "Unauthorized"}, status_code=401)

            if not target.is_file():
                return JSONResponse({"error": "Not found"}, status_code=404)

            return FileResponse(str(target), filename=clean_name)

        @app.websocket("/ws")
        async def ws_ep(websocket: WebSocket, ticket: str = ""):
            origin = websocket.headers.get("origin")
            if not self._is_origin_allowed(origin):
                await websocket.close(code=4003)
                return
            t = ticket.strip()
            tok = self._consume_ticket(t, expected_scope="ws")
            if not tok:
                await websocket.close(code=4001)
                return
            await websocket.accept()
            self._clients.add(websocket)
            for entry in self._history[-50:]:
                try:
                    await websocket.send_json(entry)
                except Exception:
                    break
            try:
                while True:
                    message_text = await websocket.receive_text()
                    if len(message_text.encode("utf-8")) > 16384:
                        _log.warning("Oversized WebSocket text frame received, dropping.")
                        continue

                    ws_cmd_schema = {
                        "type": {"type": str, "required": True, "max_chars": 32},
                        "text": {"type": str, "required": False, "max_chars": 2000},
                        "enc": {"type": str, "required": False, "max_chars": 8192},
                    }
                    ok, data, err_msg, _ = payload_guard.validate_json_payload(
                        message_text,
                        schema=ws_cmd_schema,
                        max_bytes=16384,
                        max_depth=3,
                        allow_extra=False,
                    )
                    if not ok or not data:
                        _log.warning(f"Invalid WebSocket message frame: {err_msg}")
                        continue

                    if data.get("type") == "ping":
                        try:
                            await websocket.send_json({"type": "pong"})
                        except Exception:
                            pass
                        continue

                    if data.get("type") == "command":
                        enc = data.get("enc", "")
                        t   = self._decrypt(tok, enc) if enc else (data.get("text") or "").strip()
                        if t:
                            await self._command_queue.put(t)
                            if self._wake_callback:
                                self._wake_callback()
            except WebSocketDisconnect:
                pass
            finally:
                self._clients.discard(websocket)

        return app

    # ── serve ─────────────────────────────────────────────────────────────

    async def _serve_alias(self) -> None:
        """Second HTTPS server on PORT+1 sharing the same app and in-memory state.
        Chrome HTTPS-upgrades any bare IP:PORT the user types, so this port also needs TLS.
        User types IP:8001 → Chrome tries https → self-signed cert warning → accept once → done."""
        ssl_key  = BASE_DIR / "config" / "certs" / "jarvis.key"
        ssl_cert = BASE_DIR / "config" / "certs" / "jarvis.crt"
        bind_host = _bind_host()
        if bind_host == "0.0.0.0":
            asyncio.get_event_loop().run_in_executor(None, _ensure_network_access, PORT + 1)
        cfg = uvicorn.Config(
            self.app, host=bind_host, port=PORT + 1, log_level="warning",
            ssl_keyfile=str(ssl_key), ssl_certfile=str(ssl_cert),
        )
        display_host = self._ip if bind_host == "0.0.0.0" else "127.0.0.1"
        print(f"[Dashboard] Manual entry:  {display_host}:{PORT + 1}  (type in browser, accept cert once)")
        await uvicorn.Server(cfg).serve()

    async def serve(self) -> None:
        if not _DEPS_OK:
            print("[Dashboard] fastapi/uvicorn not installed — dashboard disabled.")
            print("[Dashboard] Run:  pip install fastapi 'uvicorn[standard]' cryptography")
            return

        bind_host = _bind_host()
        # Firewall setup runs in a thread ONLY when LAN access is explicitly enabled
        if bind_host == "0.0.0.0":
            asyncio.get_event_loop().run_in_executor(None, _ensure_network_access, PORT)

        # Generate the TLS pair on first run so no private key ships in the repo.
        _ensure_certs()

        use_ssl  = self._ssl_enabled()
        ssl_key  = BASE_DIR / "config" / "certs" / "jarvis.key"
        ssl_cert = BASE_DIR / "config" / "certs" / "jarvis.crt"

        if use_ssl:
            asyncio.create_task(self._serve_alias())

        cfg = uvicorn.Config(
            self.app, host=bind_host, port=PORT, log_level="warning",
            **({"ssl_keyfile": str(ssl_key), "ssl_certfile": str(ssl_cert)} if use_ssl else {}),
        )

        proto = "https" if use_ssl else "http"
        display_host = self._ip if bind_host == "0.0.0.0" else "127.0.0.1"
        print(f"[Dashboard] {proto}://{display_host}:{PORT}")
        print("[Dashboard] Press 'Remote Control' in JARVIS UI to get the QR code.")
        await uvicorn.Server(cfg).serve()
