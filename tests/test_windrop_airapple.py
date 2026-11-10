"""HTTP integration tests: real bytes, pairing, permissions and lifecycle."""
import http.client
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.parse

import server


class TestWinDrop(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = server.ShareState(self.temp.name)
        self.httpd = server.ShareServer(("127.0.0.1", 0), self.state)
        self.worker = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        self.quiet = patch.object(server.CustomHandler, "log_message", lambda *args: None)
        self.quiet.start()
        self.worker.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.worker.join(timeout=2)
        self.quiet.stop()
        self.temp.cleanup()

    def request(self, path, method="GET", payload=None, token=None, raw=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        request_headers = dict(headers or {})
        if token:
            request_headers["Authorization"] = f"Bearer {token}"
        body = raw
        if payload is not None:
            body = json.dumps(payload).encode()
            request_headers["Content-Type"] = "application/json"
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        status, response_headers = response.status, dict(response.getheaders())
        data = response.read()
        connection.close()
        if "application/json" in response_headers.get("Content-Type", ""):
            data = json.loads(data)
        return status, data, response_headers

    def register(self, name="Mon PC", kind="computer"):
        status, data, _ = self.request("/api/session", "POST", {"name": name, "kind": kind})
        self.assertEqual(status, 201)
        return data

    def pair(self):
        sender = self.register()
        receiver = self.register("Mon iPhone", "phone")
        status, _, _ = self.request("/api/connect", "POST", {"code": receiver["code"]}, sender["token"])
        self.assertEqual(status, 200)
        return sender, receiver

    def upload(self, sender, receiver, data=b"WinDrop\x00\xff\n", filename="Pr\u00e9sentation.pdf"):
        query = urllib.parse.urlencode({"target_id": receiver["device"]["id"], "filename": filename})
        return self.request(f"/api/transfers?{query}", "POST", token=sender["token"], raw=data)

    def test_health_and_only_public_assets(self):
        self.assertEqual(self.request("/health")[1]["status"], "healthy")
        for path in ("/", "/app.js", "/app.css", "/icon.svg"):
            with self.subTest(path=path):
                status, data, headers = self.request(path)
                self.assertEqual(status, 200)
                self.assertTrue(data)
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        for path in ("/server.py", "/tests/test_windrop_airapple.py", "/.review/original/index.html", "/../server.py", "/venv/"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 404)

    def test_no_fictional_devices_and_authenticated_state(self):
        self.assertEqual(self.request("/api/state")[0], 401)
        session = self.register()
        status, snapshot, _ = self.request("/api/state", token=session["token"])
        self.assertEqual(status, 200)
        self.assertEqual(snapshot["devices"], [])
        self.assertEqual(snapshot["transfers"], [])
        self.assertEqual(len(snapshot["code"]), 6)
        self.assertNotIn("token", snapshot["device"])

    def test_pairing_is_mutual_and_only_pairs_are_visible(self):
        sender, receiver = self.pair()
        stranger = self.register("Autre appareil")
        for owner, peer in ((sender, receiver), (receiver, sender)):
            snapshot = self.request("/api/state", token=owner["token"])[1]
            self.assertEqual([d["id"] for d in snapshot["devices"]], [peer["device"]["id"]])
        self.assertEqual(self.request("/api/state", token=stranger["token"])[1]["devices"], [])

    def test_real_binary_round_trip_and_cleanup(self):
        sender, receiver = self.pair()
        original = bytes(range(256)) * 4096
        status, transfer, _ = self.upload(sender, receiver, original)
        self.assertEqual(status, 201)
        identifier = transfer["id"]
        self.assertEqual(transfer["status"], "pending")
        self.assertEqual(self.state.reserved, len(original))
        inbox = self.request("/api/state", token=receiver["token"])[1]["transfers"][0]
        self.assertEqual(inbox["direction"], "received")
        self.assertEqual(inbox["sender_name"], "Mon PC")
        self.assertNotIn("stored", inbox)
        status, downloaded, headers = self.request(f"/api/transfers/{identifier}/download", token=receiver["token"])
        self.assertEqual(status, 200)
        self.assertEqual(downloaded, original)
        self.assertIn("Pr%C3%A9sentation.pdf", headers["Content-Disposition"])
        status, result, _ = self.request(f"/api/transfers/{identifier}/complete", "POST", {}, receiver["token"])
        self.assertEqual((status, result["status"]), (200, "completed"))
        self.assertEqual(self.state.reserved, 0)
        self.assertFalse((Path(self.temp.name) / identifier).exists())
        self.assertEqual(self.request("/api/state", token=sender["token"])[1]["transfers"][0]["status"], "completed")
        self.assertEqual(self.request(f"/api/transfers/{identifier}/download", token=receiver["token"])[0], 410)

    def test_zero_byte_file(self):
        sender, receiver = self.pair()
        status, transfer, _ = self.upload(sender, receiver, b"", "vide.txt")
        self.assertEqual(status, 201)
        self.assertEqual(self.request(f"/api/transfers/{transfer['id']}/download", token=receiver["token"])[1], b"")

    def test_unpaired_and_offline_target_rejected(self):
        sender, receiver = self.register(), self.register("Autre")
        self.assertEqual(self.upload(sender, receiver)[0], 409)
        self.request("/api/connect", "POST", {"code": receiver["code"]}, sender["token"])
        self.state.sessions[receiver["token"]]["last_seen"] -= server.PRESENCE_TTL + 1
        self.assertEqual(self.upload(sender, receiver)[0], 409)
        self.assertEqual(self.request("/api/state", token=sender["token"])[1]["devices"], [])
        self.assertEqual(self.state.reserved, 0)

    def test_transfer_permissions_and_no_premature_success(self):
        sender, receiver = self.pair()
        outsider = self.register("Autre")
        identifier = self.upload(sender, receiver)[1]["id"]
        route = f"/api/transfers/{identifier}"
        self.assertEqual(self.request(route + "/download", token=outsider["token"])[0], 404)
        self.assertEqual(self.request(route + "/download", token=sender["token"])[0], 403)
        self.assertEqual(self.request(route + "/complete", "POST", {}, receiver["token"])[0], 409)
        self.assertEqual(self.request(route + "/decline", "POST", {}, sender["token"])[0], 409)
        self.assertEqual(self.request(route + "/cancel", "POST", {}, receiver["token"])[0], 409)
        self.assertEqual(self.request("/api/state", token=outsider["token"])[1]["transfers"], [])
        self.assertEqual(self.state.transfers[identifier]["status"], "pending")

    def test_decline_cancel_and_expiration_release_storage(self):
        sender, receiver = self.pair()
        for action, owner, expected in (("decline", receiver, "declined"), ("cancel", sender, "cancelled")):
            identifier = self.upload(sender, receiver)[1]["id"]
            status, result, _ = self.request(f"/api/transfers/{identifier}/{action}", "POST", {}, owner["token"])
            self.assertEqual((status, result["status"]), (200, expected))
            self.assertEqual(self.state.reserved, 0)
            self.assertFalse((Path(self.temp.name) / identifier).exists())
        identifier = self.upload(sender, receiver)[1]["id"]
        self.state.transfers[identifier]["created_at"] -= server.TRANSFER_TTL + 1
        self.state.cleanup()
        self.assertEqual(self.state.transfers[identifier]["status"], "expired")
        self.assertEqual(self.state.reserved, 0)

    def test_input_validation_and_legacy_fake_endpoint_removed(self):
        for body in ({"name": ""}, {"name": "x" * 41}, {"name": "a\n"}, {"name": []}, {"kind": []}):
            with self.subTest(body=body):
                self.assertEqual(self.request("/api/session", "POST", body)[0], 400)
        self.assertEqual(self.request("/api/session", "POST", raw=b"not json")[0], 400)
        self.assertEqual(self.request("/api/session", "POST", payload=[])[0], 400)
        sender, receiver = self.pair()
        for name in ("../secret", "x\\secret", "evil\r\n.txt", "x" * 241):
            self.assertEqual(self.upload(sender, receiver, filename=name)[0], 400)
        self.assertEqual(self.request("/api/send_file", "POST", {"filename": "fake.pdf"}, sender["token"])[0], 404)
        self.assertFalse(self.state.transfers)

    def test_origin_and_file_size_and_storage_limits(self):
        self.assertEqual(self.request("/api/session", "POST", {}, headers={"Origin": "https://untrusted.invalid"})[0], 403)
        sender, receiver = self.pair()
        with patch.object(server, "MAX_FILE_SIZE", 4):
            self.assertEqual(self.upload(sender, receiver, b"12345")[0], 413)
        with patch.object(server, "MAX_STORAGE", 4):
            self.assertEqual(self.upload(sender, receiver, b"12345")[0], 507)
        self.assertEqual(self.state.reserved, 0)
        self.assertEqual(list(Path(self.temp.name).iterdir()), [])

    def test_pairing_validation_and_attempt_limit(self):
        session = self.register()
        self.assertEqual(self.request("/api/connect", "POST", {"code": session["code"]}, session["token"])[0], 400)
        for _ in range(11):
            self.assertEqual(self.request("/api/connect", "POST", {"code": "000000"}, session["token"])[0], 404)
        self.assertEqual(self.request("/api/connect", "POST", {"code": "000000"}, session["token"])[0], 429)

    def test_profile_and_reload_preserve_session_history(self):
        sender, receiver = self.pair()
        status, _, _ = self.request("/api/profile", "POST", {"name": "PC du salon"}, sender["token"])
        self.assertEqual(status, 200)
        self.upload(sender, receiver)
        snapshot = self.request("/api/state", token=sender["token"])[1]
        self.assertEqual(snapshot["device"]["name"], "PC du salon")
        self.assertEqual(snapshot["transfers"][0]["sender_name"], "PC du salon")
        self.assertEqual(len(self.request("/api/state", token=sender["token"])[1]["transfers"]), 1)

    def test_qr_only_encodes_own_local_connection(self):
        session = self.register()
        self.assertEqual(self.request("/api/qr")[0], 401)
        with patch.object(server, "local_addresses", return_value=["192.168.1.2"]):
            address = f"http://192.168.1.2:{self.httpd.server_port}"
            route = "/api/qr?" + urllib.parse.urlencode({"address": address})
            status, result, _ = self.request(route, token=session["token"])
            self.assertEqual(status, 200)
            self.assertIn('shape-rendering="crispEdges"', result["svg"])
            self.assertIn('<rect width="100%" height="100%" fill="white"/>', result["svg"])
            with patch.object(server, "connection_qr", return_value="qr") as encoder:
                self.request(route, token=session["token"])
                encoder.assert_called_once_with(f"{address}/#connect={session['code']}")
            self.assertEqual(self.request("/api/qr?address=https://example.com", token=session["token"])[0], 400)

    def test_interrupted_upload_does_not_leave_files_or_reserved_space(self):
        sender, receiver = self.pair()
        query = urllib.parse.urlencode({"target_id": receiver["device"]["id"], "filename": "interrompu.txt"})
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        connection.request("POST", f"/api/transfers?{query}", body=b"abc", headers={
            "Content-Length": "8", "Authorization": f"Bearer {sender['token']}"})
        connection.sock.shutdown(socket.SHUT_WR)
        response = connection.getresponse()
        self.assertEqual(response.status, 400)
        response.read()
        connection.close()
        self.assertEqual(self.state.reserved, 0)
        self.assertEqual(list(Path(self.temp.name).iterdir()), [])
        self.assertFalse(self.state.transfers)


if __name__ == "__main__":
    unittest.main()
