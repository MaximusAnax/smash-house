#!/usr/bin/env python3
"""Smash house leaderboard server. Python standard library only.

The board stores match metadata and exposes narrow endpoints, each rate limited
and checking the house passcode. Optional stream controls call a local OBS helper.

  POST /read     one camera frame in, the read fields out. The image is never stored;
                 the text the reader recognised is logged so the reader can be improved.
  POST /games    one game record in, an acknowledgement (with that game's result) out.
  POST /resolve  one game id and an action in (dispute, propose, approve, reject), an
                 acknowledgement out.
  POST /broadcast create, check, finish, cancel or retry one house challenge.
  POST /notifications subscribe/unsubscribe this browser to challenge push alerts.
  GET  /health   liveness only.

Nobody reads a board from this server. After every change it writes the boards as JSON
into data/export/public/<EXPORT_KEY>/, and a separate job (publish_export.py, run from a different account)
copies that folder to the static host the page reads from.

Settings come from the environment or a .env file next to this script. See .env.example.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import rating
import broadcast
import notifications
import reader

HERE = Path(__file__).resolve().parent


def load_dotenv():
    f = HERE / ".env"
    if not f.exists():
        return
    for line in f.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_dotenv()

# The passcode is checked against a hash, so the server never holds it in the clear.
CODE_HASH = os.environ.get("HOUSE_CODE_SHA256", "").lower() or (
    hashlib.sha256(os.environ["HOUSE_CODE"].encode()).hexdigest() if os.environ.get("HOUSE_CODE") else "")
BIND = os.environ.get("BIND", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8642"))
DATA_DIR = Path(os.environ.get("DATA_DIR", str(HERE / "data"))).expanduser()
ORIGINS = [o.strip() for o in os.environ.get(
    "ALLOWED_ORIGINS", "https://smash.abaziz.org,http://localhost:8080").split(",") if o.strip()]
TZ = ZoneInfo(os.environ.get("TZ_NAME", "America/New_York"))
SITE_URL = os.environ.get("SITE_URL", "https://smash.abaziz.org/")
LAUNCH_ROSTER = [t.strip() for t in os.environ.get("LAUNCH_ROSTER", "").split(",") if t.strip()]
# Extra tags the reader should recognise. Only ever handed to the reader: they create no
# players and have no effect on placement.
KNOWN_TAGS = [t.strip() for t in os.environ.get("KNOWN_TAGS", "").split(",") if t.strip()]
DEV_SERVE_EXPORT = os.environ.get("DEV_SERVE_EXPORT", "") == "1"   # local testing only
# The boards are public to anyone who has their address, so the address carries a long
# random segment. It is set here, never committed, and reaches players inside the link
# they are sent (https://smash.abaziz.org/#k=<key>).
EXPORT_KEY = os.environ.get("EXPORT_KEY", "dev" if DEV_SERVE_EXPORT else "")

ACTIVE_DAYS = 14            # no game in this long and you leave the "right now" board
PERIOD_MIN_GAMES = {"week": 3, "month": 5}
DISPUTE_HOURS = 24
DUPLICATE_MINUTES = 10      # identical tags, Out-at and stats inside this window: the same game
ASK_MINUTES = 3             # no stats to compare, same players and winner inside this window: ask
MAX_BODY = 3 * 1024 * 1024
TAG_RE = re.compile(r"^[^\x00-\x1f]{1,20}$")
# (requests per caller, seconds, requests overall) for each endpoint.
# A real scan sends about 1.3 frames a second for up to 45 seconds, so /read allows a steady stream.
LIMITS = {"broadcast": (300, 600, 1000), "read": (120, 60, 300), "games": (20, 600, 100), "resolve": (20, 600, 100), "badcode": (10, 600, 50)}
LIMITS["notifications"] = (30, 60, 100)
# One line of text per frame read and per game submitted, for tuning the reader. Never an image.
SCAN_LOG = os.environ.get("SCAN_LOG", "1") != "0"

DB_PATH = DATA_DIR / "smash.db"
PUBLIC_DIR = DATA_DIR / "export" / "public" / (EXPORT_KEY or "unset")   # publish export/public/ as it is
PRIVATE_DIR = DATA_DIR / "export" / "private"   # the full log, for backup only
BACKUP_DIR = DATA_DIR / "backups"
LOG_DIR = DATA_DIR / "logs"
write_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
  id INTEGER PRIMARY KEY, tag TEXT NOT NULL UNIQUE COLLATE NOCASE, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS games (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, p1 INTEGER NOT NULL, p2 INTEGER NOT NULL,
  winner INTEGER NOT NULL, stocks INTEGER NOT NULL, duration_s INTEGER, char1 TEXT, char2 TEXT,
  kos1 INTEGER, falls1 INTEGER, sds1 INTEGER, kos2 INTEGER, falls2 INTEGER, sds2 INTEGER,
  logged_by TEXT, client_id TEXT UNIQUE, youtube_id TEXT,
  status TEXT NOT NULL DEFAULT 'ok',            -- ok | frozen (disputed) | void
  disputed_by TEXT, disputed_at TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS proposals (
  id INTEGER PRIMARY KEY, game_id INTEGER NOT NULL, by TEXT NOT NULL,
  kind TEXT NOT NULL,                           -- keep | void | change
  new_winner INTEGER, new_stocks INTEGER,
  status TEXT NOT NULL DEFAULT 'pending', resolved_by TEXT, created_at TEXT NOT NULL);
"""


class ApiError(Exception):
    def __init__(self, status, message, extra=None):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra or {}


def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    return conn


def init():
    # The publishing job runs as another macOS user. It may read the public export and
    # nothing else: every other file here is for this account only.
    os.umask(0o077)
    for d in (DATA_DIR, PUBLIC_DIR, PRIVATE_DIR, BACKUP_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)
    for d, mode in ((DATA_DIR, 0o711), (DATA_DIR / "export", 0o711), (PUBLIC_DIR.parent, 0o755), (PUBLIC_DIR, 0o755),
                    (PRIVATE_DIR, 0o700), (BACKUP_DIR, 0o700), (LOG_DIR, 0o700)):
        d.chmod(mode)
    conn = db()
    conn.executescript(SCHEMA + broadcast.SCHEMA + notifications.SCHEMA)
    conn.execute("BEGIN")
    broadcast.migrate(conn)
    if "youtube_id" not in {row["name"] for row in conn.execute("PRAGMA table_info(games)")}:
        conn.execute("ALTER TABLE games ADD COLUMN youtube_id TEXT")
    conn.commit()
    conn.close()
    for f in DATA_DIR.glob("smash.db*"):
        f.chmod(0o600)


# ---------- rate limiting ----------

_hits = defaultdict(deque)
_hits_lock = threading.Lock()


def allow(bucket, caller):
    """True if this caller may use this endpoint now. Records the request."""
    count, window, overall = LIMITS[bucket]
    now = time.monotonic()
    with _hits_lock:
        for key, cap in (((bucket, caller), count), ((bucket, "*"), overall)):
            q = _hits[key]
            while q and now - q[0] > window:
                q.popleft()
            if len(q) >= cap:
                return False
        _hits[(bucket, caller)].append(now)
        _hits[(bucket, "*")].append(now)
    return True


# ---------- periods ----------

def period_bounds(kind, offset, now):
    """Start and end (local, timezone-aware) of the week or month `offset` away from now."""
    local = now.astimezone(TZ)
    if kind == "week":
        day = (local - timedelta(days=local.weekday())).date() + timedelta(weeks=offset)
        nxt = day + timedelta(days=7)
        return datetime(day.year, day.month, day.day, tzinfo=TZ), datetime(nxt.year, nxt.month, nxt.day, tzinfo=TZ)
    m = local.year * 12 + (local.month - 1) + offset
    return datetime(m // 12, m % 12 + 1, 1, tzinfo=TZ), datetime((m + 1) // 12, (m + 1) % 12 + 1, 1, tzinfo=TZ)


def period_label(kind, start, end):
    if kind == "month":
        return start.strftime("%B %Y")
    last = end - timedelta(days=1)
    return f"{start.strftime('%b')} {start.day} to {last.strftime('%b')} {last.day}"


# ---------- state ----------

def load(conn):
    players = {r["id"]: r["tag"] for r in conn.execute("SELECT id, tag FROM players")}
    games = [dict(r) for r in conn.execute("SELECT g.*,c.replay_start_s,c.replay_end_s FROM games g LEFT JOIN challenges c ON c.game_id=g.id WHERE g.status='ok' ORDER BY g.at,g.id")]
    return players, games


def roster_ids(players):
    by_tag = {t.lower(): i for i, t in players.items()}
    # Roster tags nobody has played under yet still count, so the launch cannot finish without them.
    return [by_tag.get(t.lower(), "tag:" + t.lower()) for t in LAUNCH_ROSTER]


def name_of(players, key):
    return players.get(key) or next((t for t in LAUNCH_ROSTER if "tag:" + t.lower() == key), str(key))


def loser_of(g):
    return g["p2"] if g["winner"] == g["p1"] else g["p1"]


def with_tags(rows, players, extra=None):
    out = []
    for r in rows:
        row = {k: v for k, v in r.items() if k != "key"}
        row["tag"] = players[r["key"]]
        if extra:
            row.update(extra(r["key"]))
        out.append(row)
    return out


def awards(games, notes, players, gains, stats, min_games):
    def best(metric):
        cands = [(metric(k), players[k]) for k in stats]
        cands = [c for c in cands if c[0] is not None and c[0] > 0]
        if not cands:
            return None
        v, tag = max(cands, key=lambda c: (c[0], c[1]))
        return {"tag": tag, "value": v}

    upset = None
    for g in games:
        n = notes[g["id"]]
        if n["exp"] < 0.4 and (upset is None or n["exp"] < upset[0]):
            upset = (n["exp"], {"tag": players[g["winner"]], "over": players[loser_of(g)],
                                "value": n["delta"], "game": g["id"]})
    return {
        "most_improved": best(lambda k: gains.get(k) if stats[k]["games"] >= min_games else None),
        "most_wins": best(lambda k: stats[k]["wins"]),
        "most_stocks": best(lambda k: stats[k]["stocks_kept"]),
        "biggest_upset": upset[1] if upset else None,
    }


def period_board(kind, offset, now, ranked_games, notes, players):
    """Only games played after the launch placement count here, so hidden ratings stay hidden."""
    start, end = period_bounds(kind, offset, now)
    s, e = iso(start), iso(end)
    slice_ = [g for g in ranked_games if s <= g["at"] < e]
    ratings, stats = rating.period_replay(slice_)
    gains = {}
    for g in slice_:
        d = notes[g["id"]]["delta"]
        gains[g["winner"]] = gains.get(g["winner"], 0) + d
        gains[loser_of(g)] = gains.get(loser_of(g), 0) - d
    ranked, short = rating.board(ratings, stats, PERIOD_MIN_GAMES[kind])
    extra = lambda k: {"gain": gains.get(k, 0)}
    return {"label": period_label(kind, start, end), "start": s, "end": e,
            "min_games": PERIOD_MIN_GAMES[kind], "games": len(slice_),
            "ranked": with_tags(ranked, players, extra), "short": with_tags(short, players, extra),
            "awards": awards(slice_, notes, players, gains, stats, PERIOD_MIN_GAMES[kind])}


def now_positions(rp, now):
    """Rank on the Now board for each placed, recently active player."""
    cutoff = iso(now - timedelta(days=ACTIVE_DAYS))
    active = {k for k in rp["placed"] if rp["stats"][k]["last"] >= cutoff}
    ranked, _ = rating.board(rp["ratings"], rp["stats"], include=active)
    return ranked


def game_out(g, note, players):
    w, l = g["winner"], loser_of(g)
    events = [{**{k: v for k, v in e.items() if k != "key"}, "tag": players[e["key"]]} for e in note["events"]]
    return {
        "id": g["id"], "at": g["at"], "posted_at": g["created_at"], "p1": players[g["p1"]],
        "p2": players[g["p2"]], "winner": players[w], "loser": players[l], "stocks": g["stocks"],
        "duration_s": g["duration_s"], "char1": g["char1"], "char2": g["char2"],
        "phase": note["phase"], "delta": note["delta"],
        # A rating is shown only for a player who was already placed when the game was played.
        "w_before": note["w_before"] if note["w_before"] is not None and note["w_placed"] else None,
        "l_before": note["l_before"] if note["l_before"] is not None and note["l_placed"] else None,
        "reason": rating.reason(players[w], players[l], note, g["stocks"]),
        "events": events, "logged_by": g["logged_by"], "youtube_id": g["youtube_id"],
        "replay_start_s": g.get("replay_start_s"), "replay_end_s": g.get("replay_end_s"),
    }


def build_state(conn, now=None):
    now = now or now_utc()
    players, games = load(conn)
    rp = rating.replay(games, roster_ids(players))
    notes, stats = rp["notes"], rp["stats"]
    ranked_games = [g for g in games if notes[g["id"]]["phase"] == "ranked"]

    def player_row(k):
        s = stats.get(k)
        row = {"tag": players[k], "games": s["games"] if s else 0, "wins": s["wins"] if s else 0,
               "losses": s["losses"] if s else 0, "stocks_kept": s["stocks_kept"] if s else 0,
               "last": s["last"] if s else None, "placed": k in rp["placed"]}
        if row["placed"]:
            row.update(rating=rp["ratings"][k], **rating.standing(rp["league"][k], rp["ratings"][k]))
        else:
            row["placement"] = {"games": row["games"], "opponents": len(s["opponents"]) if s else 0,
                                "need_games": rating.PLACE_GAMES, "need_opponents": rating.PLACE_OPPONENTS}
        return row

    standing_of = lambda k: rating.standing(rp["league"][k], rp["ratings"][k])
    label = lambda k: {"label": standing_of(k)["label"], "league": rp["league"][k]}
    all_ranked, _ = rating.board(rp["ratings"], stats, include=rp["placed"])

    launch = None
    if rp["launch"]:
        launch = {"active": rp["launch"]["active"], "done": rp["launch"]["done"], "total": rp["launch"]["total"],
                  "remaining": [{"a": name_of(players, a), "b": name_of(players, b), "left": n}
                                for a, b, n in rp["launch"]["remaining"]]}

    pending = {}
    for r in conn.execute("SELECT * FROM proposals WHERE status='pending' ORDER BY id"):
        pending[r["game_id"]] = {"by": r["by"], "kind": r["kind"], "new_winner": players.get(r["new_winner"]),
                                 "new_stocks": r["new_stocks"], "at": r["created_at"]}
    frozen = []
    for g in conn.execute("SELECT * FROM games WHERE status='frozen' ORDER BY id"):
        frozen.append({"id": g["id"], "at": g["at"], "p1": players[g["p1"]], "p2": players[g["p2"]],
                       "winner": players[g["winner"]], "loser": players[loser_of(g)], "stocks": g["stocks"],
                       "duration_s": g["duration_s"], "disputed_by": g["disputed_by"],
                       "disputed_at": g["disputed_at"], "youtube_id": g["youtube_id"], "proposal": pending.get(g["id"])})
    frozen_ids = {f["id"] for f in frozen}

    return {
        "generated_at": iso(now),
        "config": {"start": rating.START, "k": rating.K, "stock_bonus": rating.STOCK_BONUS,
                   "active_days": ACTIVE_DAYS, "period_min_games": PERIOD_MIN_GAMES,
                   "leagues": rating.LEAGUES, "league_floors": rating.LEAGUE_FLOORS,
                   "bottom_rank_base": rating.BOTTOM_RANK_BASE, "demote_buffer": rating.DEMOTE_BUFFER,
                   "rank_steps": rating.RANK_STEPS, "place_games": rating.PLACE_GAMES,
                   "place_opponents": rating.PLACE_OPPONENTS, "dispute_hours": DISPUTE_HOURS,
                   "scan": reader.enabled(), "stream_controls": broadcast.enabled(),
                   "manual_streams": broadcast.enabled(),
                   "push": notifications.public_config()},
        "broadcast": broadcast.current(conn),
        "launch": launch,
        "players": sorted([player_row(k) for k in players],
                          key=lambda p: (not p["placed"], -(p.get("rating") or 0), p["tag"].lower())),
        "boards": {
            "current": {"label": "Right now", "ranked": with_tags(now_positions(rp, now), players, label)},
            "week": period_board("week", 0, now, ranked_games, notes, players),
            "last_week": period_board("week", -1, now, ranked_games, notes, players),
            "month": period_board("month", 0, now, ranked_games, notes, players),
            "last_month": period_board("month", -1, now, ranked_games, notes, players),
            "alltime": {"label": "All time", "ranked": with_tags(all_ranked, players, label)},
        },
        "games": [game_out(g, notes[g["id"]], players) for g in games],
        "frozen": frozen,
        "proposals": {str(gid): p for gid, p in pending.items() if gid not in frozen_ids},
    }


# ---------- writes ----------

def clean_tag(value):
    tag = " ".join(str(value or "").split())
    if not TAG_RE.match(tag):
        raise ApiError(400, "A player tag must be 1 to 20 characters.")
    return tag


def player_id(conn, tag, create=False):
    tag = clean_tag(tag)
    row = conn.execute("SELECT id FROM players WHERE tag=?", (tag,)).fetchone()
    if row:
        return row["id"]
    if not create:
        raise ApiError(404, f"No player with the tag {tag}.")
    return conn.execute("INSERT INTO players (tag, created_at) VALUES (?,?)", (tag, iso(now_utc()))).lastrowid


def small_int(v, lo, hi, what):
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ApiError(400, f"{what} is not a valid number.")
    return v


def fingerprint(tags, duration, stats):
    """What makes two submissions the same game, independent of which side was listed first:
    the tags, the loser's Out-at time and each player's KOs, falls and self-destructs.
    Characters are left out because the reader cannot give them reliably.
    None if any part is missing, because then sameness cannot be shown."""
    sides = sorted(zip([t.lower() for t in tags], stats))
    if duration is None or any(v is None for _, s in sides for v in s):
        return None
    return (tuple(sides), duration)


def find_duplicate(conn, p1, p2, winner, at, fp):
    """("same", game): an identical game within DUPLICATE_MINUTES; drop the new one.
    ("ask", game): it cannot be told apart (one of the two has no stats) and a game between
    the same players with the same winner was logged within ASK_MINUTES.
    None: a new game. A different Out-at time or different stats is always a new game."""
    lo, hi = iso(at - timedelta(minutes=DUPLICATE_MINUTES)), iso(at + timedelta(minutes=DUPLICATE_MINUTES))
    rows = conn.execute(
        "SELECT g.*, a.tag t1, b.tag t2 FROM games g JOIN players a ON a.id=g.p1 JOIN players b ON b.id=g.p2"
        " WHERE g.status!='void' AND g.at BETWEEN ? AND ? AND ((g.p1=? AND g.p2=?) OR (g.p1=? AND g.p2=?))"
        " ORDER BY g.id DESC", (lo, hi, p1, p2, p2, p1)).fetchall()
    ask = None
    for r in rows:
        theirs = fingerprint((r["t1"], r["t2"]), r["duration_s"],
                             [(r["kos1"], r["falls1"], r["sds1"]), (r["kos2"], r["falls2"], r["sds2"])])
        if fp is not None and theirs is not None:
            if theirs == fp:
                return "same", r
            continue
        close = abs((parse_iso(r["at"]) - at).total_seconds()) <= ASK_MINUTES * 60
        if close and r["winner"] == winner:
            ask = ask or r
    return ("ask", ask) if ask else None


def add_game(conn, body, verified_challenge=False):
    body = dict(body)
    challenge = None
    if body.get("challenge_id"):
        row = conn.execute("SELECT * FROM challenges WHERE id=?", (body["challenge_id"],)).fetchone()
        if not row:
            raise ApiError(400, "That challenge could not be found.")
        challenge = broadcast.unpack(conn, row)
        if not verified_challenge and challenge["status"] not in ("needs_result", "ended"):
            raise ApiError(409, "Finish the stream before logging this challenge.")
        body["youtube_id"] = challenge["youtube_id"]
        body["client_id"] = "challenge-" + challenge["id"]
    p1_tag, p2_tag = clean_tag(body.get("p1")), clean_tag(body.get("p2"))
    if p1_tag.lower() == p2_tag.lower():
        raise ApiError(400, "A game needs two different players.")
    if challenge and {p1_tag.lower(), p2_tag.lower()} != {challenge["p1"].lower(), challenge["p2"].lower()}:
        raise ApiError(400, "The players must match this challenge.")
    winner_tag = clean_tag(body.get("winner"))
    if winner_tag.lower() not in (p1_tag.lower(), p2_tag.lower()):
        raise ApiError(400, "The winner must be one of the two players.")
    stocks = body.get("stocks")
    if stocks not in (1, 2, 3):
        raise ApiError(400, "Stocks left must be 1, 2 or 3.")
    duration = small_int(body.get("duration_s"), 1, 3599, "Game length")
    chars = [(str(body.get(k) or "").strip()[:30] or None) for k in ("char1", "char2")]
    youtube_id = body.get("youtube_id")
    if youtube_id is not None and (not isinstance(youtube_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", youtube_id)):
        raise ApiError(400, "Invalid YouTube video ID.")
    raw_stats = body.get("stats") if isinstance(body.get("stats"), dict) else {}
    stats = []
    for side in ("p1", "p2"):
        s = raw_stats.get(side) if isinstance(raw_stats.get(side), dict) else {}
        stats.append(tuple(small_int(s.get(k), 0, 9, "A stat") for k in ("kos", "falls", "sds")))
    client_id = (str(body.get("client_id"))[:64] if body.get("client_id") else None)
    now = now_utc()
    at = now
    if body.get("played_at"):  # a game saved on a phone while the server was unreachable
        try:
            at = parse_iso(body["played_at"])
        except ValueError:
            raise ApiError(400, "played_at is not a valid time.")
        if at.tzinfo is None or at > now + timedelta(minutes=5) or at < now - timedelta(days=30):
            raise ApiError(400, "played_at must be within the last 30 days.")

    if client_id:
        dup = conn.execute("SELECT id FROM games WHERE client_id=?", (client_id,)).fetchone()
        if dup:
            if challenge:
                broadcast.save(conn, challenge, status="ended", game_id=dup["id"], error=None)
            return {"game_id": dup["id"], "duplicate": True}

    players_before, games_before = load(conn)
    known = {t.lower(): i for i, t in players_before.items()}
    if not challenge and p1_tag.lower() in known and p2_tag.lower() in known:
        k1, k2 = known[p1_tag.lower()], known[p2_tag.lower()]
        found = find_duplicate(conn, k1, k2, k1 if winner_tag.lower() == p1_tag.lower() else k2, at,
                               fingerprint((p1_tag, p2_tag), duration, stats))
        if found and found[0] == "same":
            return {"game_id": found[1]["id"], "duplicate": True}
        if found and not body.get("not_duplicate"):
            g = found[1]
            raise ApiError(409, "These two have a game with the same winner logged in the last few minutes. Is this a different game?",
                           {"code": "possible_duplicate",
                            "existing": {"id": g["id"], "at": g["at"], "stocks": g["stocks"],
                                         "winner": players_before[g["winner"]]}})

    before = {r["key"]: r["rank"] for r in now_positions(rating.replay(games_before, roster_ids(players_before)), now)}

    p1, p2 = player_id(conn, p1_tag, True), player_id(conn, p2_tag, True)
    winner = p1 if winner_tag.lower() == p1_tag.lower() else p2
    gid = conn.execute(
        "INSERT INTO games (at,p1,p2,winner,stocks,duration_s,char1,char2,kos1,falls1,sds1,kos2,falls2,sds2,"
        "logged_by,client_id,created_at,youtube_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (iso(at), p1, p2, winner, stocks, duration, chars[0], chars[1], *stats[0], *stats[1],
         (str(body.get("logged_by") or "").strip()[:20] or None), client_id, iso(now), youtube_id)).lastrowid
    conn.commit()
    if challenge:
        broadcast.save(conn, challenge, status="ended", game_id=gid, error=None)

    players, games = load(conn)
    rp = rating.replay(games, roster_ids(players))
    after = {r["key"]: r["rank"] for r in now_positions(rp, now)}
    moves = [{"tag": players[k], "from": before.get(k), "to": after.get(k)}
             for k in set(before) | set(after) if before.get(k) != after.get(k)]
    moves.sort(key=lambda m: (m["to"] is None, m["to"] or 0))
    game = next(g for g in games if g["id"] == gid)
    result = game_out(game, rp["notes"][gid], players)
    result["moves"] = moves
    return {"game_id": gid, "duplicate": False, "result": result}


def resolve(conn, body):
    game_id = small_int(body.get("game_id"), 1, 10 ** 9, "The game id")
    game = conn.execute("SELECT * FROM games WHERE id=? AND status!='void'", (game_id,)).fetchone()
    if not game:
        raise ApiError(404, "That game does not exist.")
    by = clean_tag(body.get("by"))
    who = conn.execute("SELECT id FROM players WHERE tag=?", (by,)).fetchone()
    if not who or who["id"] not in (game["p1"], game["p2"]):
        raise ApiError(403, "Only the two players in this game can do that.")
    action = body.get("action")
    now = now_utc()
    pending = conn.execute("SELECT * FROM proposals WHERE game_id=? AND status='pending'", (game_id,)).fetchone()

    if action == "dispute":
        if game["status"] != "ok":
            raise ApiError(400, "This game is already disputed.")
        if who["id"] == game["winner"]:
            raise ApiError(403, "Only the player who lost can dispute a game.")
        if now - parse_iso(game["created_at"]) > timedelta(hours=DISPUTE_HOURS):
            raise ApiError(400, f"The {DISPUTE_HOURS} hours to dispute this game have passed. Propose a change instead.")
        conn.execute("UPDATE games SET status='frozen', disputed_by=?, disputed_at=? WHERE id=?",
                     (by, iso(now), game_id))
    elif action == "propose":
        kind = body.get("kind")
        new_winner = new_stocks = None
        if kind == "keep":
            if game["status"] != "frozen":
                raise ApiError(400, "There is nothing to settle on this game.")
        elif kind == "change":
            new_winner = player_id(conn, body.get("winner"))
            new_stocks = body.get("stocks")
            if new_winner not in (game["p1"], game["p2"]) or new_stocks not in (1, 2, 3):
                raise ApiError(400, "Pick a winner from the two players and 1, 2 or 3 stocks.")
            if new_winner == game["winner"] and new_stocks == game["stocks"]:
                raise ApiError(400, "That is what the game already says.")
        elif kind != "void":
            raise ApiError(400, "Unknown kind of change.")
        conn.execute("UPDATE proposals SET status='replaced' WHERE game_id=? AND status='pending'", (game_id,))
        conn.execute("INSERT INTO proposals (game_id, by, kind, new_winner, new_stocks, created_at) VALUES (?,?,?,?,?,?)",
                     (game_id, by, kind, new_winner, new_stocks, iso(now)))
    elif action in ("approve", "reject"):
        if not pending:
            raise ApiError(404, "There is no open proposal on this game.")
        if action == "approve":
            # Both players have to agree: the approval comes from the one who did not propose.
            if by.lower() == pending["by"].lower():
                raise ApiError(403, "The other player has to approve this.")
            if pending["kind"] == "void":
                conn.execute("UPDATE games SET status='void' WHERE id=?", (game_id,))
            else:
                if pending["kind"] == "change":
                    conn.execute("UPDATE games SET winner=?, stocks=? WHERE id=?",
                                 (pending["new_winner"], pending["new_stocks"], game_id))
                conn.execute("UPDATE games SET status='ok' WHERE id=?", (game_id,))
        conn.execute("UPDATE proposals SET status=?, resolved_by=? WHERE id=?",
                     ("approved" if action == "approve" else "rejected", by, pending["id"]))
    else:
        raise ApiError(400, "Unknown action.")
    conn.commit()
    return {"game_id": game_id, "action": action}


# ---------- export (the hand-off to the static host and to backup) ----------

def recap(state, kind):
    b = state["boards"]["last_" + kind]
    lines = [f"Smash {kind}: {b['label']} ({b['games']} games)"]
    if not b["ranked"]:
        lines.append(f"Nobody reached {b['min_games']} games, so there is no board.")
    for r in b["ranked"][:10]:
        lines.append(f"{r['rank']}. {r['tag']}  {r['rating']}  ({r['wins']}-{r['losses']})")
    a = b["awards"]
    if a["most_improved"]:
        lines.append(f"Most improved: {a['most_improved']['tag']} (+{a['most_improved']['value']})")
    if a["biggest_upset"]:
        lines.append(f"Biggest upset: {a['biggest_upset']['tag']} over {a['biggest_upset']['over']} (+{a['biggest_upset']['value']})")
    if a["most_stocks"]:
        lines.append(f"Most stocks kept: {a['most_stocks']['tag']} ({a['most_stocks']['value']})")
    lines.append(SITE_URL)
    return "\n".join(lines) + "\n"


def write_atomic(path, text, mode=0o600):
    """Write under a temporary name, then rename, so a reader never sees half a file."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.chmod(mode)
    tmp.replace(path)


def export():
    """Runs after every change. Plain files only; pushing them anywhere is not this process's job."""
    try:
        conn = db()
        state = build_state(conn)
        write_atomic(PUBLIC_DIR / "state.json", json.dumps(state), 0o644)
        write_atomic(PUBLIC_DIR / "recap-week.txt", recap(state, "week"), 0o644)
        write_atomic(PUBLIC_DIR / "recap-month.txt", recap(state, "month"), 0o644)
        log = {"exported_at": iso(now_utc()),
               "players": [dict(r) for r in conn.execute("SELECT * FROM players ORDER BY id")],
               "games": [dict(r) for r in conn.execute("SELECT * FROM games ORDER BY id")],
               "proposals": [dict(r) for r in conn.execute("SELECT * FROM proposals ORDER BY id")]}
        write_atomic(PRIVATE_DIR / "log.json", json.dumps(log, indent=1))
        dated = BACKUP_DIR / f"smash-{now_utc().astimezone(TZ).strftime('%Y-%m-%d')}.db"
        dest = sqlite3.connect(dated)
        conn.backup(dest)
        dest.close()
        conn.close()
        for old in sorted(BACKUP_DIR.glob("smash-*.db"))[:-30]:
            old.unlink()
    except Exception as e:
        print("export failed:", repr(e), file=sys.stderr)


def reader_tags(conn):
    """Every tag the reader may name: players so far, the launch roster, and KNOWN_TAGS."""
    tags = [r["tag"] for r in conn.execute("SELECT tag FROM players ORDER BY id")]
    for t in LAUNCH_ROSTER + KNOWN_TAGS:
        if t.lower() not in {x.lower() for x in tags}:
            tags.append(t)
    return tags


# ---------- scan log ----------

_log_lock = threading.Lock()
READ_FIELDS = ("winner", "loser", "stocks", "duration_s")


def scan_log(entry):
    """Append one line of text to this month's scan log. Never raises, never holds an image."""
    if not SCAN_LOG:
        return
    try:
        now = now_utc()
        line = json.dumps({"t": iso(now), **entry}, ensure_ascii=False)
        with _log_lock:
            with open(LOG_DIR / f"scans-{now.strftime('%Y-%m')}.jsonl", "a") as f:
                f.write(line + "\n")
    except Exception as e:
        print("scan log failed:", repr(e), file=sys.stderr)


def scan_meta(body):
    """What the page says about the scan a request belongs to. Short, plain values only."""
    s = body.get("scan") if isinstance(body.get("scan"), dict) else {}
    sid = str(s.get("id") or "")
    out = {"scan": sid if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", sid) else None}
    for k in ("frame", "frames"):
        if isinstance(s.get(k), int) and 0 <= s[k] < 100000:
            out[k] = s[k]
    for k in ("size", "camera"):
        if re.fullmatch(r"\d{1,5}x\d{1,5}", str(s.get(k) or "")):
            out[k] = s[k]
    if isinstance(s.get("seconds"), (int, float)) and 0 <= s["seconds"] < 3600:
        out["seconds"] = round(s["seconds"], 1)
    if s.get("outcome") in ("locked", "partial"):
        out["outcome"] = s["outcome"]
    return out, s


def game_log_entry(body, out):
    """The line for one submitted game: what the scan read, what was sent, and what the person changed."""
    meta, s = scan_meta(body)
    p1, p2, winner = (" ".join(str(body.get(k) or "").split()) for k in ("p1", "p2", "winner"))
    sent = {"winner": winner, "loser": p2 if winner.lower() == p1.lower() else p1,
            "stocks": body.get("stocks"), "duration_s": body.get("duration_s")}
    entry = {"kind": "game", **meta, "game_id": out.get("game_id"), "duplicate": bool(out.get("duplicate")),
             "submitted": sent, "read": None, "changed": None}
    r = s.get("read") if isinstance(s.get("read"), dict) else None
    if r is not None:
        read = {}
        for k in READ_FIELDS:
            v = r.get(k)
            read[k] = (v if isinstance(v, int) and 0 <= v < 3600 else None) if k in ("stocks", "duration_s") \
                else (" ".join(str(v).split())[:20] if v else None)
        differs = lambda a, b: (str(a).lower() != str(b).lower()) if isinstance(a, str) and isinstance(b, str) else a != b
        entry["read"] = read
        entry["changed"] = {k: [read[k], sent[k]] for k in READ_FIELDS if differs(read[k], sent[k])}
    return entry


# ---------- http ----------

def decode_image(data_url):
    b64 = data_url.split(",", 1)[1] if str(data_url or "").startswith("data:") else str(data_url or "")
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:
        raise ApiError(400, "The image could not be read.")
    if not (raw[:3] == b"\xff\xd8\xff" or raw[:8] == b"\x89PNG\r\n\x1a\n"):
        raise ApiError(400, "The image must be a JPEG or PNG.")
    return raw


class Handler(BaseHTTPRequestHandler):
    server_version = "SmashBoard/2"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def caller(self):
        # Behind the tunnel every request comes from the same local address, so use the
        # visitor address the tunnel reports. The server is only reachable through it.
        return self.headers.get("CF-Connecting-IP") or self.client_address[0]

    def cors(self):
        origin = self.headers.get("Origin")
        if origin in ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-House-Code")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Max-Age", "86400")

    def send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.cors()
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.end_headers()

    def do_GET(self):
        path = self.path.partition("?")[0]
        if path == "/health":
            return self.send(200, {"ok": True})
        if DEV_SERVE_EXPORT and path == f"/export/{EXPORT_KEY}/state.json":
            return self.send(200, (PUBLIC_DIR / "state.json").read_bytes())
        self.send(404, {"error": "Not found."})

    def do_POST(self):
        path = self.path.partition("?")[0]
        bucket = {"/read": "read", "/games": "games", "/resolve": "resolve", "/broadcast": "broadcast",
                  "/notifications": "notifications"}.get(path)
        try:
            if not bucket:
                raise ApiError(404, "Not found.")
            who = self.caller()
            code = hashlib.sha256(self.headers.get("X-House-Code", "").encode()).hexdigest()
            if not hmac.compare_digest(code, CODE_HASH):
                if not allow("badcode", who):
                    raise ApiError(429, "Too many wrong codes. Try again later.")
                time.sleep(0.5)
                raise ApiError(401, "Wrong house code.")
            if not allow(bucket, who):
                raise ApiError(429, "Too many requests. Wait a minute and try again.")
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > (16384 if bucket == "notifications" else MAX_BODY):
                raise ApiError(413, "That is too large.")
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                raise ApiError(400, "The request was not valid JSON.")

            if bucket == "read":
                image = decode_image(body.get("image"))
                conn = db()
                try:
                    tags = reader_tags(conn)
                finally:
                    conn.close()
                entry = {"kind": "read", **scan_meta(body)[0], "bytes": len(image)}
                started = time.monotonic()
                try:
                    raw = reader.read_raw(image, tags, debug=SCAN_LOG)
                    entry.update(secs=round(time.monotonic() - started, 2), reader=raw)
                    fields = reader.normalize({k: v for k, v in raw.items() if k != "debug_text"})
                    entry["result"] = {k: fields[k] for k in ("p1", "p2", "winner", "stocks", "duration_s", "missing", "why")}
                    return self.send(200, fields)
                except reader.ReadError as e:
                    entry.setdefault("secs", round(time.monotonic() - started, 2))
                    entry["refused"] = e.code or e.status
                    raise ApiError(e.status, e.message, {"code": e.code} if e.code else None)
                finally:
                    scan_log(entry)
            with write_lock:
                conn = db()
                try:
                    if bucket == "broadcast":
                        out = broadcast.command(conn, body, clean_tag)
                        notifications.observe(conn, out.get("broadcast"))
                        if (out.get("broadcast") or {}).get("game_id"):
                            gid = out["broadcast"]["game_id"]
                            out["result"] = next((game for game in build_state(conn)["games"] if game["id"] == gid), None)
                    elif bucket == "notifications":
                        out = notifications.command(conn, body)
                    else:
                        out = add_game(conn, body) if bucket == "games" else resolve(conn, body)
                except broadcast.BroadcastError:
                    export()
                    raise
                finally:
                    conn.close()
                export()
            if bucket == "games":
                scan_log(game_log_entry(body, out))
            self.send(200, {"ok": True, **out})
        except (ApiError, broadcast.BroadcastError, notifications.NotificationError) as e:
            self.send(e.status, {"error": e.message, **getattr(e, "extra", {})})
        except Exception as e:
            print("error:", repr(e), file=sys.stderr)
            self.send(500, {"error": "Something went wrong on the server."})



def watch_challenges(stop):
    while not stop.is_set():
        with write_lock:
            conn = db()
            changed = False
            try:
                changed = broadcast.tick(conn, add_game)
                notifications.observe(conn, broadcast.current(conn))
            except Exception:
                conn.rollback()
                match = broadcast.latest(conn)
                if match:
                    broadcast.save(conn, match, error="The match watcher needs attention on the Mac mini.")
                    changed = True
                print("challenge watcher failed; check local OBS, YouTube, and reader settings", file=sys.stderr)
            finally:
                conn.close()
            if changed:
                export()
        stop.wait(2)


def main():
    if not re.fullmatch(r"[0-9a-f]{64}", CODE_HASH):
        sys.exit("Set HOUSE_CODE_SHA256 (or HOUSE_CODE) in the environment or in server/.env")
    if not DEV_SERVE_EXPORT and not re.fullmatch(r"[A-Za-z0-9_-]{24,}", EXPORT_KEY):
        sys.exit("Set EXPORT_KEY to a long random value (24+ letters, digits, - or _), for example from:\n"
                 "  python3 -c 'import secrets; print(secrets.token_urlsafe(24))'")
    if BIND in ("0.0.0.0", "::", ""):
        sys.exit("BIND must be 127.0.0.1 or one specific address, never all interfaces.")
    init()
    export()
    if reader.enabled():
        conn = db()
        try:
            if not reader_tags(conn):
                print("reader has no known tags: set LAUNCH_ROSTER or KNOWN_TAGS", file=sys.stderr)
        finally:
            conn.close()
    server = ThreadingHTTPServer((BIND, PORT), Handler)
    print(f"Smash board on http://{BIND}:{PORT}  data in {DATA_DIR}  reader {os.environ.get('READER', 'none')}"
          f"  launch roster {len(LAUNCH_ROSTER) or 'none'}", file=sys.stderr)
    stop = threading.Event()
    if notifications.public_config()["enabled"]:
        threading.Thread(target=notifications.watch, args=(stop, DB_PATH), daemon=True).start()
    worker = None
    if broadcast.enabled():
        worker = threading.Thread(target=watch_challenges, args=(stop,), daemon=True)
        worker.start()
    try:
        server.serve_forever()
    finally:
        stop.set()
        server.server_close()
        if worker:
            worker.join(timeout=30)


if __name__ == "__main__":
    main()
