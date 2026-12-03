"""Build the static GitHub Pages Mini App from the running local bot."""

import hashlib
import hmac
import json
import os
import shutil
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from tracker import DB_PATH, image_path, load_dotenv

ROOT = Path(__file__).parent
OUTPUT = ROOT / "docs" / "market"
LOCAL = "http://127.0.0.1:8765"


def signed_init_data(token: str, user_id: int) -> str:
    parts = {"auth_date": str(int(time.time())), "user": json.dumps({"id": user_id}, separators=(",", ":"))}
    check = "\n".join(f"{key}={value}" for key, value in sorted(parts.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    parts["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(parts)


def api(path: str, authorization: str) -> dict:
    request = urllib.request.Request(LOCAL + path, headers={"Authorization": "tma " + authorization})
    with urllib.request.urlopen(request, timeout=45) as response:
        return json.load(response)


def main() -> None:
    load_dotenv()
    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise RuntimeError("Заполни BOT_TOKEN в .env")
    with sqlite3.connect(DB_PATH) as db:
        row = db.execute("SELECT value FROM settings WHERE key = 'owner_id'").fetchone()
    if not row:
        raise RuntimeError("Сначала запусти обновлённый Старт.bat и дождись загрузки каталога")
    authorization = signed_init_data(token, int(row[0]))
    state = api("/api/state", authorization)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    images = OUTPUT / "images"
    images.mkdir(exist_ok=True)
    gifts = []
    attributes = {}
    for index, gift in enumerate(state["gifts"], 1):
        gift_id = int(gift["id"])
        item = {"id": str(gift_id), "name": gift["name"], "count": gift["count"], "image": None}
        source = image_path(gift_id)
        if source:
            name = f"{gift_id}{source.suffix}"
            shutil.copy2(source, images / name)
            item["image"] = "images/" + name
        gifts.append(item)
        try:
            options = api("/api/attributes?id=" + str(gift_id), authorization)
            for pattern in options.get("patterns", []):
                pattern["image"] = ""
            attributes[str(gift_id)] = options
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            print(f"Атрибуты {gift['name']}: недоступны ({type(error).__name__})")
            attributes[str(gift_id)] = {"backdrops": [], "patterns": []}
        print(f"Каталог: {index}/{len(state['gifts'])}", flush=True)
    for asset in ("app.css", "theme.css", "app.js", "gift-placeholder.svg"):
        shutil.copy2(ROOT / "web" / asset, OUTPUT / asset)
    page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    page = page.replace('<script src="app.js" defer></script>',
                        '<script>window.MARKET_STATIC=true</script>\n  <script src="app.js" defer></script>')
    page = page.replace("ЛОКАЛЬНЫЙ МОНИТОРИНГ", "НАСТРОЙКИ ЧЕРЕЗ TELEGRAM")
    (OUTPUT / "index.html").write_text(page, encoding="utf-8")
    (OUTPUT / "catalog.json").write_text(json.dumps({"gifts": gifts, "attributes": attributes}, ensure_ascii=False,
                                              separators=(",", ":")), encoding="utf-8")
    (ROOT / "docs" / ".nojekyll").touch()
    (ROOT / "docs" / "index.html").write_text('<meta http-equiv="refresh" content="0;url=market/">', encoding="utf-8")
    print(f"Готово: {len(gifts)} коллекций, {OUTPUT}")


if __name__ == "__main__":
    main()
