import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from telethon import types

import tracker
from tracker import alert_text, apply_webapp_settings, filter_for, format_prices, init_db, matches_filter, menu, migrate_owner_settings, normalize_filter, recipients_for, record_listings, register_subscriber, save_filter, save_setting, seller_details, watched_ids


def gift(slug="Test-1", price=8_000_000_000):
    return SimpleNamespace(slug=slug, title="Test", num=1,
                           owner_id=types.PeerUser(42), owner_name=None,
                           owner_address=None,
                           resell_amount=[types.StarsTonAmount(price)])


class TrackerTests(unittest.TestCase):
    def test_owner_id_can_follow_signed_in_account(self):
        with patch.object(tracker, "load_dotenv"), patch.dict("os.environ", {
            "API_ID": "123", "API_HASH": "hash", "BOT_TOKEN": "456:token", "OWNER_ID": "auto"
        }, clear=True):
            self.assertIsNone(tracker.load_config().owner_id)

    def test_second_tracker_cannot_lock_same_sessions(self):
        with tempfile.TemporaryDirectory() as temp:
            lock_path = Path(temp) / "tracker.lock"
            with tracker.single_instance(lock_path):
                with self.assertRaisesRegex(RuntimeError, "уже запущен"):
                    with tracker.single_instance(lock_path):
                        pass
            with tracker.single_instance(lock_path):
                pass

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        init_db(self.db)

    def tearDown(self):
        self.db.close()

    def test_seed_and_only_new_listings_alert(self):
        self.assertEqual(record_listings(self.db, 1, [gift()]), [])
        self.assertEqual(record_listings(self.db, 1, [gift()]), [])
        self.assertEqual(len(record_listings(self.db, 1, [gift("Test-2")])), 1)
        self.assertEqual(record_listings(self.db, 1, [gift(price=2_000_000_000)]), [])
        self.assertEqual(self.db.execute("SELECT price FROM listings WHERE gift_id = 1 AND slug = 'Test-1'").fetchone()[0], "2 TON")

    def test_seed_fetches_remaining_pages_before_alerts(self):
        self.assertTrue(tracker.continue_resale_pages(False, True, "next-page"))
        self.assertTrue(tracker.continue_resale_pages(False, False, "next-page"))
        self.assertFalse(tracker.continue_resale_pages(True, True, "next-page"))
        self.assertFalse(tracker.continue_resale_pages(False, False, ""))
        self.assertEqual(record_listings(self.db, 1, [gift("First-1")], seed_only=True), [])
        self.assertEqual(record_listings(self.db, 1, [gift("Second-1")], seed_only=True), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM listings WHERE gift_id = 1").fetchone()[0], 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM seeded WHERE gift_id = 1").fetchone()[0], 0)
        self.db.execute("INSERT INTO seeded VALUES (1)")
        self.db.commit()
        self.assertEqual(record_listings(self.db, 1, [gift("Third-1")]), [gift("Third-1")])

    def test_price_and_links(self):
        self.assertEqual(format_prices([types.StarsTonAmount(1_500_000_000), types.StarsAmount(100, 0)]), "1.5 TON / 100 Stars")
        self.assertEqual(format_prices([types.StarsTonAmount(10_000_000_000)]), "10 TON")
        user = SimpleNamespace(id=42, username="seller", first_name="Seller", last_name="")
        text = alert_text(gift(), [user], [])
        self.assertIn("https://t.me/nft/Test-1", text)
        self.assertIn("https://t.me/seller", text)
        self.assertIn("Объявление: https://t.me/nft/Test-1", text)
        self.assertNotIn("<code>", text)
        self.assertLess(text.index("Объявление:"), text.index("Владелец:"))
        self.assertLess(text.index("Владелец:"), text.index("Цена:"))

    def test_collectible_username(self):
        user = SimpleNamespace(id=42, username=None, usernames=[types.Username("collectible", active=True)], first_name="Seller", last_name="")
        self.assertIn("https://t.me/collectible", alert_text(gift(), [user], []))

    def test_owner_without_username_is_not_mislabeled(self):
        user = SimpleNamespace(id=42, username=None, usernames=[], first_name="Seller", last_name="")
        text = alert_text(gift(), [user], [])
        self.assertIn('tg://user?id=42', text)
        self.assertNotIn('@Seller', text)

    def test_menu_selection(self):
        gifts = [SimpleNamespace(id=1, title="Eternal Rose")]
        title, buttons = menu(self.db, gifts)
        self.assertIn("выбрано: 0", title)
        self.assertTrue(any("🌹 Eternal Rose" in button.text for row in buttons for button in row))
        self.assertNotIn("⬜", str(buttons))
        self.assertEqual(buttons[0][0].data, b"scan")
        self.assertTrue(any(button.data == b"search" for row in buttons for button in row))
        self.assertEqual(buttons[-2][0].data, b"home")

    def test_welcome_then_search_results(self):
        gifts = [SimpleNamespace(id=1, title="Eternal Rose"),
                 SimpleNamespace(id=2, title="Plush Pepe")]
        title, buttons = tracker.welcome_menu(self.db, 42, "https://example.com")
        self.assertIn("Привет", title)
        self.assertEqual(buttons[0][0].data, b"scan")
        self.assertTrue(any(button.data == b"catalog" for row in buttons for button in row))
        self.assertTrue(any(button.data == b"search" for row in buttons for button in row))
        self.assertTrue(any(button.data == b"app" for row in buttons for button in row))
        save_setting(self.db, "search_query", "pepe", user_id=42)
        title, buttons = menu(self.db, gifts, user_id=42)
        self.assertIn("Результаты: pepe · 1", title)
        self.assertTrue(any("🐸 Plush Pepe" in button.text for row in buttons for button in row))
        self.assertFalse(any("Eternal Rose" in button.text for row in buttons for button in row))
        save_setting(self.db, "search_query", "missing", user_id=42)
        title, buttons = menu(self.db, gifts, user_id=42)
        self.assertIn("Ничего не найдено", title)
        self.assertTrue(any(button.data == b"search_clear" for row in buttons for button in row))

    def test_user_settings_are_isolated_across_chat_and_miniapp(self):
        register_subscriber(self.db, 42)
        register_subscriber(self.db, 77)
        save_setting(self.db, "all", "1", user_id=42)
        self.db.execute("INSERT INTO user_watched VALUES (77, 1)")
        self.db.commit()
        save_filter(self.db, 42, 1, {"max_ton": "2", "backdrop_id": "10"})
        self.assertEqual(watched_ids(self.db, 42), set())
        self.assertEqual(watched_ids(self.db, 77), {1})
        self.assertEqual(filter_for(self.db, 1, 77)["max_ton"], "")
        self.assertEqual(filter_for(self.db, 1, 42)["max_ton"], "2")

    def test_static_miniapp_save_updates_only_sender(self):
        gifts = [SimpleNamespace(id=1, title="Test"), SimpleNamespace(id=2, title="Another")]
        register_subscriber(self.db, 42)
        register_subscriber(self.db, 77)
        self.db.execute("INSERT INTO user_watched VALUES (77, 2)")
        self.db.commit()
        apply_webapp_settings(self.db, gifts, 42, json.dumps({"v": 1, "all": False, "all_currency": "ton",
            "selected": [1], "filters": {"1": {"max_ton": "1.5", "backdrop_id": "10", "currency": "ton"}}}))
        self.assertEqual(watched_ids(self.db, 42), {1})
        self.assertEqual(watched_ids(self.db, 77), {2})
        self.assertEqual(filter_for(self.db, 1, 42)["max_ton"], "1.5")
        self.assertEqual(filter_for(self.db, 1, 42)["currency"], "ton")
        self.assertEqual(tracker.all_currency_for(self.db, 42), "ton")
        with self.assertRaises(ValueError):
            apply_webapp_settings(self.db, gifts, 42, json.dumps({"v": 1, "all": False,
                "selected": [999], "filters": {}}))
        self.assertEqual(watched_ids(self.db, 42), {1})

    def test_existing_owner_settings_are_migrated(self):
        save_setting(self.db, "all", "1")
        self.db.execute("INSERT INTO watched VALUES (1)")
        self.db.commit()
        migrate_owner_settings(self.db, 42)
        self.assertEqual(watched_ids(self.db, 42), {1})
        self.assertEqual(tracker.setting(self.db, "all", user_id=42), "1")

    def test_new_listing_recipients_use_each_users_filters(self):
        for user_id in (42, 77, 99):
            register_subscriber(self.db, user_id)
        self.db.executemany("INSERT INTO user_watched VALUES (?, 1)", [(42,), (77,)])
        self.db.commit()
        save_filter(self.db, 42, 1, {"max_ton": "0.5"})
        save_setting(self.db, "all", "1", user_id=99)
        self.assertEqual(recipients_for(self.db, 1, gift(), {99}), [77, 99])

    def test_all_gifts_currency_applies_to_every_collection(self):
        for user_id in (42, 77):
            register_subscriber(self.db, user_id)
        save_setting(self.db, "all", "1", user_id=42)
        save_setting(self.db, "all_currency", "stars", user_id=42)
        self.db.execute("INSERT INTO user_watched VALUES (77, 1)")
        self.db.commit()
        self.assertEqual(recipients_for(self.db, 1, gift(), {42}), [77])
        stars_gift = gift()
        stars_gift.resell_amount = [types.StarsAmount(125, 0)]
        save_filter(self.db, 42, 1, {"currency": "ton"})
        self.assertEqual(recipients_for(self.db, 1, stars_gift, {42}), [42, 77])
        self.assertEqual(recipients_for(self.db, 2, stars_gift, {42}), [42])

    def test_all_gifts_price_limits_and_minimums(self):
        register_subscriber(self.db, 42)
        save_setting(self.db, "all", "1", user_id=42)
        tracker.save_all_currency(self.db, 42, "stars")
        with self.assertRaisesRegex(ValueError, "125 Stars"):
            tracker.save_all_limits(self.db, 42, {"all_max_stars": "124"})
        with self.assertRaisesRegex(ValueError, "7 TON"):
            tracker.save_all_limits(self.db, 42, {"all_max_ton": "6"})
        tracker.save_all_limits(self.db, 42, {"all_max_stars": "125", "all_max_ton": "7"})
        candidate = gift()
        candidate.resell_amount = [types.StarsAmount(126, 0)]
        self.assertEqual(recipients_for(self.db, 1, candidate, {42}), [])
        candidate.resell_amount = [types.StarsAmount(125, 0)]
        self.assertEqual(recipients_for(self.db, 1, candidate, {42}), [42])

    def test_ton_from_price_applies_to_selected_and_all_gifts(self):
        register_subscriber(self.db, 42)
        tracker.apply_webapp_settings(self.db, [SimpleNamespace(id=1)], 42, json.dumps({
            "v": 1, "all": False, "selected": ["1"], "filters": {},
            "all_currency": "ton", "all_min_ton": "100"}))
        self.assertEqual(tracker.all_limits_for(self.db, 42)["all_min_ton"], "100")
        with self.assertRaisesRegex(ValueError, "выше цены до"):
            tracker.normalize_all_limits({"all_min_ton": "100", "all_max_ton": "50"})
        cheap = gift(price=8_000_000_000)
        expensive = gift(price=120_000_000_000)
        self.assertEqual(recipients_for(self.db, 1, cheap, set()), [])
        self.assertEqual(recipients_for(self.db, 1, expensive, set()), [42])
        self.assertEqual(tracker.recipient_currency(self.db, 42, 1, set()), "ton")
        save_setting(self.db, "all", "1", user_id=42)
        self.assertEqual(recipients_for(self.db, 1, cheap, {42}), [])
        self.assertEqual(recipients_for(self.db, 1, expensive, {42}), [42])

    def test_stars_from_price_excludes_cheaper_listings(self):
        register_subscriber(self.db, 42)
        tracker.apply_webapp_settings(self.db, [SimpleNamespace(id=1)], 42, json.dumps({
            "v": 1, "all": True, "selected": [], "filters": {},
            "all_currency": "stars", "all_min_stars": "500"}))
        cheap = gift()
        cheap.resell_amount = [types.StarsAmount(125, 0)]
        expensive = gift()
        expensive.resell_amount = [types.StarsAmount(600, 0)]
        self.assertEqual(recipients_for(self.db, 1, cheap, {42}), [])
        self.assertEqual(recipients_for(self.db, 1, expensive, {42}), [42])

    def test_paused_user_receives_no_listings_and_resume_restores_filter(self):
        register_subscriber(self.db, 42)
        save_setting(self.db, "all", "1", user_id=42)
        self.db.execute("INSERT INTO pending_alerts VALUES (42, 1, 'Test-1', 'old')")
        self.db.commit()
        tracker.save_scanning(self.db, 42, False)
        self.assertFalse(tracker.scanning_for(self.db, 42))
        self.assertEqual(self.db.execute("SELECT count(*) FROM pending_alerts").fetchone()[0], 0)
        self.assertEqual(recipients_for(self.db, 1, gift(), {42}), [])
        tracker.save_scanning(self.db, 42, True)
        self.assertEqual(recipients_for(self.db, 1, gift(), {42}), [42])

    def test_large_gift_id_round_trips_as_string(self):
        gift_id = 6000000000000000001
        gifts = [SimpleNamespace(id=gift_id, title="Large ID")]
        register_subscriber(self.db, 42)
        self.db.execute("INSERT INTO user_watched VALUES (?, ?)", (42, gift_id))
        self.db.commit()
        url = tracker.webapp_start_url(self.db, gifts, 42, "https://example.com/market")
        encoded = url.split("state=", 1)[1]
        import base64
        snapshot = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        self.assertEqual(snapshot["selected"], [str(gift_id)])
        tracker.apply_webapp_settings(self.db, gifts, 42, json.dumps({"v": 1, "all": False,
            "all_currency": "stars", "all_max_stars": "125", "selected": [str(gift_id)], "filters": {}}))
        self.assertEqual(watched_ids(self.db, 42), {gift_id})
        self.assertEqual(tracker.all_limits_for(self.db, 42)["all_max_stars"], "125")
        self.assertTrue(tracker.scanning_for(self.db, 42))
        tracker.apply_webapp_settings(self.db, gifts, 42, json.dumps({"v": 1, "all": True,
            "scanning": False, "selected": [], "filters": {}}))
        self.assertFalse(tracker.scanning_for(self.db, 42))

    def test_webapp_settings_round_trip_ton_selection_and_minimums(self):
        gifts = [SimpleNamespace(id=1)]
        register_subscriber(self.db, 42)
        tracker.apply_webapp_settings(self.db, gifts, 42, json.dumps({
            "v": 1, "all": True, "scanning": True, "all_currency": "ton",
            "all_min_ton": "100", "all_min_stars": "125", "selected": [], "filters": {}}))
        saved = tracker.webapp_settings(self.db, gifts, 42)
        self.assertEqual(saved["all_currency"], "ton")
        self.assertEqual(saved["all_min_ton"], "100")
        self.assertEqual(saved["all_min_stars"], "125")
        self.assertEqual(tracker.all_limits_for(self.db, 42)["all_max_ton"], "")

    def test_status_line_reports_clear_counts(self):
        record_listings(self.db, 1, [gift()])
        line = tracker.status_line(self.db, 125, 10, 3, 2, 1, 0, 0)
        self.assertIn("СОСТОЯНИЕ: работает", line)
        self.assertIn("\n  Проверено: 3/10", line)
        self.assertIn("\n  Лотов в базе: 1", line)
        self.assertIn("\n  Отправлено: 1", line)

    def test_price_backdrop_and_pattern_filters(self):
        candidate = gift(price=2_000_000_000)
        candidate.attributes = [
            types.StarGiftAttributeBackdrop("Emerald", 10, 0, 0, 0, 0, types.StarGiftAttributeRarityRare()),
            types.StarGiftAttributePattern("Stars", SimpleNamespace(id=20), types.StarGiftAttributeRarityRare()),
        ]
        self.assertTrue(matches_filter(candidate, {"max_ton": "2", "backdrop_id": "10", "pattern_id": "20"}))
        self.assertFalse(matches_filter(candidate, {"max_ton": "1", "backdrop_id": "10", "pattern_id": "20"}))
        self.assertFalse(matches_filter(candidate, {"max_stars": "500"}))
        self.assertFalse(matches_filter(candidate, {"backdrop_id": "11"}))
        self.assertFalse(matches_filter(candidate, {"pattern_id": "21"}))
        self.assertFalse(matches_filter(candidate, {"max_ton": "1", "max_stars": "500", "pattern_id": "20"}))
        candidate.resell_amount.append(types.StarsAmount(100, 0))
        self.assertTrue(matches_filter(candidate, {"max_ton": "1", "max_stars": "150", "pattern_id": "20"}))

    def test_filter_normalization(self):
        self.assertEqual(normalize_filter({"max_ton": "1,25", "max_stars": "", "backdrop_id": "10"})["max_ton"], "1.25")
        with self.assertRaises(ValueError):
            normalize_filter({"max_ton": "NaN"})
        with self.assertRaises(ValueError):
            normalize_filter({"pattern_id": "oops"})
        with self.assertRaises(ValueError):
            normalize_filter({"currency": "btc"})

    def test_currency_filter_matches_only_selected_payment_method(self):
        candidate = gift(price=2_000_000_000)
        self.assertTrue(matches_filter(candidate, {"currency": "ton"}))
        self.assertFalse(matches_filter(candidate, {"currency": "stars"}))
        candidate.resell_amount.append(types.StarsAmount(100, 0))
        self.assertTrue(matches_filter(candidate, {"currency": "stars", "max_stars": "150"}))
        self.assertFalse(matches_filter(candidate, {"currency": "ton", "max_ton": "1", "max_stars": "150"}))
        save_filter(self.db, 42, 1, {"currency": "stars"})
        self.assertEqual(filter_for(self.db, 1, 42)["currency"], "stars")

    def test_alert_shows_only_chosen_currency_for_dual_price(self):
        candidate = gift(price=1_000_000_000)
        candidate.resell_amount.append(types.StarsAmount(125, 0))
        self.assertIn("125 Stars", alert_text(candidate, [], [], "stars"))
        self.assertNotIn("TON", alert_text(candidate, [], [], "stars"))
        self.assertIn("1 TON", alert_text(candidate, [], [], "ton"))
        self.assertNotIn("Stars", alert_text(candidate, [], [], "ton"))

    def test_recent_feed_records_only_public_seller_username(self):
        candidate = gift("Test-2")
        public = SimpleNamespace(id=42, username="seller", first_name="Seller", last_name="")
        tracker.record_recent_listing(self.db, 1, candidate, [public], [], now=1_700_000_000)
        feed = tracker.recent_feed_payload(self.db)
        self.assertEqual(feed["items"][0]["seller"], "@seller")
        self.assertEqual(feed["items"][0]["url"], "https://t.me/nft/Test-2")
        self.assertEqual(feed["items"][0]["seen_at"], "2023-11-14T22:13:20Z")
        hidden = SimpleNamespace(id=42, username=None, first_name="Private", last_name="")
        tracker.record_recent_listing(self.db, 1, candidate, [hidden], [], now=1_700_000_001)
        self.assertEqual(tracker.recent_feed_payload(self.db)["items"][0]["seller"], "скрыт")

    def test_existing_filter_table_gets_currency_column(self):
        db = sqlite3.connect(":memory:")
        try:
            db.execute("CREATE TABLE user_gift_filters (user_id INTEGER, gift_id INTEGER, max_ton TEXT, max_stars TEXT, backdrop_id INTEGER, pattern_id INTEGER, PRIMARY KEY(user_id, gift_id))")
            db.execute("INSERT INTO user_gift_filters VALUES (42, 1, '2', NULL, NULL, NULL)")
            init_db(db)
            self.assertEqual(filter_for(db, 1, 42)["currency"], "all")
            self.assertEqual(filter_for(db, 1, 42)["max_ton"], "2")
        finally:
            db.close()


class SellerDetailsTests(unittest.IsolatedAsyncioTestCase):
    async def test_alert_uses_telegram_link_preview(self):
        class FakeBot:
            async def send_message(self, user_id, message, **kwargs):
                self.sent = (user_id, message, kwargs)

        db = sqlite3.connect(":memory:")
        try:
            init_db(db)
            db.execute("INSERT INTO pending_alerts VALUES (42, 1, 'Test-1', 'https://t.me/nft/Test-1')")
            db.execute("INSERT INTO pending_alerts VALUES (42, 1, 'Test-2', 'https://t.me/nft/Test-2')")
            db.commit()
            bot = FakeBot()
            sent = await tracker.deliver_pending(bot, db, target=(1, "Test-2"))
            self.assertEqual(sent, 1)
            self.assertEqual(bot.sent[0], 42)
            self.assertIn("Test-2", bot.sent[1])
            self.assertTrue(bot.sent[2]["link_preview"])
            self.assertEqual(db.execute("SELECT slug FROM pending_alerts").fetchone()[0], "Test-1")
        finally:
            db.close()

    async def test_caches_telegram_catalog_image(self):
        class FakeClient:
            async def download_media(self, sticker, file, thumb):
                self.sticker = sticker
                return b"RIFF\x00\x00\x00\x00WEBPsample"

        with tempfile.TemporaryDirectory() as temp:
            old_dir = tracker.IMAGE_DIR
            tracker.IMAGE_DIR = Path(temp)
            try:
                sticker = SimpleNamespace(thumbs=[], mime_type="image/webp")
                await tracker.cache_gift_images(FakeClient(), [SimpleNamespace(id=123, sticker=sticker)])
                self.assertTrue((Path(temp) / "123.webp").is_file())
            finally:
                tracker.IMAGE_DIR = old_dir

    async def test_caches_selected_pattern_image(self):
        class FakeClient:
            async def download_media(self, document, file, thumb):
                return b"RIFF\x00\x00\x00\x00WEBPsample"

        with tempfile.TemporaryDirectory() as temp:
            old_dir = tracker.PATTERN_DIR
            tracker.PATTERN_DIR = Path(temp)
            try:
                document = SimpleNamespace(thumbs=[], mime_type="image/webp")
                path = await tracker.cache_pattern_image(FakeClient(), 20, document)
                self.assertEqual(path, Path(temp) / "20.webp")
                self.assertTrue(path.is_file())
            finally:
                tracker.PATTERN_DIR = old_dir

    async def test_attribute_options_use_telegram_ids(self):
        class FakeClient:
            async def __call__(self, request):
                self.gift_id = request.gift_id
                return SimpleNamespace(attributes=[
                    types.StarGiftAttributeBackdrop("Emerald", 10, 0, 0, 0, 0, types.StarGiftAttributeRarityRare()),
                    types.StarGiftAttributePattern("Stars", SimpleNamespace(id=20), types.StarGiftAttributeRarityRare()),
                ])

        client = FakeClient()
        documents = {}
        options = await tracker.attribute_options(client, 123, documents)
        self.assertEqual(client.gift_id, 123)
        self.assertEqual(options["backdrops"], [{"id": "10", "name": "Emerald", "center": "#000000", "edge": "#000000"}])
        self.assertEqual(options["patterns"], [{"id": "20", "name": "Stars", "image": "/patterns/20"}])
        self.assertIn(20, documents)

    async def test_fetches_missing_seller_profile(self):
        class FakeClient:
            async def __call__(self, request):
                self.request = request
                return SimpleNamespace(gift=gift(), users=[SimpleNamespace(id=42, username="seller", first_name="Seller", last_name="")], chats=[])

        client = FakeClient()
        detailed_gift, users, chats = await seller_details(client, gift(), [], [])
        self.assertEqual(client.request.slug, "Test-1")
        self.assertIn("https://t.me/seller", alert_text(detailed_gift, users, chats))

    async def test_skips_fetch_when_seller_is_present(self):
        class FakeClient:
            async def __call__(self, request):
                raise AssertionError("Unexpected lookup")

        users = [SimpleNamespace(id=42, username="seller", first_name="Seller", last_name="")]
        _, actual, _ = await seller_details(FakeClient(), gift(), users, [])
        self.assertIs(actual, users)

    async def test_resolves_peer_when_gift_detail_has_no_username(self):
        class FakeClient:
            async def __call__(self, request):
                return SimpleNamespace(gift=gift(), users=[], chats=[])

            async def get_entity(self, peer):
                return SimpleNamespace(id=42, username="resolved", first_name="Seller", last_name="")

        detailed_gift, users, chats = await seller_details(FakeClient(), gift(), [], [])
        self.assertIn("https://t.me/resolved", alert_text(detailed_gift, users, chats))

    async def test_wallet_host_is_shown_as_host_not_owner(self):
        candidate = gift()
        candidate.owner_id = None
        candidate.owner_address = "UQwallet"
        candidate.host_id = types.PeerUser(77)

        class FakeClient:
            async def __call__(self, request):
                return SimpleNamespace(gift=candidate, users=[], chats=[])

            async def get_entity(self, peer):
                return SimpleNamespace(id=77, username="hosted_profile")

        detailed, users, chats = await seller_details(FakeClient(), candidate, [], [])
        text = alert_text(detailed, users, chats)
        self.assertIn("Владелец: UQwallet", text)
        self.assertIn("Профиль с подарком: <a href=\"https://t.me/hosted_profile\">", text)


if __name__ == "__main__":
    unittest.main()
