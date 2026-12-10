"""Push boundaries, queue recovery, and privacy. No push service is contacted."""
import base64
import hashlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import notifications
import server


def b64(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


class NotificationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        paths = patch.multiple(server, DATA_DIR=root, DB_PATH=root / "smash.db", PUBLIC_DIR=root / "export/public/dev",
                               PRIVATE_DIR=root / "export/private", BACKUP_DIR=root / "backups", LOG_DIR=root / "logs")
        paths.start()
        self.addCleanup(paths.stop)
        key = root / "private.pem"
        key.write_text("test key; no network")
        env = patch.dict("os.environ", PUSH_PUBLIC_KEY=b64(b"\x04" + b"x" * 64), PUSH_PRIVATE_KEY_FILE=str(key),
                         PUSH_PYTHON="test", PUSH_SUBJECT="mailto:house@example.test", PUSH_SIGNER_URL="")
        env.start()
        self.addCleanup(env.stop)
        server.init()
        self.conn = server.db()
        self.addCleanup(self.conn.close)
        self.subscription = {"endpoint": "https://web.push.apple.com/test-device",
                             "keys": {"p256dh": b64(b"\x04" + b"x" * 64), "auth": b64(b"x" * 16)}}
        self.match = dict(id="challenge-1", p1="Comet", p2="Quill", status="creating")
        self.conn.execute("INSERT INTO challenges (id,client_id,p1,p2,status,created_at,changed_at) VALUES (?,?,?,?,?,?,?)",
                          ("challenge-1", "request-1", "Comet", "Quill", "creating", time.time(), time.time()))
        self.conn.commit()

    def subscribe(self):
        return notifications.command(self.conn, {"action": "subscribe", "subscription": self.subscription})

    def count(self, table):
        return self.conn.execute("SELECT count(*) FROM " + table).fetchone()[0]

    def test_subscriptions_are_idempotent_private_and_removable(self):
        self.subscribe()
        self.subscribe()
        self.assertEqual(self.count("push_subscriptions"), 1)
        public = json.dumps(server.build_state(self.conn))
        self.assertNotIn(self.subscription["endpoint"], public)
        self.assertNotIn(self.subscription["keys"]["auth"], public)
        self.assertNotIn("private.pem", public)
        self.assertTrue(json.loads(public)["config"]["push"]["enabled"])
        notifications.command(self.conn, {"action": "unsubscribe", "subscription": self.subscription})
        self.assertEqual(self.count("push_subscriptions"), 0)

    def test_arbitrary_hosts_credentials_ports_and_malformed_keys_are_rejected(self):
        self.assertTrue(notifications.endpoint_ok("https://web-alt.push.apple.com/test-device"))
        for endpoint in ("http://web.push.apple.com/test", "https://127.0.0.1/test", "https://example.test/test",
                         "https://web.push.apple.com.evil.test/test", "https://user@web.push.apple.com/test",
                         "https://web-alt.push.apple.com.evil.test/test",
                         "https://web.push.apple.com:8000/test", "https://web.push.apple.com/test#fragment"):
            with self.subTest(endpoint=endpoint), self.assertRaises(notifications.NotificationError):
                notifications.command(self.conn, {"action": "subscribe", "subscription": {**self.subscription, "endpoint": endpoint}})
        self.subscription["keys"]["auth"] = "invalid"
        with self.assertRaises(notifications.NotificationError):
            self.subscribe()
        self.assertEqual(self.count("push_subscriptions"), 0)

    def test_optional_configuration_does_not_break_existing_site(self):
        with patch.dict("os.environ", PUSH_PRIVATE_KEY_FILE=""):
            self.assertEqual(notifications.public_config(), {"enabled": False, "public_key": ""})
            notifications.observe(self.conn, self.match)
            self.assertEqual(self.count("push_events"), 0)
            with self.assertRaises(notifications.NotificationError):
                self.subscribe()

    def test_a_local_signer_enables_push_without_a_key_in_this_account(self):
        with patch.dict("os.environ", PUSH_PRIVATE_KEY_FILE="", PUSH_SUBJECT="", PUSH_SIGNER_URL="http://127.0.0.1:8643"):
            self.assertTrue(notifications.public_config()["enabled"])
            self.assertTrue(self.subscribe()["subscribed"])
        for url in ("http://example.test:8643", "https://127.0.0.1:8643", "http://127.0.0.1:8643/x", "http://127.0.0.1"):
            with self.subTest(url=url), patch.dict("os.environ", PUSH_PRIVATE_KEY_FILE="", PUSH_SIGNER_URL=url):
                self.assertFalse(notifications.public_config()["enabled"])

    def test_created_and_live_are_recorded_once_without_a_subscriber_backlog(self):
        notifications.observe(self.conn, self.match)
        self.subscribe()
        notifications.observe(self.conn, self.match)
        self.assertEqual(self.count("push_deliveries"), 0)
        self.match["status"] = "live"
        notifications.observe(self.conn, self.match)
        notifications.observe(self.conn, self.match)
        self.assertEqual(self.count("push_events"), 2)
        self.assertEqual(self.count("push_deliveries"), 1)

    def test_manual_stream_notifies_once_only_when_live(self):
        self.subscribe()
        self.match["mode"] = "manual"
        for status in ("creating", "starting", "waiting", "stopping", "ended", "cancelled"):
            notifications.observe(self.conn, dict(self.match, status=status))
        self.assertEqual(self.count("push_events"), 0)
        self.match["status"] = "live"
        notifications.observe(self.conn, self.match)
        notifications.observe(self.conn, self.match)
        self.assertEqual(self.count("push_events"), 1)
        self.assertEqual(self.count("push_deliveries"), 1)
        with patch.object(notifications, "send", return_value={"0": "sent"}) as send:
            notifications.deliver(server.DB_PATH)
            notifications.deliver(server.DB_PATH)
            send.assert_called_once()
            payload = send.call_args.args[1]
            self.assertEqual(payload["title"], "House stream is live")
            self.assertEqual(payload["body"], "Tap to watch the house stream.")

    def test_delivery_is_not_repeated_after_restart(self):
        self.subscribe()
        notifications.observe(self.conn, self.match)
        with patch.object(notifications, "send", return_value={"0": "sent"}) as send:
            notifications.deliver(server.DB_PATH)
            notifications.deliver(server.DB_PATH)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[1]["kind"], "created")

    def test_transient_failure_retries_and_expired_subscriptions_are_removed(self):
        self.subscribe()
        notifications.observe(self.conn, self.match)
        with patch.object(notifications, "send", return_value={"0": "failed"}) as send:
            notifications.deliver(server.DB_PATH)
            notifications.deliver(server.DB_PATH)
            send.assert_called_once()
        self.conn.execute("UPDATE push_deliveries SET next_attempt=0")
        self.conn.commit()
        with patch.object(notifications, "send", return_value={"0": "expired"}):
            notifications.deliver(server.DB_PATH)
        self.assertEqual(self.count("push_subscriptions"), 0)
        self.assertEqual(self.count("push_deliveries"), 0)

    def test_ended_cancelled_old_and_superseded_notices_are_not_sent(self):
        self.subscribe()
        notifications.observe(self.conn, self.match)
        for status in ("ended", "cancelled", "live"):
            self.conn.execute("UPDATE challenges SET status=?", (status,))
            self.conn.execute("UPDATE push_deliveries SET sent=0")
            self.conn.commit()
            with patch.object(notifications, "send") as send:
                notifications.deliver(server.DB_PATH)
                send.assert_not_called()
        self.conn.execute("UPDATE challenges SET status='creating'")
        self.conn.execute("UPDATE push_events SET expires_at=0")
        self.conn.execute("UPDATE push_deliveries SET sent=0")
        self.conn.commit()
        with patch.object(notifications, "send") as send:
            notifications.deliver(server.DB_PATH)
            send.assert_not_called()

    def test_subscribe_http_requires_house_code_and_does_not_return_endpoints(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            url = "http://127.0.0.1:%d/notifications" % httpd.server_port
            body = json.dumps({"action": "subscribe", "subscription": self.subscription}).encode()
            with patch.object(server, "CODE_HASH", hashlib.sha256(b"test").hexdigest()):
                with self.assertRaises(HTTPError) as error:
                    urlopen(Request(url, data=body), timeout=3)
                self.assertEqual(error.exception.code, 401)
                error.exception.close()
                with urlopen(Request(url, data=body, headers={"X-House-Code": "test"}), timeout=3) as response:
                    result = json.load(response)
                    self.assertEqual(result, {"ok": True, "subscribed": True})
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
