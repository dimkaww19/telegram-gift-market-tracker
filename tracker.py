"""Telegram collectible gift resale alerts and per-user bot controls."""

import asyncio
import base64
import html
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from telethon import Button, TelegramClient, events, types
from telethon.errors import FloodWaitError, MessageNotModifiedError, TimedOutError, UserIsBlockedError
from telethon.tl.functions.payments import GetResaleStarGiftsRequest, GetStarGiftsRequest, GetStarGiftUpgradeAttributesRequest, GetUniqueStarGiftRequest

LOG = logging.getLogger("gift_tracker")
DB_PATH = Path("tracker.sqlite3")
IMAGE_DIR = Path(__file__).parent / "gift_images"
PATTERN_DIR = Path(__file__).parent / "pattern_images"
LOCK_PATH = Path(__file__).parent / "tracker.lock"
PAGE_SIZE = 8


@contextmanager
def single_instance(path: Path = LOCK_PATH):
    """Keep the Telegram SQLite sessions owned by one tracker process."""
    lock_file = path.open("a+b")
    try:
        if lock_file.seek(0, os.SEEK_END) == 0:
            lock_file.write(b"1")
            lock_file.flush()
        lock_file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Бот уже запущен. Закрой другое окно трекера перед повторным запуском.") from exc
        try:
            yield
        finally:
            lock_file.seek(0)
            if os.name == "nt":
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    finally:
        lock_file.close()


def load_dotenv(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def decimal_text(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


@dataclass(frozen=True)
class Config:
    api_id: int
    api_hash: str
    bot_token: str
    owner_id: int | None
    poll_seconds: float
    scan_batch: int
    site_url: str | None = None


def load_config() -> Config:
    load_dotenv()
    required = ("API_ID", "API_HASH", "BOT_TOKEN")
    missing = [key for key in required if not os.getenv(key)]
    if missing:
        raise ValueError("Missing environment variables: " + ", ".join(missing))
    owner = os.getenv("OWNER_ID", "auto").strip().lower()
    site_url = os.getenv("MINIAPP_URL", "").strip().rstrip("/") or None
    if site_url and not site_url.startswith("https://"):
        raise ValueError("MINIAPP_URL должен начинаться с https://")
    return Config(
        int(os.environ["API_ID"]), os.environ["API_HASH"],
        os.environ["BOT_TOKEN"], None if owner in ("", "auto") else int(owner),
        max(1.0, float(os.getenv("POLL_SECONDS", "3"))),
        max(1, int(os.getenv("SCAN_BATCH", "10"))), site_url,
    )


def init_db(db: sqlite3.Connection) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS watched (gift_id INTEGER PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS listings (gift_id INTEGER NOT NULL, slug TEXT NOT NULL, price TEXT NOT NULL, PRIMARY KEY (gift_id, slug))")
    db.execute("CREATE TABLE IF NOT EXISTS seeded (gift_id INTEGER PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS gift_filters (gift_id INTEGER PRIMARY KEY, max_ton TEXT, max_stars TEXT, backdrop_id INTEGER, pattern_id INTEGER)")
    if "currency" not in {row[1] for row in db.execute("PRAGMA table_info(gift_filters)")}:
        db.execute("ALTER TABLE gift_filters ADD COLUMN currency TEXT NOT NULL DEFAULT 'all'")
    db.execute("CREATE TABLE IF NOT EXISTS subscribers (user_id INTEGER PRIMARY KEY, dashboard_id INTEGER, launcher_id INTEGER)")
    if "launcher_id" not in {row[1] for row in db.execute("PRAGMA table_info(subscribers)")}:
        db.execute("ALTER TABLE subscribers ADD COLUMN launcher_id INTEGER")
    db.execute("CREATE TABLE IF NOT EXISTS user_settings (user_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY (user_id, key))")
    db.execute("CREATE TABLE IF NOT EXISTS user_watched (user_id INTEGER NOT NULL, gift_id INTEGER NOT NULL, PRIMARY KEY (user_id, gift_id))")
    db.execute("CREATE TABLE IF NOT EXISTS user_gift_filters (user_id INTEGER NOT NULL, gift_id INTEGER NOT NULL, max_ton TEXT, max_stars TEXT, backdrop_id INTEGER, pattern_id INTEGER, PRIMARY KEY (user_id, gift_id))")
    if "currency" not in {row[1] for row in db.execute("PRAGMA table_info(user_gift_filters)")}:
        db.execute("ALTER TABLE user_gift_filters ADD COLUMN currency TEXT NOT NULL DEFAULT 'all'")
    db.execute("CREATE TABLE IF NOT EXISTS pending_alerts (user_id INTEGER NOT NULL, gift_id INTEGER NOT NULL, slug TEXT NOT NULL, text TEXT NOT NULL, PRIMARY KEY (user_id, gift_id, slug))")
    db.execute("CREATE TABLE IF NOT EXISTS recent_listings (gift_id INTEGER NOT NULL, slug TEXT NOT NULL, title TEXT NOT NULL, num INTEGER NOT NULL, price TEXT NOT NULL, seller TEXT NOT NULL, seen_at INTEGER NOT NULL, PRIMARY KEY (gift_id, slug))")
    db.execute("CREATE INDEX IF NOT EXISTS recent_listings_seen_at ON recent_listings(seen_at DESC)")
    db.commit()


def setting(db: sqlite3.Connection, key: str, default: str = "", user_id: int | None = None) -> str:
    if user_id is None:
        row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    else:
        row = db.execute("SELECT value FROM user_settings WHERE user_id = ? AND key = ?", (user_id, key)).fetchone()
    return row[0] if row else default


def save_setting(db: sqlite3.Connection, key: str, value: str, user_id: int | None = None) -> None:
    if user_id is None:
        db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))
    else:
        db.execute("INSERT OR REPLACE INTO user_settings VALUES (?, ?, ?)", (user_id, key, value))
    db.commit()


def watched_ids(db: sqlite3.Connection, user_id: int | None = None) -> set[int]:
    if user_id is None:
        return {row[0] for row in db.execute("SELECT gift_id FROM watched")}
    return {row[0] for row in db.execute("SELECT gift_id FROM user_watched WHERE user_id = ?", (user_id,))}


def filter_for(db: sqlite3.Connection, gift_id: int, user_id: int | None = None) -> dict:
    if user_id is None:
        row = db.execute("SELECT max_ton, max_stars, backdrop_id, pattern_id, currency FROM gift_filters WHERE gift_id = ?", (gift_id,)).fetchone()
    else:
        row = db.execute("SELECT max_ton, max_stars, backdrop_id, pattern_id, currency FROM user_gift_filters WHERE user_id = ? AND gift_id = ?", (user_id, gift_id)).fetchone()
    if not row:
        return {"max_ton": "", "max_stars": "", "backdrop_id": "", "pattern_id": "", "currency": "all"}
    values = dict(zip(("max_ton", "max_stars", "backdrop_id", "pattern_id", "currency"),
                      ("" if value is None else str(value) for value in row)))
    values["currency"] = values["currency"] or "all"
    return values


def all_currency_for(db: sqlite3.Connection, user_id: int) -> str:
    value = setting(db, "all_currency", "all", user_id=user_id)
    return value if value in ("all", "ton", "stars") else "all"


def scanning_for(db: sqlite3.Connection, user_id: int) -> bool:
    return setting(db, "scanning", "1", user_id=user_id) == "1"


def save_scanning(db: sqlite3.Connection, user_id: int, enabled: bool) -> None:
    with db:
        db.execute("INSERT OR REPLACE INTO user_settings VALUES (?, 'scanning', ?)",
                   (user_id, "1" if enabled else "0"))
        if not enabled:
            db.execute("DELETE FROM pending_alerts WHERE user_id = ?", (user_id,))


def normalize_all_limits(data: dict) -> dict[str, str]:
    result = {}
    for key, minimum in (("all_min_ton", Decimal("7")), ("all_max_ton", Decimal("7")),
                         ("all_min_stars", Decimal("125")), ("all_max_stars", Decimal("125"))):
        value = str(data.get(key) or "").strip().replace(",", ".")
        if not value:
            result[key] = decimal_text(minimum) if key.startswith("all_min_") else ""
            continue
        try:
            number = Decimal(value)
        except InvalidOperation:
            raise ValueError(f"Неверная цена: {key}") from None
        if not number.is_finite() or number < minimum:
            unit = "TON" if key.endswith("_ton") else "Stars"
            raise ValueError(f"Минимальный предел — {decimal_text(minimum)} {unit}")
        if key.endswith("_stars") and number != number.to_integral_value():
            raise ValueError("Предел в Stars должен быть целым числом")
        result[key] = decimal_text(number)
    if result["all_min_ton"] and result["all_max_ton"] and Decimal(result["all_min_ton"]) > Decimal(result["all_max_ton"]):
        raise ValueError("Цена от TON не может быть выше цены до TON")
    if result["all_min_stars"] and result["all_max_stars"] and Decimal(result["all_min_stars"]) > Decimal(result["all_max_stars"]):
        raise ValueError("Цена от Stars не может быть выше цены до Stars")
    return result


def all_limits_for(db: sqlite3.Connection, user_id: int) -> dict[str, str]:
    return {key: setting(db, key, "", user_id=user_id) or
            ({"all_min_ton": "7", "all_min_stars": "125"}.get(key, ""))
            for key in ("all_min_ton", "all_max_ton", "all_min_stars", "all_max_stars")}


def save_all_limits(db: sqlite3.Connection, user_id: int, data: dict) -> None:
    values = normalize_all_limits(data)
    with db:
        for key, value in values.items():
            db.execute("INSERT OR REPLACE INTO user_settings VALUES (?, ?, ?)", (user_id, key, value))
        db.execute("DELETE FROM pending_alerts WHERE user_id = ?", (user_id,))


def save_all_currency(db: sqlite3.Connection, user_id: int, currency: str) -> None:
    if currency not in ("all", "ton", "stars"):
        raise ValueError("Неверная валюта")
    with db:
        db.execute("INSERT OR REPLACE INTO user_settings VALUES (?, 'all_currency', ?)", (user_id, currency))
        db.execute("DELETE FROM pending_alerts WHERE user_id = ?", (user_id,))


def filter_is_active(criteria: dict) -> bool:
    return criteria.get("currency", "all") != "all" or any(
        criteria.get(key) for key in ("max_ton", "max_stars", "backdrop_id", "pattern_id"))


def save_filter(db: sqlite3.Connection, user_id: int, gift_id: int, criteria: dict) -> None:
    values = normalize_filter(criteria)
    db.execute("INSERT OR REPLACE INTO user_gift_filters (user_id, gift_id, max_ton, max_stars, backdrop_id, pattern_id, currency) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (user_id, gift_id, values["max_ton"], values["max_stars"], values["backdrop_id"], values["pattern_id"], values["currency"]))
    db.commit()


def register_subscriber(db: sqlite3.Connection, user_id: int) -> None:
    db.execute("INSERT OR IGNORE INTO subscribers (user_id) VALUES (?)", (user_id,))
    db.commit()


def migrate_owner_settings(db: sqlite3.Connection, owner_id: int) -> None:
    if setting(db, "owner_settings_migrated") == "1":
        return
    register_subscriber(db, owner_id)
    db.execute("INSERT OR IGNORE INTO user_settings SELECT ?, key, value FROM settings WHERE key != 'owner_settings_migrated'", (owner_id,))
    db.execute("INSERT OR IGNORE INTO user_watched SELECT ?, gift_id FROM watched", (owner_id,))
    db.execute("INSERT OR IGNORE INTO user_gift_filters (user_id, gift_id, max_ton, max_stars, backdrop_id, pattern_id, currency) SELECT ?, gift_id, max_ton, max_stars, backdrop_id, pattern_id, currency FROM gift_filters", (owner_id,))
    db.execute("INSERT OR REPLACE INTO settings VALUES ('owner_settings_migrated', '1')")
    db.commit()


def normalize_filter(data: dict) -> dict:
    currency = str(data.get("currency") or "all").lower()
    if currency not in ("all", "ton", "stars"):
        raise ValueError("Неверная валюта")
    result = {"currency": currency}
    for key in ("max_ton", "max_stars"):
        value = str(data.get(key) or "").strip().replace(",", ".")
        if value:
            try:
                number = Decimal(value)
            except InvalidOperation:
                raise ValueError(f"Неверная цена: {key}") from None
            if not number.is_finite() or number < 0:
                raise ValueError(f"Неверная цена: {key}")
            result[key] = decimal_text(number)
        else:
            result[key] = None
    for key in ("backdrop_id", "pattern_id"):
        value = data.get(key)
        if value in (None, ""):
            result[key] = None
        else:
            try:
                number = int(value)
            except (TypeError, ValueError):
                raise ValueError(f"Неверный атрибут: {key}") from None
            if number <= 0:
                raise ValueError(f"Неверный атрибут: {key}")
            result[key] = number
    return result


def matches_filter(gift, criteria: dict) -> bool:
    limits = {"max_ton": [], "max_stars": []}
    for amount in getattr(gift, "resell_amount", None) or []:
        if isinstance(amount, types.StarsTonAmount):
            limits["max_ton"].append(Decimal(amount.amount) / Decimal(1_000_000_000))
        elif isinstance(amount, types.StarsAmount):
            limits["max_stars"].append(Decimal(amount.amount) + Decimal(amount.nanos) / Decimal(1_000_000_000))
    currency = criteria.get("currency") or "all"
    if currency not in ("all", "ton", "stars"):
        return False
    allowed = ("max_ton",) if currency == "ton" else (("max_stars",) if currency == "stars" else tuple(limits))
    if currency != "all" and not any(limits[key] for key in allowed):
        return False
    requested = [key for key in allowed if criteria.get(key) or
                 (key == "max_ton" and criteria.get("min_ton")) or
                 (key == "max_stars" and criteria.get("min_stars"))]
    if requested:
        def within_price(key, price):
            if key == "max_ton" and criteria.get("min_ton") and price < Decimal(criteria["min_ton"]):
                return False
            if key == "max_stars" and criteria.get("min_stars") and price < Decimal(criteria["min_stars"]):
                return False
            return not criteria.get(key) or price <= Decimal(criteria[key])
        if not any(any(within_price(key, price) for price in limits[key]) for key in requested):
            return False
    attrs = getattr(gift, "attributes", None) or []
    if criteria.get("backdrop_id") and not any(isinstance(attr, types.StarGiftAttributeBackdrop) and
                                               attr.backdrop_id == int(criteria["backdrop_id"]) for attr in attrs):
        return False
    if criteria.get("pattern_id") and not any(isinstance(attr, types.StarGiftAttributePattern) and
                                              attr.document.id == int(criteria["pattern_id"]) for attr in attrs):
        return False
    return True


def image_path(gift_id: int) -> Path | None:
    for extension in ("webp", "png", "jpg", "gif"):
        path = IMAGE_DIR / f"{gift_id}.{extension}"
        if path.is_file():
            return path
    return None


def pattern_path(pattern_id: int) -> Path | None:
    for extension in ("webp", "png", "jpg", "gif"):
        path = PATTERN_DIR / f"{pattern_id}.{extension}"
        if path.is_file():
            return path
    return None


def image_extension(data: bytes) -> str | None:
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    return None


async def cache_gift_images(client: TelegramClient, gifts: list) -> None:
    IMAGE_DIR.mkdir(exist_ok=True)
    semaphore = asyncio.Semaphore(4)

    async def cache_one(gift):
        if image_path(gift.id):
            return
        sticker = getattr(gift, "sticker", None)
        if not sticker:
            return
        async with semaphore:
            thumbs = [thumb for thumb in getattr(sticker, "thumbs", None) or []
                      if isinstance(thumb, (types.PhotoSize, types.PhotoCachedSize))]
            thumbs.sort(key=lambda thumb: getattr(thumb, "size", 0), reverse=True)
            try:
                for thumb in [*thumbs, None]:
                    if thumb is None and getattr(sticker, "mime_type", "") not in ("image/webp", "image/png", "image/jpeg", "image/gif"):
                        break
                    data = await client.download_media(sticker, file=bytes, thumb=thumb)
                    if data and (extension := image_extension(data)):
                        (IMAGE_DIR / f"{gift.id}.{extension}").write_bytes(data)
                        return
            except Exception:
                LOG.warning("Could not cache gift image %s", gift.id, exc_info=True)

    await asyncio.gather(*(cache_one(gift) for gift in gifts))


async def cache_pattern_image(client: TelegramClient, pattern_id: int, document) -> Path | None:
    if existing := pattern_path(pattern_id):
        return existing
    PATTERN_DIR.mkdir(exist_ok=True)
    thumbs = [thumb for thumb in getattr(document, "thumbs", None) or []
              if isinstance(thumb, (types.PhotoSize, types.PhotoCachedSize))]
    thumbs.sort(key=lambda thumb: getattr(thumb, "size", 0), reverse=True)
    for thumb in [*thumbs, None]:
        if thumb is None and getattr(document, "mime_type", "") not in ("image/webp", "image/png", "image/jpeg", "image/gif"):
            break
        data = await client.download_media(document, file=bytes, thumb=thumb)
        if data and (extension := image_extension(data)):
            path = PATTERN_DIR / f"{pattern_id}.{extension}"
            path.write_bytes(data)
            return path
    return None


def format_prices(amounts: list, currency: str = "all") -> str:
    prices = []
    for amount in amounts or []:
        if isinstance(amount, types.StarsTonAmount) and currency in ("all", "ton"):
            value = Decimal(amount.amount) / Decimal(1_000_000_000)
            prices.append(f"{decimal_text(value)} TON")
        elif isinstance(amount, types.StarsAmount) and currency in ("all", "stars"):
            value = Decimal(amount.amount) + Decimal(amount.nanos) / Decimal(1_000_000_000)
            prices.append(f"{decimal_text(value)} Stars")
    return " / ".join(prices) or "не указана"


def public_username(entity) -> str | None:
    username = getattr(entity, "username", None)
    if username:
        return username
    for item in getattr(entity, "usernames", None) or []:
        if getattr(item, "active", False) and getattr(item, "username", None):
            return item.username
    return None


def seller_label(gift, users: list, chats: list) -> str:
    owner = gift.owner_id
    if isinstance(owner, types.PeerUser):
        user = next((u for u in users if u.id == owner.user_id), None)
        username = public_username(user)
        if username:
            username = html.escape(username)
            return f'<a href="https://t.me/{username}">@{username}</a>'
        name = html.escape(" ".join(filter(None, (getattr(user, "first_name", ""), getattr(user, "last_name", "")))) or str(owner.user_id))
        return f'<a href="tg://user?id={owner.user_id}">{name}</a>'
    if isinstance(owner, types.PeerChannel):
        chat = next((c for c in chats if c.id == owner.channel_id), None)
        username = public_username(chat)
        if username:
            username = html.escape(username)
            return f'<a href="https://t.me/{username}">@{username}</a>'
        if chat and getattr(chat, "title", None):
            return html.escape(chat.title)
    if gift.owner_name:
        return html.escape(gift.owner_name)
    if gift.owner_address:
        return html.escape(gift.owner_address)
    return "скрыт"


def host_profile_label(gift, users: list, chats: list) -> str | None:
    host = getattr(gift, "host_id", None)
    if not isinstance(host, (types.PeerUser, types.PeerChannel)):
        return None
    entities = users if isinstance(host, types.PeerUser) else chats
    host_id = host.user_id if isinstance(host, types.PeerUser) else host.channel_id
    hosted = next((entity for entity in entities if entity.id == host_id), None)
    username = public_username(hosted)
    if username:
        safe = html.escape(username)
        return f'<a href="https://t.me/{safe}">@{safe}</a>'
    return None


def alert_text(gift, users: list, chats: list, currency: str = "all") -> str:
    title = html.escape(gift.title)
    slug = html.escape(gift.slug, quote=True)
    url = f"https://t.me/nft/{slug}"
    lines = [f"🎁 <b>{title} #{gift.num}</b> · на продаже",
             f"🔗 Объявление: {url}",
             f"👤 Владелец: {seller_label(gift, users, chats)}",
             f"💰 Цена: {html.escape(format_prices(gift.resell_amount, currency))}"]
    if getattr(gift, "owner_address", None) and (host := host_profile_label(gift, users, chats)):
        lines.append(f"📍 Профиль с подарком: {host}")
    attributes = getattr(gift, "attributes", None) or []
    traits = [("Модель", types.StarGiftAttributeModel),
              ("Фон", types.StarGiftAttributeBackdrop),
              ("Узор", types.StarGiftAttributePattern)]
    details = [f"{label}: {html.escape(attr.name)}" for label, kind in traits
               if (attr := next((a for a in attributes if isinstance(a, kind)), None))]
    if details:
        lines.append(" · ".join(details))
    return "\n".join(lines)


def public_seller(gift, users: list, chats: list) -> str:
    username = public_username(owner_entity(gift, users, chats))
    return f"@{username}" if username else "скрыт"


def record_recent_listing(db: sqlite3.Connection, gift_id: int, gift, users: list, chats: list,
                          now: int | None = None) -> None:
    timestamp = int(time.time()) if now is None else now
    with db:
        db.execute("INSERT OR REPLACE INTO recent_listings VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (gift_id, gift.slug, gift.title, gift.num, format_prices(gift.resell_amount),
                    public_seller(gift, users, chats), timestamp))
        db.execute("DELETE FROM recent_listings WHERE rowid NOT IN "
                   "(SELECT rowid FROM recent_listings ORDER BY seen_at DESC, rowid DESC LIMIT 60)")


def recent_feed_payload(db: sqlite3.Connection) -> dict:
    rows = db.execute("SELECT gift_id, slug, title, num, price, seller, seen_at "
                      "FROM recent_listings ORDER BY seen_at DESC, rowid DESC LIMIT 60").fetchall()
    items = []
    for gift_id, slug, title, num, price, seller, seen_at in rows:
        items.append({"gift_id": str(gift_id), "slug": slug, "title": title, "num": num,
                      "url": f"https://t.me/nft/{slug}", "price": price,
                      "seller": seller, "seen_at": datetime.fromtimestamp(seen_at, timezone.utc).isoformat().replace("+00:00", "Z")})
    total = db.execute("SELECT count(*) FROM listings").fetchone()[0]
    return {"updated_at": items[0]["seen_at"] if items else None,
            "listings": total, "items": items}


def status_line(db: sqlite3.Connection, catalog_size: int, targets: int, checked: int,
                new_lots: int, sent: int, timeouts: int, errors: int) -> str:
    known = db.execute("SELECT count(*) FROM listings").fetchone()[0]
    pending = db.execute("SELECT count(*) FROM pending_alerts").fetchone()[0]
    state = "работает" if targets else "ждёт подписки"
    return (f"СОСТОЯНИЕ: {state}\n"
            f"  Коллекций в каталоге: {catalog_size}\n"
            f"  Отслеживается: {targets}\n"
            f"  Проверено: {checked}/{targets}\n"
            f"  Лотов в базе: {known}\n"
            f"  Новых за запуск: {new_lots}\n"
            f"  Отправлено: {sent}\n"
            f"  В очереди: {pending}\n"
            f"  Тайм-аутов: {timeouts}\n"
            f"  Ошибок сканирования: {errors}")


def owner_entity(gift, users: list, chats: list):
    owner = gift.owner_id
    if isinstance(owner, types.PeerUser):
        return next((u for u in users if u.id == owner.user_id), None)
    if isinstance(owner, types.PeerChannel):
        return next((c for c in chats if c.id == owner.channel_id), None)
    return None


async def seller_details(client: TelegramClient, gift, users: list, chats: list) -> tuple[object, list, list]:
    """Try gift details and peer lookup when the resale page lacks a public username."""
    if public_username(owner_entity(gift, users, chats)):
        return gift, users, chats
    try:
        details = await client(GetUniqueStarGiftRequest(slug=gift.slug))
        gift = details.gift
        users = [*details.users, *users]
        chats = [*details.chats, *chats]
    except Exception:
        LOG.exception("Could not load seller details for %s", gift.slug)
    if public_username(owner_entity(gift, users, chats)):
        return gift, users, chats
    if isinstance(gift.owner_id, (types.PeerUser, types.PeerChannel)):
        try:
            entity = await client.get_entity(gift.owner_id)
            if isinstance(gift.owner_id, types.PeerUser):
                users.insert(0, entity)
            else:
                chats.insert(0, entity)
        except Exception:
            LOG.debug("Could not resolve owner peer for %s", gift.slug, exc_info=True)
    if getattr(gift, "owner_address", None) and isinstance(getattr(gift, "host_id", None), (types.PeerUser, types.PeerChannel)):
        try:
            entity = await client.get_entity(gift.host_id)
            (users if isinstance(gift.host_id, types.PeerUser) else chats).insert(0, entity)
        except Exception:
            LOG.debug("Could not resolve host peer for %s", gift.slug, exc_info=True)
    return gift, users, chats


def record_listings(db: sqlite3.Connection, gift_id: int, gifts: list, seed_only: bool = False) -> list:
    """Seed each collection silently; return only newly listed gifts thereafter."""
    seeded = not seed_only and db.execute("SELECT 1 FROM seeded WHERE gift_id = ?", (gift_id,)).fetchone()
    changed = []
    with db:
        for gift in gifts:
            price = format_prices(gift.resell_amount)
            old = db.execute("SELECT price FROM listings WHERE gift_id = ? AND slug = ?", (gift_id, gift.slug)).fetchone()
            if seeded and old is None:
                changed.append(gift)
            db.execute("INSERT OR REPLACE INTO listings VALUES (?, ?, ?)", (gift_id, gift.slug, price))
        if not seed_only:
            db.execute("INSERT OR IGNORE INTO seeded VALUES (?)", (gift_id,))
    return changed


def continue_resale_pages(was_seeded: bool, known: bool, next_offset: str) -> bool:
    """Seed all available pages; later stop once a known listing is reached."""
    return bool(next_offset) and (not was_seeded or not known)


async def catalog(client: TelegramClient) -> list:
    response = await client(GetStarGiftsRequest(hash=0))
    return sorted((g for g in response.gifts if getattr(g, "availability_resale", None)),
                  key=lambda g: (getattr(g, "title", "") or "", g.id))


async def attribute_options(client: TelegramClient, gift_id: int, pattern_documents: dict | None = None) -> dict:
    response = await client(GetStarGiftUpgradeAttributesRequest(gift_id=gift_id))
    if pattern_documents is not None:
        pattern_documents.update({attr.document.id: attr.document for attr in response.attributes
                                  if isinstance(attr, types.StarGiftAttributePattern)})
    return {
        "backdrops": [{"id": str(attr.backdrop_id), "name": attr.name,
                       "center": f"#{attr.center_color:06x}", "edge": f"#{attr.edge_color:06x}"}
                      for attr in response.attributes if isinstance(attr, types.StarGiftAttributeBackdrop)],
        "patterns": [{"id": str(attr.document.id), "name": attr.name,
                      "image": f"/patterns/{attr.document.id}"}
                     for attr in response.attributes if isinstance(attr, types.StarGiftAttributePattern)],
    }


def gift_name(gift) -> str:
    return getattr(gift, "title", None) or f"Подарок {gift.id}"


GIFT_EMOJI = {
    "cup": "🏆", "brick": "🧱", "shard": "💎", "candle": "🕯️", "box": "📦",
    "year": "🎆", "binky": "🍼", "ring": "💍", "tie": "🎀", "muffin": "🧁",
    "cane": "🍬", "flame": "🔥", "clover": "🍀", "cookie": "🍪", "ball": "🔮",
    "charm": "💘", "calendar": "📅", "cap": "🧢", "glasses": "👓", "egg": "🥚",
    "skull": "💀", "rose": "🌹", "eye": "🧿", "amulet": "🪬", "pen": "🖊️",
    "broom": "🧹", "socks": "🧦", "lamp": "🪔", "star": "⭐", "brownie": "🍫",
    "heart": "❤️", "helmet": "🪖", "pot": "🫖", "horse": "🐴", "drink": "🥤",
    "cake": "🎂", "lollipop": "🍭", "cream": "🍦", "key": "🗝️", "ramen": "🍜",
    "gem": "💎", "dryer": "💨", "bunny": "🐰", "hat": "🎩", "bells": "🔔",
    "chimp": "🐵", "bundle": "🎀", "frog": "🐸", "figure": "🗽", "sword": "⚔️",
    "pop": "🍭", "bag": "👜", "potion": "🧪", "rider": "🏍️", "snake": "🐍",
    "bouquet": "💐", "pumpkin": "🎃", "arm": "💪", "oscar": "🏆", "pack": "🎒",
    "moon": "🌙", "mask": "🎭", "bracelet": "📿", "sparkler": "🎇", "perfume": "🧴",
    "pepe": "🐸", "float": "🛟", "peach": "🍑", "posy": "💐", "bird": "🐦",
    "player": "🎵", "dog": "🐕", "jar": "🏺", "flower": "🌸", "cat": "🐈",
    "tongue": "👅", "stilettos": "👠", "cigar": "🚬", "globe": "🌐", "mittens": "🧤",
    "wine": "🍷", "basket": "🧺", "agaric": "🍄", "notepad": "📝", "rocket": "🚀",
    "board": "🛹", "watch": "⌚", "gadget": "🎮", "book": "📚", "bear": "🧸",
    "strike": "🥊", "medal": "🏅", "doll": "🪆", "sign": "🤟", "cupcake": "🧁",
    "wreath": "🎄", "witch": "🧙", "stocking": "🧦", "santa": "🎅", "snoop": "🐕",
    "papakha": "🧢", "locket": "💗", "bell": "🔔",
}


def gift_emoji(gift) -> str:
    name = gift_name(gift).lower()
    for word, emoji in GIFT_EMOJI.items():
        if re.search(rf"\b{re.escape(word)}\b", name):
            return emoji
    sticker = getattr(gift, "sticker", None)
    for attribute in getattr(sticker, "attributes", []):
        if getattr(attribute, "alt", None):
            return attribute.alt
    return "🎁"


def welcome_menu(db: sqlite3.Connection, user_id: int, site_url: str | None = None):
    all_on = setting(db, "all", user_id=user_id) == "1"
    count = len(watched_ids(db, user_id))
    following = "все коллекции" if all_on else f"коллекций: {count}"
    if all_on:
        currency = {"all": "TON и Stars", "ton": "только TON", "stars": "только Stars"}[all_currency_for(db, user_id)]
        limits = all_limits_for(db, user_id)
        following += (f", {currency}, TON от {limits['all_min_ton']} до {limits['all_max_ton'] or '∞'}, "
                      f"Stars от {limits['all_min_stars']} до {limits['all_max_stars'] or '∞'}")
    scanning = scanning_for(db, user_id)
    buttons = [[Button.inline("⏸ Остановить поиск" if scanning else "▶ Начать поиск", b"scan")],
               [Button.inline("🎁 Посмотреть подарки", b"catalog")],
               [Button.inline("🔎 Найти подарок", b"search")]]
    if site_url:
        buttons.append([Button.inline("🌐 Открыть мини‑апп", b"app")])
    buttons.append([Button.inline("✖ Закрыть меню", b"close")])
    text = ("👋 Привет! Я слежу за новыми лотами на маркете подарков Telegram.\n\n"
            "Выбери подарки, цену, фон и узор — подходящие объявления со ссылкой пришлю сюда, в чат. "
            "Имя продавца покажу, когда оно доступно в Telegram.\n\n"
            f"Сейчас отслеживается: {following}. Поиск {'включён' if scanning else 'остановлен'}.")
    return text, buttons


def search_prompt():
    return ("🔎 Напиши название подарка следующим сообщением. Я удалю запрос из чата и покажу найденные коллекции здесь.",
            [[Button.inline("🎁 Все подарки", b"catalog")],
             [Button.inline("🏠 На главную", b"home")]])


def menu(db: sqlite3.Connection, gifts: list, page: int = 0, user_id: int | None = None,
         site_url: str | None = None):
    selected = watched_ids(db, user_id)
    all_on = setting(db, "all", user_id=user_id) == "1"
    query = setting(db, "search_query", user_id=user_id).strip().casefold()
    shown = [gift for gift in gifts if query in gift_name(gift).casefold()]
    pages = max(1, (len(shown) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    scanning = scanning_for(db, user_id) if user_id is not None else True
    buttons = [[Button.inline("⏸ Остановить поиск" if scanning else "▶ Начать поиск", b"scan")],
               [Button.inline("✅ Все подарки включены" if all_on else "🌍 Следить за всеми", b"all")],
               [Button.inline("🔎 Найти подарок", b"search")]]
    if all_on and user_id is not None:
        currency = all_currency_for(db, user_id)
        buttons.insert(2, [Button.inline(("✅ " if currency == mode else "") + label,
                                         f"all_currency:{mode}".encode())
                           for mode, label in (("all", "Всё"), ("ton", "💎 TON"), ("stars", "⭐ Stars"))])
        limits = all_limits_for(db, user_id)
        buttons.insert(3, [Button.inline(f"💎 До {limits['all_max_ton'] or '∞'} TON", b"all_price:t"),
                           Button.inline(f"⭐ До {limits['all_max_stars'] or '∞'} Stars", b"all_price:s")])
    if query:
        buttons.append([Button.inline("✖ Сбросить поиск", b"search_clear")])
    for gift in shown[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
        label = ("✅ " if gift.id in selected and not all_on else "") + gift_emoji(gift) + " " + gift_name(gift)
        buttons.append([Button.inline(label[:45], f"gift:{gift.id}:{page}".encode()),
                        Button.inline("⚙", f"filter:{gift.id}:{page}".encode())])
    if len(shown) > PAGE_SIZE:
        buttons.append([Button.inline("◀", f"page:{page-1}".encode()),
                        Button.inline(f"{page+1}/{pages}", b"noop"),
                        Button.inline("▶", f"page:{page+1}".encode())])
    if site_url:
        buttons.append([Button.inline("🌐 Открыть мини‑апп", b"app")])
    buttons.append([Button.inline("🏠 На главную", b"home")])
    buttons.append([Button.inline("✖ Закрыть меню", b"close")])
    mode = "все подарки" if all_on else f"выбрано: {len(selected)}"
    heading = f"🔎 Результаты: {query} · {len(shown)}" if query else f"🎁 Каталог подарков · {len(gifts)} коллекций"
    empty = "\nНичего не найдено. Попробуй другое название." if not shown else ""
    return f"{heading}\nОтслеживание: {mode}. Нажми на подарок, чтобы выбрать его; ⚙ — цена, фон и узор.{empty}", buttons


def webapp_settings(db: sqlite3.Connection, gifts: list, user_id: int) -> dict:
    return {"all": setting(db, "all", user_id=user_id) == "1",
             "scanning": scanning_for(db, user_id),
             "all_currency": all_currency_for(db, user_id),
             **all_limits_for(db, user_id),
             "selected": [str(gift_id) for gift_id in sorted(watched_ids(db, user_id))],
             "filters": {str(g.id): filter_for(db, g.id, user_id) for g in gifts
                         if filter_is_active(filter_for(db, g.id, user_id))}}


def webapp_start_url(db: sqlite3.Connection, gifts: list, user_id: int, site_url: str) -> str:
    state = webapp_settings(db, gifts, user_id)
    encoded = base64.urlsafe_b64encode(json.dumps(state, separators=(",", ":")).encode()).decode().rstrip("=")
    return f"{site_url}/?v=3&state={encoded}"


def apply_webapp_settings(db: sqlite3.Connection, gifts: list, user_id: int, raw: str) -> None:
    if not isinstance(raw, str):
        raise ValueError("Неверные настройки")
    if len(raw.encode("utf-8")) > 4096:
        raise ValueError("Слишком много настроек")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("Неверные настройки")
    if payload.get("v") != 1 or type(payload.get("all")) is not bool:
        raise ValueError("Неверные настройки")
    scanning = payload.get("scanning", True)
    if type(scanning) is not bool:
        raise ValueError("Неверное состояние поиска")
    all_currency = payload.get("all_currency", "all")
    if all_currency not in ("all", "ton", "stars"):
        raise ValueError("Неверная валюта для всех подарков")
    all_limits = normalize_all_limits(payload)
    allowed = {g.id for g in gifts}
    selected = payload.get("selected")
    filters = payload.get("filters")
    if not isinstance(selected, list) or not isinstance(filters, dict) or len(selected) > len(allowed) or len(filters) > len(allowed):
        raise ValueError("Неверные настройки")
    if any(type(gift_id) not in (int, str) for gift_id in selected):
        raise ValueError("Неверный подарок")
    selected_ids = {int(gift_id) for gift_id in selected}
    if not selected_ids <= allowed:
        raise ValueError("Неизвестный подарок")
    normalized = {}
    for gift_id, values in filters.items():
        gift_id = int(gift_id)
        if gift_id not in allowed or not isinstance(values, dict):
            raise ValueError("Неверный фильтр")
        normalized[gift_id] = normalize_filter(values)
    with db:
        db.execute("DELETE FROM user_watched WHERE user_id = ?", (user_id,))
        db.executemany("INSERT INTO user_watched VALUES (?, ?)", ((user_id, gift_id) for gift_id in selected_ids))
        db.execute("INSERT OR REPLACE INTO user_settings VALUES (?, 'all', ?)", (user_id, "1" if payload["all"] else "0"))
        db.execute("INSERT OR REPLACE INTO user_settings VALUES (?, 'scanning', ?)", (user_id, "1" if scanning else "0"))
        db.execute("INSERT OR REPLACE INTO user_settings VALUES (?, 'all_currency', ?)", (user_id, all_currency))
        for key, value in all_limits.items():
            db.execute("INSERT OR REPLACE INTO user_settings VALUES (?, ?, ?)", (user_id, key, value))
        db.execute("DELETE FROM user_gift_filters WHERE user_id = ?", (user_id,))
        db.executemany("INSERT INTO user_gift_filters (user_id, gift_id, max_ton, max_stars, backdrop_id, pattern_id, currency) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       ((user_id, gift_id, values["max_ton"], values["max_stars"], values["backdrop_id"], values["pattern_id"], values["currency"])
                        for gift_id, values in normalized.items()))
        db.execute("DELETE FROM pending_alerts WHERE user_id = ?", (user_id,))


def recipients_for(db: sqlite3.Connection, gift_id: int, gift, all_on_users: set[int]) -> list[int]:
    result = []
    for (user_id,) in db.execute("SELECT user_id FROM subscribers"):
        if not scanning_for(db, user_id):
            continue
        watching_all = user_id in all_on_users
        if not watching_all and gift_id not in watched_ids(db, user_id):
            continue
        criteria = filter_for(db, gift_id, user_id)
        global_currency = all_currency_for(db, user_id)
        if watching_all or criteria["currency"] == "all":
            criteria["currency"] = global_currency
        limits = all_limits_for(db, user_id)
        criteria["min_ton"] = limits["all_min_ton"]
        criteria["min_stars"] = limits["all_min_stars"]
        for global_key, gift_key in (("all_max_ton", "max_ton"), ("all_max_stars", "max_stars")):
            if limit := limits[global_key]:
                current = criteria.get(gift_key)
                criteria[gift_key] = decimal_text(min(Decimal(limit), Decimal(current))) if current else limit
        if matches_filter(gift, criteria):
            result.append(user_id)
    return result


def recipient_currency(db: sqlite3.Connection, user_id: int, gift_id: int, all_on_users: set[int]) -> str:
    if user_id in all_on_users:
        return all_currency_for(db, user_id)
    currency = filter_for(db, gift_id, user_id)["currency"]
    return all_currency_for(db, user_id) if currency == "all" else currency


def filter_menu(db: sqlite3.Connection, gift, user_id: int, page: int):
    criteria = filter_for(db, gift.id, user_id)
    currency_label = {"all": "TON и Stars", "ton": "только TON", "stars": "только Stars"}[criteria["currency"]]
    text = (f"⚙ Фильтры · {gift_name(gift)}\n"
            f"Валюта: {currency_label}\n"
            f"Цена до: {criteria['max_ton'] or 'любая'} TON / {criteria['max_stars'] or 'любая'} Stars\n"
            f"Фон: {criteria['backdrop_id'] or 'любой'} · Узор: {criteria['pattern_id'] or 'любой'}\n"
            "Выбирай кнопками. Подходящие новые лоты бот пришлёт в этот чат.")
    buttons = [
        [Button.inline(("✅ " if criteria["currency"] == mode else "") + label,
                       f"currency:{gift.id}:{page}:{mode}".encode())
         for mode, label in (("all", "Всё"), ("ton", "💎 TON"), ("stars", "⭐ Stars"))],
        [Button.inline("💎 Цена TON", f"price:{gift.id}:t:{page}:".encode()),
         Button.inline("⭐ Цена Stars", f"price:{gift.id}:s:{page}:".encode())],
        [Button.inline("🎨 Фон", f"traits:{gift.id}:b:{page}:0".encode()),
         Button.inline("✦ Узор", f"traits:{gift.id}:p:{page}:0".encode())],
        [Button.inline("Сбросить фильтры", f"clear:{gift.id}:{page}".encode())],
        [Button.inline("← К подаркам", f"page:{page}".encode())],
    ]
    return text, buttons


def price_menu(gift, field: str, page: int, draft: str):
    currency = "TON" if field == "t" else "Stars"
    text = f"💰 {gift_name(gift)} · цена до {currency}\n{draft or '—'}\nНабери сумму кнопками и нажми «Сохранить»."
    def key(label: str, value: str):
        return Button.inline(label, f"pk:{gift.id}:{field}:{page}:{draft}:{value}".encode())
    buttons = [[key(str(n), str(n)) for n in row] for row in ((1, 2, 3), (4, 5, 6), (7, 8, 9))]
    buttons.append([key(".", "d"), key("0", "0"), key("⌫", "b")])
    buttons.append([key("Сохранить", "s"), key("Без порога", "c")])
    buttons.append([Button.inline("← К фильтрам", f"filter:{gift.id}:{page}".encode())])
    return text, buttons


def global_price_menu(field: str, draft: str):
    currency, minimum = ("TON", "7") if field == "t" else ("Stars", "125")
    text = (f"💰 Все подарки · цена до {currency}\n{draft or '—'}\n"
            f"Минимальный предел: {minimum} {currency}. Набери сумму и нажми «Сохранить».")
    def key(label: str, value: str):
        return Button.inline(label, f"gpk:{field}:{draft}:{value}".encode())
    buttons = [[key(str(n), str(n)) for n in row] for row in ((1, 2, 3), (4, 5, 6), (7, 8, 9))]
    buttons.append([key(".", "d"), key("0", "0"), key("⌫", "b")])
    buttons.append([key("Сохранить", "s"), key("Без порога", "c")])
    buttons.append([Button.inline("← К подаркам", b"catalog")])
    return text, buttons


def trait_menu(gift, field: str, page: int, option_page: int, options: dict, selected_id: str):
    items = options["backdrops" if field == "b" else "patterns"]
    pages = max(1, (len(items) + 5) // 6)
    option_page = max(0, min(option_page, pages - 1))
    title = "фон" if field == "b" else "узор"
    text = f"{gift_name(gift)} · выбери {title}\nТекущий ID: {selected_id or 'любой'}"
    buttons = [[Button.inline("✅ Любой" if not selected_id else "Любой", f"choose:{gift.id}:{field}:{page}:0".encode())]]
    for item in items[option_page * 6:(option_page + 1) * 6]:
        marker = "✅ " if selected_id == str(item["id"]) else ""
        buttons.append([Button.inline((marker + item["name"])[:55], f"choose:{gift.id}:{field}:{page}:{item['id']}".encode())])
    buttons.append([Button.inline("◀", f"traits:{gift.id}:{field}:{page}:{option_page-1}".encode()),
                    Button.inline(f"{option_page+1}/{pages}", b"noop"),
                    Button.inline("▶", f"traits:{gift.id}:{field}:{page}:{option_page+1}".encode())])
    buttons.append([Button.inline("← К фильтрам", f"filter:{gift.id}:{page}".encode())])
    return text, buttons


async def poll(client: TelegramClient, bot: TelegramClient, db: sqlite3.Connection,
               gifts: list, config: Config, live_url: str | None = None) -> None:
    from recent_feed import publish_recent_feed

    cursor = 0
    timeout_streak: dict[int, int] = {}
    retry_after: dict[int, float] = {}
    last_catalog_refresh = time.monotonic()
    last_status = 0.0
    checked: set[int] = set()
    new_lots = sent = timeouts = errors = 0
    publish_task: asyncio.Task | None = None

    async def publish(payload: dict):
        try:
            await asyncio.to_thread(publish_recent_feed, payload)
        except Exception:
            LOG.exception("Не удалось обновить ленту новых лотов")

    def schedule_publish():
        nonlocal publish_task
        if publish_task is None or publish_task.done():
            payload = recent_feed_payload(db)
            payload["live_url"] = live_url
            publish_task = asyncio.create_task(publish(payload))

    while True:
        if time.monotonic() - last_catalog_refresh > 1800:
            try:
                gifts[:] = await catalog(client)
                await cache_gift_images(client, gifts)
                last_catalog_refresh = time.monotonic()
                LOG.info("Каталог обновлён: %d коллекций", len(gifts))
            except Exception:
                LOG.exception("Не удалось обновить каталог подарков")
        active_users = {row[0] for row in db.execute("SELECT user_id FROM subscribers")
                        if scanning_for(db, row[0])}
        all_on_users = {row[0] for row in db.execute(
            "SELECT user_id FROM user_settings WHERE key = 'all' AND value = '1'")
            if row[0] in active_users}
        selected = {gift_id for user_id, gift_id in db.execute("SELECT user_id, gift_id FROM user_watched")
                    if user_id in active_users}
        targets = [g for g in gifts if all_on_users or g.id in selected]
        schedule_publish()
        sent += await deliver_pending(bot, db, limit=5)
        if time.monotonic() - last_status >= 30:
            LOG.info(status_line(db, len(gifts), len(targets), len(checked & {g.id for g in targets}),
                                 new_lots, sent, timeouts, errors))
            last_status = time.monotonic()
        if not targets:
            await asyncio.sleep(config.poll_seconds)
            continue
        batch = [targets[(cursor + index) % len(targets)] for index in range(min(config.scan_batch, len(targets)))]
        cursor = (cursor + len(batch)) % len(targets)
        for base in batch:
            if time.monotonic() < retry_after.get(base.id, 0):
                continue
            try:
                offset = ""
                was_seeded = bool(db.execute("SELECT 1 FROM seeded WHERE gift_id = ?", (base.id,)).fetchone())
                for page in range(5):
                    result = await client(GetResaleStarGiftsRequest(gift_id=base.id, offset=offset, limit=100))
                    known = any(db.execute("SELECT 1 FROM listings WHERE gift_id = ? AND slug = ?", (base.id, gift.slug)).fetchone() for gift in result.gifts)
                    new_slugs = {gift.slug for gift in result.gifts if was_seeded and not db.execute(
                        "SELECT 1 FROM listings WHERE gift_id = ? AND slug = ?", (base.id, gift.slug)).fetchone()}
                    new_lots += len(new_slugs)
                    for gift in record_listings(db, base.id, result.gifts, seed_only=not was_seeded):
                        recipients = recipients_for(db, base.id, gift, all_on_users)
                        if not recipients and gift.slug not in new_slugs:
                            continue
                        try:
                            detailed_gift, users, chats = await seller_details(client, gift, result.users, result.chats)
                            if gift.slug in new_slugs:
                                record_recent_listing(db, base.id, detailed_gift, users, chats)
                                schedule_publish()
                            if recipients:
                                db.executemany("INSERT OR REPLACE INTO pending_alerts VALUES (?, ?, ?, ?)",
                                               ((user_id, base.id, gift.slug,
                                                 alert_text(detailed_gift, users, chats,
                                                            recipient_currency(db, user_id, base.id, all_on_users)))
                                                for user_id in recipients))
                                db.commit()
                                sent += await deliver_pending(bot, db, target=(base.id, gift.slug))
                        except Exception:
                            LOG.exception("Не удалось подготовить уведомление для %s; повторим при следующей проверке", gift.slug)
                            db.execute("DELETE FROM listings WHERE gift_id = ? AND slug = ?", (base.id, gift.slug))
                            db.commit()
                    offset = result.next_offset or ""
                    if not continue_resale_pages(was_seeded, known, offset):
                        break
                else:
                    LOG.info("Подарок %s: просмотрены первые 5 страниц лотов", base.id)
                if not was_seeded:
                    db.execute("INSERT OR IGNORE INTO seeded VALUES (?)", (base.id,))
                    db.commit()
                checked.add(base.id)
                schedule_publish()
                timeout_streak.pop(base.id, None)
                retry_after.pop(base.id, None)
            except FloodWaitError as exc:
                errors += 1
                LOG.warning("Telegram ограничил запросы: пауза %s секунд", exc.seconds)
                await asyncio.sleep(exc.seconds + 1)
            except (TimedOutError, TimeoutError) as exc:
                timeouts += 1
                timeout_streak[base.id] = timeout_streak.get(base.id, 0) + 1
                delay = min(300, 10 * 2 ** min(timeout_streak[base.id] - 1, 5))
                retry_after[base.id] = time.monotonic() + delay
                LOG.warning("Тайм-аут маркета для подарка %s; повтор через %s секунд (%s)",
                            base.id, delay, type(exc).__name__)
            except Exception:
                errors += 1
                LOG.exception("Ошибка проверки подарка %s", base.id)
            await asyncio.sleep(config.poll_seconds)
            if time.monotonic() - last_status >= 30:
                LOG.info(status_line(db, len(gifts), len(targets), len(checked & {g.id for g in targets}),
                                     new_lots, sent, timeouts, errors))
                last_status = time.monotonic()
        schedule_publish()


async def deliver_pending(bot: TelegramClient, db: sqlite3.Connection, limit: int = 50,
                          target: tuple[int, str] | None = None) -> int:
    if target:
        rows = db.execute("SELECT user_id, gift_id, slug, text FROM pending_alerts "
                          "WHERE gift_id = ? AND slug = ? ORDER BY rowid LIMIT ?",
                          (*target, limit)).fetchall()
    else:
        rows = db.execute("SELECT user_id, gift_id, slug, text FROM pending_alerts ORDER BY rowid LIMIT ?",
                          (limit,)).fetchall()
    sent = 0
    for user_id, gift_id, slug, message in rows:
        if not scanning_for(db, user_id):
            db.execute("DELETE FROM pending_alerts WHERE user_id = ? AND gift_id = ? AND slug = ?",
                       (user_id, gift_id, slug))
            db.commit()
            continue
        try:
            await bot.send_message(user_id, message, parse_mode="html", link_preview=True)
        except UserIsBlockedError:
            LOG.info("Пользователь %s заблокировал бота; подписка остановлена", user_id)
            db.execute("DELETE FROM subscribers WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM pending_alerts WHERE user_id = ?", (user_id,))
            db.commit()
        except FloodWaitError as exc:
            LOG.warning("Telegram ограничил рассылку: пауза %s секунд", exc.seconds)
            await asyncio.sleep(exc.seconds + 1)
            return sent
        except Exception:
            LOG.exception("Не удалось отправить лот %s пользователю %s; повторим позже", slug, user_id)
            return sent
        else:
            db.execute("DELETE FROM pending_alerts WHERE user_id = ? AND gift_id = ? AND slug = ?", (user_id, gift_id, slug))
            db.commit()
            sent += 1
    return sent


async def main() -> None:
    from miniapp import set_menu_button, start_feed_server, start_server, start_tunnel, wait_for_tunnel

    config = load_config()
    db = sqlite3.connect(DB_PATH)
    init_db(db)
    user = TelegramClient("market_user", config.api_id, config.api_hash,
                          request_retries=2, raise_last_call_error=True)
    bot = TelegramClient("alert_bot", config.api_id, config.api_hash)
    await user.start()
    if config.owner_id is None:
        account = await user.get_me()
        if account is None:
            raise RuntimeError("Не удалось определить ID аккаунта Telegram")
        config = replace(config, owner_id=account.id)
        LOG.info("Bot owner ID detected from signed-in Telegram account: %s", config.owner_id)
    migrate_owner_settings(db, config.owner_id)
    save_setting(db, "owner_id", str(config.owner_id))
    await bot.start(bot_token=config.bot_token)
    gifts = await catalog(user)
    LOG.info("Бот запущен. В каталоге %d коллекций подарков", len(gifts))
    await cache_gift_images(user, gifts)
    loop = asyncio.get_running_loop()
    options_cache = {}
    pattern_documents = {}

    async def get_options(gift_id: int) -> dict:
        if gift_id not in options_cache:
            options_cache[gift_id] = await attribute_options(user, gift_id, pattern_documents)
        return options_cache[gift_id]

    def load_options(gift_id: int) -> dict:
        future = asyncio.run_coroutine_threadsafe(get_options(gift_id), loop)
        return future.result(timeout=30)

    def load_pattern(pattern_id: int) -> Path | None:
        document = pattern_documents.get(pattern_id)
        if document is None:
            return None
        future = asyncio.run_coroutine_threadsafe(cache_pattern_image(user, pattern_id, document), loop)
        return future.result(timeout=30)

    server = start_server(config.bot_token, config.owner_id, gifts, load_options=load_options, load_pattern=load_pattern)
    tunnel = None
    feed_server = feed_tunnel = None
    live_feed_url = None
    miniapp_url = None
    if config.site_url:
        miniapp_url = config.site_url
        try:
            await asyncio.to_thread(set_menu_button, config.bot_token, None, None)
        except Exception:
            LOG.exception("Could not reset Telegram menu button; chat controls still work")
        LOG.info("Мини-апп настроен: %s", miniapp_url)
        try:
            feed_server = start_feed_server(config.bot_token, gifts)
            feed_tunnel, candidate_url = await asyncio.to_thread(start_tunnel, 8767, 45)
            if not await asyncio.to_thread(wait_for_tunnel, feed_tunnel, candidate_url + "/api/recent", 60):
                raise RuntimeError("Прямая лента не отвечает через HTTPS")
            live_feed_url = candidate_url
            LOG.info("Прямая лента новых лотов: %s/api/recent", live_feed_url)
        except Exception:
            LOG.warning("Прямая лента недоступна; останется обновление через GitHub", exc_info=True)
            if feed_tunnel:
                feed_tunnel.terminate()
                await asyncio.to_thread(feed_tunnel.wait, 5)
                feed_tunnel = None
            if feed_server:
                feed_server.shutdown()
                feed_server.server_close()
                feed_server = None
    else:
        try:
            tunnel, miniapp_url = await asyncio.to_thread(start_tunnel)
            reachable = await asyncio.to_thread(wait_for_tunnel, tunnel, miniapp_url)
            await asyncio.to_thread(set_menu_button, config.bot_token, None, miniapp_url)
            LOG.info("Mini App menu configured (HTTPS verified: %s): %s", reachable, miniapp_url)
        except Exception:
            LOG.exception("Mini App setup failed; chat menu remains available")
            if tunnel:
                tunnel.terminate()
                await asyncio.to_thread(tunnel.wait, 5)
                tunnel = None
            miniapp_url = None

    @bot.on(events.NewMessage(pattern=r"^/(start|menu)(?:@\w+)?$"))
    async def start(event):
        if not event.is_private:
            return
        user_id = event.sender_id
        register_subscriber(db, user_id)
        save_setting(db, "dashboard_view", "home", user_id=user_id)
        save_setting(db, "awaiting_search", "0", user_id=user_id)
        save_setting(db, "search_query", "", user_id=user_id)
        previous = db.execute("SELECT dashboard_id FROM subscribers WHERE user_id = ?", (user_id,)).fetchone()[0]
        if previous:
            try:
                await bot.delete_messages(user_id, [previous])
            except Exception:
                LOG.warning("Could not remove previous dashboard for %s", user_id)
        previous_launcher = db.execute("SELECT launcher_id FROM subscribers WHERE user_id = ?", (user_id,)).fetchone()[0]
        if previous_launcher:
            try:
                await bot.delete_messages(user_id, [previous_launcher])
            except Exception:
                LOG.warning("Could not remove previous app launcher for %s", user_id)
        text, buttons = welcome_menu(db, user_id, config.site_url)
        dashboard = await event.respond(text, buttons=buttons)
        db.execute("UPDATE subscribers SET dashboard_id = ?, launcher_id = NULL WHERE user_id = ?", (dashboard.id, user_id))
        db.commit()
        try:
            await event.delete()
        except Exception:
            LOG.debug("Could not remove /start command from %s", user_id)

    @bot.on(events.NewMessage())
    async def search_message(event):
        if not event.is_private or event.out or (event.raw_text or "").startswith("/"):
            return
        user_id = event.sender_id
        if setting(db, "awaiting_search", user_id=user_id) != "1":
            return
        query = " ".join(event.raw_text.split())[:80]
        if not query:
            return
        save_setting(db, "search_query", query, user_id=user_id)
        save_setting(db, "awaiting_search", "0", user_id=user_id)
        save_setting(db, "dashboard_view", "catalog", user_id=user_id)
        try:
            await event.delete()
        except Exception:
            LOG.debug("Could not remove search query from %s", user_id)
        text, buttons = menu(db, gifts, user_id=user_id, site_url=config.site_url)
        row = db.execute("SELECT dashboard_id FROM subscribers WHERE user_id = ?", (user_id,)).fetchone()
        try:
            if not row or not row[0]:
                raise ValueError("Dashboard missing")
            await bot.edit_message(user_id, row[0], text, buttons=buttons)
        except MessageNotModifiedError:
            pass
        except Exception:
            dashboard = await bot.send_message(user_id, text, buttons=buttons)
            db.execute("UPDATE subscribers SET dashboard_id = ? WHERE user_id = ?", (dashboard.id, user_id))
            db.commit()

    @bot.on(events.CallbackQuery)
    async def callback(event):
        user_id = event.sender_id
        if not event.is_private or not db.execute("SELECT 1 FROM subscribers WHERE user_id = ?", (user_id,)).fetchone():
            await event.answer("Сначала отправь /start", alert=True)
            return
        data = event.data.decode("ascii", errors="ignore")
        if data == "close":
            await event.answer()
            await event.delete()
            old_launcher = db.execute("SELECT launcher_id FROM subscribers WHERE user_id = ?", (user_id,)).fetchone()[0]
            if old_launcher:
                try:
                    await bot.delete_messages(user_id, [old_launcher])
                except Exception:
                    LOG.debug("Could not remove app launcher from %s", user_id)
            db.execute("UPDATE subscribers SET dashboard_id = NULL, launcher_id = NULL WHERE user_id = ?", (user_id,))
            db.commit()
            save_setting(db, "awaiting_search", "0", user_id=user_id)
            return
        if data == "app":
            if not config.site_url:
                await event.answer("Мини‑апп пока недоступен", alert=True)
                return
            old_launcher = db.execute("SELECT launcher_id FROM subscribers WHERE user_id = ?", (user_id,)).fetchone()[0]
            if old_launcher:
                try:
                    await bot.delete_messages(user_id, [old_launcher])
                except Exception:
                    LOG.warning("Could not remove old app launcher for %s", user_id)
            url = webapp_start_url(db, gifts, user_id, config.site_url)
            keyboard = types.ReplyInlineMarkup(
                rows=[types.KeyboardButtonRow(buttons=[types.KeyboardButtonWebView("🌐 Открыть мини‑апп", url)])])
            launcher = await bot.send_message(user_id, "Открой мини‑апп кнопкой в этом сообщении. После выбора нажми «Применить в боте».", buttons=keyboard)
            db.execute("UPDATE subscribers SET launcher_id = ? WHERE user_id = ?", (launcher.id, user_id))
            db.commit()
            await event.answer()
            return
        page = 0
        gift = None
        view = None
        if data == "home":
            save_setting(db, "dashboard_view", "home", user_id=user_id)
            save_setting(db, "awaiting_search", "0", user_id=user_id)
            view = welcome_menu(db, user_id, config.site_url)
        elif data == "catalog":
            save_setting(db, "dashboard_view", "catalog", user_id=user_id)
            save_setting(db, "awaiting_search", "0", user_id=user_id)
            save_setting(db, "search_query", "", user_id=user_id)
        elif data == "search":
            save_setting(db, "dashboard_view", "search", user_id=user_id)
            save_setting(db, "awaiting_search", "1", user_id=user_id)
            view = search_prompt()
        elif data == "search_clear":
            save_setting(db, "search_query", "", user_id=user_id)
            save_setting(db, "dashboard_view", "catalog", user_id=user_id)
        elif data == "all":
            save_setting(db, "all", "0" if setting(db, "all", user_id=user_id) == "1" else "1", user_id=user_id)
            db.execute("DELETE FROM pending_alerts WHERE user_id = ?", (user_id,))
            db.commit()
        elif data == "scan":
            save_scanning(db, user_id, not scanning_for(db, user_id))
            if setting(db, "dashboard_view", "home", user_id=user_id) == "home":
                view = welcome_menu(db, user_id, config.site_url)
        elif data.startswith("all_currency:"):
            currency = data.split(":", 1)[1]
            if currency not in ("all", "ton", "stars"):
                await event.answer("Неверная валюта")
                return
            save_all_currency(db, user_id, currency)
        elif data.startswith("all_price:"):
            field = data.split(":", 1)[1]
            if field not in ("t", "s"):
                await event.answer("Неверная валюта")
                return
            view = global_price_menu(field, "")
        elif data.startswith("gpk:"):
            try:
                _, field, draft, key = data.split(":")
                if field not in ("t", "s") or len(draft) > 12 or any(c not in "0123456789." for c in draft):
                    raise ValueError
                if key in "0123456789" and len(key) == 1:
                    draft = (draft + key)[:12]
                elif key == "d" and "." not in draft:
                    draft = (draft or "0") + "."
                elif key == "b":
                    draft = draft[:-1]
                elif key in ("s", "c"):
                    limits = all_limits_for(db, user_id)
                    limits["all_max_ton" if field == "t" else "all_max_stars"] = draft if key == "s" else ""
                    save_all_limits(db, user_id, limits)
                    view = menu(db, gifts, user_id=user_id, site_url=config.site_url)
                else:
                    raise ValueError
                if view is None:
                    view = global_price_menu(field, draft)
            except ValueError as exc:
                await event.answer(str(exc) or "Неверная цена", alert=True)
                return
        elif data.startswith("gift:"):
            try:
                _, gift_id, page_text = data.split(":")
                gift_id, page = int(gift_id), int(page_text)
            except ValueError:
                await event.answer("Неверная кнопка")
                return
            if gift_id not in {g.id for g in gifts}:
                await event.answer("Подарок не найден")
                return
            if gift_id in watched_ids(db, user_id):
                db.execute("DELETE FROM user_watched WHERE user_id = ? AND gift_id = ?", (user_id, gift_id))
            else:
                db.execute("INSERT OR IGNORE INTO user_watched VALUES (?, ?)", (user_id, gift_id))
            db.commit()
            save_setting(db, "all", "0", user_id=user_id)
        elif data.startswith("page:"):
            try:
                page = int(data.split(":", 1)[1])
            except ValueError:
                await event.answer("Неверная страница")
                return
        elif data.startswith(("filter:", "clear:", "currency:", "price:", "pk:", "traits:", "choose:")):
            try:
                parts = data.split(":")
                gift_id = int(parts[1])
                gift = next(g for g in gifts if g.id == gift_id)
                if parts[0] in ("filter", "clear"):
                    page = int(parts[2])
                    if parts[0] == "clear":
                        save_filter(db, user_id, gift_id, {})
                    view = filter_menu(db, gift, user_id, page)
                elif parts[0] == "currency":
                    page, currency = int(parts[2]), parts[3]
                    if currency not in ("all", "ton", "stars"):
                        raise ValueError
                    criteria = filter_for(db, gift_id, user_id)
                    criteria["currency"] = currency
                    save_filter(db, user_id, gift_id, criteria)
                    if setting(db, "all", user_id=user_id) != "1":
                        db.execute("INSERT OR IGNORE INTO user_watched VALUES (?, ?)", (user_id, gift_id))
                        db.commit()
                    view = filter_menu(db, gift, user_id, page)
                elif parts[0] == "price":
                    field, page = parts[2], int(parts[3])
                    if field not in ("t", "s"):
                        raise ValueError
                    view = price_menu(gift, field, page, "")
                elif parts[0] == "pk":
                    field, page, draft, key = parts[2], int(parts[3]), parts[4], parts[5]
                    if field not in ("t", "s") or len(draft) > 12 or any(c not in "0123456789." for c in draft):
                        raise ValueError
                    if key in "0123456789" and len(key) == 1:
                        draft = (draft + key)[:12]
                    elif key == "d" and "." not in draft:
                        draft = (draft or "0") + "."
                    elif key == "b":
                        draft = draft[:-1]
                    elif key in ("s", "c"):
                        if key == "s" and (not draft or draft.endswith(".")):
                            await event.answer("Набери сумму", alert=True)
                            return
                        criteria = filter_for(db, gift_id, user_id)
                        criteria["max_ton" if field == "t" else "max_stars"] = draft if key == "s" else ""
                        save_filter(db, user_id, gift_id, criteria)
                        if setting(db, "all", user_id=user_id) != "1":
                            db.execute("INSERT OR IGNORE INTO user_watched VALUES (?, ?)", (user_id, gift_id))
                            db.commit()
                        view = filter_menu(db, gift, user_id, page)
                    else:
                        raise ValueError
                    if view is None:
                        view = price_menu(gift, field, page, draft)
                elif parts[0] == "traits":
                    field, page, option_page = parts[2], int(parts[3]), int(parts[4])
                    if field not in ("b", "p"):
                        raise ValueError
                    options = await get_options(gift_id)
                    criteria = filter_for(db, gift_id, user_id)
                    view = trait_menu(gift, field, page, option_page, options,
                                      criteria["backdrop_id" if field == "b" else "pattern_id"])
                elif parts[0] == "choose":
                    field, page, chosen = parts[2], int(parts[3]), parts[4]
                    if field not in ("b", "p"):
                        raise ValueError
                    options = await get_options(gift_id)
                    items = options["backdrops" if field == "b" else "patterns"]
                    if chosen != "0" and chosen not in {str(item["id"]) for item in items}:
                        raise ValueError
                    criteria = filter_for(db, gift_id, user_id)
                    criteria["backdrop_id" if field == "b" else "pattern_id"] = "" if chosen == "0" else chosen
                    save_filter(db, user_id, gift_id, criteria)
                    if setting(db, "all", user_id=user_id) != "1":
                        db.execute("INSERT OR IGNORE INTO user_watched VALUES (?, ?)", (user_id, gift_id))
                        db.commit()
                    view = filter_menu(db, gift, user_id, page)
            except (ValueError, StopIteration, IndexError, KeyError):
                await event.answer("Неверная кнопка", alert=True)
                return
            except Exception:
                LOG.exception("Could not update chat controls for %s", user_id)
                await event.answer("Не удалось загрузить варианты. Попробуй ещё раз.", alert=True)
                return
        elif data != "noop":
            await event.answer("Неизвестная кнопка")
            return
        await event.answer()
        if data == "noop":
            return
        text, buttons = view if view is not None else menu(db, gifts, page, user_id, config.site_url)
        try:
            await event.edit(text, buttons=buttons)
        except MessageNotModifiedError:
            pass

    @bot.on(events.Raw)
    async def webapp_data(update):
        message = getattr(update, "message", None)
        if not isinstance(message, types.MessageService):
            return
        if not isinstance(message.action, types.MessageActionWebViewDataSentMe):
            return
        peer = message.from_id if isinstance(message.from_id, types.PeerUser) else message.peer_id
        if not isinstance(peer, types.PeerUser):
            LOG.warning("Данные мини-аппа пришли без отправителя: %s", type(update).__name__)
            return
        user_id = peer.user_id
        if not db.execute("SELECT 1 FROM subscribers WHERE user_id = ?", (user_id,)).fetchone():
            return
        try:
            apply_webapp_settings(db, gifts, user_id, message.action.data)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            LOG.exception("Не удалось сохранить настройки мини-аппа пользователя %s", user_id)
            return
        LOG.info("Настройки мини-аппа сохранены для пользователя %s", user_id)
        row = db.execute("SELECT dashboard_id, launcher_id FROM subscribers WHERE user_id = ?", (user_id,)).fetchone()
        for message_id in (message.id, row[1]):
            if message_id:
                try:
                    await bot.delete_messages(user_id, [message_id])
                except Exception:
                    LOG.debug("Could not remove setup message %s", message_id)
        db.execute("UPDATE subscribers SET launcher_id = NULL WHERE user_id = ?", (user_id,))
        db.commit()
        if row[0]:
            current_view = setting(db, "dashboard_view", "home", user_id=user_id)
            if current_view == "home":
                text, buttons = welcome_menu(db, user_id, config.site_url)
            elif current_view == "search":
                text, buttons = search_prompt()
            else:
                text, buttons = menu(db, gifts, user_id=user_id, site_url=config.site_url)
            try:
                await bot.edit_message(user_id, row[0], text + "\n\n✅ Настройки мини-аппа сохранены.", buttons=buttons)
            except MessageNotModifiedError:
                pass
            except Exception:
                LOG.exception("Could not update dashboard after Mini App save for %s", user_id)
                await bot.send_message(user_id, "✅ Настройки мини-аппа сохранены.")
        else:
            await bot.send_message(user_id, "✅ Настройки мини-аппа сохранены.")

    try:
        await poll(user, bot, db, gifts, config, live_feed_url)
    finally:
        if miniapp_url:
            try:
                await asyncio.to_thread(set_menu_button, config.bot_token, None, None)
            except Exception:
                LOG.exception("Could not reset Mini App menu button")
        if tunnel:
            tunnel.terminate()
            await asyncio.to_thread(tunnel.wait, 5)
        if feed_tunnel:
            feed_tunnel.terminate()
            await asyncio.to_thread(feed_tunnel.wait, 5)
        if feed_server:
            feed_server.shutdown()
            feed_server.server_close()
        server.shutdown()
        server.server_close()
        await user.disconnect()
        await bot.disconnect()
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    logging.getLogger("telethon").setLevel(logging.ERROR)
    try:
        with single_instance():
            asyncio.run(main())
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    except sqlite3.OperationalError as exc:
        if "database is locked" in str(exc).lower():
            raise SystemExit("Telegram-сессия занята другим процессом. Закрой его и запусти бот снова.") from None
        raise
    except KeyboardInterrupt:
        pass
