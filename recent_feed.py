"""Publish a small public listing feed for the static GitHub Pages Mini App."""

import json
import logging
import os
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

LOG = logging.getLogger("gift_tracker.recent_feed")
ISSUE_API = "https://api.github.com/repos/dimkaww19/telegram-gift-market-tracker/issues/1"
PUBLISH_INTERVAL = 60
_last_attempt = 0.0
_last_digest = ""


def _github_token() -> str | None:
    token = os.getenv("GITHUB_TOKEN", "").strip()
    if token:
        return token
    environment = dict(os.environ, GCM_INTERACTIVE="never", GIT_TERMINAL_PROMPT="0")
    try:
        result = subprocess.run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            text=True, capture_output=True, timeout=10, env=environment, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    return fields.get("password")


def publish_recent_feed(payload: dict) -> bool:
    """Publish changed listings at most once per minute; never expose credentials."""
    global _last_attempt, _last_digest
    items = payload.get("items") or []
    if not items:
        return False
    digest = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    now = time.monotonic()
    if digest == _last_digest or now - _last_attempt < PUBLISH_INTERVAL:
        return False
    _last_attempt = now
    token = _github_token()
    if not token:
        LOG.warning("Recent listings feed needs GITHUB_TOKEN or saved GitHub credentials")
        return False
    body = json.dumps({"updated_at": datetime.now(timezone.utc).isoformat(), "items": items},
                      ensure_ascii=False, separators=(",", ":"))
    request = urllib.request.Request(
        ISSUE_API, data=json.dumps({"body": body}, ensure_ascii=False).encode("utf-8"), method="PATCH",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json", "X-GitHub-Api-Version": "2022-11-28",
                 "User-Agent": "telegram-gift-market-tracker"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15):
            pass
    except urllib.error.HTTPError as error:
        LOG.warning("Recent listings feed update failed with GitHub HTTP %s", error.code)
        return False
    except (OSError, TimeoutError) as error:
        LOG.warning("Recent listings feed update failed: %s", type(error).__name__)
        return False
    _last_digest = digest
    LOG.info("Published %d recent listings", len(items))
    return True
