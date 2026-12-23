"""WinDrop: real browser-to-browser sharing, on the local network or across networks.

Python standard library only. No native AirDrop / BLE emulation.
Cross-network access uses an optional Cloudflare quick tunnel (cloudflared).
"""
from __future__ import annotations

import argparse
from functools import lru_cache
import http.server
import ipaddress
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from vendor.qrcodegen import QrCode
import offline

PORT = 8091
BASE_DIR = Path(__file__).resolve().parent
MAX_FILE_SIZE = None  # No size limit: only the free disk space counts.
MAX_FOLDER_SIZE = None  # A folder travels as one uncompressed ZIP (ZIP64 when large).
MAX_STORAGE = None  # None = free disk space of the temporary folder.
DISK_MARGIN = 256 * 1024 * 1024  # Always leave this much free on the disk.
CHUNK_SIZE = 32 * 1024 * 1024  # Cloudflare refuses request bodies over 100 MB: big files go in parts.
MAX_CHUNK = 64 * 1024 * 1024
PRESENCE_TTL = 45
TRANSFER_TTL = 3600
SESSION_TTL = 30 * 24 * 3600
EVERYONE_TTL = 600
VISIBILITIES = {"off", "contacts", "everyone"}
STATIC_FILES = {"/": "index.html", "/index.html": "index.html", "/app.css": "app.css",
                "/app.js": "app.js", "/icon.svg": "icon.svg", "/app-icon.png": "app-icon.png",
                "/manifest.webmanifest": "manifest.webmanifest"}
mimetypes.add_type("application/manifest+json", ".webmanifest")


def data_dir():
    """Folder for preferences and paired devices (survives restarts)."""
    override = os.environ.get("WINDROP_HOME")
    if override:
        return Path(override)
    base = os.environ.get("APPDATA")
    return Path(base) / "WinDrop" if base else Path.home() / ".windrop"


@lru_cache(maxsize=128)
def connection_qr(link):
    qr = QrCode.encode_text(link, QrCode.Ecc.MEDIUM)
    size = qr.get_size()
    path = " ".join(f"M{x + 4},{y + 4}h1v1h-1z" for y in range(size)
                    for x in range(size) if qr.get_module(x, y))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size + 8} {size + 8}" shape-rendering="crispEdges">'
            f'<rect width="100%" height="100%" fill="white"/><path d="{path}" fill="#1d1d1f"/></svg>')


class APIError(Exception):
    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


_interface_cache = [0.0, []]


def interfaces():
    """Adapter descriptions by IPv4 address, refreshed every few seconds."""
    if time.monotonic() - _interface_cache[0] > 4:
        _interface_cache[:] = [time.monotonic(), offline.network_interfaces()]
    return {ip: description for ip, description, _ in _interface_cache[1]}


def usable(address, description=""):
    ip = ipaddress.ip_address(address)
    return not ip.is_loopback and not ip.is_link_local and offline.classify(address, description)[0] != "virtual"


def local_addresses():
    """List actual IPv4 interfaces (Wi-Fi, Ethernet, Bluetooth, Wi-Fi Direct, VPN), without external requests."""
    known = interfaces()
    if known:
        return sorted(address for address, description in known.items() if usable(address, description))
    found = set()
    try:
        found.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    try:
        found.update(info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
    except OSError:
        pass
    return sorted(address for address in found
                  if not ipaddress.ip_address(address).is_loopback
                  and not ipaddress.ip_address(address).is_link_local)


def address_label(address):
    return offline.classify(address, interfaces().get(address, ""))[1]


def address_kind(address):
    return offline.classify(address, interfaces().get(address, ""))[0]


def wifi_qr_text(ssid, password):
    escape = lambda value: "".join("\\" + c if c in '\\;,:"' else c for c in value)
    return f"WIFI:T:WPA;S:{escape(ssid)};P:{escape(password)};;"


def find_cloudflared():
    local = BASE_DIR / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
    if local.is_file():
        return str(local)
    return shutil.which("cloudflared")


def resolve_doh(host):
    """Resolve through DNS-over-HTTPS (Cloudflare, then Google), contacted by IP address.
    The local resolver must not be asked about a brand-new tunnel name: an early "does not
    exist" answer is cached for minutes by Windows, the router and the ISP, and the invitation
    link then looks invalid even once the tunnel works."""
    for server in ("https://1.1.1.1/dns-query", "https://8.8.8.8/resolve"):
        try:
            request = urllib.request.Request(f"{server}?name={host}&type=A",
                                             headers={"Accept": "application/dns-json", "User-Agent": "WinDrop"})
            with urllib.request.urlopen(request, timeout=6) as response:
                answers = json.loads(response.read()).get("Answer") or []
            found = [answer["data"] for answer in answers if answer.get("type") == 1]
            if found:
                return found[0]
        except Exception:
            continue
    return None


def probe_public(url):
    """True once the tunnel answers from the Internet as WinDrop."""
    import http.client
    import ssl
    host = urllib.parse.urlsplit(url).hostname
    address = resolve_doh(host)
    if not address:
        return False
    context = ssl.create_default_context()
    with socket.create_connection((address, 443), timeout=8) as raw:
        with context.wrap_socket(raw, server_hostname=host) as tls:
            connection = http.client.HTTPConnection(host, timeout=8)
            connection.sock = tls
            connection.request("GET", "/health", headers={"User-Agent": "WinDrop"})
            response = connection.getresponse()
            return response.status == 200 and json.loads(response.read()).get("service") == "WinDrop_AirApple"


class Tunnel:
    """Optional public HTTPS access through a Cloudflare quick tunnel (no account needed)."""
    URL_PATTERN = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
    READY_PATTERN = re.compile(r"Registered tunnel connection|Connection [0-9a-f-]+ registered", re.I)
    READY_TIMEOUT = 90

    def __init__(self, port, on_change=None):
        self.port = port
        self.on_change = on_change
        self.lock = threading.Lock()
        self.process = None
        self.status = "off"
        self.url = None
        self.key = None
        self.error = None
        self.pending_url = None
        self.registered = False

    @property
    def available(self):
        return find_cloudflared() is not None

    @property
    def host(self):
        return urllib.parse.urlsplit(self.url).netloc if self.url and self.status == "on" else None

    def info(self):
        return {"available": self.available, "status": self.status, "url": self.url if self.status == "on" else None,
                "error": self.error}

    def _changed(self):
        if self.on_change:
            try:
                self.on_change(self)
            except Exception:  # A notification failure must never stop the tunnel.
                pass

    def start(self):
        with self.lock:
            if self.process and self.process.poll() is None:
                return
            executable = find_cloudflared()
            if not executable:
                self.status, self.error = "error", "cloudflared est introuvable sur ce PC."
                self._changed()
                return
            self.status, self.url, self.error = "starting", None, None
            self.pending_url, self.registered = None, False
            self.key = secrets.token_urlsafe(12)
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            # An empty config file: a personal ~/.cloudflared/config.yml (named tunnel) would make
            # cloudflared refuse to open a quick tunnel. HTTP/2 over TCP 443 passes firewalls that
            # block QUIC (UDP 7844), where the tunnel would otherwise never connect.
            config = Path(tempfile.gettempdir()) / "windrop-cloudflared.yml"
            try:
                config.write_text("{}\n", "utf-8")
            except OSError:
                config = None
            command = [executable, "tunnel", "--no-autoupdate", "--protocol", "http2"]
            if config:
                command += ["--config", str(config)]
            command += ["--url", f"http://127.0.0.1:{self.port}"]
            try:
                self.process = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    creationflags=flags, text=True, encoding="utf-8", errors="replace")
            except OSError as error:
                self.status, self.error, self.process = "error", f"cloudflared n’a pas démarré : {error}", None
                self._changed()
                return
            process = self.process
        self._changed()
        threading.Thread(target=self._watch, args=(process,), daemon=True).start()

    def _watch(self, process):
        for line in process.stderr:
            match = self.URL_PATTERN.search(line)
            probe = False
            with self.lock:
                if process is not self.process:
                    continue
                if match and "api.trycloudflare.com" not in match.group(0) and not self.pending_url:
                    self.pending_url = match.group(0)
                    probe = self.registered
                elif self.READY_PATTERN.search(line) and not self.registered:
                    self.registered = True
                    probe = bool(self.pending_url)
            if probe:
                threading.Thread(target=self._wait_reachable, args=(process,), daemon=True).start()
        process.wait()
        with self.lock:
            if process is not self.process:
                return
            if self.status != "off":
                self.status, self.error = "error", "Le tunnel Internet s’est arrêté. Réessayez."
            self.process, self.url = None, None
        self._changed()

    def _wait_reachable(self, process):
        """cloudflared prints the address before Cloudflare can route it: a link shared too early
        fails (and the phone caches the DNS failure). Publish it only once it answers."""
        url = self.pending_url
        deadline = time.monotonic() + self.READY_TIMEOUT
        while time.monotonic() < deadline:
            if process is not self.process:
                return
            try:
                if probe_public(url):
                    break
            except Exception as error:
                if os.environ.get("WINDROP_DEBUG"):
                    print("[tunnel probe]", repr(error), flush=True)
            time.sleep(2)
        # After the deadline the link is published anyway: the PC's own DNS may be the culprit.
        with self.lock:
            if process is not self.process or self.status == "on":
                return
            self.url, self.status = url, "on"
        self._changed()

    def stop(self):
        with self.lock:
            process, self.process = self.process, None
            self.status, self.url, self.key, self.error = "off", None, None, None
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        self._changed()


class ShareState:
    def __init__(self, storage_dir=None, data_file=None):
        self.lock = threading.RLock()
        self.sessions = {}
        self.transfers = {}
        self.storage_dir = Path(storage_dir or tempfile.mkdtemp(prefix="windrop-"))
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.reserved = 0
        self.connect_attempts = {}
        self.listeners = []
        self.data_file = Path(data_file) if data_file else None
        self.load()

    # Persistence of devices and pairings ("contacts") across restarts.
    def load(self):
        if not self.data_file or not self.data_file.is_file():
            return
        try:
            saved = json.loads(self.data_file.read_text("utf-8"))
            for token, session in saved.get("sessions", {}).items():
                session["peers"] = set(session.get("peers", []))
                session.setdefault("visibility", "contacts")
                session.setdefault("everyone_until", 0)
                session.setdefault("network", "local")
                session.setdefault("host", False)
                if {"id", "name", "kind", "code", "last_seen"} <= session.keys():
                    self.sessions[token] = session
        except (OSError, ValueError, AttributeError, TypeError):
            self.sessions = {}

    def save(self):
        if not self.data_file:
            return
        payload = {"sessions": {token: {**session, "peers": sorted(session["peers"])}
                                for token, session in self.sessions.items()}}
        try:
            self.data_file.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.data_file.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
            os.replace(temporary, self.data_file)
        except OSError:
            pass

    def emit(self, event):
        for listener in list(self.listeners):
            try:
                listener(event)
            except Exception:
                pass

    def close(self):
        self.save()
        shutil.rmtree(self.storage_dir, ignore_errors=True)

    def check_space(self, size):
        """Refuse an upload only when the disk (or the optional MAX_STORAGE cap) cannot hold it."""
        unwritten = sum(item["size"] - item.get("received", item["size"])
                        for item in self.transfers.values() if item["status"] == "uploading" and item["stored"])
        if MAX_STORAGE is not None and self.reserved + size > MAX_STORAGE:
            raise APIError("L’espace temporaire est plein. Terminez les transferts en attente.", 507)
        try:
            free = shutil.disk_usage(self.storage_dir).free
        except OSError:
            return
        if size + unwritten + DISK_MARGIN > free:
            raise APIError("Pas assez d’espace disque sur le PC pour ce fichier.", 507)

    def cleanup(self):
        now = time.time()
        for item in self.transfers.values():
            if item["status"] == "uploading" and now - item.get("updated_at", item["created_at"]) > TRANSFER_TTL:
                item["status"] = "expired"
            if item["status"] in {"pending", "downloading"} and now - item["created_at"] > TRANSFER_TTL:
                item["status"] = "expired"
            if item["status"] in {"declined", "cancelled", "expired", "completed"}:
                self.remove_file(item)
        for token, session in list(self.sessions.items()):
            if now - session["last_seen"] > SESSION_TTL:
                del self.sessions[token]
        for key, attempts in list(self.connect_attempts.items()):
            if now - attempts[0] > 60:
                del self.connect_attempts[key]
        for identifier, item in list(self.transfers.items()):
            if now - item["created_at"] > TRANSFER_TTL * 8 and not item["stored"]:
                del self.transfers[identifier]

    def remove_file(self, item):
        if item["stored"]:
            try:
                (self.storage_dir / item["id"]).unlink(missing_ok=True)
            except OSError:
                return  # An active download may still hold the file on Windows.
            self.reserved -= item["size"]
            item["stored"] = False

    def authenticate(self, authorization):
        token = authorization.removeprefix("Bearer ")
        session = self.sessions.get(token)
        if not session or not authorization.startswith("Bearer "):
            raise APIError("La session a expiré. Reconnectez votre appareil.", 401)
        session["last_seen"] = time.time()
        return session

    def register(self, payload, network="local", host=False):
        self.cleanup()
        if len(self.sessions) >= 256:
            raise APIError("Trop d’appareils connectés. Réessayez plus tard.", 503)
        name = self.validate_name(payload.get("name", "Mon ordinateur"))
        kind = payload.get("kind", "computer")
        if not isinstance(kind, str) or kind not in {"computer", "phone", "tablet"}:
            raise APIError("Type d’appareil invalide.")
        visibility = payload.get("visibility", "contacts")
        if not isinstance(visibility, str) or visibility not in VISIBILITIES:
            raise APIError("Visibilité invalide.")
        token = secrets.token_urlsafe(32)
        codes = {session["code"] for session in self.sessions.values()}
        code = str(secrets.randbelow(900000) + 100000)
        while code in codes:
            code = str(secrets.randbelow(900000) + 100000)
        session = {"id": secrets.token_hex(12), "name": name, "kind": kind,
                   "code": code, "peers": set(), "last_seen": time.time(),
                   "visibility": "contacts", "everyone_until": 0, "network": network, "host": host}
        self.set_visibility(session, visibility)
        self.sessions[token] = session
        self.save()
        return {"token": token, "device": self.public_device(session), "code": code}

    @staticmethod
    def set_visibility(session, visibility):
        if not isinstance(visibility, str) or visibility not in VISIBILITIES:
            raise APIError("Visibilité invalide.")
        session["visibility"] = visibility
        session["everyone_until"] = time.time() + EVERYONE_TTL if visibility == "everyone" else 0

    @staticmethod
    def discoverable(session, now=None):
        now = now or time.time()
        if session["visibility"] == "everyone" and now >= session["everyone_until"]:
            session["visibility"], session["everyone_until"] = "contacts", 0
        return session["visibility"] == "everyone"

    def visible_to(self, viewer, other, now=None):
        now = now or time.time()
        return (other["id"] != viewer["id"] and now - other["last_seen"] < PRESENCE_TTL
                and other["visibility"] != "off"
                and (other["id"] in viewer["peers"] or self.discoverable(other, now)))

    @staticmethod
    def validate_name(name):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40 or any(ord(c) < 32 for c in name):
            raise APIError("Choisissez un nom de 1 à 40 caractères.")
        return name.strip()

    @staticmethod
    def public_device(session):
        return {key: session[key] for key in ("id", "name", "kind")}

    def snapshot(self, session, port, tunnel=None, hotspot=None):
        self.cleanup()
        now = time.time()
        self.discoverable(session, now)
        devices = []
        for peer in self.sessions.values():
            if self.visible_to(session, peer, now):
                devices.append({**self.public_device(peer), "network": peer.get("network", "local"),
                                "contact": peer["id"] in session["peers"]})
        devices.sort(key=lambda device: (not device["contact"], device["name"].lower()))
        online = {device["id"] for device in devices}
        contacts = sorted(({**self.public_device(peer), "online": peer["id"] in online}
                           for peer in self.sessions.values() if peer["id"] in session["peers"]),
                          key=lambda device: (not device["online"], device["name"].lower()))
        transfers = []
        for item in reversed(list(self.transfers.values())):
            if item["status"] == "uploading" and item["sender_id"] != session["id"]:
                continue  # The recipient only hears about a file once it has fully arrived.
            if session["id"] in (item["sender_id"], item["recipient_id"]):
                public = {k: v for k, v in item.items() if k not in {"stored", "delivered", "updated_at"}}
                public["direction"] = "sent" if item["sender_id"] == session["id"] else "received"
                transfers.append(public)
        internet = tunnel.info() if tunnel else {"available": False, "status": "off", "url": None, "error": None}
        bluetooth = next((f"http://{address}:{port}" for address in local_addresses() if address_kind(address) == "bluetooth"), None)
        if internet["url"]:
            internet["link"] = f"{internet['url']}/#join={tunnel.key}&connect={session['code']}"
        return {"device": self.public_device(session), "code": session["code"],
                "visibility": session["visibility"],
                "everyone_remaining": max(0, round(session["everyone_until"] - now)) if session["visibility"] == "everyone" else 0,
                "host": session.get("host", False), "network": session.get("network", "local"),
                "devices": devices, "contacts": contacts, "transfers": transfers,
                "addresses": [f"http://{address}:{port}" for address in local_addresses()],
                "address_labels": {f"http://{address}:{port}": address_label(address) for address in local_addresses()},
                "internet": internet, "max_file_size": MAX_FILE_SIZE, "max_folder_size": MAX_FOLDER_SIZE,
                "chunk_size": CHUNK_SIZE,
                "offline": {"wifi": hotspot.info(port) if hotspot else {"available": False, "status": "off"},
                            "bluetooth": {"available": os.name == "nt" and offline.fsquirt() is not None, "url": bluetooth}}}

    def pair(self, first, second):
        first["peers"].add(second["id"])
        second["peers"].add(first["id"])

    def connect(self, session, code, client_ip):
        now = time.time()
        attempts = self.connect_attempts.setdefault(client_ip, [now, 0])
        if now - attempts[0] > 60:
            attempts[:] = [now, 0]
        attempts[1] += 1
        if attempts[1] > 12:
            raise APIError("Trop de tentatives. Réessayez dans une minute.", 429)
        if not isinstance(code, str):
            raise APIError("Code introuvable. Vérifiez le code et gardez l’autre fenêtre ouverte.", 404)
        target = next((s for s in self.sessions.values() if s["code"] == code
                       and now - s["last_seen"] < PRESENCE_TTL), None)
        if not target:
            raise APIError("Code introuvable. Vérifiez le code et gardez l’autre fenêtre ouverte.", 404)
        if target["id"] == session["id"]:
            raise APIError("C’est le code de cet appareil. Saisissez celui de l’autre appareil.")
        self.pair(session, target)
        self.save()
        return {"device": self.public_device(target)}

    def forget(self, session, device_id):
        session["peers"].discard(device_id)
        for other in self.sessions.values():
            if other["id"] == device_id:
                other["peers"].discard(session["id"])
        self.save()

    def transfer_for(self, session, identifier):
        item = self.transfers.get(identifier)
        if not item or session["id"] not in (item["sender_id"], item["recipient_id"]):
            raise APIError("Transfert introuvable.", 404)
        return item


class ShareServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, state=None, tunnel=None):
        self.state = state or ShareState()
        self.last_cleanup = 0
        try:
            super().__init__(address, CustomHandler)
        except OSError:
            if state is None:
                self.state.close()
            raise
        self.tunnel = tunnel or Tunnel(self.server_port)
        self.hotspot = offline.WifiHotspot(credentials=hotspot_credentials)
        self.on_internet_toggle = None
        self.startup_get = None  # Set by the launcher on Windows (start with Windows).
        self.startup_set = None

    def service_actions(self):
        if time.monotonic() - self.last_cleanup > 30:
            with self.state.lock:
                self.state.cleanup()
                self.state.save()
            self.last_cleanup = time.monotonic()


LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}


class CustomHandler(http.server.BaseHTTPRequestHandler):
    server_version = "WinDrop/3"

    def setup(self):
        super().setup()
        self.connection.settimeout(60)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; manifest-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
        super().end_headers()

    # How this request reached the PC.
    def from_loopback(self):
        try:
            return ipaddress.ip_address(self.client_address[0]).is_loopback
        except ValueError:
            return False

    def via_internet(self):
        """Requests relayed by the Cloudflare tunnel arrive from loopback with Cloudflare headers."""
        return self.from_loopback() and bool(self.headers.get("Cf-Connecting-Ip") or self.headers.get("Cf-Ray"))

    def is_host(self):
        return self.from_loopback() and not self.via_internet()

    def client_key(self):
        if self.via_internet():
            return "internet:" + (self.headers.get("Cf-Connecting-Ip") or "inconnu")
        return self.client_address[0]

    def send_json(self, payload, status=200):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def check_origin(self):
        origin = self.headers.get("Origin")
        host = self.headers.get("Host")
        if origin and origin not in {f"http://{host}", f"https://{host}"}:
            raise APIError("Cette origine n’est pas autorisée.", 403)
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            raise APIError("Cette origine n’est pas autorisée.", 403)

    def content_length(self, maximum):
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            raise APIError("Taille de requête invalide.")
        if length < 0:
            raise APIError("Taille de requête requise.", 411)
        if maximum is not None and length > maximum:
            raise APIError(f"Requête trop volumineuse ({maximum // 1024 ** 2} Mo maximum).", 413)
        return length

    def read_json(self):
        length = self.content_length(65536)
        try:
            payload = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            raise APIError("Données JSON invalides.")
        if not isinstance(payload, dict):
            raise APIError("Un objet JSON est attendu.")
        return payload

    def do_GET(self):
        try:
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == "/health":
                self.send_json({"status": "healthy", "service": "WinDrop_AirApple", "port": self.server.server_port})
                return
            if parsed.path == "/api/state":
                with self.server.state.lock:
                    session = self.server.state.authenticate(self.headers.get("Authorization", ""))
                    snapshot = self.server.state.snapshot(session, self.server.server_port, self.server.tunnel, self.server.hotspot)
                snapshot["host"] = self.is_host()
                snapshot["startup"] = self.server.startup_get() if self.is_host() and self.server.startup_get else None
                self.send_json(snapshot)
                return
            if parsed.path == "/api/qr":
                with self.server.state.lock:
                    session = self.server.state.authenticate(self.headers.get("Authorization", ""))
                    code = session["code"]
                address = urllib.parse.parse_qs(parsed.query).get("address", [""])[0]
                tunnel = self.server.tunnel
                hotspot = self.server.hotspot
                if parsed.path == "/api/qr" and urllib.parse.parse_qs(parsed.query).get("wifi"):
                    if hotspot.status not in ("on", "starting"):
                        raise APIError("Le réseau Wi-Fi WinDrop est désactivé.", 409)
                    self.send_json({"svg": connection_qr(wifi_qr_text(hotspot.ssid, hotspot.password))})
                    return
                if hotspot.status in ("on", "starting") and address == hotspot.info(self.server.server_port)["url"]:
                    self.send_json({"svg": connection_qr(f"{address}/#connect={code}")})
                    return
                if tunnel.url and tunnel.status == "on" and address == tunnel.url:
                    self.send_json({"svg": connection_qr(f"{address}/#join={tunnel.key}&connect={code}")})
                    return
                valid = [f"http://{ip}:{self.server.server_port}" for ip in local_addresses()]
                if address not in valid:
                    raise APIError("Adresse de connexion invalide.")
                self.send_json({"svg": connection_qr(f"{address}/#connect={code}")})
                return
            parts = parsed.path.strip("/").split("/")
            if len(parts) == 4 and parts[:2] == ["api", "transfers"] and parts[3] == "download":
                self.download(parts[2])
                return
            filename = STATIC_FILES.get(parsed.path)
            if not filename:
                raise APIError("Page introuvable.", 404)
            data = (BASE_DIR / filename).read_bytes()
            self.send_response(200)
            media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
            self.send_header("Content-Type", media_type + ("; charset=utf-8" if media_type.startswith("text/") or filename.endswith((".js", ".webmanifest")) else ""))
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except APIError as error:
            self.send_json({"error": str(error)}, error.status)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def do_POST(self):
        try:
            self.check_origin()
            parsed = urllib.parse.urlsplit(self.path)
            state = self.server.state
            if parsed.path == "/api/session":
                payload = self.read_json()
                internet = self.via_internet()
                if internet:
                    tunnel = self.server.tunnel
                    join = payload.get("join")
                    if tunnel.status != "on" or not isinstance(join, str) or not tunnel.key \
                            or not secrets.compare_digest(join, tunnel.key):
                        raise APIError("Ce lien d’invitation n’est plus valide. Demandez un nouveau lien au PC.", 403)
                with state.lock:
                    result = state.register(payload, "internet" if internet else "local", self.is_host())
                self.send_json(result, 201)
                return
            with state.lock:
                session = state.authenticate(self.headers.get("Authorization", ""))
            if parsed.path == "/api/transfers":
                self.upload(session, urllib.parse.parse_qs(parsed.query))
                return
            parts = parsed.path.strip("/").split("/")
            if len(parts) == 4 and parts[:2] == ["api", "transfers"] and parts[3] == "chunk":
                self.upload_chunk(session, parts[2], urllib.parse.parse_qs(parsed.query))
                return
            payload = self.read_json()
            if parsed.path == "/api/internet":
                if not self.is_host():
                    raise APIError("Seul le PC qui héberge WinDrop peut changer l’accès Internet.", 403)
                enabled = payload.get("enabled")
                if not isinstance(enabled, bool):
                    raise APIError("Valeur invalide.")
                tunnel = self.server.tunnel
                if enabled:
                    if not tunnel.available:
                        raise APIError("Installez cloudflared pour activer l’accès depuis Internet.", 409)
                    tunnel.start()
                else:
                    tunnel.stop()
                if self.server.on_internet_toggle:
                    self.server.on_internet_toggle(enabled)
                self.send_json({"internet": tunnel.info()})
                return
            if parsed.path in ("/api/hotspot", "/api/bluetooth"):
                if not self.is_host():
                    raise APIError("Ce réglage n’est disponible que sur le PC qui héberge WinDrop.", 403)
                if parsed.path == "/api/hotspot":
                    enabled = payload.get("enabled")
                    if not isinstance(enabled, bool):
                        raise APIError("Valeur invalide.")
                    hotspot = self.server.hotspot
                    if enabled and not hotspot.available:
                        raise APIError("Le module Wi-Fi Direct n’est pas installé (requirements-offline.txt).", 409)
                    hotspot.start() if enabled else hotspot.stop()
                    self.send_json({"wifi": hotspot.info(self.server.server_port)})
                    return
                action = payload.get("action")
                if action not in ("pan", "settings", "send", "receive"):
                    raise APIError("Action Bluetooth inconnue.")
                try:
                    offline.open_bluetooth(action)
                except OSError as error:
                    raise APIError(str(error), 409)
                self.send_json({"ok": True})
                return
            if parsed.path == "/api/startup":
                if not self.is_host() or not self.server.startup_set:
                    raise APIError("Ce réglage n’est disponible que sur le PC qui héberge WinDrop.", 403)
                enabled = payload.get("enabled")
                if not isinstance(enabled, bool):
                    raise APIError("Valeur invalide.")
                try:
                    self.server.startup_set(enabled)
                except OSError:
                    raise APIError("Windows a refusé de modifier le démarrage automatique.", 500)
                self.send_json({"startup": self.server.startup_get()})
                return
            with state.lock:
                if parsed.path == "/api/connect":
                    result = state.connect(session, payload.get("code"), self.client_key())
                elif parsed.path == "/api/profile":
                    session["name"] = state.validate_name(payload.get("name"))
                    state.save()
                    result = {"device": state.public_device(session)}
                elif parsed.path == "/api/visibility":
                    state.set_visibility(session, payload.get("visibility"))
                    state.save()
                    result = {"visibility": session["visibility"]}
                elif parsed.path == "/api/forget":
                    device_id = payload.get("device_id")
                    if not isinstance(device_id, str):
                        raise APIError("Appareil invalide.")
                    state.forget(session, device_id)
                    result = {"ok": True}
                else:
                    parts = parsed.path.strip("/").split("/")
                    if len(parts) != 4 or parts[:2] != ["api", "transfers"]:
                        raise APIError("Action introuvable.", 404)
                    item = state.transfer_for(session, parts[2])
                    action = parts[3]
                    if action == "cancel" and session["id"] == item["sender_id"] and item["status"] in ("pending", "uploading"):
                        item["status"] = "cancelled"
                    elif action == "decline" and session["id"] == item["recipient_id"] and item["status"] == "pending":
                        item["status"] = "declined"
                    elif action == "complete" and session["id"] == item["recipient_id"] and item["status"] == "downloading" and item.get("delivered"):
                        item["status"] = "completed"
                        sender = next((s for s in state.sessions.values() if s["id"] == item["sender_id"]), None)
                        if sender:  # An accepted exchange makes both devices contacts.
                            state.pair(sender, session)
                            state.save()
                    else:
                        raise APIError("Cette action n’est plus disponible pour ce transfert.", 409)
                    state.remove_file(item)
                    result = {"status": item["status"]}
            self.send_json(result)
        except APIError as error:
            self.close_connection = True
            self.send_json({"error": str(error), **error.extra}, error.status)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def upload(self, session, query):
        """Two ways in: the whole file in one request (local network), or with ?size=N an empty
        request that opens the transfer, followed by /chunk parts (needed through Cloudflare)."""
        folder = query.get("folder", [""])[0] == "1"
        chunked = "size" in query
        if chunked:
            try:
                size = int(query["size"][0])
            except ValueError:
                raise APIError("Taille invalide.")
            if size < 0:
                raise APIError("Taille invalide.")
            # Empty body. Cloudflare drops "Content-Length: 0", so a missing header is fine here.
            if self.headers.get("Content-Length") is None:
                self.close_connection = True
            else:
                self.content_length(0)
        else:
            size = self.content_length(MAX_FOLDER_SIZE if folder else MAX_FILE_SIZE)
        limit = MAX_FOLDER_SIZE if folder else MAX_FILE_SIZE
        if limit is not None and size > limit:
            raise APIError("Fichier trop volumineux.", 413)
        filename = query.get("filename", [""])[0]
        if folder and not filename.lower().endswith(".zip"):
            raise APIError("Dossier invalide.")
        if not filename or len(filename) > 240 or any(c in filename for c in "/\\") or any(ord(c) < 32 for c in filename):
            raise APIError("Nom de fichier invalide.")
        state = self.server.state
        with state.lock:
            state.cleanup()
            target = next((s for s in state.sessions.values() if s["id"] == query.get("target_id", [""])[0]), None)
            if not target or not state.visible_to(session, target):
                raise APIError("Cet appareil n’est plus disponible. Réessayez quand il réapparaît.", 409)
            state.check_space(size)
            identifier = secrets.token_hex(16)
            state.reserved += size
            now = time.time()
            item = {"id": identifier, "filename": filename, "size": size, "folder": folder,
                    "sender_id": session["id"], "sender_name": session["name"], "sender_kind": session["kind"],
                    "recipient_id": target["id"], "recipient_name": target["name"],
                    "created_at": now, "updated_at": now, "status": "uploading", "received": 0, "stored": True}
            state.transfers[identifier] = item
        path = state.storage_dir / identifier
        try:
            with path.open("xb") as output:
                if not chunked:
                    self.copy_body(output, size)
                    item["received"] = size
        except BaseException:
            path.unlink(missing_ok=True)
            with state.lock:
                state.reserved -= size
                item["stored"] = False
                state.transfers.pop(identifier, None)
            raise
        if not chunked or size == 0:
            self.finish_upload(item, target)
            self.send_json({"id": identifier, "status": "pending"}, 201)
        else:
            self.send_json({"id": identifier, "status": "uploading", "received": 0, "chunk_size": CHUNK_SIZE}, 201)

    def copy_body(self, output, length):
        remaining = length
        while remaining:
            chunk = self.rfile.read(min(256 * 1024, remaining))
            if not chunk:
                raise APIError("Envoi interrompu. Réessayez.")
            output.write(chunk)
            remaining -= len(chunk)

    def upload_chunk(self, session, identifier, query):
        state = self.server.state
        length = self.content_length(MAX_CHUNK)
        try:
            offset = int(query.get("offset", [""])[0])
        except ValueError:
            raise APIError("Position invalide.")
        with state.lock:
            item = state.transfer_for(session, identifier)
            if item["sender_id"] != session["id"] or item["status"] != "uploading" or not item["stored"]:
                raise APIError("Cet envoi n’est plus disponible.", 409)
            # A part may be sent again after a network error: anything up to what we have is accepted.
            if not 0 <= offset <= item["received"] or offset + length > item["size"] or item.get("writing"):
                raise APIError("Morceau inattendu.", 409, received=item["received"])
            item["writing"] = True
        try:
            with (state.storage_dir / identifier).open("r+b") as output:
                output.seek(offset)
                output.truncate()
                self.copy_body(output, length)
            with state.lock:
                item["received"] = offset + length
                item["updated_at"] = time.time()
                done = item["received"] == item["size"] and item["status"] == "uploading"
                target = next((s for s in state.sessions.values() if s["id"] == item["recipient_id"]), None)
        except BaseException:
            with state.lock:
                try:
                    item["received"] = min(item["received"], (state.storage_dir / identifier).stat().st_size)
                except OSError:
                    pass
            raise
        finally:
            item.pop("writing", None)
        if done:
            self.finish_upload(item, target)
        self.send_json({"id": identifier, "status": item["status"], "received": item["received"]})

    def finish_upload(self, item, target):
        state = self.server.state
        with state.lock:
            if item["status"] != "uploading":
                return
            item["status"] = "pending"
            item["created_at"] = time.time()  # The acceptance delay starts once the file is complete.
            recipient_is_host = bool(target and target.get("host", False))
        state.emit({"type": "incoming", "filename": item["filename"], "sender": item["sender_name"],
                    "recipient_is_host": recipient_is_host})

    def download(self, identifier):
        state = self.server.state
        with state.lock:
            session = state.authenticate(self.headers.get("Authorization", ""))
            state.cleanup()
            item = state.transfer_for(session, identifier)
            if item["recipient_id"] != session["id"]:
                raise APIError("Seul le destinataire peut recevoir ce fichier.", 403)
            if item["status"] not in {"pending", "downloading"} or not item["stored"]:
                raise APIError("Ce fichier n’est plus disponible.", 410)
            item["status"] = "downloading"
            filename = urllib.parse.quote(item["filename"], safe="")
            source = (state.storage_dir / identifier).open("rb")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(item["size"]))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{filename}")
            self.end_headers()
            shutil.copyfileobj(source, self.wfile, 256 * 1024)
            self.wfile.flush()
            with state.lock:
                item["delivered"] = True
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            with state.lock:
                item["status"] = "pending"
            raise
        finally:
            source.close()


def hotspot_credentials():
    """Same network name and password every time, so phones rejoin it automatically."""
    config = load_config()
    if not (isinstance(config.get("hotspot_ssid"), str) and isinstance(config.get("hotspot_password"), str)):
        config["hotspot_ssid"], config["hotspot_password"] = offline.new_credentials()
        save_config(config)
    return config["hotspot_ssid"], config["hotspot_password"]


def load_config():
    try:
        return json.loads((data_dir() / "config.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(config):
    try:
        folder = data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "config.json").write_text(json.dumps(config, indent=2), "utf-8")
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser(description="WinDrop — partage local et entre réseaux")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--internet", action="store_true", help="ouvrir un tunnel HTTPS public (cloudflared)")
    args = parser.parse_args()
    server = ShareServer((args.host, args.port), ShareState(data_file=data_dir() / "devices.json"))
    print(f"[WinDrop] http://localhost:{server.server_port}", flush=True)
    for address in local_addresses():
        print(f"[{address_label(address)}] http://{address}:{server.server_port}", flush=True)
    if args.internet:
        server.tunnel.on_change = lambda tunnel: tunnel.url and print(f"[Internet] {tunnel.url}", flush=True)
        server.tunnel.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.tunnel.stop()
        server.hotspot.stop()
        server.server_close()
        server.state.close()


if __name__ == "__main__":
    sys.exit(main())
