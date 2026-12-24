"""Read-only SportScore feed. The local demo clock never depends on this service."""
import asyncio
from datetime import datetime, timedelta, timezone
import time

import httpx


BASE = "https://sportscore.com"
REFRESH = 60
MAX_STALE = 600


def _text(value, limit=120):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    value = " ".join(str(value).split())[:limit]
    return "" if value in ("-", "—") else value


def _match(row, now):
    if not isinstance(row, dict):
        return None
    home, away = _text(row.get("home")), _text(row.get("away"))
    status = _text(row.get("status")).lower()
    detail = _text(row.get("status_text"))
    if not home or not away or status not in ("live", "finished", "upcoming"):
        return None
    try:
        start = datetime.fromisoformat(_text(row.get("time")).replace("Z", "+00:00"))
        if start.tzinfo is None:
            return None
        start = start.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None
    if status == "upcoming" and (start <= now or detail.lower() in {
        "abnormal", "cancelled", "canceled", "postponed", "abandoned"
    }):
        return None
    home_score = _text(row.get("home_score"), 48) if status != "upcoming" else ""
    away_score = _text(row.get("away_score"), 48) if status != "upcoming" else ""
    if status == "finished":
        # An empty "Finished" row can appear before play. Never infer a result
        # or switch it to live. Reconsider it on the next provider refresh.
        if start > now:
            return None
        if not (home_score or away_score) and detail.casefold() not in {
            "abandoned", "match abandoned", "no result", "cancelled", "canceled"
        }:
            return None
    return {
        "home": home, "away": away, "time": start.isoformat(),
        "home_score": home_score, "away_score": away_score,
        "competition": _text(row.get("competition")) or "Cricket",
        "status": status, "detail": detail,
    }


def _group(pages, now):
    # The live widget comes first and takes precedence over calendar duplicates.
    unique = {}
    for page in pages:
        for raw in page or ():
            match = _match(raw, now)
            if match:
                key = (match["time"], match["home"].casefold(), match["away"].casefold())
                unique.setdefault(key, match)
    groups = {"live": [], "upcoming": [], "finished": []}
    for match in sorted(unique.values(), key=lambda m: m["time"]):
        groups[match["status"]].append(match)
    groups["finished"].reverse()
    return groups


async def _page(client, day):
    params = {"sport": "cricket", "limit": 50, "src": "krikbuzz-live"}
    path = "/api/widget/matches/"
    if day:
        path = "/api/v1/fixtures/"
        params["date"] = day.isoformat()
    try:
        response = await asyncio.wait_for(client.get(path, params=params), timeout=9)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or data.get("sport") != "cricket":
            return None
        rows = data.get("matches")
        if isinstance(rows, list) and (not rows or any(isinstance(r, dict) and
                r.get("home") and r.get("away") and r.get("status") for r in rows)):
            return rows[:50]
    except (httpx.HTTPError, ValueError, asyncio.TimeoutError):
        pass
    return None


async def _fetch(now):
    today = now.date()
    days = [None] + [today + timedelta(days=n) for n in (0, -1, 1, 2)]
    try:
        async with httpx.AsyncClient(base_url=BASE, timeout=8.0) as client:
            return await asyncio.gather(*(_page(client, day) for day in days))
    except (ImportError, OSError, ValueError, httpx.HTTPError):
        # An unusable system proxy or certificate store must not break the demo.
        return [None] * len(days)


class ScoreFeed:
    """Share one refresh among viewers, including during provider outages."""

    def __init__(self):
        self._lock = asyncio.Lock()
        self._refresh_at = 0
        self._last_good = None
        self._saved_at = 0
        self._failed = False

    async def read(self):
        async with self._lock:
            if time.monotonic() >= self._refresh_at:
                now = datetime.now(timezone.utc)
                pages = await _fetch(now)
                # A calendar without today's feed cannot establish live status.
                self._failed = pages[0] is None and pages[1] is None
                if not self._failed:
                    self._last_good = {
                        **_group(pages, now),
                        "checked_at": now.isoformat(),
                        "partial": any(page is None for page in pages),
                    }
                    self._saved_at = time.monotonic()
                self._refresh_at = time.monotonic() + REFRESH
            if self._last_good is None or time.monotonic() - self._saved_at > MAX_STALE:
                return None
            return {**self._last_good, "stale": self._failed}


scores = ScoreFeed()
