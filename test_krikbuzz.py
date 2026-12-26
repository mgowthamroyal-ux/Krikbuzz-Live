import unittest, time, secrets, asyncio, json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import httpx
from fastapi.testclient import TestClient
import server as s

class TestMatch(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(s, "DATABASE_URL", ""))
        self.temp=TemporaryDirectory()
        s.DB_PATH=str(Path(self.temp.name)/"test.sqlite")
        s.INTERVAL=3600
        s.match_ai.ENABLED=False
        s.match_ai.reset_backoff()
        s.inflight_narration.clear()
        s.limits.clear()
        self.client=TestClient(s.app)
        self.client.__enter__()
        self.base="/api/matches/demo/"
        self.account={"name":"Fan","email":"fan@example.test","password":secrets.token_urlsafe(18)}
        self.signup=self.client.post("/api/auth/signup",json={**self.account,"role":"admin"}).json()
        self.auth={"Authorization":"Bearer "+self.signup["token"]}

    def tearDown(self):
        self.client.__exit__(None,None,None)
        self.temp.cleanup()

    def step(self,n):
        async def advance():
            for _ in range(n):
                await s.advance()
        self.client.portal.call(advance)

    def test_health_roles_and_tokens(self):
        self.assertEqual(self.client.get("/api/health").json(),{"status":"ok"})
        self.assertEqual(self.signup["user"]["role"],"fan")
        self.assertEqual(self.client.post(self.base+"simulate",headers=self.auth).status_code,403)
        self.assertEqual(self.client.post(self.base+"simulate").status_code,401)
        self.assertEqual(self.client.post("/api/auth/signup",json=self.account).status_code,409)
        self.assertIn("token",self.client.post("/api/auth/login",json=self.account).json())
        self.assertEqual(self.client.post("/api/auth/logout",headers=self.auth).status_code,200)
        self.assertEqual(self.client.get(self.base+"predictions",headers=self.auth).status_code,401)
        self.assertIn('data-mode="server"',self.client.get("/").text)

    def test_history_and_extras(self):
        deliveries=self.client.get(self.base+"balls").json()["balls"]
        self.assertEqual([x["seq"] for x in deliveries],list(range(1,109)))
        self.assertEqual(sum(x["runs"] for x in deliveries),156)
        self.assertEqual(sum(x["wicket"] for x in deliveries),4)
        self.assertEqual(sum(x["legal"] for x in deliveries),104)
        self.assertEqual(deliveries[-2:],self.client.get(self.base+"balls?since=106").json()["balls"])
        self.assertEqual(s.FIXTURE[-1]["total"],183)

    def test_live_and_ordered_replay(self):
        with self.client.websocket_connect("/ws?matchId=demo&since=106") as ws:
            self.step(1)
            self.assertEqual([ws.receive_json()["seq"] for _ in range(3)],[107,108,109])
        self.step(3)
        with self.client.websocket_connect("/ws?matchId=demo&since=109") as ws:
            self.step(1)
            self.assertEqual([ws.receive_json()["seq"] for _ in range(4)],[110,111,112,113])

    def test_pick_lock_scoring_and_loop(self):
        def pick(over):
            return self.client.post(self.base+"predictions",headers=self.auth,json={"innings":2,"over":over,"bucket":"6-10"})
        self.assertEqual(pick(18).status_code,409)
        self.assertEqual(pick(19).status_code,200)
        self.assertEqual(pick(19).status_code,409)
        self.step(5)
        self.assertEqual(pick(19).status_code,409)
        self.step(5)
        self.assertEqual(self.client.get(self.base+"leaderboard").json()["leaderboard"][0]["points"],10)
        self.assertEqual(pick(20).status_code,200)
        self.step(6)
        self.assertEqual(self.client.get(self.base+"leaderboard").json()["leaderboard"][0]["points"],13)
        self.step(1)
        self.assertEqual(s.live["seq"],125)
        self.assertEqual(s.live["legalBalls"],1)
        self.assertEqual(s.live["cycle"],2)
        self.assertEqual(s.score("11+",3),0)

    def test_chat_and_questions(self):
        def send(text):
            return self.client.post(self.base+"chat",headers=self.auth,json={"text":text})
        self.assertEqual(send("you idiot").status_code,422)
        s.limits.clear()
        with self.client.websocket_connect("/ws?matchId=demo&since=108&ui=1") as ws:
            self.assertEqual(ws.receive_json()["type"],"ready")
            for i in range(5):
                self.assertEqual(send("Great six!").status_code,200)
                self.assertEqual(ws.receive_json()["text"],"Great six!")
            self.assertEqual(send("Wow").status_code,429)
        def ask(q):
            return self.client.post(self.base+"ask",json={"question":q}).json()
        self.assertEqual(ask("What did I miss?")["refs"],[107,108])
        self.assertIn("8 runs",ask("What did I miss?")["answer"])
        self.assertIn("leads India",ask("Who is the top scorer?")["answer"])
        self.assertEqual(ask("Who will win?")["answer"],s.match_ai.UNKNOWN)
        self.assertEqual(ask("What is the stadium capacity?")["answer"],s.match_ai.UNKNOWN)

    def send_chat(self, text):
        return self.client.post(self.base + "chat", headers=self.auth, json={"text": text})

    def test_chat_greeting_reaches_another_viewer_without_ai(self):
        with patch.object(s.match_ai, "ENABLED", True), patch.object(s.match_ai, "_post_chat") as api:
            with self.client.websocket_connect("/ws?matchId=demo&since=108&ui=1") as viewer:
                self.assertEqual(viewer.receive_json()["type"], "ready")
                for greeting in ("helllo", "Hello 👋", "hi", "Hey everyone!", "Hello"):
                    response = self.send_chat(greeting)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(viewer.receive_json(), response.json())
                self.assertEqual(self.send_chat("hi").status_code, 429)
            api.assert_not_called()

    def test_chat_when_provider_is_rate_limited(self):
        async def limited(*args, **kwargs):
            return FakeResponse(429, None, headers={"Retry-After": "15"})

        with patch.object(s.match_ai, "ENABLED", True), patch.object(
            s.match_ai.httpx, "AsyncClient", make_fake_client(limited)
        ):
            with self.assertLogs(s.match_ai.__name__, "WARNING") as logs:
                self.assertEqual(self.send_chat("Great match!").status_code, 200)
            self.assertIn("429", logs.output[0])
            self.assertNotIn("Great match!", logs.output[0])
            self.assertTrue(s.match_ai.in_backoff())
            self.assertEqual(self.send_chat("helllo").status_code, 200)
            self.assertEqual(self.send_chat("Go India!").status_code, 200)
            self.assertEqual(self.send_chat("hi you idiot").status_code, 422)
            reply = self.send_chat("Great match! Extra text needs review.")
            self.assertEqual(reply.status_code, 503)
            self.assertIn("Try again", reply.json()["detail"])
        stored = self.client.get(self.base + "chat").json()["messages"]
        self.assertEqual([m["text"] for m in stored], ["Great match!", "helllo", "Go India!"])

    def test_sports_questions_during_outage_require_a_full_match(self):
        question = "Can India win this match?"
        with patch.object(s.match_ai, "ENABLED", True), patch.object(
            s.match_ai, "choose_validated", return_value=None
        ) as review:
            self.assertEqual(self.send_chat(question).status_code, 200)
            self.assertEqual(self.send_chat("Who is the top scorer?").status_code, 200)
            self.assertEqual(self.send_chat(question + " extra text").status_code, 503)
            self.assertEqual(self.send_chat(question + " idiot").status_code, 422)
            review.return_value = "block"
            self.assertEqual(self.send_chat(question).status_code, 422)
        stored = self.client.get(self.base + "chat").json()["messages"]
        self.assertEqual([m["text"] for m in stored], [question, "Who is the top scorer?"])

    def test_chat_timeout_invalid_reply_and_recovery(self):
        async def timeout(*args, **kwargs):
            raise httpx.ReadTimeout("simulated timeout")

        async def invalid(*args, **kwargs):
            return FakeResponse(200, "no clear verdict")

        async def healthy(*args, **kwargs):
            return FakeResponse(200, "allow")

        with patch.object(s.match_ai, "ENABLED", True):
            for handler in (timeout, invalid):
                s.match_ai.reset_backoff()
                with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(handler)):
                    self.assertEqual(self.send_chat("How many runs?").status_code, 503)
                    self.assertTrue(s.match_ai.in_backoff("chat"))
                    self.assertFalse(s.match_ai.in_backoff())
                    self.assertEqual(self.send_chat("Nice shot!").status_code, 200)
            with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(healthy)), patch.object(
                s.match_ai, "time"
            ) as clock:
                clock.monotonic.return_value = time.monotonic() + 65
                self.assertEqual(self.send_chat("How many runs?").status_code, 200)
                self.assertFalse(s.match_ai.in_backoff("chat"))

    def test_chat_still_checks_messages_after_commentary_failure(self):
        calls = []
        async def provider(url, headers, json):
            task = json["messages"][0]["content"]
            calls.append(task)
            if "Moderate a cricket chat" in task:
                return FakeResponse(200, "allow")
            return FakeResponse(500, None)

        with patch.object(s.match_ai, "ENABLED", True), patch.object(
            s.match_ai.httpx, "AsyncClient", make_fake_client(provider)
        ):
            self.assertIsNone(self.client.portal.call(s.match_ai.generate_commentary, s.live))
            self.assertTrue(s.match_ai.in_backoff())
            self.assertEqual(self.send_chat("Can India chase this?").status_code, 200)
            self.assertEqual(len(calls), 2)
            self.assertTrue(s.match_ai.in_backoff())

    def test_chat_never_overrides_a_block_or_approves_by_prefix(self):
        with patch.object(s.match_ai, "ENABLED", True), patch.object(
            s.match_ai, "choose_validated", return_value="block"
        ) as review:
            self.assertEqual(self.send_chat("Great match!").status_code, 422)
            self.assertEqual(self.send_chat("hello you meanie").status_code, 422)
            self.assertEqual(review.await_count, 2)
            review.return_value = None
            self.assertEqual(self.send_chat("hello\nmore words").status_code, 503)
            self.assertEqual(self.send_chat("Great match! you idiot").status_code, 422)
            self.assertEqual(self.send_chat("  ").status_code, 422)
        self.assertEqual(self.client.get(self.base + "chat").json()["messages"], [])

    def test_ask_current_chase_only(self):
        def ask(question):
            response = self.client.post(self.base + "ask", json={"question":question})
            self.assertEqual(response.status_code, 200)
            return response.json()

        self.assertIn("156/4", ask("What’s India's current score?")["answer"])
        self.assertIn("leads India", ask("Who's the top scorer right now?")["answer"])
        self.assertIn("27 from 16", ask("How many runs does India need?")["answer"])
        self.assertIn("Required rate", ask("Required run-rate for this chase?")["answer"])
        self.assertIn("6 in hand", ask("How many wickets are left?")["answer"])
        for text in ("last 2 balls", "last two deliveries", "What did I miss?"):
            self.assertEqual(ask(text)["refs"], [107,108])

    def test_top_scorers_at_different_points_in_the_chase(self):
        # After the header advances, the answer must still identify its own score.
        async def check():
            balls = [s.event(i, 1, i + 1) for i in range(55)]
            for count, expected, score in (
                (34, "Vihaan leads India with 17 runs.", "44/1 at 5.2"),
                (36, "Vihaan leads India with 18 runs.", "45/1 at 5.4"),
                (39, "Vihaan and Dev share the lead with 18 runs each.", "54/1 at 6.1"),
                (55, "Vihaan leads India with 26 runs.", "74/2 at 8.5"),
            ):
                with self.subTest(deliveries=count):
                    result = await s.match_ai.answer("top scorer", balls[:count])
                    self.assertEqual(result, {"answer": f"{expected} (IND {score} overs)", "refs": []})

        self.client.portal.call(check)

    def test_ask_labels_match_the_stored_score(self):
        for question in ("Who is the top scorer?", "What is India's target?",
                         "How many wickets are left?", "Required run rate?", "What did I miss?"):
            with self.subTest(question=question):
                result = self.client.post(self.base+"ask", json={"question":question}).json()
                self.assertIn("(IND 156/4 at 17.2 overs)", result["answer"])
        self.step(5)
        result = self.client.post(self.base+"ask", json={"question":"What is India's target?"}).json()
        self.assertEqual(result["answer"], "India need 21 from 11 balls. Target 183. (IND 162/4 at 18.1 overs)")

    def test_ask_refuses_other_matches_before_keyword_or_model(self):
        # A model defaulting to 'score' cannot turn an unrelated question into a total.
        with patch.object(s.match_ai, "choose", return_value="score") as choose:
            for text in ("What was the score yesterday?", "What was the score last week?",
                         "Who is Pakistan's top scorer?", "What is Arjun's score?",
                         "Who was Australia's top scorer?", "Score after 8 overs?",
                         "What was the score in the last 5 balls?", "What is the pitch report?",
                         "Will India win?", "Who will score the most runs tomorrow?"):
                with self.subTest(question=text):
                    response = self.client.post(self.base + "ask", json={"question":text})
                    self.assertEqual(response.json(), {"answer":s.match_ai.UNKNOWN})
            choose.assert_not_called()

    def test_websocket_disconnect_during_host_cancellation(self):
        from anyio import CancelScope
        from starlette.websockets import WebSocket

        async def disconnect():
            incoming = asyncio.Queue()
            incoming.put_nowait({"type": "websocket.connect"})
            drained = asyncio.Event()

            async def send(message):
                if message["type"] != "websocket.send":
                    return
                # Disconnect during the ready frame. Cancel the host just as
                # the sender starts its own asynchronous cleanup.
                incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
                try:
                    await asyncio.Event().wait()
                finally:
                    host.cancel()
                    await asyncio.sleep(0)
                    drained.set()

            ws = WebSocket({"type": "websocket", "path": "/ws", "headers": []}, incoming.get, send)
            async with asyncio.timeout(3):
                with CancelScope() as host:
                    await s.stream(ws, "demo", since=s.live["seq"], ui=1)
                    await asyncio.sleep(0)  # Outer cancellation must still take effect.
            self.assertTrue(host.cancelled_caught)
            self.assertTrue(drained.is_set())
            self.assertNotIn(ws, s.subscribers)

        self.client.portal.call(disconnect)

    def test_parallel_delivery(self):
        # Fifty connections to this local ASGI instance, without external network.
        async def fanout():
            from starlette.websockets import WebSocket
            received=[]
            tasks=[]
            queues=[]
            for i in range(50):
                q=asyncio.Queue()
                queues.append(q)
                await q.put({"type":"websocket.connect"})
                async def capture(message,i=i):
                    if message["type"]=="websocket.send":
                        received.append((i,json.loads(message["text"])["seq"],time.perf_counter()))
                socket=WebSocket({"type":"websocket","path":"/ws","headers":[]},q.get,capture)
                tasks.append(asyncio.create_task(s.stream(socket,"demo",108)))
            async with asyncio.timeout(3):
                while len(s.subscribers)<50:
                    await asyncio.sleep(.001)
                start=time.perf_counter()
                await s.advance()
                while len(received)<50:
                    await asyncio.sleep(.001)
            for q in queues:
                await q.put({"type":"websocket.disconnect","code":1000})
            await asyncio.gather(*tasks)
            self.assertEqual({(i,seq) for i,seq,t in received},{(i,109) for i in range(50)})
            self.assertLess(max(t for _,_,t in received)-start,1)
        self.client.portal.call(fanout)

class FakeResponse:
    def __init__(self, status_code=200, content=None, headers=None):
        self.status_code = status_code
        self._content = content
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://example.test/v1/chat/completions")
            response = httpx.Response(self.status_code, request=request, headers=self.headers)
            raise httpx.HTTPStatusError("HTTP error", request=request, response=response)

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}

def make_fake_client(handler):
    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, *args, **kwargs):
            return await handler(*args, **kwargs)
    return FakeAsyncClient

def commentary_reply(payload):
    """Mock a provider response with one grounded sentence per supplied row."""
    lines = {}
    for key, facts in json.loads(payload["messages"][1]["content"]).items():
        bowler, batter = facts["bowler"], facts["batter"]
        if facts["extra"]:
            lines[key] = f"{bowler} bowls a {facts['extra']} to {batter}."
        elif facts["wicket"]:
            lines[key] = f"Wicket for {bowler} as {batter} departs."
        else:
            outcome = {0: "a dot ball", 1: "a single", 2: "two runs", 4: "a four", 6: "a six"}
            lines[key] = f"{batter} gets {outcome[facts['runs']]} off {bowler}."
    return FakeResponse(200, json.dumps(lines))

class TestGeminiOptimization(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(s, "DATABASE_URL", ""))
        self.temp = TemporaryDirectory()
        s.DB_PATH = str(Path(self.temp.name) / "test.sqlite")
        s.INTERVAL = 3600
        self._orig = (s.match_ai.ENABLED, s.match_ai.URL, s.match_ai.KEY, s.match_ai.MODEL)
        s.match_ai.ENABLED = True
        s.match_ai.URL = "https://example.test/v1/chat/completions"
        s.match_ai.KEY = "test-placeholder-not-real"
        s.match_ai.MODEL = "gemini-3.5-flash-lite"
        s.match_ai.reset_backoff()
        s.inflight_narration.clear()
        s.limits.clear()
        self.client = TestClient(s.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        s.match_ai.ENABLED, s.match_ai.URL, s.match_ai.KEY, s.match_ai.MODEL = self._orig
        s.match_ai.reset_backoff()
        s.inflight_narration.clear()
        self.temp.cleanup()

    def test_idle_clock_spends_nothing_then_fills_one_over_without_spoilers(self):
        requests = []
        async def provider(*args, **kwargs):
            requests.append(kwargs["json"])
            return commentary_reply(requests[-1])

        async def tick():
            before = set(s.jobs)
            ball = await s.advance()
            await asyncio.gather(*(s.jobs - before))
            return ball

        async def run():
            with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(provider)):
                await tick()
                self.assertEqual(requests, [])
                queue = asyncio.Queue()
                s.subscribers[object()] = (queue, 1)
                first = await tick()
                self.assertEqual(len(requests), 1)
                self.assertEqual((await s.history())[-1]["seq"], first["seq"])
                for kind in ("ball", "commentary"):
                    message = json.loads(queue.get_nowait())
                    self.assertEqual((message["type"], message["seq"]), (kind, first["seq"]))
                self.assertTrue(queue.empty())
                second = await tick()
                self.assertEqual(len(requests), 1)
                self.assertTrue(s.match_ai.validate_commentary(second["commentary"], second))
                self.assertEqual(len(await s.db.all("SELECT * FROM commentary_cache")), 6)
        self.client.portal.call(run)

    def test_demo_loop_uses_twenty_valid_batches_then_only_cache(self):
        calls = []
        async def provider(*args, **kwargs):
            calls.append(kwargs["json"])
            return commentary_reply(calls[-1])

        async def run():
            with patch("storage.time") as clock, patch.object(
                s.match_ai.httpx, "AsyncClient", make_fake_client(provider)
            ):
                clock.time.return_value = time.time()
                for cycle in (1, 2):
                    for pos in range(len(s.FIXTURE)):
                        ball = s.event(pos, cycle, (cycle - 1) * len(s.FIXTURE) + pos + 1)
                        await s.enrich(ball)
                        clock.time.return_value += 2.8
                    self.assertEqual(len(calls), 20)
                    cached = await s.db.all("SELECT position,text FROM commentary_cache")
                    self.assertEqual(len(cached), 124)
                    for row in cached:
                        self.assertTrue(s.match_ai.validate_commentary(row["text"], s.FIXTURE[row["position"]]))
        self.client.portal.call(run)

    def test_partial_batch_validates_independently_and_skips_cache_hits(self):
        requested = []
        async def provider(*args, **kwargs):
            payload = kwargs["json"]
            requested.append(json.loads(payload["messages"][1]["content"]))
            if len(requested) == 1:
                return FakeResponse(200, json.dumps({
                    "0": "Arjun takes a single.", "1": "Vihaan takes a single.", "2": None,
                    "999": "This row was never requested."}))
            return commentary_reply(payload)

        async def run():
            with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(provider)):
                await s.enrich(s.event(0, 1, 1))
                self.assertEqual(len(await s.db.all("SELECT * FROM commentary_cache")), 1)
                await s.enrich(s.event(1, 2, 125))
            self.assertEqual([len(r) for r in requested], [6, 5])
            self.assertEqual(requested[1]["0"]["label"], "0.2")
            self.assertEqual(len(await s.db.all("SELECT * FROM commentary_cache")), 6)
        self.client.portal.call(run)

    def test_malformed_batch_keeps_fixture_commentary(self):
        async def run():
            for content in ("oops", "[]", '{"0":', '{"0": 4}'):
                with patch.object(s.match_ai, "_post_chat", return_value=content):
                    self.assertEqual(await s.match_ai.generate_lines(s.FIXTURE[:6]), {})
        self.client.portal.call(run)

    def test_provider_cooldown_then_chat_recovers_before_commentary(self):
        with patch.object(s.match_ai, "time") as clock:
            clock.monotonic.return_value = 100
            s.match_ai._record_failure("90", scope="match", rate_limited=True)
            clock.monotonic.return_value = 175
            self.assertTrue(s.match_ai.in_backoff("chat"))
            clock.monotonic.return_value = 191
            self.assertFalse(s.match_ai.in_backoff("chat"))
            self.assertTrue(s.match_ai.in_backoff("match"))
            clock.monotonic.return_value = 221
            self.assertFalse(s.match_ai.in_backoff("match"))
            s.match_ai._record_failure(scope="match", rate_limited=True)
            clock.monotonic.return_value = 400
            self.assertFalse(s.match_ai.in_backoff("chat"))
            self.assertTrue(s.match_ai.in_backoff("match"))

    def test_budget_keeps_room_for_moderation_and_caps_total(self):
        calls = []
        async def provider(*args, **kwargs):
            calls.append(1)
            return FakeResponse(200, "allow")

        async def run():
            with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(provider)):
                for scope, maximum in (("match", 5), ("question", 4), ("chat", 5)):
                    results = await asyncio.gather(*(
                        s.match_ai._post_chat([], scope=scope) for _ in range(15)))
                    self.assertEqual(results.count("allow"), maximum)
                self.assertEqual(len(calls), 14)
                self.assertFalse(s.match_ai.in_backoff("chat"))
                with self.assertRaises(s.match_ai.ModerationUnavailable):
                    await s.match_ai.abusive("A message needing review")
                self.assertTrue(await s.match_ai.abusive("idiot"))
        self.client.portal.call(run)

    def test_commentary_cache_reused_across_cycles(self):
        calls = 0
        ball_c1 = s.event(0, cycle=1, seq=900)
        ball_c2 = s.event(0, cycle=2, seq=1024)
        generated = f"{ball_c1['batter']} takes a single off {ball_c1['bowler']} to move India to {ball_c1['total']}/{ball_c1['wickets']}."

        async def handler(*args, **kwargs):
            nonlocal calls
            calls += 1
            return FakeResponse(200, json.dumps({"0": generated}))

        async def run():
            with s.db.local:
                s.db.local.execute(s.BALL_INSERT, s.ball_values(ball_c1))
                s.db.local.execute(s.BALL_INSERT, s.ball_values(ball_c2))
            with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(handler)):
                await s.enrich(ball_c1)
                await s.enrich(ball_c2)
            row_count = s.db.local.execute("SELECT COUNT(*) FROM commentary_cache").fetchone()[0]
            choice = s.db.local.execute("SELECT choice FROM commentary_cache").fetchone()[0]
            stored_c1 = json.loads(s.db.local.execute("SELECT payload FROM balls WHERE seq=900").fetchone()[0])
            stored_c2 = json.loads(s.db.local.execute("SELECT payload FROM balls WHERE seq=1024").fetchone()[0])
            return row_count, choice, stored_c1, stored_c2

        row_count, choice, stored_c1, stored_c2 = self.client.portal.call(run)
        self.assertEqual(calls, 1)
        self.assertEqual(row_count, 1)
        self.assertEqual(choice, s.match_ai.CACHE_MODE)
        self.assertEqual(stored_c1["commentary"], generated)
        self.assertEqual(stored_c2["commentary"], generated)

    def test_invalid_ai_and_corrupt_cache_not_trusted(self):
        ball = s.event(1, cycle=1, seq=901)  # four by Vihaan off J. Cole
        original = ball["commentary"]
        key = s.delivery_cache_key(ball)
        valid_sentence = f"{ball['batter']} strikes a four off {ball['bowler']} to move India to {ball['total']}/{ball['wickets']}."

        async def bad_handler(*args, **kwargs):
            return FakeResponse(200, json.dumps({"1": f"{ball['batter']} drives a four through the covers off {ball['bowler']}."}))

        async def good_handler(*args, **kwargs):
            return FakeResponse(200, json.dumps({"1": valid_sentence}))

        async def run():
            with s.db.local:
                s.db.local.execute(s.BALL_INSERT, s.ball_values(ball))
            with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(bad_handler)):
                await s.enrich(ball)
            count_after_bad = s.db.local.execute("SELECT COUNT(*) FROM commentary_cache").fetchone()[0]
            stored_after_bad = json.loads(s.db.local.execute("SELECT payload FROM balls WHERE seq=901").fetchone()[0])

            # Insert a tampered cache row and verify it is rejected and replaced by validated AI output.
            with s.db.local:
                s.db.local.execute(
                    "INSERT OR REPLACE INTO commentary_cache(cache_key,position,model,choice,text,created) VALUES(?,?,?,?,?,?)",
                    (key, ball["position"], s.match_ai.MODEL, s.match_ai.CACHE_MODE, "Tampered fake text.", time.time()),
                )

            with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(good_handler)):
                await s.enrich(ball)
            stored_after_good = json.loads(s.db.local.execute("SELECT payload FROM balls WHERE seq=901").fetchone()[0])
            cached = s.db.local.execute("SELECT choice,text FROM commentary_cache WHERE cache_key=?", (key,)).fetchone()
            return count_after_bad, stored_after_bad, stored_after_good, (cached["choice"], cached["text"])

        count_after_bad, stored_after_bad, stored_after_good, cached_pair = self.client.portal.call(run)
        self.assertEqual(count_after_bad, 0)
        self.assertEqual(stored_after_bad["commentary"], original)
        self.assertEqual(stored_after_good["commentary"], valid_sentence)
        self.assertEqual(cached_pair, (s.match_ai.CACHE_MODE, valid_sentence))

    def test_old_template_cache_entries_excluded(self):
        ball = s.event(0, cycle=1, seq=903)
        legacy_key = s.delivery_cache_key(ball)
        generated = f"{ball['batter']} nudges a single off {ball['bowler']} for India."
        calls = 0

        async def handler(*args, **kwargs):
            nonlocal calls
            calls += 1
            return FakeResponse(200, json.dumps({"0": generated}))

        async def run():
            with s.db.local:
                s.db.local.execute(s.BALL_INSERT, s.ball_values(ball))
                # Simulate an old template-selection cache entry under the same key.
                s.db.local.execute(
                    "INSERT OR REPLACE INTO commentary_cache(cache_key,position,model,choice,text,created) VALUES(?,?,?,?,?,?)",
                    (legacy_key, ball["position"], s.match_ai.MODEL, "action", ball["commentary"], time.time()),
                )
            with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(handler)):
                await s.enrich(ball)
            stored = json.loads(s.db.local.execute("SELECT payload FROM balls WHERE seq=903").fetchone()[0])
            cached = s.db.local.execute("SELECT choice,text FROM commentary_cache WHERE cache_key=?", (legacy_key,)).fetchone()
            return stored["commentary"], (cached["choice"], cached["text"])

        commentary, cached_pair = self.client.portal.call(run)
        self.assertEqual(calls, 1)
        self.assertEqual(commentary, generated)
        self.assertEqual(cached_pair, (s.match_ai.CACHE_MODE, generated))

    def test_commentary_validator_grounding(self):
        single_ball = s.event(0, cycle=1, seq=910)   # 1 run
        four_ball = s.event(1, cycle=1, seq=911)     # 4 runs
        dot_ball = s.event(2, cycle=1, seq=912)      # 0 runs
        wide_ball = next(s.event(i, 1, 913) for i, x in enumerate(s.FIXTURE) if x["extra"] == "wide")
        nb_ball = next(s.event(i, 1, 914) for i, x in enumerate(s.FIXTURE) if x["extra"] == "no-ball")
        wkt_ball = next(s.event(i, 1, 915) for i, x in enumerate(s.FIXTURE) if x["wicket"])

        # Valid generated sentences grounded strictly in each ball's facts.
        self.assertTrue(s.match_ai.validate_commentary(
            f"{single_ball['batter']} takes a single off {single_ball['bowler']} to move India to {single_ball['total']}/{single_ball['wickets']}.",
            single_ball,
        ))
        self.assertTrue(s.match_ai.validate_commentary(
            f"{four_ball['batter']} strikes a four off {four_ball['bowler']}, pushing India to {four_ball['total']}/{four_ball['wickets']}!",
            four_ball,
        ))
        self.assertTrue(s.match_ai.validate_commentary(
            f"{dot_ball['bowler']} keeps {dot_ball['batter']} quiet for a dot ball.",
            dot_ball,
        ))
        self.assertTrue(s.match_ai.validate_commentary(
            f"{wide_ball['bowler']} bowls a wide to {wide_ball['batter']}, giving India 1 extra run.",
            wide_ball,
        ))
        self.assertTrue(s.match_ai.validate_commentary(
            f"{nb_ball['bowler']} bowls a no-ball to {nb_ball['batter']}, adding 1 extra run for India.",
            nb_ball,
        ))
        self.assertTrue(s.match_ai.validate_commentary(
            f"Wicket for {wkt_ball['bowler']} as {wkt_ball['batter']} departs with India at {wkt_ball['total']}/{wkt_ball['wickets']}.",
            wkt_ball,
        ))

        # Hallucinated / invalid sentences must all be rejected.
        self.assertFalse(s.match_ai.validate_commentary(
            f"Kohli takes a single off {single_ball['bowler']}.", single_ball))  # invented player
        self.assertFalse(s.match_ai.validate_commentary(
            f"Sameer takes a single off {single_ball['bowler']}.", single_ball))  # wrong fixture player
        self.assertFalse(s.match_ai.validate_commentary(
            f"{four_ball['batter']} hits a four over deep midwicket off {four_ball['bowler']}.", four_ball))  # shot direction
        self.assertFalse(s.match_ai.validate_commentary(
            f"{single_ball['batter']} smashes a four off {single_ball['bowler']}.", single_ball))  # wrong runs
        self.assertFalse(s.match_ai.validate_commentary(
            f"{dot_ball['batter']} picks up a single off {dot_ball['bowler']}.", dot_ball))  # runs on dot
        self.assertFalse(s.match_ai.validate_commentary(
            f"{single_ball['batter']} takes a single, leaving India on 199/9.", single_ball))  # wrong score
        self.assertFalse(s.match_ai.validate_commentary(
            f"{single_ball['batter']} takes a single off {single_ball['bowler']} with a strong strike rate.", single_ball))  # invented stat
        self.assertFalse(s.match_ai.validate_commentary(
            f"{dot_ball['bowler']} removes {dot_ball['batter']} for a wicket.", dot_ball))  # wicket on non-wicket
        self.assertFalse(s.match_ai.validate_commentary(
            f"{wkt_ball['batter']} defends cleanly off {wkt_ball['bowler']} for no run.", wkt_ball))  # missing wicket
        self.assertFalse(s.match_ai.validate_commentary(
            f"{wide_ball['batter']} takes a single off {wide_ball['bowler']}.", wide_ball))  # missing wide
        self.assertFalse(s.match_ai.validate_commentary(
            f"Four! {four_ball['batter']} moves India to {four_ball['total']}/{four_ball['wickets']}.", four_ball))  # two sentences

    def test_rate_limit_and_timeout_backoff_with_fallback(self):
        calls = 0
        ball = s.event(2, cycle=1, seq=902)
        valid_sentence = f"{ball['bowler']} holds {ball['batter']} quiet for a dot ball."

        async def rate_limited(*args, **kwargs):
            nonlocal calls
            calls += 1
            return FakeResponse(429, None, headers={"Retry-After": "10"})

        async def timeout_handler(*args, **kwargs):
            nonlocal calls
            calls += 1
            raise httpx.ReadTimeout("Timed out")

        async def ok_handler(*args, **kwargs):
            nonlocal calls
            calls += 1
            return FakeResponse(200, json.dumps({"0": valid_sentence}))

        async def run():
            with s.db.local:
                s.db.local.execute(s.BALL_INSERT, s.ball_values(ball))
            with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(rate_limited)):
                await s.enrich(ball)
                self.assertTrue(s.match_ai.in_backoff())
                # Second call during backoff must skip HTTP entirely.
                await s.enrich(ball)
            self.assertEqual(calls, 1)
            self.assertEqual(s.db.local.execute("SELECT COUNT(*) FROM commentary_cache").fetchone()[0], 0)
            stored = json.loads(s.db.local.execute("SELECT payload FROM balls WHERE seq=902").fetchone()[0])
            self.assertEqual(stored["commentary"], ball["commentary"])

            # Timeout also activates backoff and returns fallback commentary.
            s.match_ai.reset_backoff()
            with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(timeout_handler)):
                choice, line, validated = await s.match_ai.narration_choice(ball)
                self.assertEqual((choice, line, validated), ("action", ball["commentary"], False))
                self.assertTrue(s.match_ai.in_backoff())
            self.assertEqual(calls, 2)

            # Valid call after backoff expires clears backoff state.
            s.match_ai.reset_backoff()
            with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(ok_handler)):
                choice, line, validated = await s.match_ai.narration_choice(ball)
                self.assertEqual((choice, line, validated), (s.match_ai.CACHE_MODE, valid_sentence, True))
                self.assertFalse(s.match_ai.in_backoff())
            self.assertEqual(calls, 3)

        self.client.portal.call(run)

    def test_inflight_deduplication_and_scoreboard_independence(self):
        calls = 0
        release = asyncio.Event()

        async def slow_handler(*args, json=None, **kwargs):
            nonlocal calls
            calls += 1
            await release.wait()
            return commentary_reply(json)

        async def run():
            q1, q2 = asyncio.Queue(), asyncio.Queue()
            s.subscribers[object()] = (q1, 1)
            s.subscribers[object()] = (q2, 1)
            try:
                with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(slow_handler)):
                    before = set(s.jobs)
                    t0 = time.perf_counter()
                    ball = await s.advance()
                    elapsed = time.perf_counter() - t0
                    self.assertLess(elapsed, 0.25)
                    # Immediate ball event reached both subscribers before AI finished.
                    m1 = json.loads(q1.get_nowait())
                    m2 = json.loads(q2.get_nowait())
                    self.assertEqual((m1["type"], m1["seq"]), ("ball", ball["seq"]))
                    self.assertEqual((m2["type"], m2["seq"]), ("ball", ball["seq"]))
                    # Concurrent enrich for identical delivery shares the single in-flight call.
                    dup_ball = dict(ball, seq=ball["seq"] + 500)
                    with s.db.local:
                        s.db.local.execute(s.BALL_INSERT, s.ball_values(dup_ball))
                    extra_task = asyncio.create_task(s.enrich(dup_ball))
                    await asyncio.sleep(0.02)
                    release.set()
                    await extra_task
                    await asyncio.gather(*tuple(s.jobs - before))
                    # Both subscribers received the commentary update without extra API calls.
                    self.assertEqual(calls, 1)
                    self.assertEqual(json.loads(q1.get_nowait())["type"], "commentary")
                    self.assertEqual(json.loads(q2.get_nowait())["type"], "commentary")
            finally:
                s.subscribers.clear()

        self.client.portal.call(run)

    def test_ask_and_moderation_use_ai_when_enabled(self):
        async def handler(url, headers=None, json=None):
            sys_msg = json["messages"][0]["content"]
            if "Moderate a cricket chat" in sys_msg:
                text = json["messages"][1]["content"]
                return FakeResponse(200, "block" if "meanie" in text else "allow")
            return FakeResponse(200, "score")

        async def run():
            with patch.object(s.match_ai.httpx, "AsyncClient", make_fake_client(handler)):
                self.assertTrue(await s.match_ai.abusive("you meanie"))
                self.assertFalse(await s.match_ai.abusive("great match"))
                reply = await s.match_ai.answer("Give me an update please", await s.history(cycle=s.live["cycle"]))
                self.assertIn("India are", reply["answer"])

        self.client.portal.call(run)

    def test_pwa_manifest_icons_and_service_worker(self):
        m_resp = self.client.get("/manifest.webmanifest")
        self.assertEqual(m_resp.status_code, 200)
        self.assertIn("application/manifest+json", m_resp.headers.get("content-type", ""))
        manifest = m_resp.json()
        self.assertEqual(manifest["name"], "Krikbuzz Live")
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["theme_color"], "#030d1b")
        for icon in manifest["icons"]:
            r = self.client.get(icon["src"])
            self.assertEqual(r.status_code, 200, icon["src"])

        sw_resp = self.client.get("/sw.js")
        self.assertEqual(sw_resp.status_code, 200)
        self.assertEqual(sw_resp.headers.get("service-worker-allowed"), "/")
        self.assertIn("no-cache", sw_resp.headers.get("cache-control", ""))
        sw_text = sw_resp.text
        self.assertIn("url.pathname.startsWith('/api/')", sw_text)
        self.assertIn("request.headers.has('Authorization')", sw_text)
        self.assertIn("url.pathname === '/ws'", sw_text)

        home_html = self.client.get("/").text
        self.assertIn('rel="manifest"', home_html)
        self.assertIn('href="manifest.webmanifest"', home_html)
        self.assertIn('rel="apple-touch-icon"', home_html)

if __name__=="__main__":
    unittest.main()
