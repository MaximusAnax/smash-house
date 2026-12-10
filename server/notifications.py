"""Private subscriptions and a durable, short-lived challenge push queue.

Sending runs separately from the challenge watcher; network failures cannot block OBS.
Only the public VAPID key is exported. Subscription endpoints/keys stay in SQLite.
"""
import base64
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
from urllib.parse import urlsplit

SCHEMA = """
CREATE TABLE IF NOT EXISTS push_subscriptions (
  endpoint TEXT PRIMARY KEY, p256dh TEXT NOT NULL, auth TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS push_events (
  id TEXT PRIMARY KEY, challenge_id TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
  expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS push_deliveries (
  event_id TEXT NOT NULL, endpoint TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  next_attempt REAL NOT NULL DEFAULT 0, sent INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (event_id, endpoint));
"""


class NotificationError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def public_config():
    key = os.environ.get("PUSH_PUBLIC_KEY", "")
    private = os.environ.get("PUSH_PRIVATE_KEY_FILE", "")
    # Either this account holds the signing key, or a local signer in another account does.
    keyed = (private and Path(private).is_file()
             and re.fullmatch(r"mailto:[^\s@]+@[^\s@]+", os.environ.get("PUSH_SUBJECT", "")))
    signer = re.fullmatch(r"http://127\.0\.0\.1:\d{2,5}", os.environ.get("PUSH_SIGNER_URL", ""))
    enabled = bool(re.fullmatch(r"[A-Za-z0-9_-]{87}", key) and (keyed or signer)
                   and (os.environ.get("PUSH_PYTHON") or os.environ.get("OBS_PYTHON")))
    return {"enabled": enabled, "public_key": key if enabled else ""}


def endpoint_ok(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 4096:
        return False
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        allowed = host in ("fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com")
        allowed = allowed or (host.endswith(".push.apple.com") and host != ".push.apple.com")
        allowed = allowed or (host.endswith(".notify.windows.com") and host != ".notify.windows.com")
        return (allowed and url.scheme == "https" and url.port in (None, 443)
                and not url.username and not url.password and not url.fragment and url.path not in ("", "/"))
    except ValueError:
        return False


def key_ok(value, length):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return False
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        return len(raw) == length and (length != 65 or raw[0] == 4)
    except (ValueError, TypeError):
        return False


def command(conn, body):
    action = body.get("action")
    subscription = body.get("subscription")
    if not isinstance(subscription, dict) or not endpoint_ok(subscription.get("endpoint")):
        raise NotificationError(400, "This browser's push service is not supported.")
    endpoint = subscription["endpoint"]
    if action == "unsubscribe":
        conn.execute("DELETE FROM push_deliveries WHERE endpoint=?", (endpoint,))
        conn.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (endpoint,))
        conn.commit()
        return {"subscribed": False}
    if action != "subscribe":
        raise NotificationError(400, "Choose a valid notification action.")
    if not public_config()["enabled"]:
        raise NotificationError(503, "Push notifications need their one-time setup on the Mac mini.")
    keys = subscription.get("keys")
    if not isinstance(keys, dict) or not key_ok(keys.get("p256dh"), 65) or not key_ok(keys.get("auth"), 16):
        raise NotificationError(400, "The push subscription is incomplete. Try enabling notifications again.")
    if (not conn.execute("SELECT 1 FROM push_subscriptions WHERE endpoint=?", (endpoint,)).fetchone()
            and conn.execute("SELECT count(*) FROM push_subscriptions").fetchone()[0] >= 100):
        raise NotificationError(409, "The house has reached its notification device limit.")
    conn.execute("INSERT INTO push_subscriptions VALUES (?,?,?,?) ON CONFLICT(endpoint) DO UPDATE SET "
                 "p256dh=excluded.p256dh, auth=excluded.auth", (endpoint, keys["p256dh"], keys["auth"], time.time()))
    conn.commit()
    return {"subscribed": True}


def observe(conn, match):
    if not public_config()["enabled"] or not match or match["status"] not in ("creating", "starting", "waiting", "live"):
        return
    manual = match.get("mode") == "manual"
    if manual and match["status"] != "live":
        return
    kind = "live" if match["status"] == "live" else "created"
    event_id = match["id"] + ":" + kind
    payload = json.dumps({"challenge_id": match["id"], "kind": kind,
                          "title": "House stream is live" if manual else "Live now" if kind == "live" else "New house challenge",
                          "body": "Tap to watch the house stream." if manual else match["p1"] + " vs. " + match["p2"]
                                  + (" is live. Tap to watch." if kind == "live" else ". The stream is starting.")})
    inserted = conn.execute("INSERT OR IGNORE INTO push_events VALUES (?,?,?,?,?)",
                            (event_id, match["id"], kind, payload, time.time() + 180)).rowcount
    if inserted:
        conn.execute("INSERT INTO push_deliveries (event_id,endpoint) SELECT ?,endpoint FROM push_subscriptions", (event_id,))
    conn.commit()


def send(targets, payload):
    script = Path(__file__).resolve().parent.parent / "tools/web_push.py"
    try:
        result = subprocess.run([os.environ.get("PUSH_PYTHON") or os.environ["OBS_PYTHON"], str(script)],
                                input=json.dumps({"targets": targets, "payload": payload}),
                                capture_output=True, text=True, timeout=65)
        if result.returncode:
            raise ValueError("helper failed")
        return json.loads(result.stdout)["results"]
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        print("push delivery failed; check the optional push helper setup", flush=True)
        return {}


def deliver(db_path):
    """One worker only. Persist attempts before sending and retry transient failures."""
    now = time.time()
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("DELETE FROM push_deliveries WHERE event_id IN (SELECT id FROM push_events WHERE expires_at < ?)", (now,))
        conn.execute("DELETE FROM push_events WHERE expires_at < ?", (now - 7 * 86400,))
        job = conn.execute("SELECT e.* FROM push_events e JOIN push_deliveries d ON d.event_id=e.id "
                           "WHERE d.sent=0 AND d.attempts<3 AND d.next_attempt<=? AND e.expires_at>? "
                           "ORDER BY e.expires_at LIMIT 1", (now, now)).fetchone()
        if not job:
            conn.commit()
            return
        match = conn.execute("SELECT status FROM challenges WHERE id=?", (job["challenge_id"],)).fetchone()
        if (not match or match["status"] not in ("creating", "starting", "waiting", "live")
                or (job["kind"] == "created" and match["status"] == "live")):
            conn.execute("UPDATE push_deliveries SET sent=1 WHERE event_id=?", (job["id"],))
            conn.commit()
            return
        rows = conn.execute("SELECT s.* FROM push_subscriptions s JOIN push_deliveries d ON s.endpoint=d.endpoint "
                            "WHERE d.event_id=? AND d.sent=0 AND d.attempts<3 AND d.next_attempt<=? LIMIT 10",
                            (job["id"], now)).fetchall()
        targets = {}
        for index, row in enumerate(rows):
            targets[str(index)] = {"endpoint": row["endpoint"], "keys": {"p256dh": row["p256dh"], "auth": row["auth"]}}
            conn.execute("UPDATE push_deliveries SET attempts=attempts+1,next_attempt=? WHERE event_id=? AND endpoint=?",
                         (now + 20, job["id"], row["endpoint"]))
        conn.commit()
    finally:
        conn.close()
    results = send(targets, json.loads(job["payload"]))
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        for index, target in targets.items():
            status = results.get(index) if isinstance(results, dict) else None
            if status == "expired":
                conn.execute("DELETE FROM push_deliveries WHERE endpoint=?", (target["endpoint"],))
                conn.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (target["endpoint"],))
            elif status == "sent":
                conn.execute("UPDATE push_deliveries SET sent=1 WHERE event_id=? AND endpoint=?", (job["id"], target["endpoint"]))
        conn.commit()
    finally:
        conn.close()


def watch(stop, db_path):
    while not stop.is_set():
        try:
            deliver(db_path)
        except Exception:
            print("push worker needs attention; check the Mac mini setup", flush=True)
        stop.wait(2)
