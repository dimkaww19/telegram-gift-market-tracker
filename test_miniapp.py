import hashlib
import hmac
import json
import sqlite3
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import miniapp
from tracker import init_db, register_subscriber


def signed_data(token="test-token", user_id=42, now=None):
    now = int(time.time()) if now is None else now
    parts = {"auth_date": str(now), "user": json.dumps({"id": user_id}, separators=(",", ":"))}
    check = "\n".join(f"{key}={value}" for key, value in sorted(parts.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    parts["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(parts)


class MiniAppTests(unittest.TestCase):
    def test_signed_owner_and_expiry(self):
        data = signed_data(now=1_000_000)
        self.assertTrue(miniapp.valid_telegram_user(data, "test-token", 42, now=1_000_001))
        self.assertFalse(miniapp.valid_telegram_user(data, "test-token", 43, now=1_000_001))
        self.assertFalse(miniapp.valid_telegram_user(data, "wrong-token", 42, now=1_000_001))
        self.assertFalse(miniapp.valid_telegram_user(data, "test-token", 42, now=1_100_000))

    def test_owner_can_change_watch_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            old_path = miniapp.DB_PATH
            miniapp.DB_PATH = Path(temp) / "state.sqlite3"
            try:
                with closing(sqlite3.connect(miniapp.DB_PATH)) as db:
                    init_db(db)
                    register_subscriber(db, 42)
                pattern_file = Path(temp) / "pattern.webp"
                pattern_file.write_bytes(b"RIFF\x00\x00\x00\x00WEBPsample")
                server = miniapp.start_server("test-token", 42, [SimpleNamespace(id=123, title="Big Year", availability_resale=8)], port=0,
                                              load_options=lambda gift_id: {"backdrops": [{"id": "10", "name": "Emerald"}], "patterns": []},
                                              load_pattern=lambda pattern_id: pattern_file if pattern_id == 20 else None)
                try:
                    base = f"http://127.0.0.1:{server.server_port}"
                    with urllib.request.urlopen(base + "/") as response:
                        self.assertIn(b"app.js", response.read())
                    with self.assertRaises(urllib.error.HTTPError) as denied:
                        urllib.request.urlopen(base + "/api/state")
                    self.assertEqual(denied.exception.code, 403)
                    auth = {"Authorization": "tma " + signed_data()}
                    request = urllib.request.Request(base + "/api/watch", data=json.dumps({"mode": "gift", "id": "123", "enabled": True}).encode(), headers={**auth, "Content-Type": "application/json"})
                    with urllib.request.urlopen(request) as response:
                        self.assertTrue(json.load(response)["ok"])
                    with urllib.request.urlopen(urllib.request.Request(base + "/api/state", headers=auth)) as response:
                        self.assertEqual(json.load(response)["selected"], ["123"])
                    request = urllib.request.Request(base + "/api/watch", data=json.dumps({"mode": "all_currency", "currency": "stars"}).encode(), headers={**auth, "Content-Type": "application/json"})
                    with urllib.request.urlopen(request) as response:
                        self.assertTrue(json.load(response)["ok"])
                    with urllib.request.urlopen(urllib.request.Request(base + "/api/state", headers=auth)) as response:
                        self.assertEqual(json.load(response)["all_currency"], "stars")
                    with urllib.request.urlopen(urllib.request.Request(base + "/api/recent", headers=auth)) as response:
                        self.assertEqual(json.load(response)["listings"], 0)
                    request = urllib.request.Request(base + "/api/watch", data=json.dumps({"mode": "scanning", "enabled": False}).encode(), headers={**auth, "Content-Type": "application/json"})
                    with urllib.request.urlopen(request) as response:
                        self.assertTrue(json.load(response)["ok"])
                    with urllib.request.urlopen(urllib.request.Request(base + "/api/state", headers=auth)) as response:
                        self.assertFalse(json.load(response)["scanning"])
                    request = urllib.request.Request(base + "/api/watch", data=json.dumps({"mode": "all_limits", "all_max_ton": "7", "all_max_stars": "125"}).encode(), headers={**auth, "Content-Type": "application/json"})
                    with urllib.request.urlopen(request) as response:
                        self.assertTrue(json.load(response)["ok"])
                    with urllib.request.urlopen(urllib.request.Request(base + "/api/state", headers=auth)) as response:
                        self.assertEqual(json.load(response)["all_max_stars"], "125")
                    request = urllib.request.Request(base + "/api/watch", data=json.dumps({"mode": "all_limits", "all_max_stars": "124"}).encode(), headers={**auth, "Content-Type": "application/json"})
                    with self.assertRaises(urllib.error.HTTPError) as invalid:
                        urllib.request.urlopen(request)
                    self.assertEqual(invalid.exception.code, 400)
                    with urllib.request.urlopen(urllib.request.Request(base + "/api/attributes?id=123", headers=auth)) as response:
                        self.assertEqual(json.load(response)["backdrops"][0]["name"], "Emerald")
                    with urllib.request.urlopen(base + "/patterns/20") as response:
                        self.assertEqual(response.headers["Content-Type"], "image/webp")
                    payload = {"id": "123", "max_ton": "1.5", "max_stars": "", "backdrop_id": "10", "pattern_id": "", "currency": "ton"}
                    request = urllib.request.Request(base + "/api/filter", data=json.dumps(payload).encode(), headers={**auth, "Content-Type": "application/json"})
                    with urllib.request.urlopen(request) as response:
                        self.assertTrue(json.load(response)["ok"])
                    with urllib.request.urlopen(urllib.request.Request(base + "/api/state", headers=auth)) as response:
                        saved_filter = json.load(response)["filters"]["123"]
                        self.assertEqual(saved_filter["max_ton"], "1.5")
                        self.assertEqual(saved_filter["currency"], "ton")
                finally:
                    server.shutdown()
                    server.server_close()
            finally:
                miniapp.DB_PATH = old_path

    def test_public_feed_server_exposes_only_recent_data(self):
        with tempfile.TemporaryDirectory() as temp:
            old_path = miniapp.DB_PATH
            miniapp.DB_PATH = Path(temp) / "state.sqlite3"
            try:
                with closing(sqlite3.connect(miniapp.DB_PATH)) as db:
                    init_db(db)
                    register_subscriber(db, 42)
                gifts = [SimpleNamespace(id=123, title="Big Year", availability_resale=8)]
                server = miniapp.start_feed_server("test-token", gifts, port=0)
                try:
                    base = f"http://127.0.0.1:{server.server_port}"
                    with urllib.request.urlopen(base + "/api/recent") as response:
                        self.assertEqual(json.load(response)["listings"], 0)
                        self.assertEqual(response.headers["Access-Control-Allow-Origin"], "https://dimkaww19.github.io")
                    with self.assertRaises(urllib.error.HTTPError) as denied:
                        urllib.request.urlopen(base + "/api/watch")
                    self.assertEqual(denied.exception.code, 404)
                    with self.assertRaises(urllib.error.HTTPError) as denied:
                        urllib.request.urlopen(base + "/api/settings")
                    self.assertEqual(denied.exception.code, 403)
                    auth = {"Authorization": "tma " + signed_data()}
                    payload = {"v": 1, "all": True, "scanning": True, "all_currency": "ton",
                               "all_min_ton": "100", "all_min_stars": "125", "all_max_ton": "", "all_max_stars": "",
                               "selected": [], "filters": {}}
                    request = urllib.request.Request(base + "/api/apply", data=json.dumps(payload).encode(),
                        headers={**auth, "Content-Type": "application/json", "Origin": "https://dimkaww19.github.io"})
                    with urllib.request.urlopen(request) as response:
                        saved = json.load(response)
                        self.assertEqual(saved["all_currency"], "ton")
                        self.assertEqual(saved["all_min_ton"], "100")
                        self.assertEqual(response.headers["Access-Control-Allow-Origin"], "https://dimkaww19.github.io")
                    with urllib.request.urlopen(urllib.request.Request(base + "/api/settings", headers=auth)) as response:
                        reloaded = json.load(response)
                        self.assertEqual(reloaded["all_currency"], "ton")
                        self.assertEqual(reloaded["all_min_ton"], "100")
                        self.assertEqual(reloaded["all_min_stars"], "125")
                    request = urllib.request.Request(base + "/api/apply", data=json.dumps(payload).encode(),
                        headers={"Content-Type": "application/json"})
                    with self.assertRaises(urllib.error.HTTPError) as denied:
                        urllib.request.urlopen(request)
                    self.assertEqual(denied.exception.code, 403)
                    request = urllib.request.Request(base + "/api/apply", method="OPTIONS",
                        headers={"Origin": "https://dimkaww19.github.io",
                                 "Access-Control-Request-Headers": "authorization,content-type"})
                    with urllib.request.urlopen(request) as response:
                        self.assertEqual(response.status, 204)
                        self.assertIn("Authorization", response.headers["Access-Control-Allow-Headers"])
                finally:
                    server.shutdown()
                    server.server_close()
            finally:
                miniapp.DB_PATH = old_path


if __name__ == "__main__":
    unittest.main()
