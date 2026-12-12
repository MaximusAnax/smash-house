"""Challenge lifecycle checks with simulated OBS, YouTube, and OCR."""

import base64
import copy
import hashlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import broadcast
import server

PLAY = {"screen": "other", "players": [], "debug_text": [["6:52.34", 0.85, 0.05, 0.03, 1]]}
# What the reader returned for three frames of one real fight through the capture card (tags
# replaced). There is no timer, a tag in view makes it call the frame "victory", and the % is
# read once, missed once and misread twice.
FIGHT = [
    {"screen": "victory", "players": [], "debug_text": [
        ["Quill", 0.510, 0.411, 0.026, 1], ["Cobalt", 0.644, 0.449, 0.025, 1],
        ["126%", 0.676, 0.853, 0.07, 1], ["Cobalt", 0.301, 0.935, 0.016, 1], ["Quill", 0.687, 0.935, 0.02, 1]]},
    {"screen": "other", "players": [], "debug_text": [
        ["57,7", 0.285, 0.853, 0.07, 1], ["1263", 0.674, 0.853, 0.085, 1], ["Cobalt", 0.301, 0.932, 0.019, 1]]},
    {"screen": "victory", "players": [], "debug_text": [
        ["Cobalt", 0.612, 0.103, 0.025, 1], ["Quill", 0.561, 0.492, 0.028, 1],
        ["68\u0e3f%", 0.286, 0.853, 0.07, 1], ["1283", 0.673, 0.853, 0.085, 1], ["Cobalt", 0.298, 0.933, 0.021, 1]]}]
# The victory splash and a stats screen the reader did not recognise as one: names, and the
# stats screen's own figures, which are low on the screen but small.
NOT_A_FIGHT = [
    {"screen": "victory", "players": [], "debug_text": [
        ["CAPTAIN", 0.138, 0.053, 0.052, 1], ["FALCON", 0.139, 0.093, 0.054, 1], ["Cobalt", 0.192, 0.170, 0.041, 1]]},
    {"screen": "other", "players": [], "debug_text": [
        ["2", 0.371, 0.041, 0.137, 1], ["2:22", 0.283, 0.558, 0.096, 1], ["1", 0.390, 0.693, 0.037, 1],
        ["3", 0.799, 0.693, 0.039, 1], ["-3", 0.371, 0.767, 0.044, 1], ["-1", 0.786, 0.770, 0.041, 1],
        ["O", 0.798, 0.848, 0.041, 1], ["OK", 0.404, 0.920, 0.031, 1]]}]
RESULT = {"screen": "stats", "stocks_left": 2, "players": [
    {"tag": "Cobalt", "place": 1, "falls": 1, "sds": 0, "kos": 3, "out_at": None},
    {"tag": "Quill", "place": 2, "falls": 3, "sds": 0, "kos": 1, "out_at": "2:30"}], "missing": []}


class ChallengeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        settings = dict(DATA_DIR=root, DB_PATH=root / "smash.db", PUBLIC_DIR=root / "export/public/dev",
                        PRIVATE_DIR=root / "export/private", BACKUP_DIR=root / "backups", LOG_DIR=root / "logs")
        paths = patch.multiple(server, **settings)
        paths.start()
        self.addCleanup(paths.stop)
        environment = patch.dict("os.environ", dict(OBS_PYTHON="test", YOUTUBE_CREDENTIALS_FILE="test",
                                 YOUTUBE_STREAM_ID="stream", READER="command", READER_CMD="test"))
        environment.start()
        self.addCleanup(environment.stop)
        server.init()
        self.conn = server.db()
        self.addCleanup(self.conn.close)
        self.active = False
        self.calls = []
        self.events = {}
        self.raw = copy.deepcopy(PLAY)
        for owner, name, value in ((broadcast, "output", self.output), (broadcast, "youtube", self.youtube),
                                   (broadcast.reader, "read_raw", lambda *a, **k: copy.deepcopy(self.raw))):
            mocked = patch.object(owner, name, side_effect=value)
            mocked.start()
            self.addCleanup(mocked.stop)

    def output(self, action, body=None):
        self.calls.append(("obs", action))
        if action == "start":
            self.active = True
        if action == "stop":
            self.active = False
        data = {"active": self.active, "recording": False, "duration_ms": 120000}
        if action == "screenshot":
            data["image"] = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()
        return data

    def youtube(self, action, body):
        self.calls.append(("youtube", action))
        if action == "create":
            video = "demo_vid%03d" % (len(self.events) + 1)
            self.events[body["id"]] = video
            return {"youtube_id": video}
        if action == "find":
            return {"youtube_id": self.events.get(body["id"])}
        if action == "stream":
            return {"server": "rtmps://example.test", "key": "secret-test-key"}
        if action == "status":
            return {"status": "live"}
        if action == "finish":
            return {"status": "complete"}
        return {}

    def challenge(self, token="request-0001", p1="Cobalt", p2="Quill"):
        return broadcast.command(self.conn, dict(action="challenge", client_id=token, p1=p1, p2=p2), server.clean_tag)["broadcast"]

    def command(self, action, challenge_id=None):
        match = broadcast.current(self.conn)
        return broadcast.command(self.conn, dict(action=action, challenge_id=challenge_id or match["id"]), server.clean_tag)

    def tick(self, count=1):
        for _ in range(count):
            self.conn.execute("UPDATE challenges SET last_attempt=0")
            self.conn.commit()
            broadcast.tick(self.conn, server.add_game)

    def live(self):
        self.challenge()
        self.tick(3)
        self.assertEqual(broadcast.current(self.conn)["status"], "live")

    def finish(self):
        self.tick(3)  # several gameplay frames
        self.raw = copy.deepcopy(RESULT)
        self.tick(3)  # matching stats twice, then stop and score

    def manual(self):
        return broadcast.command(self.conn, dict(action="go_live", client_id="manual-request-01"), server.clean_tag)["broadcast"]

    def test_manual_stream_does_not_read_or_score_and_can_end(self):
        match = self.manual()
        self.assertEqual(self.manual()["id"], match["id"])
        self.tick(3)
        self.raw = copy.deepcopy(RESULT)
        self.tick(6)
        self.assertEqual(broadcast.current(self.conn)["status"], "live")
        self.assertNotIn(("obs", "screenshot"), self.calls)
        self.command("stop")
        self.tick()
        self.assertEqual(broadcast.current(self.conn)["status"], "ended")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM games").fetchone()[0], 0)

    def test_challenge_joins_house_stream_and_scores_without_stopping_it(self):
        old = self.manual()
        self.tick(3)
        calls = len(self.calls)
        match = self.challenge()
        self.assertEqual(self.challenge()["id"], match["id"])
        with self.assertRaises(broadcast.BroadcastError):
            self.challenge(token="competing-request")
        self.tick()
        current = broadcast.current(self.conn)
        self.assertEqual(current["parent_id"], old["id"])
        self.assertEqual(current["youtube_id"], current["house_stream"]["youtube_id"])
        self.assertEqual(current["status"], "live")
        for challenge_id in (old["id"], current["id"]):
            with self.assertRaises(broadcast.BroadcastError):
                self.command("stop", challenge_id)
        self.finish()
        current = broadcast.current(self.conn)
        self.assertEqual(current["id"], old["id"])
        self.assertEqual(current["status"], "live")
        self.assertEqual(current["recent_challenges"][0]["game_id"], 1)
        self.assertEqual(current["recent_challenges"][0]["replay_start_s"], 115)
        self.assertEqual(current["recent_challenges"][0]["replay_end_s"], 120)
        self.assertTrue(self.active)
        self.assertEqual(len(self.events), 1)
        self.assertNotIn(("obs", "stop"), self.calls[calls:])
        self.assertNotIn(("obs", "start"), self.calls[calls:])
        self.assertNotIn(("youtube", "finish"), self.calls[calls:])
        self.command("stop")
        self.tick()
        self.assertFalse(self.active)
        self.assertEqual(broadcast.current(self.conn)["mode"], "manual")

    def test_cancelling_embedded_challenge_preserves_house_stream_and_survives_restart(self):
        old = self.manual()
        self.tick(3)
        self.challenge()
        server.init()
        self.tick()
        self.command("cancel")
        self.tick()
        self.assertEqual(broadcast.current(self.conn)["id"], old["id"])
        self.assertTrue(self.active)
        self.challenge(token="next-challenge")
        self.tick()
        self.assertEqual(broadcast.current(self.conn)["status"], "live")
        self.assertEqual(len(self.events), 1)

    def test_embedded_challenge_pushes_created_and_live_once(self):
        import notifications
        self.manual()
        self.tick(3)
        with patch.object(notifications, "public_config", return_value={"enabled": True}):
            notifications.observe(self.conn, broadcast.current(self.conn))
            match = self.challenge()
            notifications.observe(self.conn, match)
            self.tick()
            notifications.observe(self.conn, broadcast.current(self.conn))
            notifications.observe(self.conn, broadcast.current(self.conn))
        events = [json.loads(row[0]) for row in self.conn.execute("SELECT payload FROM push_events WHERE challenge_id=?", (match["id"],))]
        self.assertEqual({event["kind"] for event in events}, {"created", "live"})
        self.assertTrue(all("Cobalt vs. Quill" in event["body"] for event in events))

    def test_embedded_cancellation_does_not_need_obs_and_releases_house_controls(self):
        house = self.manual()
        self.tick(3)
        self.challenge()
        self.tick()
        self.command("cancel")
        with patch.object(broadcast, "output", side_effect=broadcast.BroadcastError(503, "OBS unavailable")) as obs:
            self.tick()
            obs.assert_not_called()
        self.assertEqual(broadcast.current(self.conn)["id"], house["id"])
        self.assertEqual(broadcast.current(self.conn)["recent_challenges"][0]["status"], "cancelled")
        self.command("stop", house["id"])
        self.assertEqual(broadcast.current(self.conn)["status"], "stopping")

    def test_finish_embedded_challenge_reviews_result_without_ending_house_stream(self):
        house = self.manual()
        self.tick(3)
        challenge = self.challenge()
        self.tick()
        calls = len(self.calls)
        self.command("finish_challenge")
        self.command("finish_challenge")  # repeated clicks are harmless
        with patch.object(broadcast, "output", side_effect=broadcast.BroadcastError(503, "OBS unavailable")):
            self.tick()
        review = broadcast.current(self.conn)
        self.assertEqual(review["status"], "needs_result")
        self.assertEqual(review["youtube_id"], review["house_stream"]["youtube_id"])
        self.assertIsNone(review["replay_end_s"])
        self.assertTrue(self.active)
        with self.assertRaises(broadcast.BroadcastError):
            self.command("stop", house["id"])
        out = server.add_game(self.conn, dict(p1="Cobalt", p2="Quill", winner="Cobalt", stocks=2,
                                            duration_s=150, challenge_id=challenge["id"]))
        self.assertEqual(out["result"]["youtube_id"], review["youtube_id"])
        self.assertEqual(broadcast.current(self.conn)["id"], house["id"])
        self.assertNotIn(("obs", "stop"), self.calls[calls:])
        self.assertNotIn(("youtube", "finish"), self.calls[calls:])

    def test_embedded_scoring_survives_missing_obs_replay_end_time(self):
        house = self.manual()
        self.tick(3)
        self.challenge()
        self.tick()
        self.tick(3)
        self.raw = copy.deepcopy(RESULT)
        self.tick(2)
        self.assertEqual(broadcast.current(self.conn)["status"], "stopping")
        with patch.object(broadcast, "output", side_effect=broadcast.BroadcastError(503, "OBS unavailable")):
            self.tick()
        current = broadcast.current(self.conn)
        self.assertEqual(current["id"], house["id"])
        self.assertEqual(current["recent_challenges"][0]["status"], "ended")
        self.assertIsNone(current["recent_challenges"][0]["replay_end_s"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM games").fetchone()[0], 1)

    def test_export_advertises_manual_stream_support_only_when_configured(self):
        self.assertTrue(server.build_state(self.conn)["config"]["manual_streams"])
        with patch.dict("os.environ", OBS_PYTHON=""):
            config = server.build_state(self.conn)["config"]
            self.assertFalse(config["manual_streams"])
            self.assertFalse(config["stream_controls"])

    def test_long_session_warns_without_ending_an_active_challenge(self):
        house = self.manual()
        self.tick(3)
        self.assertFalse(broadcast.current(self.conn)["archive_warning"])
        self.conn.execute("UPDATE challenges SET created_at=created_at-? WHERE id=?",
                          (broadcast.ARCHIVE_WARNING_AFTER_S, house["id"]))
        self.conn.commit()
        self.assertTrue(broadcast.current(self.conn)["archive_warning"])
        self.challenge()
        self.tick(2)
        self.assertTrue(broadcast.current(self.conn)["house_stream"]["archive_warning"])
        self.assertTrue(self.active)
        self.assertNotIn(("obs", "stop"), self.calls)
        with self.assertRaises(broadcast.BroadcastError):
            self.command("stop", house["id"])

    def test_idle_worker_leaves_obs_idle(self):
        self.tick(3)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.active)

    def test_challenge_starts_stream_and_scores_once(self):
        match = self.challenge()
        self.assertEqual(self.challenge()["id"], match["id"])
        self.tick(3)
        self.assertTrue(self.active)
        self.finish()
        result = broadcast.current(self.conn)
        self.assertEqual(result["status"], "ended")
        self.assertFalse(self.active)
        games = server.build_state(self.conn)["games"]
        self.assertEqual(len(games), 1)
        self.assertEqual(games[0]["youtube_id"], result["youtube_id"])
        self.assertEqual((games[0]["winner"], games[0]["stocks"], games[0]["duration_s"]), ("Cobalt", 2, 150))
        self.tick(5)
        self.assertEqual(len(server.build_state(self.conn)["games"]), 1)
        self.assertEqual(self.challenge()["id"], match["id"])
        self.assertEqual(sum(call == ("youtube", "create") for call in self.calls), 1)
        self.assertNotIn("secret-test-key", json.dumps(server.build_state(self.conn)))

    def test_one_active_match_even_between_separate_connections(self):
        self.challenge()
        other = server.db()
        try:
            with self.assertRaises(broadcast.BroadcastError):
                broadcast.command(other, dict(action="challenge", client_id="request-0002", p1="Comet", p2="Marble"), server.clean_tag)
        finally:
            other.close()
        with self.assertRaises(broadcast.BroadcastError):
            self.challenge("request-0003", p1="Quill", p2="Quill")

    def test_old_page_cannot_stop_new_challenge(self):
        first = self.challenge()
        self.command("cancel")
        self.tick()
        self.challenge("request-0002")
        with self.assertRaises(broadcast.BroadcastError):
            self.command("stop", first["id"])

    def test_cancel_does_not_stop_unrelated_obs_output(self):
        self.active = True
        self.challenge()
        self.tick()
        self.command("cancel")
        self.tick()
        self.assertTrue(self.active)
        self.assertNotIn(("obs", "stop"), self.calls)
        self.assertEqual(broadcast.current(self.conn)["status"], "cancelled")

    def test_previous_stats_and_victory_cannot_score_new_match(self):
        self.live()
        self.raw = copy.deepcopy(RESULT)
        self.tick(4)
        self.raw = {"screen": "victory", "players": []}
        self.tick(4)
        self.raw = copy.deepcopy(RESULT)
        self.tick(4)
        self.assertTrue(self.active)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM games").fetchone()[0], 0)

    def test_a_real_fight_without_a_timer_counts_as_gameplay(self):
        match = self.challenge()
        self.tick(3)
        for frame in FIGHT:
            self.raw = copy.deepcopy(frame)
            self.tick()
        self.raw = copy.deepcopy(RESULT)
        self.tick(3)
        self.assertEqual(broadcast.current(self.conn)["status"], "ended")
        self.assertEqual(len(server.build_state(self.conn)["games"]), 1)
        self.assertEqual(broadcast.current(self.conn)["id"], match["id"])

    def test_results_screens_do_not_count_as_gameplay(self):
        self.live()
        for frame in NOT_A_FIGHT:
            self.raw = copy.deepcopy(frame)
            self.tick(4)
            self.assertEqual(broadcast.latest(self.conn)["seen_play"], 0)
        self.raw = copy.deepcopy(RESULT)
        self.tick(4)
        self.assertTrue(self.active)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM games").fetchone()[0], 0)

    def test_other_players_and_disagreeing_results_are_ignored(self):
        self.live()
        self.tick(3)
        self.raw = copy.deepcopy(RESULT)
        self.raw["players"][1]["tag"] = "Marble"
        self.tick(3)
        self.assertTrue(self.active)
        self.raw = copy.deepcopy(RESULT)
        self.tick()
        self.raw["stocks_left"] = 1
        self.tick()
        self.assertTrue(self.active)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM games").fetchone()[0], 0)

    def test_partial_read_stops_stream_and_allows_manual_review(self):
        self.live()
        self.tick(3)
        self.raw = copy.deepcopy(RESULT)
        self.raw["players"][1]["kos"] = None
        self.tick(3)
        match = broadcast.current(self.conn)
        self.assertFalse(self.active)
        self.assertEqual(match["status"], "needs_result")
        body = dict(p1="Cobalt", p2="Quill", winner="Cobalt", stocks=2, challenge_id=match["id"])
        out = server.add_game(self.conn, body)
        self.assertEqual(broadcast.current(self.conn)["game_id"], out["game_id"])
        self.assertTrue(server.add_game(self.conn, body)["duplicate"])
        self.challenge("request-0002")

    def test_reader_failure_is_visible_and_manual_finish_still_works(self):
        self.live()
        original = broadcast.current(self.conn)
        self.raw = {"screen": "error", "players": [], "missing": ["reader"]}
        self.tick()
        self.assertIn("reader", broadcast.current(self.conn)["error"])
        self.command("stop")
        self.tick()
        self.assertFalse(self.active)
        review = broadcast.current(self.conn)
        self.assertEqual(review["status"], "needs_result")
        self.assertEqual(review["youtube_id"], original["youtube_id"])
        out = server.add_game(self.conn, dict(p1="Cobalt", p2="Quill", winner="Cobalt", stocks=2,
                                            duration_s=150, challenge_id=original["id"]))
        self.assertEqual(out["result"]["youtube_id"], original["youtube_id"])
        self.assertEqual(broadcast.current(self.conn)["status"], "ended")

    def test_lost_youtube_create_reply_is_recovered_without_duplicate(self):
        self.challenge()
        real = self.youtube
        def lost_reply(action, body):
            result = real(action, body)
            if action == "create":
                raise broadcast.BroadcastError(503, "Connection lost")
            return result
        with patch.object(broadcast, "youtube", side_effect=lost_reply):
            self.tick()
        self.tick()
        self.assertEqual(len(self.events), 1)
        self.assertEqual(broadcast.current(self.conn)["status"], "starting")

    def test_unconfirmed_creation_never_blindly_creates_again(self):
        self.challenge()
        real = self.youtube
        def lost_create(action, body):
            if action == "create":
                raise broadcast.BroadcastError(503, "Connection lost")
            return real(action, body)
        with patch.object(broadcast, "youtube", side_effect=lost_create):
            self.tick()
        self.tick(3)
        self.assertEqual(len(self.events), 0)
        self.assertIn("confirm", broadcast.current(self.conn)["error"])

    def test_failed_obs_start_is_retried_on_same_event(self):
        self.challenge()
        self.tick()
        with patch.object(broadcast, "output", side_effect=broadcast.BroadcastError(503, "Disconnected")):
            self.tick()
        self.tick(2)
        self.assertTrue(self.active)
        self.assertEqual(len(self.events), 1)

    def test_rejected_event_creation_can_be_retried_after_setup_is_fixed(self):
        self.challenge()
        real = self.youtube
        def reject_create(action, body):
            if action == "create":
                raise broadcast.BroadcastError(503, "YouTube rejected the request", rejected=True)
            return real(action, body)
        with patch.object(broadcast, "youtube", side_effect=reject_create):
            self.tick()
        self.assertEqual(broadcast.latest(self.conn)["creation_attempted"], 0)
        self.tick()
        self.assertEqual(len(self.events), 1)
        self.assertEqual(broadcast.current(self.conn)["status"], "starting")

    def test_result_commit_recovers_after_lost_final_status(self):
        self.live()
        self.tick(3)
        self.raw = copy.deepcopy(RESULT)
        self.tick(2)
        real = server.add_game
        def lost_after_save(conn, body, **kw):
            real(conn, body, **kw)
            raise broadcast.BroadcastError(503, "Reply lost")
        broadcast.tick(self.conn, lost_after_save)  # throttled until next scheduled tick
        self.conn.execute("UPDATE challenges SET last_attempt=0")
        self.conn.commit()
        broadcast.tick(self.conn, lost_after_save)
        self.tick(2)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM games").fetchone()[0], 1)
        self.assertEqual(broadcast.current(self.conn)["status"], "ended")

    def test_old_database_and_plain_results(self):
        self.conn.executescript("DROP TABLE games;" + server.SCHEMA.replace(", youtube_id TEXT", ""))
        self.conn.commit()
        server.init()
        server.init()
        out = server.add_game(self.conn, dict(p1="Cobalt", p2="Quill", winner="Quill", stocks=1))
        self.assertIsNone(out["result"]["youtube_id"])

    def test_http_challenge_requires_house_code(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            url = "http://127.0.0.1:%d/broadcast" % httpd.server_port
            data = json.dumps(dict(action="challenge", client_id="request-0001", p1="Cobalt", p2="Quill")).encode()
            with patch.object(server, "CODE_HASH", hashlib.sha256(b"test").hexdigest()):
                with self.assertRaises(HTTPError) as error:
                    urlopen(Request(url, data=data), timeout=3)
                self.assertEqual(error.exception.code, 401)
                error.exception.close()
                self.assertIsNone(broadcast.current(self.conn))
                headers = {"X-House-Code": "test", "Content-Type": "application/json"}
                with urlopen(Request(url, data=data, headers=headers), timeout=3) as response:
                    self.assertEqual(json.load(response)["broadcast"]["status"], "creating")
                published = json.loads((server.PUBLIC_DIR / "state.json").read_text())
                self.assertNotIn("password", json.dumps(published).lower())
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
