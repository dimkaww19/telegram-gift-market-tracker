import json
import unittest
from unittest.mock import patch

import recent_feed


class RecentFeedTests(unittest.TestCase):
    def setUp(self):
        recent_feed._last_attempt = 0.0
        recent_feed._last_digest = ""

    def test_publishes_changes_once_per_interval(self):
        payload = {"updated_at": None, "listings": 1,
                   "items": [{"slug": "Rose-1", "price": "1 TON"}]}
        response = unittest.mock.MagicMock()
        response.__enter__.return_value = response
        with patch.object(recent_feed, "_github_token", return_value="secret"), \
             patch.object(recent_feed.time, "monotonic", side_effect=[100, 120, 161]), \
             patch.object(recent_feed.urllib.request, "urlopen", return_value=response) as urlopen:
            self.assertTrue(recent_feed.publish_recent_feed(payload))
            self.assertFalse(recent_feed.publish_recent_feed({**payload, "items": [{"slug": "Rose-2"}]}))
            self.assertTrue(recent_feed.publish_recent_feed({**payload, "items": [{"slug": "Rose-2"}]}))
        self.assertEqual(urlopen.call_count, 2)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "PATCH")
        body = json.loads(json.loads(request.data)["body"])
        self.assertEqual(body["items"], [{"slug": "Rose-2"}])
        self.assertEqual(body["listings"], 1)
        self.assertIn("published_at", body)
        self.assertNotIn("secret", request.data.decode())

    def test_count_or_live_url_change_publishes_without_new_items(self):
        response = unittest.mock.MagicMock()
        response.__enter__.return_value = response
        with patch.object(recent_feed, "_github_token", return_value="secret"), \
             patch.object(recent_feed.time, "monotonic", side_effect=[100, 161, 222]), \
             patch.object(recent_feed.urllib.request, "urlopen", return_value=response) as urlopen:
            self.assertTrue(recent_feed.publish_recent_feed({"items": [], "listings": 0}))
            self.assertTrue(recent_feed.publish_recent_feed({"items": [], "listings": 4}))
            self.assertTrue(recent_feed.publish_recent_feed({"items": [], "listings": 4,
                                                              "live_url": "https://example.trycloudflare.com"}))
        self.assertEqual(urlopen.call_count, 3)
