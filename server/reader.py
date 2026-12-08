"""Reading a results screen: one image in, the read fields out. Nothing is written to disk.

Which reader does the work is a setting, because it is still being decided:
  READER=none      scanning is off; people type the result
  READER=command   an external program (READER_CMD): image bytes on stdin, JSON on stdout.
                   The macOS text-recognition reader in reader_ocr/ (smash_reader) plugs in here.
(Local vision models were tried on 54 real photos and failed, so there is no model reader.)

Every reader returns the same raw shape, and normalize() turns it into the fields the
page shows:
  {"screen": "stats" | "victory" | "detail" | "other" | "error",
   "players": [{"tag", "character", "place", "kos", "falls", "sds", "out_at"}, ...],
   "missing": [...], "notes": [...], "stocks_left": 1-3 or null}
With SMASH_DEBUG=1 the reader also returns "debug_text" (recognised text and positions,
never the image); the server asks for it only to write its scan log.
"players" may be empty when the reader could not name both players; it never guesses.
A number it did not see is null. "character" may always be null.
"error" (with "reader" in "missing") means the reader itself failed, not that the screen was wrong.
"""
import json
import os
import re
import shlex
import subprocess
import sys
import time

class ReadError(Exception):
    def __init__(self, status, message, code=None):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


def _int(v):
    try:
        return abs(int(v))  # the screen prints falls as negative numbers
    except (TypeError, ValueError):
        return None


def _text(v, limit):
    return " ".join(str(v or "").split())[:limit] or None


def _seconds(v):
    m = re.match(r"^\s*(\d{1,2}):([0-5]\d)", str(v or ""))
    return (int(m.group(1)) * 60 + int(m.group(2))) or None if m else None


def normalize(raw):
    """Raw reader output -> fields for the confirm form. Raises ReadError for unreadable screens."""
    if not isinstance(raw, dict):
        raise ReadError(502, "The screen could not be read. Type the result in.")
    screen = raw.get("screen")
    if screen == "error" or "reader" in [str(m).lower() for m in (raw.get("missing") or [])]:
        # The reader itself broke. Do not blame the screen: the person should type the result in.
        raise ReadError(503, "The reader is not working right now. Type the result in.", "reader")
    if screen in ("splash", "victory"):
        raise ReadError(422, "That is the victory screen. Press A to reach the stats, then scan again.", "victory")
    if screen == "detail":
        raise ReadError(422, "A panel is in detail view, which hides the time. Switch it back, then scan again.", "detail")
    declared = [str(m).lower() for m in (raw.get("missing") or [])]
    if "human opponent" in declared:
        raise ReadError(422, "One player is a CPU. CPU games aren't ranked, so there is nothing to log.", "cpu")
    players = [p for p in (raw.get("players") or []) if isinstance(p, dict)]
    if screen != "stats" or "stats screen" in declared or len(players) not in (0, 2):
        raise ReadError(422, "That does not look like a 1v1 results screen. Scan again or type the result in.", "other")

    # "screen" and "why" pass on what the reader itself said, so the page can explain a gap.
    out = {"screen": "stats", "p1": None, "p2": None, "char1": None, "char2": None, "winner": None, "stocks": None,
           "duration_s": None, "stats": {}}
    if not players:
        # The reader saw the stats screen but could not name both players. Hand back an
        # empty form for the person to fill in rather than a guess.
        out["missing"] = ["p1", "p2", "winner", "stocks", "duration_s"]
        out["why"] = declared[0][:20] if declared else None
        return out
    for i, p in enumerate(players, 1):
        out[f"p{i}"] = _text(p.get("tag"), 20)
        out[f"char{i}"] = _text(p.get("character"), 30)
        out["stats"][f"p{i}"] = {"kos": _int(p.get("kos")), "falls": _int(p.get("falls")), "sds": _int(p.get("sds"))}

    places = [_int(p.get("place")) for p in players]
    outs = [_seconds(p.get("out_at")) for p in players]
    w = None
    if set(places) == {1, 2}:
        w = places.index(1)
    elif (outs[0] is None) != (outs[1] is None):
        w = 0 if outs[0] is None else 1   # only the loser has an "Out at" time
    if w is not None:
        out["winner"] = out[f"p{w + 1}"]
        s = out["stats"][f"p{w + 1}"]
        given = _int(raw.get("stocks_left"))
        if given in (1, 2, 3):
            out["stocks"] = given
        elif s["falls"] is not None and s["sds"] is not None:
            # Stocks left = 3 - falls - self-destructs. Never from KOs: a loser's
            # self-destruct can give the winner an extra KO.
            left = 3 - s["falls"] - s["sds"]
            out["stocks"] = left if left in (1, 2, 3) else None
        out["duration_s"] = outs[1 - w]
    out["missing"] = [k for k in ("p1", "p2", "winner", "stocks", "duration_s") if out[k] is None]
    # The reader's own word for what it could not see ("tags", "stocks", "out at"), for the page's hint.
    out["why"] = declared[0][:20] if declared else None
    return out


def _command(image, tags, debug=False):
    cmd = os.environ.get("READER_CMD", "")
    if not cmd:
        raise ReadError(503, "Scanning is not set up on the server. Type the result in.")
    # The reader matches what it sees against the known tags, passed as SMASH_TAGS.
    env = dict(os.environ)
    names = [t for t in (tags or []) if "," not in t]
    if names:
        env["SMASH_TAGS"] = ",".join(names)
    if debug:
        env["SMASH_DEBUG"] = "1"
    started = time.time()
    done = subprocess.run(shlex.split(cmd), input=image, capture_output=True, timeout=60, env=env)
    took = time.time() - started
    err = done.stderr.decode(errors="replace").strip()
    if done.returncode != 0 or err or took > 10:
        # Goes to the server's log, so a reader that fails or stalls says why. Never the image, never tags.
        print(f"reader: exit {done.returncode} after {took:.1f}s, {len(image)} bytes in, {len(done.stdout)} bytes out: "
              f"{err[:500] or 'no message'}", file=sys.stderr, flush=True)
    return json.loads(done.stdout)


def enabled():
    return os.environ.get("READER", "none") == "command" and bool(os.environ.get("READER_CMD"))


def read_raw(image, tags=None, debug=False):
    """Image bytes in, the reader's own JSON out. `tags` are the player tags the server knows."""
    if not enabled():
        raise ReadError(503, "Scanning is not set up on the server. Type the result in.")
    try:
        raw = _command(image, tags, debug)
    except Exception:
        raise ReadError(502, "The screen could not be read. Type the result in.")
    if not isinstance(raw, dict):
        raise ReadError(502, "The screen could not be read. Type the result in.")
    return raw


def read_frame(image, tags=None):
    """Image bytes in, normalized fields out."""
    return normalize(read_raw(image, tags))
