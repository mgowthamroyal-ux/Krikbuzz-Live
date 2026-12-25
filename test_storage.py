"""Run the restart contract against an isolated database, never a configured deployment."""
import secrets
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
import server as s


class TestStorage(unittest.TestCase):
    # A separate integration runner may override this with a disposable test database.
    url = ""

    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(s, "DATABASE_URL", self.url))
        self.enterContext(patch.object(s, "DB_PATH", str(Path(folder) / "restart.sqlite")))
        self.enterContext(patch.object(s, "INTERVAL", 3600))
        self.enterContext(patch.object(s.match_ai, "ENABLED", False))
        s.limits.clear()

    def test_restart_preserves_match_and_fan(self):
        base = "/api/matches/demo/"
        account = {"email": "fan@example.test", "password": secrets.token_urlsafe(18), "name": "Fan"}
        pick = {"innings": 2, "over": 19, "bucket": "6-10"}
        with TestClient(s.app) as client:
            self.assertEqual(bool(s.db.pool), bool(self.url))
            signup = client.post("/api/auth/signup", json=account).json()
            auth = {"Authorization": "Bearer " + signup["token"]}
            uid = signup["user"]["id"]
            self.assertEqual(client.post(base + "predictions", headers=auth, json=pick).status_code, 200)
            chat = client.post(base + "chat", headers=auth, json={"text": "Great match!"}).json()
            self.assertEqual(chat["userId"], uid)
            for _ in range(4):
                client.portal.call(s.advance)
            self.assertEqual(s.live["seq"], 112)

        with TestClient(s.app) as client:
            self.assertEqual(s.live["seq"], 112)
            self.assertEqual(client.post("/api/auth/login", json=account).json()["user"], signup["user"])
            self.assertEqual(client.post(base + "predictions", headers=auth, json=pick).status_code, 409)
            saved = client.get(base + "predictions", headers=auth).json()["predictions"]["19"]
            self.assertEqual(saved["bucket"], pick["bucket"])
            self.assertIsNone(saved["points"])
            for _ in range(5):
                client.portal.call(s.advance)
            # Fail after awarding points but before commit. Retry must score exactly once.
            with patch.object(s, "standings", side_effect=RuntimeError("test rollback")):
                with self.assertRaisesRegex(RuntimeError, "test rollback"):
                    client.portal.call(s.advance)
            self.assertEqual(s.live["seq"], 117)
            self.assertEqual(client.get(base + "balls?since=117").json()["balls"], [])
            self.assertEqual(client.get(base + "leaderboard").json()["leaderboard"][0]["points"], 0)
            self.assertEqual(client.portal.call(s.advance)["seq"], 118)

        with TestClient(s.app) as client:
            self.assertEqual(client.get("/api/matches").json()["matches"][0]["latest"]["seq"], 118)
            replay = client.get(base + "balls?since=108").json()["balls"]
            self.assertEqual([b["seq"] for b in replay], list(range(109, 119)))
            messages = client.get(base + "chat").json()["messages"]
            self.assertEqual(messages, [{"id": chat["id"], "userId": uid, "name": "Fan", "text": "Great match!"}])
            saved = client.get(base + "predictions", headers=auth).json()["predictions"]["19"]
            self.assertEqual(saved["points"], 10)
            self.assertEqual(client.get(base + "leaderboard").json()["leaderboard"],
                             [{"userId": uid, "name": "Fan", "points": 10}])
            self.assertEqual(client.portal.call(s.advance)["seq"], 119)
