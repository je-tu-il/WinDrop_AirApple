"""WinDrop: real browser-to-browser sharing on the local network.

Python standard library only. No native AirDrop / BLE emulation.
"""
from __future__ import annotations

import argparse
from functools import lru_cache
import http.server
import ipaddress
import json
import mimetypes
from pathlib import Path
import secrets
import shutil
import socket
import tempfile
import threading
import time
import urllib.parse
from vendor.qrcodegen import QrCode

PORT = 8091
BASE_DIR = Path(__file__).resolve().parent
MAX_FILE_SIZE = 100 * 1024 * 1024
MAX_STORAGE = 500 * 1024 * 1024
PRESENCE_TTL = 45
TRANSFER_TTL = 3600
STATIC_FILES = {"/": "index.html", "/index.html": "index.html", "/app.css": "app.css",
                "/app.js": "app.js", "/icon.svg": "icon.svg", "/app-icon.png": "app-icon.png"}


@lru_cache(maxsize=128)
def connection_qr(link):
    qr = QrCode.encode_text(link, QrCode.Ecc.MEDIUM)
    size = qr.get_size()
    path = " ".join(f"M{x + 4},{y + 4}h1v1h-1z" for y in range(size)
                    for x in range(size) if qr.get_module(x, y))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size + 8} {size + 8}" shape-rendering="crispEdges">'
            f'<rect width="100%" height="100%" fill="white"/><path d="{path}" fill="#172334"/></svg>')


class APIError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def local_addresses():
    """List actual IPv4 interfaces, without making an external network request."""
    try:
        addresses = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        addresses = []
    return sorted({address for address in addresses
                   if not ipaddress.ip_address(address).is_loopback
                   and not ipaddress.ip_address(address).is_link_local})


class ShareState:
    def __init__(self, storage_dir=None):
        self.lock = threading.RLock()
        self.sessions = {}
        self.transfers = {}
        self.storage_dir = Path(storage_dir or tempfile.mkdtemp(prefix="windrop-"))
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.reserved = 0
        self.connect_attempts = {}

    def close(self):
        shutil.rmtree(self.storage_dir, ignore_errors=True)

    def cleanup(self):
        now = time.time()
        for item in self.transfers.values():
            if item["status"] in {"pending", "downloading"} and now - item["created_at"] > TRANSFER_TTL:
                item["status"] = "expired"
            if item["status"] in {"declined", "cancelled", "expired", "completed"}:
                self.remove_file(item)
        for token, session in list(self.sessions.items()):
            if now - session["last_seen"] > TRANSFER_TTL * 8:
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

    def register(self, payload):
        self.cleanup()
        if len(self.sessions) >= 128:
            raise APIError("Trop d’appareils connectés. Réessayez plus tard.", 503)
        name = self.validate_name(payload.get("name", "Mon ordinateur"))
        kind = payload.get("kind", "computer")
        if not isinstance(kind, str) or kind not in {"computer", "phone", "tablet"}:
            raise APIError("Type d’appareil invalide.")
        token = secrets.token_urlsafe(32)
        codes = {session["code"] for session in self.sessions.values()}
        code = str(secrets.randbelow(900000) + 100000)
        while code in codes:
            code = str(secrets.randbelow(900000) + 100000)
        session = {"id": secrets.token_hex(12), "name": name, "kind": kind,
                   "code": code, "peers": set(), "last_seen": time.time()}
        self.sessions[token] = session
        return {"token": token, "device": self.public_device(session), "code": code}

    @staticmethod
    def validate_name(name):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40 or any(ord(c) < 32 for c in name):
            raise APIError("Choisissez un nom de 1 à 40 caractères.")
        return name.strip()

    @staticmethod
    def public_device(session):
        return {key: session[key] for key in ("id", "name", "kind")}

    def snapshot(self, session, port):
        self.cleanup()
        devices = [self.public_device(peer) for peer in self.sessions.values()
                   if peer["id"] in session["peers"] and time.time() - peer["last_seen"] < PRESENCE_TTL]
        transfers = []
        for item in reversed(list(self.transfers.values())):
            if session["id"] in (item["sender_id"], item["recipient_id"]):
                public = {k: v for k, v in item.items() if k not in {"stored", "delivered"}}
                public["direction"] = "sent" if item["sender_id"] == session["id"] else "received"
                transfers.append(public)
        return {"device": self.public_device(session), "code": session["code"],
                "devices": devices, "transfers": transfers,
                "addresses": [f"http://{address}:{port}" for address in local_addresses()],
                "max_file_size": MAX_FILE_SIZE}

    def connect(self, session, code, client_ip):
        now = time.time()
        attempts = self.connect_attempts.setdefault(client_ip, [now, 0])
        if now - attempts[0] > 60:
            attempts[:] = [now, 0]
        attempts[1] += 1
        if attempts[1] > 12:
            raise APIError("Trop de tentatives. Réessayez dans une minute.", 429)
        target = next((s for s in self.sessions.values() if s["code"] == code
                       and now - s["last_seen"] < PRESENCE_TTL), None)
        if not target:
            raise APIError("Code introuvable. Vérifiez le code et gardez l’autre fenêtre ouverte.", 404)
        if target["id"] == session["id"]:
            raise APIError("C’est le code de cet appareil. Saisissez celui de l’autre appareil.")
        session["peers"].add(target["id"])
        target["peers"].add(session["id"])
        return {"device": self.public_device(target)}

    def transfer_for(self, session, identifier):
        item = self.transfers.get(identifier)
        if not item or session["id"] not in (item["sender_id"], item["recipient_id"]):
            raise APIError("Transfert introuvable.", 404)
        return item


class ShareServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, state=None):
        self.state = state or ShareState()
        self.last_cleanup = 0
        try:
            super().__init__(address, CustomHandler)
        except OSError:
            if state is None:
                self.state.close()
            raise

    def service_actions(self):
        if time.monotonic() - self.last_cleanup > 30:
            with self.state.lock:
                self.state.cleanup()
            self.last_cleanup = time.monotonic()


class CustomHandler(http.server.BaseHTTPRequestHandler):
    server_version = "WinDrop/2"

    def setup(self):
        super().setup()
        self.connection.settimeout(60)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
        super().end_headers()

    def send_json(self, payload, status=200):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def check_origin(self):
        origin = self.headers.get("Origin")
        if origin and origin != f"http://{self.headers.get('Host')}":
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
        if length > maximum:
            raise APIError("Fichier trop volumineux (100 Mo maximum par fichier).", 413)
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
                    snapshot = self.server.state.snapshot(session, self.server.server_port)
                self.send_json(snapshot)
                return
            if parsed.path == "/api/qr":
                with self.server.state.lock:
                    session = self.server.state.authenticate(self.headers.get("Authorization", ""))
                    code = session["code"]
                address = urllib.parse.parse_qs(parsed.query).get("address", [""])[0]
                valid = [f"http://{ip}:{self.server.server_port}" for ip in local_addresses()]
                if address not in valid:
                    raise APIError("Adresse de connexion locale invalide.")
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
            self.send_header("Content-Type", media_type + ("; charset=utf-8" if media_type.startswith("text/") or filename.endswith(".js") else ""))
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
            if parsed.path == "/api/session":
                payload = self.read_json()
                with self.server.state.lock:
                    result = self.server.state.register(payload)
                self.send_json(result, 201)
                return
            with self.server.state.lock:
                session = self.server.state.authenticate(self.headers.get("Authorization", ""))
            if parsed.path == "/api/transfers":
                self.upload(session, urllib.parse.parse_qs(parsed.query))
                return
            payload = self.read_json()
            with self.server.state.lock:
                if parsed.path == "/api/connect":
                    result = self.server.state.connect(session, payload.get("code"), self.client_address[0])
                elif parsed.path == "/api/profile":
                    session["name"] = self.server.state.validate_name(payload.get("name"))
                    result = {"device": self.server.state.public_device(session)}
                else:
                    parts = parsed.path.strip("/").split("/")
                    if len(parts) != 4 or parts[:2] != ["api", "transfers"]:
                        raise APIError("Action introuvable.", 404)
                    item = self.server.state.transfer_for(session, parts[2])
                    action = parts[3]
                    if action == "cancel" and session["id"] == item["sender_id"] and item["status"] == "pending":
                        item["status"] = "cancelled"
                    elif action == "decline" and session["id"] == item["recipient_id"] and item["status"] == "pending":
                        item["status"] = "declined"
                    elif action == "complete" and session["id"] == item["recipient_id"] and item["status"] == "downloading" and item.get("delivered"):
                        item["status"] = "completed"
                    else:
                        raise APIError("Cette action n’est plus disponible pour ce transfert.", 409)
                    self.server.state.remove_file(item)
                    result = {"status": item["status"]}
            self.send_json(result)
        except APIError as error:
            self.close_connection = True
            self.send_json({"error": str(error)}, error.status)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def upload(self, session, query):
        size = self.content_length(MAX_FILE_SIZE)
        filename = query.get("filename", [""])[0]
        if not filename or len(filename) > 240 or any(c in filename for c in "/\\") or any(ord(c) < 32 for c in filename):
            raise APIError("Nom de fichier invalide.")
        state = self.server.state
        with state.lock:
            state.cleanup()
            target = next((s for s in state.sessions.values() if s["id"] == query.get("target_id", [""])[0]), None)
            if not target or target["id"] not in session["peers"] or time.time() - target["last_seen"] >= PRESENCE_TTL:
                raise APIError("Cet appareil est déconnecté. Reconnectez-le avant l’envoi.", 409)
            if state.reserved + size > MAX_STORAGE:
                raise APIError("L’espace temporaire est plein. Terminez les transferts en attente.", 507)
            identifier = secrets.token_hex(16)
            state.reserved += size
        path = state.storage_dir / identifier
        try:
            with path.open("xb") as output:
                remaining = size
                while remaining:
                    chunk = self.rfile.read(min(256 * 1024, remaining))
                    if not chunk:
                        raise APIError("Envoi interrompu. Réessayez.")
                    output.write(chunk)
                    remaining -= len(chunk)
            with state.lock:
                state.transfers[identifier] = {"id": identifier, "filename": filename, "size": size,
                    "sender_id": session["id"], "sender_name": session["name"],
                    "recipient_id": target["id"], "recipient_name": target["name"],
                    "created_at": time.time(), "status": "pending", "stored": True}
        except BaseException:
            path.unlink(missing_ok=True)
            with state.lock:
                state.reserved -= size
            raise
        self.send_json({"id": identifier, "status": "pending"}, 201)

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


def main():
    parser = argparse.ArgumentParser(description="WinDrop — partage local")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--host", default="0.0.0.0")
    args = parser.parse_args()
    server = ShareServer((args.host, args.port))
    print(f"[WinDrop] http://localhost:{server.server_port}", flush=True)
    for address in local_addresses():
        print(f"[Reseau local] http://{address}:{server.server_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        server.state.close()


if __name__ == "__main__":
    main()
