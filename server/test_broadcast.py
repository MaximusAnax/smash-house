"""Regression checks for OBS retries, match ownership, and older board databases."""

import json
import hashlib
from http.server import ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import broadcast
import server


class BroadcastTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        settings = {
            "DATA_DIR": root, "DB_PATH": root / "smash.db",
            "PUBLIC_DIR": root / "export/public/dev",
            "PRIVATE_DIR": root / "export/private", "BACKUP_DIR": root / "backups",
            "LOG_DIR": root / "logs",
        }
        paths = patch.multiple(server, **settings)
        paths.start()
        self.addCleanup(paths.stop)
        enabled = patch.dict("os.environ", {"OBS_PYTHON": "/test/python"})
        enabled.start()
        self.addCleanup(enabled.stop)
        server.init()
        self.conn = server.db()
        self.addCleanup(self.conn.close)
        self.active = False
        self.calls = []
        output = patch.object(broadcast, "output", side_effect=self.output)
        output.start()
        self.addCleanup(output.stop)

    def output(self, action):
        self.calls.append(action)
        if action == "start":
            self.active = True
        if action == "stop":
            self.active = False
        return {"active": self.active, "recording": False, "reconnecting": False}

    def command(self, action, video="demo_vid001", **extra):
        return broadcast.command(self.conn, {"action": action, "youtube_id": video, **extra}, server.clean_tag)

    def prepare(self, video="demo_vid001"):
        return self.command("prepare", video, p1="Cobalt", p2="Quill")

    def test_retries_and_replay_are_preserved(self):
        self.prepare()
        self.command("start")
        self.command("start")
        self.assertTrue(self.active)
        self.command("stop")
        self.command("stop")
        self.assertFalse(self.active)
        self.assertEqual(broadcast.current(self.conn)["status"], "ended")
        body = dict(p1="Cobalt", p2="Quill", winner="Cobalt", stocks=2,
                    client_id="result-1", youtube_id="demo_vid001")
        result = server.add_game(self.conn, body)
        self.assertEqual(result["result"]["youtube_id"], body["youtube_id"])
        self.assertTrue(server.add_game(self.conn, body)["duplicate"])
        state = server.build_state(self.conn)
        self.assertEqual(state["games"][0]["youtube_id"], body["youtube_id"])
        self.assertEqual(state["broadcast"]["status"], "ended")
        with self.assertRaises(broadcast.BroadcastError):
            self.prepare()

    def test_old_phone_cannot_stop_next_match(self):
        self.prepare()
        self.command("stop")
        self.prepare("demo_vid002")
        self.command("start", "demo_vid002")
        with self.assertRaises(broadcast.BroadcastError):
            self.command("stop")
        self.assertTrue(self.active)
        with self.assertRaises(broadcast.BroadcastError):
            self.prepare("demo_vid003")

    def test_preparation_rejects_unrelated_obs_stream(self):
        self.active = True
        with self.assertRaises(broadcast.BroadcastError):
            self.prepare()
        self.assertIsNone(broadcast.current(self.conn))

    def test_cancel_does_not_stop_manually_started_stream(self):
        self.prepare()
        self.active = True
        self.command("stop")
        self.assertTrue(self.active)
        self.assertNotIn("stop", self.calls)

    def test_unknown_start_outcome_can_be_stopped(self):
        self.prepare()
        with patch.object(broadcast, "output", side_effect=[
                {"active": False}, broadcast.BroadcastError(503, "Connection lost")]):
            with self.assertRaises(broadcast.BroadcastError):
                self.command("start")
        self.assertEqual(broadcast.current(self.conn)["status"], "error")
        self.active = True
        self.command("stop")
        self.assertFalse(self.active)
        self.assertEqual(broadcast.current(self.conn)["status"], "ended")

    def test_old_database_and_plain_result(self):
        # Model the schema deployed before the YouTube field existed.
        self.conn.execute("DROP TABLE games")
        self.conn.executescript(server.SCHEMA.replace(", youtube_id TEXT", ""))
        self.conn.commit()
        server.init()
        server.init()
        result = server.add_game(self.conn, dict(p1="Cobalt", p2="Quill", winner="Quill", stocks=1))
        self.assertIsNone(result["result"]["youtube_id"])
        server.export()
        state = json.loads((server.PUBLIC_DIR / "state.json").read_text())
        self.assertIsNone(state["games"][0]["youtube_id"])

    def test_broadcast_http_requires_house_code(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            url = "http://127.0.0.1:%d/broadcast" % httpd.server_port
            body = json.dumps(dict(action="prepare", youtube_id="demo_vid001",
                                   p1="Cobalt", p2="Quill")).encode()
            with patch.object(server, "CODE_HASH", hashlib.sha256(b"test").hexdigest()):
                with self.assertRaises(HTTPError) as error:
                    urlopen(Request(url, data=body), timeout=3)
                self.assertEqual(error.exception.code, 401)
                error.exception.close()
                self.assertIsNone(broadcast.current(self.conn))
                headers = {"X-House-Code": "test", "Content-Type": "application/json"}
                with urlopen(Request(url, data=body, headers=headers), timeout=3) as response:
                    self.assertEqual(json.load(response)["broadcast"]["status"], "prepared")
                published = json.loads((server.PUBLIC_DIR / "state.json").read_text())
                self.assertEqual(published["broadcast"]["youtube_id"], "demo_vid001")
                self.assertNotIn("password", json.dumps(published).lower())
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
