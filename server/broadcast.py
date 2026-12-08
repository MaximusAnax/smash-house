"""Persist one match broadcast at a time and call the optional local OBS helper."""

import json
import os
from pathlib import Path
import re
import subprocess
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS broadcasts (
  youtube_id TEXT PRIMARY KEY, p1 TEXT NOT NULL, p2 TEXT NOT NULL,
  status TEXT NOT NULL, changed_at REAL NOT NULL, error TEXT);
"""
ACTIVE = ("prepared", "sending", "stopping", "error")


class BroadcastError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def enabled():
    return bool(os.environ.get("OBS_PYTHON"))


def current(conn):
    row = conn.execute("SELECT * FROM broadcasts ORDER BY changed_at DESC, rowid DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def output(action):
    interpreter = os.environ.get("OBS_PYTHON", "")
    if not interpreter:
        raise BroadcastError(503, "Stream controls have not been set up on the Mac mini.")
    script = Path(__file__).resolve().parent.parent / "tools" / "obs_output.py"
    try:
        result = subprocess.run([interpreter, str(script), action], capture_output=True,
                                text=True, timeout=25)
        if result.returncode:
            # Only this helper's fixed messages reach the caller.
            raise BroadcastError(503, "OBS could not complete the request. Check OBS and its local settings.")
        data = json.loads(result.stdout)
        if not isinstance(data.get("active"), bool) or not isinstance(data.get("recording"), bool):
            raise ValueError("Invalid OBS response")
        return data
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise BroadcastError(503, "OBS did not respond. Check that OBS is open on the Mac mini.")


def update(conn, video, status, error=None):
    conn.execute("UPDATE broadcasts SET status=?, changed_at=?, error=? WHERE youtube_id=?",
                 (status, time.time(), error, video))
    conn.commit()


def command(conn, body, clean_tag):
    if not enabled():
        raise BroadcastError(503, "Stream controls have not been set up on the Mac mini.")
    action = body.get("action")
    if action not in ("prepare", "status", "start", "stop"):
        raise BroadcastError(400, "Choose a valid stream action.")
    match = current(conn)
    if action == "prepare":
        video = body.get("youtube_id")
        if not isinstance(video, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
            raise BroadcastError(400, "Enter a valid YouTube event link.")
        p1, p2 = clean_tag(body.get("p1")), clean_tag(body.get("p2"))
        if p1.lower() == p2.lower():
            raise BroadcastError(400, "Choose two different players.")
        if match and match["status"] in ACTIVE:
            raise BroadcastError(409, "Finish the current broadcast before preparing another.")
        if conn.execute("SELECT 1 FROM broadcasts WHERE youtube_id=?", (video,)).fetchone():
            raise BroadcastError(409, "Create a fresh YouTube event for this match.")
        if output("status")["active"]:
            raise BroadcastError(409, "OBS is already streaming. Finish that stream first.")
        conn.execute("INSERT INTO broadcasts VALUES (?,?,?,?,?,NULL)",
                     (video, p1, p2, "prepared", time.time()))
        conn.commit()
        return {"broadcast": current(conn)}
    if action == "status" and (not match or match["status"] == "ended"):
        return {"broadcast": match}
    if not match or body.get("youtube_id") != match["youtube_id"]:
        raise BroadcastError(409, "The stream changed. Refresh before trying again.")
    video, status = match["youtube_id"], match["status"]
    if action == "start" and status in ("stopping", "ended"):
        raise BroadcastError(409, "Create a fresh YouTube event for the next match.")
    if action == "stop" and status == "ended":
        return {"broadcast": match}
    try:
        if action == "start":
            if status == "prepared" and output("status")["active"]:
                raise BroadcastError(409, "OBS is already streaming. Check the selected YouTube event.")
            # Persist intent before sending a command. A lost response can be retried.
            update(conn, video, "sending")
            data = output("start")
            return {"broadcast": current(conn), "obs": data}
        if action == "stop":
            if status == "prepared":
                # Cancelling a prepared event must leave an unrelated OBS stream alone.
                update(conn, video, "ended")
                return {"broadcast": current(conn)}
            update(conn, video, "stopping")
            data = output("stop")
            if not data["active"]:
                update(conn, video, "ended")
            return {"broadcast": current(conn), "obs": data}
        data = output("status")
        if status == "stopping" and not data["active"]:
            update(conn, video, "ended")
        elif status == "sending" and not data["active"] and time.time() - match["changed_at"] > 30:
            update(conn, video, "error", "OBS stopped sending video. Check YouTube Studio before retrying.")
        return {"broadcast": current(conn), "obs": data}
    except BroadcastError as exc:
        if exc.status == 503 and action in ("start", "stop"):
            update(conn, video, "error", exc.message)
        raise
