"""Local visual preview of the Mini App, with sample data only."""

import json
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).parent
GIFTS = [
    {"id": "1", "name": "Plush Pepe", "count": 248, "image": "demo/plushpepe.webp"},
    {"id": "2", "name": "Heart Locket", "count": 91, "image": "demo/heartlocket.webp"},
    {"id": "3", "name": "Eternal Rose", "count": 56, "image": "demo/eternalrose.webp"},
    {"id": "4", "name": "Durov's Cap", "count": 134, "image": "demo/durovscap.webp"},
]
state = {"all": False, "scanning": True, "all_currency": "all", "all_max_ton": "", "all_max_stars": "",
         "selected": ["1"], "listings": 529, "filters": {}, "gifts": GIFTS}


class PreviewHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send_body(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status, data):
        self.send_body(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_GET(self):
        if self.path == "/api/state":
            self.send_json(200, state)
        elif self.path.startswith("/api/attributes?"):
            self.send_json(200, {"backdrops": [{"id": "10", "name": "Изумрудный", "center": "#42776d", "edge": "#142f35"},
                                                {"id": "11", "name": "Синий", "center": "#4b75aa", "edge": "#1c2b54"},
                                                {"id": "12", "name": "Золотой", "center": "#ad8746", "edge": "#43321c"}],
                                 "patterns": [{"id": "20", "name": "Звёзды", "image": "demo/stars.svg"},
                                              {"id": "21", "name": "Цветы", "image": "demo/flowers.svg"}]})
        elif self.path == "/":
            page = (ROOT / "web/index.html").read_text(encoding="utf-8")
            page = page.replace(
                '<script src="app.js" defer></script>',
                '<script>window.Telegram={WebApp:{initData:"preview",ready(){},expand(){}}};</script>\n'
                '<script src="app.js" defer></script>',
            )
            page = page.replace("МАРКЕТ / ТРЕКЕР <span>", "ДЕМО · БЕЗ TELEGRAM <span>")
            self.send_body(200, page.encode(), "text/html; charset=utf-8")
        elif self.path in ("/app.css", "/theme.css", "/app.js", "/gift-placeholder.svg", "/demo/stars.svg", "/demo/flowers.svg") or self.path in {f"/demo/{name}.webp" for name in ("plushpepe", "heartlocket", "eternalrose", "durovscap")}:
            suffix = self.path[1:]
            kind = "text/css" if suffix.endswith(".css") else "image/svg+xml" if suffix.endswith(".svg") else "image/webp" if suffix.endswith(".webp") else "text/javascript"
            self.send_body(200, (ROOT / "web" / suffix).read_bytes(), kind)
        else:
            self.send_json(404, {"error": "Не найдено"})

    def do_POST(self):
        if self.path not in ("/api/watch", "/api/filter"):
            self.send_json(404, {"error": "Не найдено"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 512:
                raise ValueError
            data = json.loads(self.rfile.read(length))
            if self.path == "/api/filter":
                gift_id = str(data["id"])
                if gift_id not in {gift["id"] for gift in GIFTS}:
                    raise ValueError
                state["filters"][gift_id] = {key: data.get(key, "") for key in
                                             ("max_ton", "max_stars", "backdrop_id", "pattern_id", "currency")}
                self.send_json(200, {"ok": True})
                return
            if data.get("mode") == "all" and type(data.get("enabled")) is bool:
                state["all"] = data["enabled"]
            elif data.get("mode") == "scanning" and type(data.get("enabled")) is bool:
                state["scanning"] = data["enabled"]
            elif data.get("mode") == "all_currency" and data.get("currency") in ("all", "ton", "stars"):
                state["all_currency"] = data["currency"]
            elif data.get("mode") == "all_limits":
                ton = str(data.get("max_ton", ""))
                stars = str(data.get("max_stars", ""))
                if ton and float(ton) < 7 or stars and int(stars) < 125:
                    raise ValueError
                state["all_max_ton"] = ton
                state["all_max_stars"] = stars
            elif data.get("mode") == "gift" and type(data.get("enabled")) is bool:
                gift_id = str(data["id"])
                if gift_id not in {gift["id"] for gift in GIFTS}:
                    raise ValueError
                state["all"] = False
                selected = set(state["selected"])
                if data["enabled"]:
                    selected.add(gift_id)
                else:
                    selected.discard(gift_id)
                state["selected"] = sorted(selected)
            else:
                raise ValueError
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            self.send_json(400, {"error": "Неверный запрос"})
            return
        self.send_json(200, {"ok": True})


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 8766), PreviewHandler) as server:
        print("Демонстрация дизайна: http://127.0.0.1:8766")
        print("Для завершения закройте это окно или нажмите Ctrl+C.")
        webbrowser.open("http://127.0.0.1:8766")
        server.serve_forever()
