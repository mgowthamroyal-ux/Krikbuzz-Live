"""Offline tests for the optional real match feed."""
import asyncio
from datetime import date, datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import patch

import httpx

import cricket_scores as feed


NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)


def row(status="live", hour=10, **extra):
    return dict({"home": "India", "away": "Sri Lanka", "status": status,
                 "time": f"2026-12-24T{hour:02d}:00:00Z",
                 "competition": "T20", "home_score": "140/4", "away_score": "-"}, **extra)


class TestCricketScores(unittest.IsolatedAsyncioTestCase):
    async def test_home_uses_utf8_on_windows(self):
        import server
        read_text = Path.read_text

        def windows_read(path, encoding=None, **kwargs):
            return read_text(path, encoding=encoding or "cp1252", **kwargs)

        with patch.object(Path, "read_text", windows_read):
            html = await server.home()
        for label in ("<b>•</b> T20", ">0–5</button>", ">6–10</button>"):
            self.assertIn(label, html)

    async def test_widget_retries_transient_failure_only_once(self):
        for status, headers, calls in ((503, {}, 2), (429, {}, 1), (503, {"Retry-After": "60"}, 1)):
            seen = []

            def upstream(request):
                seen.append(request)
                if len(seen) == 1:
                    return httpx.Response(status, headers=headers)
                return httpx.Response(200, json={"sport": "cricket", "matches": [row()]})

            async with httpx.AsyncClient(base_url=feed.BASE, transport=httpx.MockTransport(upstream)) as client:
                with self.assertLogs(feed.log, level="WARNING"):
                    result = await feed._page(client, None, retry=True)
                self.assertEqual(result, [row()] if calls == 2 else None)
                self.assertEqual(len(seen), calls)

    def test_fixture_link_is_a_local_cricket_slug_only(self):
        self.assertEqual(feed._match(row(url="/cricket/match/blue-star-vs-walton/"), NOW)["slug"],
                         "blue-star-vs-walton")
        for url in (None, "https://example.org/", "/football/match/x/", "/cricket/match/../"):
            self.assertEqual(feed._match(row(url=url), NOW)["slug"], "")

    def test_card_preserves_zeroes_and_newer_live_score(self):
        match = row(home_score="72/3", cricket={"home": {"overs": "9.5"}},
                    scorecard={"innings": [{"inning": 1, "extras": 0,
                        "batting": [{"name": "A", "runs": 0, "dismissal": "not out"}, None],
                        "bowling": [{"name": "B", "wickets": 2, "maidens": 0}]}]})
        answer = feed._scorecard({"sport": "cricket", "match": match},
                                 feed._match(row(home_score="70/2"), NOW))
        self.assertEqual(answer["home_score"], "72/3")
        self.assertEqual(answer["overs"], {"home": "9.5"})
        innings = answer["innings"][0]
        self.assertEqual(innings["extras"], "0")
        self.assertEqual(innings["batting"][0]["runs"], "0")
        self.assertEqual(innings["bowling"][0]["wickets"], "2")

    def test_card_rejects_rematches_regressions_and_malformed_data(self):
        expected = feed._match(row(), NOW)
        for match in (None, row(hour=8), row(home="Other"), row(away="Other"),
                      row(home_score="129/3"), row(home_score=""), row(status="finished")):
            self.assertIsNone(feed._scorecard({"sport":"cricket", "match":match}, expected))
        for data in (None, {}, {"sport":"football", "match":row()}):
            self.assertIsNone(feed._scorecard(data, expected))
        empty = feed._scorecard({"sport":"cricket", "match": row(scorecard={"innings":[None, {}]},
                                cricket={"home":{"overs":"9.8"}})}, expected)
        self.assertEqual(empty["innings"], [])
        self.assertEqual(empty["overs"], {})

    async def test_card_route_only_fetches_selected_listed_match_once(self):
        import server
        cache = feed.ScoreFeed()
        fixtures = [row(url="/cricket/match/india-vs-sri-lanka/"),
                    row("upcoming", time="2099-01-01T14:00:00Z", url="/cricket/match/other/")]
        card = {"overs": {"home":"10"}, "innings":[]}
        with patch.object(server, "cricket_feed", cache), patch.object(feed, "_fetch", return_value=[fixtures]), \
             patch.object(feed, "_fetch_card", return_value=card) as fetch:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app),
                                         base_url="http://test") as client:
                groups = (await client.get("/api/cricket/scores")).json()
                fetch.assert_not_called()
                match = groups["live"][0]
                path = "/api/cricket/scorecard"
                params = {"slug":match["slug"], "start":match["time"]}
                for invalid in (dict(params, slug="other"), dict(params, start="unknown"),
                                {"slug":"other", "start":groups["upcoming"][0]["time"]}):
                    self.assertIsNone((await client.get(path, params=invalid)).json()["card"])
                fetch.assert_not_called()
                results = await asyncio.gather(*(client.get(path, params=params) for _ in range(10)))
                self.assertTrue(all(r.json()["card"] == card for r in results))
                self.assertEqual(results[0].headers["cache-control"], "no-store")
                fetch.assert_awaited_once_with(match)

    def test_live_is_explicit_and_score_format_is_preserved(self):
        groups = feed._group([[row(), row("upcoming", 7), row("unknown", 8),
                               row("upcoming", 14, status_text="Abnormal"),
                               row(time="invalid"), None, {}, row(away="")]], NOW)
        self.assertEqual(len(groups["live"]), 1)
        self.assertEqual(groups["live"][0]["home_score"], "140/4")
        self.assertEqual(groups["live"][0]["away_score"], "")
        self.assertFalse(groups["upcoming"])
        self.assertFalse(groups["finished"])

    def test_unconfirmed_finals_never_displace_a_valid_fixture(self):
        bad = row("finished", 13, home_score="-", away_score="-", status_text="Finished")
        scheduled = row("upcoming", 13)
        grouped = feed._group([[bad], [scheduled]], NOW)
        self.assertEqual(grouped["finished"], [])
        self.assertEqual(grouped["live"], [])
        self.assertEqual(len(grouped["upcoming"]), 1)
        self.assertIsNone(feed._match(row("finished", 13, away_score="140/8"), NOW))

    def test_no_scores_rechecked_after_start_without_inventing_a_result(self):
        missing = row("finished", 10, home_score="—", away_score=None, status_text="Finished")
        self.assertIsNone(feed._match(missing, NOW))
        confirmed = dict(missing, home_score="144/6", away_score="145/5")
        self.assertEqual(feed._group([[missing], [confirmed]], NOW)["finished"][0]["away_score"], "145/5")
        self.assertEqual(feed._match(dict(missing, status_text="No result"), NOW)["detail"], "No result")
        self.assertEqual(feed._match(dict(missing, status="live", status_text="Live"), NOW)["status"], "live")

    def test_calendar_order_timezone_and_duplicates(self):
        groups = feed._group([[row()], [row("finished", time="2026-12-24T15:30:00+05:30"),
            row("finished", 5), row("finished", 8, away_score=0),
            row("upcoming", 19), row("upcoming", 13)]], NOW)
        self.assertEqual(len(groups["live"]), 1)
        self.assertEqual([m["time"][11:13] for m in groups["finished"]], ["08", "05"])
        self.assertEqual(groups["finished"][0]["away_score"], "0")
        self.assertEqual([m["time"][11:13] for m in groups["upcoming"]], ["13", "19"])
        self.assertEqual(groups["upcoming"][0]["home_score"], "")

    async def test_provider_contract(self):
        def upstream(request):
            self.assertEqual(request.url.host, "sportscore.com")
            self.assertEqual(request.url.params["sport"], "cricket")
            self.assertNotIn("authorization", request.headers)
            if request.url.path == "/api/widget/matches/":
                return httpx.Response(200, json={"sport": "cricket", "matches": [row()]})
            self.assertEqual(request.url.path, "/api/v1/fixtures/")
            self.assertEqual(request.url.params["date"], "2026-12-25")
            return httpx.Response(200, json={"sport": "cricket", "matches": []})

        async with httpx.AsyncClient(base_url=feed.BASE, transport=httpx.MockTransport(upstream)) as client:
            self.assertEqual(await feed._page(client, None), [row()])
            self.assertEqual(await feed._page(client, date(2026, 12, 25)), [])

    async def test_invalid_provider_responses(self):
        for error in (httpx.Response(429), httpx.Response(200, text="not json"),
                      httpx.Response(200, json={"matches": []}),
                      httpx.Response(200, json={"sport": "cricket", "matches": [None]}),
                      httpx.ReadTimeout("slow")):
            def upstream(request):
                if isinstance(error, Exception):
                    raise error
                return error
            async with httpx.AsyncClient(base_url=feed.BASE, transport=httpx.MockTransport(upstream)) as client:
                self.assertIsNone(await feed._page(client, None))

    async def test_one_refresh_for_fifty_viewers(self):
        cache = feed.ScoreFeed()
        with patch.object(feed, "_fetch", return_value=[[row()], [], [], [], []]) as fetch:
            viewers = await asyncio.gather(*(cache.read() for _ in range(50)))
            self.assertTrue(all(v == viewers[0] for v in viewers))
            self.assertEqual(len(viewers[0]["live"]), 1)
            fetch.assert_awaited_once()

    async def test_outage_expiry_and_recovery(self):
        cache = feed.ScoreFeed()
        with patch.object(feed, "_fetch", side_effect=[
                [[row()], [], [], [], []], [None]*5, [None]*5, [None, [], [], [], []]]):
            healthy = await cache.read()
            self.assertFalse(healthy["stale"])
            cache._refresh_at = 0
            stale = await cache.read()
            self.assertTrue(stale["stale"])
            self.assertEqual(healthy["checked_at"], stale["checked_at"])
            cache._saved_at -= feed.MAX_STALE + 1
            cache._refresh_at = 0
            self.assertIsNone(await cache.read())
            cache._refresh_at = 0
            recovered = await cache.read()
            self.assertTrue(recovered["partial"])
            self.assertFalse(recovered["stale"])
            self.assertEqual(recovered["live"], [])

    async def test_scores_route_and_no_fake_match_on_failure(self):
        import server
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app),
                                     base_url="http://test") as client:
            with patch.object(server.cricket_feed, "read", return_value=None):
                response = await client.get("/api/cricket/scores")
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertEqual((await client.get("/api/health")).json(), {"status": "ok"})
            data = feed._group([[row()]], NOW)
            with patch.object(server.cricket_feed, "read", return_value=data):
                response = await client.get("/api/cricket/scores")
                self.assertEqual(response.json(), data)
                self.assertEqual(response.headers["cache-control"], "no-store")
