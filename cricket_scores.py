"""Read-only SportScore feed. The local demo clock never depends on this service."""
import asyncio
from datetime import datetime, timedelta, timezone
import logging
import re
import time

import httpx


BASE = "https://sportscore.com"
REFRESH = 60
MAX_STALE = 600
log = logging.getLogger(__name__)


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
    link = re.fullmatch(r"/cricket/match/([a-z0-9][a-z0-9-]{0,179})/?", _text(row.get("url"), 210))
    return {
        "home": home, "away": away, "time": start.isoformat(),
        "slug": link[1] if link else "",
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


def _records(value, limit):
    if isinstance(value, list):
        return [item for item in value[:limit] if isinstance(item, dict)]
    return []


def _players(rows, fields):
    return [
        {"name": _text(p["name"]), **{field: _text(p.get(field), 120 if field == "dismissal" else 12)
                                     for field in fields}}
        for p in _records(rows, 16) if _text(p.get("name"))
    ]


def _compatible_score(old, new, status):
    # The widget and detail feeds refresh separately. Accept a more recent live
    # score, but never replace a known score with a blank or older one.
    if old == new:
        return True
    if status != "live" or not new:
        return False
    if not old:
        return True
    if not all(re.fullmatch(r"[0-9]+/[0-9]+", s) for s in (old, new)):
        return False
    return all(int(a) <= int(b) for a, b in zip(old.split("/"), new.split("/")))


def _scorecard(data, expected):
    """Only use figures for the same meeting. A slug can refer to a rematch."""
    if not isinstance(data, dict) or data.get("sport") != "cricket":
        return None
    raw = data.get("match")
    row = _match(raw, datetime.now(timezone.utc))
    fields = ("time", "home", "away", "status")
    if not row or any(row[key] != expected[key] for key in fields):
        return None
    if not all(_compatible_score(expected[k], row[k], row["status"]) for k in ("home_score", "away_score")):
        return None
    overs = {}
    cricket = raw.get("cricket")
    for side in ("home", "away"):
        team = cricket.get(side) if isinstance(cricket, dict) else None
        if isinstance(team, dict):
            value = _text(team.get("overs"), 10)
            if re.fullmatch(r"\d{1,4}(?:\.[0-5])?", value):
                overs[side] = value
    innings = []
    card = raw.get("scorecard")
    for item in _records(card.get("innings") if isinstance(card, dict) else None, 6):
        batting = _players(item.get("batting"), ("runs", "balls", "fours", "sixes", "sr", "dismissal"))
        bowling = _players(item.get("bowling"), ("overs", "maidens", "runs", "wickets", "econ"))
        if batting or bowling:
            innings.append({"number": _text(item.get("inning"), 3), "batting": batting,
                            "bowling": bowling, "extras": _text(item.get("extras"), 6)})
    return {"home_score": row["home_score"], "away_score": row["away_score"],
            "detail": row["detail"], "overs": overs, "innings": innings}


async def _fetch_card(match):
    params = {"sport": "cricket", "slug": match["slug"], "src": "krikbuzz-live"}
    try:
        async with httpx.AsyncClient(base_url=BASE, timeout=8.0) as client:
            response = await asyncio.wait_for(client.get("/api/widget/match/", params=params), 9)
            response.raise_for_status()
            return _scorecard(response.json(), match)
    except (httpx.HTTPError, ValueError, asyncio.TimeoutError, ImportError, OSError):
        return None


async def _page(client, day, *, retry=False):
    params = {"sport": "cricket", "limit": 50, "src": "krikbuzz-live"}
    path = "/api/widget/matches/"
    if day:
        path = "/api/v1/fixtures/"
        params["date"] = day.isoformat()
    try:
        deadline = 9 if day else (8 if retry else 6)
        response = await asyncio.wait_for(client.get(path, params=params), timeout=deadline)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or data.get("sport") != "cricket":
            return None
        rows = data.get("matches")
        if isinstance(rows, list) and (not rows or any(isinstance(r, dict) and
                r.get("home") and r.get("away") and r.get("status") for r in rows)):
            return rows[:50]
        log.warning("SportScore %s returned an unexpected data format", day or "widget")
    except (httpx.HTTPError, ValueError, asyncio.TimeoutError) as exc:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        log.warning("SportScore %s failed (%s)", day or "widget", status or type(exc).__name__)
        transient = isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, asyncio.TimeoutError))
        if retry and (transient or status in (500, 502, 503, 504)):
            if response is None or "retry-after" not in response.headers:
                await asyncio.sleep(0.35)
                return await _page(client, day)
    return None


async def _fetch(now):
    today = now.date()
    days = [None] + [today + timedelta(days=n) for n in (0, -1, 1, 2)]
    try:
        async with httpx.AsyncClient(base_url=BASE, timeout=8.0) as client:
            return await asyncio.gather(*(_page(client, day, retry=day is None) for day in days))
    except (ImportError, OSError, ValueError, httpx.HTTPError) as exc:
        log.warning("SportScore client unavailable (%s)", type(exc).__name__)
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
        self._cards = {}
        self._card_locks = {}
        self._card_slots = asyncio.Semaphore(4)

    async def scorecard(self, slug, start):
        # Accept only fixtures already shown in our feed. Never proxy arbitrary URLs.
        snapshot = self._last_good
        if not slug or not snapshot or self._failed or time.monotonic() - self._saved_at > MAX_STALE:
            return None
        match = next((m for group in ("live", "finished") for m in snapshot[group]
                      if m["slug"] == slug and m["time"] == start), None)
        if not match:
            return None
        key = (slug, start)
        async with self._card_locks.setdefault(key, asyncio.Lock()):
            cached = self._cards.get(key)
            if cached and cached[0] == match and time.monotonic() < cached[1]:
                return cached[2]
            async with self._card_slots:
                card = await _fetch_card(match)
            self._cards[key] = (match, time.monotonic() + REFRESH, card)
            return card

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
                    keep = {(m["slug"], m["time"]) for group in ("live", "finished")
                            for m in self._last_good[group]}
                    self._cards = {k: v for k, v in self._cards.items() if k in keep}
                    self._card_locks = {k: v for k, v in self._card_locks.items() if k in keep}
                self._refresh_at = time.monotonic() + REFRESH
            if self._last_good is None or time.monotonic() - self._saved_at > MAX_STALE:
                return None
            return {**self._last_good, "stale": self._failed}


scores = ScoreFeed()
