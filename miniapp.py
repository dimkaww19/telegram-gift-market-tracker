"""Owner-only Telegram Mini App served from the local tracker process."""

import hashlib
import hmac
import json
import logging
import queue
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tracker import DB_PATH, all_currency_for, all_limits_for, filter_for, gift_name, image_path, recent_feed_payload, save_all_currency, save_all_limits, save_filter, save_scanning, save_setting, scanning_for, setting, watched_ids

LOG = logging.getLogger("gift_tracker.miniapp")
ROOT = Path(__file__).parent
ASSETS = {"/": ("web/index.html", "text/html; charset=utf-8"),
          "/app.css": ("web/app.css", "text/css; charset=utf-8"),
          "/app.js": ("web/app.js", "text/javascript; charset=utf-8"),
          "/theme.css": ("web/theme.css", "text/css; charset=utf-8"),
          "/gift-placeholder.svg": ("web/gift-placeholder.svg", "image/svg+xml")}


def telegram_user_id(init_data: str, bot_token: str, now: int | None = None) -> int | None:
    try:
        parts = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
        supplied_hash = parts.pop("hash")
        auth_date = int(parts["auth_date"])
        timestamp = int(time.time()) if now is None else now
        if not (0 <= timestamp - auth_date <= 86400):
            return False
        check = "\n".join(f"{key}={value}" for key, value in sorted(parts.items()))
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(supplied_hash, expected):
            return False
        user = json.loads(parts["user"])
        return int(user["id"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None


def valid_telegram_user(init_data: str, bot_token: str, owner_id: int, now: int | None = None) -> bool:
    return telegram_user_id(init_data, bot_token, now) == owner_id


def make_handler(bot_token: str, owner_id: int, gifts: list, load_options=None, load_pattern=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            LOG.debug(fmt, *args)

        def send_json(self, status: int, data: dict):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def authorized_user_id(self) -> int | None:
            header = self.headers.get("Authorization", "")
            user_id = telegram_user_id(header[4:], bot_token) if header.startswith("tma ") else None
            if user_id is None:
                return None
            with closing(sqlite3.connect(DB_PATH, timeout=5)) as db:
                registered = db.execute("SELECT 1 FROM subscribers WHERE user_id = ?", (user_id,)).fetchone()
            return user_id if registered else None

        def send_image(self, file: Path):
            content_type = {"webp": "image/webp", "png": "image/png", "jpg": "image/jpeg", "gif": "image/gif"}[file.suffix[1:]]
            body = file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path in ASSETS:
                filename, content_type = ASSETS[path]
                body = (ROOT / filename).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
                return
            if path.startswith("/images/"):
                try:
                    gift_id = int(path.removeprefix("/images/"))
                    if gift_id not in {g.id for g in gifts}:
                        raise ValueError
                    file = image_path(gift_id)
                    if not file:
                        raise ValueError
                except ValueError:
                    self.send_json(404, {"error": "Изображение не найдено"})
                    return
                self.send_image(file)
                return
            if path.startswith("/patterns/"):
                try:
                    pattern_id = int(path.removeprefix("/patterns/"))
                    file = load_pattern(pattern_id) if load_pattern else None
                    if not file:
                        raise ValueError
                except (ValueError, TimeoutError):
                    self.send_json(404, {"error": "Изображение узора недоступно"})
                    return
                except Exception:
                    LOG.exception("Could not load pattern %s", path)
                    self.send_json(502, {"error": "Не удалось загрузить узор"})
                    return
                self.send_image(file)
                return
            if path == "/api/attributes":
                if self.authorized_user_id() is None:
                    self.send_json(403, {"error": "Нет доступа"})
                    return
                try:
                    gift_id = int(urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)["id"][0])
                    if gift_id not in {g.id for g in gifts}:
                        raise ValueError
                except (ValueError, KeyError, IndexError):
                    self.send_json(400, {"error": "Подарок не найден"})
                    return
                try:
                    self.send_json(200, load_options(gift_id) if load_options else {"backdrops": [], "patterns": []})
                except Exception:
                    LOG.exception("Could not load gift attributes for %s", gift_id)
                    self.send_json(502, {"error": "Не удалось загрузить фоны и узоры из Telegram"})
                return
            if path == "/api/recent":
                if self.authorized_user_id() is None:
                    self.send_json(403, {"error": "Нет доступа"})
                    return
                with closing(sqlite3.connect(DB_PATH, timeout=5)) as db:
                    self.send_json(200, recent_feed_payload(db))
                return
            if path != "/api/state":
                self.send_json(404, {"error": "Не найдено"})
                return
            user_id = self.authorized_user_id()
            if user_id is None:
                self.send_json(403, {"error": "Открой мини‑апп через своего Telegram‑бота"})
                return
            with closing(sqlite3.connect(DB_PATH, timeout=5)) as db:
                selected = watched_ids(db, user_id)
                all_on = setting(db, "all", user_id=user_id) == "1"
                scanning = scanning_for(db, user_id)
                all_currency = all_currency_for(db, user_id)
                all_limits = all_limits_for(db, user_id)
                listings = db.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
                filters = {str(g.id): filter_for(db, g.id, user_id) for g in gifts}
            self.send_json(200, {"all": all_on, "scanning": scanning,
                                 "all_currency": all_currency, **all_limits,
                                 "selected": [str(gift_id) for gift_id in sorted(selected)],
                                 "listings": listings,
                                 "filters": filters,
                                 "gifts": [{"id": str(g.id), "name": gift_name(g),
                                            "count": getattr(g, "availability_resale", 0) or 0,
                                            "image": f"/images/{g.id}" if image_path(g.id) else None}
                                           for g in list(gifts)]})

        def do_POST(self):
            if self.path not in ("/api/watch", "/api/filter"):
                self.send_json(404, {"error": "Не найдено"})
                return
            user_id = self.authorized_user_id()
            if user_id is None:
                self.send_json(403, {"error": "Нет доступа"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if self.headers.get("Content-Type", "").split(";", 1)[0] != "application/json" or not 1 <= length <= 1024:
                    raise ValueError("Неверный запрос")
                data = json.loads(self.rfile.read(length))
                if self.path == "/api/filter":
                    gift_id = int(data["id"])
                    if gift_id not in {g.id for g in gifts}:
                        raise ValueError("Подарок не найден")
                    with closing(sqlite3.connect(DB_PATH, timeout=5)) as db:
                        save_filter(db, user_id, gift_id, data)
                    self.send_json(200, {"ok": True})
                    return
                mode = data["mode"]
                if mode == "all_currency" and data.get("currency") in ("all", "ton", "stars"):
                    with closing(sqlite3.connect(DB_PATH, timeout=5)) as db:
                        save_all_currency(db, user_id, data["currency"])
                elif mode == "all_limits":
                    with closing(sqlite3.connect(DB_PATH, timeout=5)) as db:
                        save_all_limits(db, user_id, data)
                elif mode == "scanning" and type(data.get("enabled")) is bool:
                    with closing(sqlite3.connect(DB_PATH, timeout=5)) as db:
                        save_scanning(db, user_id, data["enabled"])
                elif mode == "all" and type(data.get("enabled")) is bool:
                    with closing(sqlite3.connect(DB_PATH, timeout=5)) as db:
                        save_setting(db, "all", "1" if data["enabled"] else "0", user_id=user_id)
                elif mode == "gift" and type(data.get("enabled")) is bool:
                    gift_id = int(data["id"])
                    if gift_id not in {g.id for g in list(gifts)}:
                        raise ValueError("Подарок не найден")
                    with closing(sqlite3.connect(DB_PATH, timeout=5)) as db:
                        if data["enabled"]:
                            db.execute("INSERT OR IGNORE INTO user_watched VALUES (?, ?)", (user_id, gift_id))
                        else:
                            db.execute("DELETE FROM user_watched WHERE user_id = ? AND gift_id = ?", (user_id, gift_id))
                        db.execute("INSERT OR REPLACE INTO user_settings VALUES (?, 'all', '0')", (user_id,))
                        db.commit()
                else:
                    raise ValueError("Неверный режим")
            except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
                self.send_json(400, {"error": str(exc)})
                return
            self.send_json(200, {"ok": True})

    return Handler


def start_server(bot_token: str, owner_id: int, gifts: list, port: int = 8765, load_options=None, load_pattern=None):
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(bot_token, owner_id, gifts, load_options, load_pattern))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def start_feed_server(bot_token: str, gifts: list, port: int = 8767):
    """Expose the public feed and signed per-user settings through a tunnel."""
    class FeedHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            LOG.debug(fmt, *args)

        def send_json(self, status, data):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "https://dimkaww19.github.io")
            self.send_header("Vary", "Origin")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def authorized_user_id(self):
            header = self.headers.get("Authorization", "")
            user_id = telegram_user_id(header[4:], bot_token) if header.startswith("tma ") else None
            if not isinstance(user_id, int) or isinstance(user_id, bool):
                return None
            with closing(sqlite3.connect(DB_PATH, timeout=5)) as db:
                found = db.execute("SELECT 1 FROM subscribers WHERE user_id = ?", (user_id,)).fetchone()
            return user_id if found else None

        def do_OPTIONS(self):
            if urllib.parse.urlsplit(self.path).path not in ("/api/settings", "/api/apply"):
                self.send_error(404)
                return
            if self.headers.get("Origin") != "https://dimkaww19.github.io":
                self.send_error(403)
                return
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "https://dimkaww19.github.io")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Vary", "Origin")
            self.end_headers()

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/api/settings":
                user_id = self.authorized_user_id()
                if user_id is None:
                    self.send_json(403, {"error": "Нет доступа"})
                    return
                with closing(sqlite3.connect(DB_PATH, timeout=5)) as db:
                    from tracker import webapp_settings
                    self.send_json(200, webapp_settings(db, gifts, user_id))
                return
            if path != "/api/recent":
                self.send_error(404)
                return
            with closing(sqlite3.connect(DB_PATH, timeout=5)) as db:
                self.send_json(200, recent_feed_payload(db))

        def do_POST(self):
            if urllib.parse.urlsplit(self.path).path != "/api/apply":
                self.send_error(404)
                return
            user_id = self.authorized_user_id()
            if user_id is None:
                self.send_json(403, {"error": "Нет доступа"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if self.headers.get("Content-Type", "").split(";", 1)[0] != "application/json" or not 1 <= size <= 4096:
                    raise ValueError("Неверный запрос")
                raw = self.rfile.read(size).decode("utf-8")
                from tracker import apply_webapp_settings, webapp_settings
                with closing(sqlite3.connect(DB_PATH, timeout=5)) as db:
                    apply_webapp_settings(db, gifts, user_id, raw)
                    result = webapp_settings(db, gifts, user_id)
            except (ValueError, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                self.send_json(400, {"error": str(exc)})
                return
            self.send_json(200, result)

    server = ThreadingHTTPServer(("127.0.0.1", port), FeedHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def start_tunnel(port: int = 8765, timeout: int = 45):
    binary = ROOT / "tools" / "cloudflared.exe"
    executable = str(binary) if binary.exists() else shutil.which("cloudflared")
    if not executable:
        raise RuntimeError("cloudflared.exe не найден. Запусти Старт.bat для установки.")
    flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    process = subprocess.Popen([executable, "tunnel", "--no-autoupdate", "--protocol", "http2",
                                "--url", f"http://127.0.0.1:{port}"],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, errors="replace", creationflags=flags)
    messages = queue.Queue()

    def read_output():
        for line in process.stdout:
            LOG.info("cloudflared: %s", line.rstrip())
            match = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if match:
                messages.put(match.group(0))
        messages.put(None)

    threading.Thread(target=read_output, daemon=True).start()
    try:
        url = messages.get(timeout=timeout)
    except queue.Empty:
        process.terminate()
        raise RuntimeError("Туннель не выдал HTTPS‑адрес за 45 секунд")
    if not url:
        raise RuntimeError("Не удалось запустить HTTPS‑туннель")
    return process, url


def wait_for_tunnel(process, url: str, timeout: int = 20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("HTTPS‑туннель завершился до подключения")
        try:
            with urllib.request.urlopen(url, timeout=4) as response:
                if response.status == 200:
                    return True
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(1)
    LOG.warning("Не удалось проверить HTTPS‑адрес из этого компьютера: %s", url)
    return False


def set_menu_button(bot_token: str, owner_id: int | None, url: str | None):
    menu = {"type": "web_app", "text": "Маркет", "web_app": {"url": url}} if url else {"type": "commands"}
    args = {"menu_button": menu}
    if owner_id is not None:
        args["chat_id"] = owner_id
    payload = json.dumps(args).encode()
    request = urllib.request.Request(f"https://api.telegram.org/bot{bot_token}/setChatMenuButton",
                                     data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.load(response)
    except urllib.error.URLError:
        raise RuntimeError("Не удалось настроить кнопку мини‑аппа через Telegram Bot API") from None
    if not result.get("ok"):
        raise RuntimeError("Telegram не принял кнопку мини‑аппа")
