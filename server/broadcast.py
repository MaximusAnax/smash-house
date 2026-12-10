"""One active house challenge, its YouTube event, and automatic result capture."""

import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
import uuid

import reader

SCHEMA = """
CREATE TABLE IF NOT EXISTS challenges (
  id TEXT PRIMARY KEY, client_id TEXT NOT NULL UNIQUE,
  p1 TEXT NOT NULL, p2 TEXT NOT NULL, youtube_id TEXT UNIQUE,
  status TEXT NOT NULL, created_at REAL NOT NULL, changed_at REAL NOT NULL,
  creation_attempted INTEGER NOT NULL DEFAULT 0, obs_started INTEGER NOT NULL DEFAULT 0, game_id INTEGER,
  error TEXT, last_attempt REAL NOT NULL DEFAULT 0,
  seen_play INTEGER NOT NULL DEFAULT 0, candidate TEXT, candidate_count INTEGER NOT NULL DEFAULT 0,
  result_json TEXT, finish_kind TEXT, stopped_at REAL);
CREATE TABLE IF NOT EXISTS broadcast_modes (id TEXT PRIMARY KEY, mode TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pending_challenge (slot INTEGER PRIMARY KEY CHECK(slot=1), body TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_challenge ON challenges ((1))
  WHERE status NOT IN ('ended', 'cancelled');
"""


class BroadcastError(Exception):
    def __init__(self, status, message, rejected=False):
        self.status, self.message, self.rejected = status, message, rejected


def enabled():
    return bool(os.environ.get("OBS_PYTHON") and os.environ.get("YOUTUBE_CREDENTIALS_FILE")
                and os.environ.get("YOUTUBE_STREAM_ID") and reader.enabled())


def latest(conn):
    row = conn.execute("SELECT * FROM challenges ORDER BY created_at DESC, rowid DESC LIMIT 1").fetchone()
    if not row:
        return None
    match = dict(row)
    mode = conn.execute("SELECT mode FROM broadcast_modes WHERE id=?", (match["id"],)).fetchone()
    match["mode"] = mode[0] if mode else "challenge"
    return match


def current(conn):
    match = latest(conn)
    if not match:
        return None
    public = {key: match[key] for key in (
        "id", "mode", "p1", "p2", "youtube_id", "status", "game_id", "error", "created_at", "changed_at")}
    if match["status"] == "needs_result" and match["result_json"]:
        public["suggested_result"] = json.loads(match["result_json"])
    pending = conn.execute("SELECT body FROM pending_challenge WHERE slot=1").fetchone()
    if pending:
        request = json.loads(pending[0])
        public["pending_challenge"] = {k: request[k] for k in ("p1", "p2")}
    return public


def save(conn, match, **fields):
    fields["changed_at"] = time.time()
    conn.execute("UPDATE challenges SET " + ",".join(key + "=?" for key in fields) + " WHERE id=?",
                 (*fields.values(), match["id"]))
    conn.commit()
    match.update(fields)


# Fixed wording for the failures a helper names. Anything else stays generic.
HELPER_REASONS = {
    "obs_account": "OBS has a YouTube account connected, so it waits for someone to pick a broadcast. "
                   "On the Mac mini, open OBS Settings, then Stream, and choose Disconnect Account.",
    "obs_not_started": "OBS did not start streaming. Check OBS on the Mac mini for an open window, then retry.",
}


def helper(script, action, body=None):
    interpreter = os.environ.get("OBS_PYTHON")
    if not interpreter:
        raise BroadcastError(503, "The Mac mini needs its streaming setup completed.")
    path = Path(__file__).resolve().parent.parent / "tools" / script
    try:
        done = subprocess.run([interpreter, str(path), action], input=json.dumps(body or {}),
                              capture_output=True, text=True, timeout=25)
        if done.returncode:
            # Raw helper output can contain private API details. Keep the public error fixed.
            name = "YouTube" if script == "youtube_live.py" else "OBS"
            try:
                detail = json.loads(done.stdout)
                rejected, reason = detail.get("rejected") is True, detail.get("reason")
            except (ValueError, AttributeError):
                rejected, reason = False, None
            message = HELPER_REASONS.get(reason if isinstance(reason, str) else None)
            raise BroadcastError(503, message or name + " could not complete the request. Check the Mac mini setup.",
                                 rejected=rejected)
        result = json.loads(done.stdout)
        if not isinstance(result, dict):
            raise ValueError("Invalid helper response")
        return result
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise BroadcastError(503, "The streaming helper did not respond. Check the Mac mini.")


def output(action, body=None):
    return helper("obs_output.py", action, body)


def youtube(action, body):
    return helper("youtube_live.py", action, body)


def command(conn, body, clean_tag):
    action = body.get("action")
    if action == "status":
        return {"broadcast": current(conn)}
    if action in ("challenge", "go_live"):
        if not enabled():
            raise BroadcastError(503, "Automatic challenges need OBS, YouTube, and the results reader set up on the mini.")
        p1, p2 = ("House", "stream") if action == "go_live" else (clean_tag(body.get("p1")), clean_tag(body.get("p2")))
        if p1.lower() == p2.lower():
            raise BroadcastError(400, "Choose another player to challenge.")
        token = body.get("client_id")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", token):
            raise BroadcastError(400, "Refresh the page and try creating the challenge again.")
        existing = conn.execute("SELECT * FROM challenges WHERE client_id=?", (token,)).fetchone()
        if existing:
            if {existing["p1"].lower(), existing["p2"].lower()} != {p1.lower(), p2.lower()}:
                raise BroadcastError(409, "That challenge request already belongs to another pair.")
            return {"broadcast": current(conn)}
        pending = conn.execute("SELECT body FROM pending_challenge WHERE slot=1").fetchone()
        if pending:
            if json.loads(pending[0]) == dict(action=action, client_id=token, p1=p1, p2=p2):
                return {"broadcast": current(conn)}
            raise BroadcastError(409, "A challenge is already waiting for the current stream to end.")
        active = latest(conn)
        if (action == "challenge" and active and active["mode"] == "manual"
                and active["status"] not in ("ended", "cancelled")):
            conn.execute("INSERT INTO pending_challenge VALUES (1,?)",
                         (json.dumps(dict(action=action, client_id=token, p1=p1, p2=p2)),))
            save(conn, active, status="stopping", finish_kind="manual", stopped_at=time.time(), error=None)
            return {"broadcast": current(conn)}
        now = time.time()
        try:
            conn.execute("INSERT INTO challenges (id,client_id,p1,p2,status,created_at,changed_at) VALUES (?,?,?,?,?,?,?)",
                         (str(uuid.uuid4()), token, p1, p2, "creating", now, now))
            if action == "go_live":
                row = conn.execute("SELECT id FROM challenges WHERE client_id=?", (token,)).fetchone()
                conn.execute("INSERT INTO broadcast_modes VALUES (?, 'manual')", (row[0],))
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            raise BroadcastError(409, "A challenge is already happening. Open House stream to watch it.")
        return {"broadcast": current(conn)}
    match = latest(conn)
    if not match or body.get("challenge_id") != match["id"]:
        raise BroadcastError(409, "The challenge changed. Refresh before trying again.")
    if action == "stop":
        if match["status"] not in ("ended", "cancelled", "needs_result"):
            save(conn, match, status="stopping", finish_kind="manual", stopped_at=time.time(), error=None)
    elif action == "cancel":
        if match["status"] not in ("ended", "cancelled"):
            save(conn, match, status="stopping", finish_kind="cancel", stopped_at=time.time(), error=None)
    elif action == "retry":
        save(conn, match, last_attempt=0, error=None)
    else:
        raise BroadcastError(400, "Choose a valid challenge action.")
    return {"broadcast": current(conn)}


def result_body(match, raw):
    fields = reader.normalize(raw)
    expected = {match["p1"].lower(), match["p2"].lower()}
    actual = {str(fields.get(key) or "").lower() for key in ("p1", "p2")}
    if actual != expected:
        raise reader.ReadError(422, "The screen belongs to different players.")
    return fields


def complete_result(fields):
    if fields.get("missing") or fields.get("stocks") not in (1, 2, 3):
        return False
    if type(fields.get("duration_s")) is not int or not 1 <= fields["duration_s"] <= 3599:
        return False
    stats = fields.get("stats", {})
    for side in ("p1", "p2"):
        if any(type(stats.get(side, {}).get(key)) is not int or not 0 <= stats[side][key] <= 3
               for key in ("kos", "falls", "sds")):
            return False
    winner = "p1" if fields["winner"] == fields["p1"] else "p2"
    loser = "p2" if winner == "p1" else "p1"
    return (3 - stats[winner]["falls"] - stats[winner]["sds"] == fields["stocks"]
            and stats[loser]["falls"] + stats[loser]["sds"] == 3
            and stats["p1"]["kos"] == stats["p2"]["falls"]
            and stats["p2"]["kos"] == stats["p1"]["falls"])


def read_results(conn, match):
    data = output("screenshot")
    if not data.get("active"):
        raise BroadcastError(503, "OBS stopped streaming. Finish this challenge or check OBS.")
    value = data.get("image", "")
    if not value.startswith("data:image/png;base64,") or len(value) > 6 * 1024 * 1024:
        raise BroadcastError(503, "OBS did not return a readable screenshot.")
    image = base64.b64decode(value.split(",", 1)[1], validate=True)
    raw = reader.read_raw(image, [match["p1"], match["p2"]], debug=True)
    if raw.get("screen") == "error" or "reader" in (raw.get("missing") or []):
        raise reader.ReadError(503, "The results reader needs attention on the Mac mini.")
    # Require several non-results frames after the challenge begins so a previous
    # match's stats screen cannot immediately become this challenge's result.
    if match["seen_play"] < 3:
        text = raw.get("debug_text", [])
        clock = any(isinstance(item, list) and len(item) >= 3
                    and isinstance(item[2], (int, float)) and item[2] < 0.25
                    and re.fullmatch(r"\d{1,2}:\d{2}(?:[.,:]\d{1,2})?", str(item[0]).strip())
                    for item in text)
        # Text recognition often misses one fighter's damage and reads the stylised % of the
        # other as a digit or symbol ("1263", "57,7"). So one damage figure is enough, and a
        # tall number low on the screen counts without its %. Nothing on the stats screen is
        # that tall that low: its figures there are under 0.05 of the height.
        damage = any(isinstance(item, list) and len(item) >= 4
                     and isinstance(item[2], (int, float)) and item[2] > 0.65
                     and (re.search(r"\d.*%", str(item[0]))
                          or (isinstance(item[3], (int, float)) and item[3] >= 0.06
                              and re.fullmatch(r"\d\S{0,5}", str(item[0]).strip())))
                     for item in text)
        gameplay = raw.get("screen") not in ("stats", "error", "detail") and (clock or damage)
        count = match["seen_play"] + 1 if gameplay else 0
        save(conn, match, seen_play=count)
        return
    try:
        fields = result_body(match, raw)
    except reader.ReadError:
        save(conn, match, candidate=None, candidate_count=0)
        return
    signature = json.dumps(fields, sort_keys=True)
    count = match["candidate_count"] + 1 if signature == match["candidate"] else 1
    save(conn, match, candidate=signature, candidate_count=count)
    if count >= 2:
        save(conn, match, result_json=signature, status="stopping", finish_kind="result",
             stopped_at=time.time(), error=None)


def tick(conn, add_game):
    """One worker step, serialized with HTTP writes by the board's write lock."""
    match = latest(conn)
    if not match or match["status"] in ("ended", "cancelled", "needs_result"):
        pending = conn.execute("SELECT body FROM pending_challenge WHERE slot=1").fetchone()
        if pending and (not match or match["status"] in ("ended", "cancelled")):
            body = json.loads(pending[0])
            # Delete and insert in one transaction; command commits the new challenge.
            conn.execute("DELETE FROM pending_challenge WHERE slot=1")
            try:
                command(conn, body, lambda tag: tag)
            except Exception:
                conn.rollback()
                raise
            return True
        return False
    now = time.time()
    delay = 15 if match["error"] else 2
    if now - match["last_attempt"] < delay:
        return False
    save(conn, match, last_attempt=now)
    try:
        phase = match["status"]
        if phase == "creating":
            settings = None
            if not match["youtube_id"]:
                if match["creation_attempted"]:
                    # A timed-out create may already have succeeded. Search by the
                    # persisted challenge marker instead of creating a second event.
                    found = youtube("find", match)
                    if not found.get("youtube_id"):
                        raise BroadcastError(503, "Waiting for YouTube to confirm event creation. Check YouTube Studio before cancelling.")
                    save(conn, match, youtube_id=found["youtube_id"])
                else:
                    if output("status")["active"]:
                        raise BroadcastError(409, "OBS is already streaming. Stop it before this challenge starts.")
                    settings = youtube("stream", match)
                    save(conn, match, creation_attempted=1)
                    try:
                        event = youtube("create", match)
                    except BroadcastError as exc:
                        if exc.rejected:
                            save(conn, match, creation_attempted=0)
                        raise
                    save(conn, match, youtube_id=event["youtube_id"])
            youtube("bind", match)
            settings = settings or youtube("stream", match)
            output("configure", settings)
            save(conn, match, status="starting", error=None)
        elif phase == "starting":
            # Start is idempotent. The next tick can safely recover a lost reply.
            save(conn, match, obs_started=1)
            output("start")
            save(conn, match, status="waiting", error=None)
        elif phase == "waiting":
            state = youtube("status", match)["status"]
            if state == "live":
                save(conn, match, status="live", error=None)
            elif state == "complete":
                save(conn, match, status="stopping", finish_kind="manual", stopped_at=now)
            elif now - match["created_at"] > 120:
                raise BroadcastError(503, "YouTube has not gone live yet. Check OBS and the YouTube channel.")
        elif phase == "live":
            if match["mode"] == "manual":
                if not output("status")["active"]:
                    save(conn, match, status="stopping", finish_kind="manual", stopped_at=now)
            else:
                read_results(conn, match)
            if match["error"]:
                save(conn, match, error=None)
        elif phase == "stopping":
            if match["obs_started"] and output("stop")["active"]:
                return True
            if not match["youtube_id"] and match["creation_attempted"]:
                found = youtube("find", match)
                if found.get("youtube_id"):
                    save(conn, match, youtube_id=found["youtube_id"])
                else:
                    raise BroadcastError(503, "YouTube event creation is unresolved. Check YouTube Studio before retrying.")
            if match["finish_kind"] == "cancel":
                if match["youtube_id"]:
                    youtube("cancel", match)
                save(conn, match, status="cancelled", error=None)
            else:
                if match["youtube_id"] and youtube("finish", match)["status"] != "complete":
                    if now - match["stopped_at"] > 90:
                        raise BroadcastError(503, "YouTube is still finishing the event. Check YouTube Studio, retry, or cancel the challenge.")
                    return True
                if match["mode"] == "manual":
                    save(conn, match, status="ended", error=None)
                    return True
                fields = json.loads(match["result_json"]) if match["result_json"] else None
                if fields and complete_result(fields):
                    body = dict(fields, challenge_id=match["id"], youtube_id=match["youtube_id"],
                                client_id="challenge-" + match["id"], logged_by=match["p1"],
                                played_at=datetime.fromtimestamp(match["stopped_at"], timezone.utc).isoformat())
                    out = add_game(conn, body, verified_challenge=True)
                    save(conn, match, status="ended", game_id=out["game_id"], error=None)
                else:
                    save(conn, match, status="needs_result", error="The stream ended. Review or scan the result to finish this challenge.")
        return True
    except (BroadcastError, reader.ReadError, ValueError) as exc:
        saved = conn.execute("SELECT status,game_id FROM challenges WHERE id=?", (match["id"],)).fetchone()
        if saved and saved["status"] == "ended" and saved["game_id"]:
            save(conn, match, error=None)
            return True
        message = exc.message if isinstance(exc, (BroadcastError, reader.ReadError)) else "The capture could not be read. Check OBS."
        save(conn, match, error=message)
        return True
