"""Rating, league and placement rules for the Smash house leaderboard. No I/O here.

Points: every player has a rating (START for someone new). A game moves points from the
loser to the winner. How many depends on how surprising the result was (the Elo
expectation) and, a little, on how many stocks the winner had left.

Leagues sit on the ongoing rating, 100 points each, with three ranks inside each.

Placement: a player has no visible rating or league until placed.
  - Launch: if a roster is given, every pair on it plays twice. No points move during
    that phase. When the last pair finishes, ratings for everyone are fitted from all
    of those games at once and the roster is revealed together.
  - Otherwise (no roster, or anyone who joins later): PLACE_GAMES games against at
    least PLACE_OPPONENTS different opponents, with points moving normally but hidden.

A game is a dict with: id, at (ISO string, sortable), p1, p2, winner, stocks (1-3).
p1 / p2 / winner are player keys (any hashable).
"""
import math

START = 1500
K = 32
# The margin is deliberately small: who you beat has to matter more than how.
STOCK_BONUS = {1: 1.0, 2: 1.1, 3: 1.2}

# Worst to best. The floor is the rating at which you promote into the league.
LEAGUES = ["Stage Hazard", "Gangstah", "Monstah", "Moissanite Dahmins", "True Elijah"]
LEAGUE_FLOORS = [None, 1400, 1500, 1600, 1700]
BOTTOM_RANK_BASE = 1300    # the bottom league's three ranks cover 1300-1399; below that is rank 1
DEMOTE_BUFFER = 25         # you drop a league only this far below its floor
RANK_STEPS = (33, 67)      # rank 1 below the first, rank 2 below the second, else rank 3

PLACE_GAMES = 10
PLACE_OPPONENTS = 5
LAUNCH_GAMES_PER_PAIR = 2
# How firmly the launch fit pulls everyone toward START (smaller = firmer). Chosen from a
# simulated 8-player, everyone-twice launch: a 14-0 player lands around 1755-1770 (top
# league), 12-2 around 1690, 9-5 around 1570, so an ordinary record stays within a league.
FIT_PRIOR = 0.8


def expected(r_a, r_b):
    """Chance that a player rated r_a beats one rated r_b."""
    return 1.0 / (1.0 + 10 ** ((r_b - r_a) / 400.0))


def points(r_winner, r_loser, stocks):
    """Points the winner takes from the loser. Always at least 1."""
    raw = K * (1.0 - expected(r_winner, r_loser)) * STOCK_BONUS.get(stocks, 1.0)
    return max(1, int(raw + 0.5))


# ---------- leagues ----------

def natural_league(r):
    """League index a rating falls in, ignoring history."""
    return sum(1 for f in LEAGUE_FLOORS[1:] if r >= f)


def next_league(current, r):
    """League after the rating becomes r: promote on crossing a floor, demote only past the buffer."""
    nat = natural_league(r)
    if nat > current:
        return nat
    while current > 0 and r < LEAGUE_FLOORS[current] - DEMOTE_BUFFER:
        current -= 1
    return current


def league_rank(league, r):
    """Rank inside a league: 1 to 3, 3 is best. The top league has no ranks."""
    if league == len(LEAGUES) - 1:
        return None
    base = BOTTOM_RANK_BASE if league == 0 else LEAGUE_FLOORS[league]
    off = r - base
    return 1 if off < RANK_STEPS[0] else 2 if off < RANK_STEPS[1] else 3


def standing(league, r):
    rank = league_rank(league, r)
    return {"league": league, "league_name": LEAGUES[league], "rank": rank,
            "label": LEAGUES[league] + (f" {rank}" if rank else "")}


# ---------- placement fit ----------

def fit(games, keys):
    """Ratings for `keys` fitted from all `games` at once (order does not matter).

    A Bradley-Terry fit with a gentle pull toward START, centred so the average is START.
    Only who won counts here; the stock margin does not.
    """
    keys = sorted(keys, key=str)
    theta = {k: 0.0 for k in keys}
    scale = math.log(10) / 400.0
    for _ in range(300):
        for k in keys:
            grad, curv = -theta[k] / FIT_PRIOR ** 2, 1.0 / FIT_PRIOR ** 2
            for g in games:
                if k not in (g["p1"], g["p2"]):
                    continue
                other = g["p2"] if k == g["p1"] else g["p1"]
                e = 1.0 / (1.0 + math.exp(theta[other] - theta[k]))
                grad += (1.0 if g["winner"] == k else 0.0) - e
                curv += e * (1.0 - e)
            theta[k] += grad / curv
    mean = sum(theta.values()) / len(theta) if theta else 0.0
    return {k: int(round(START + (theta[k] - mean) / scale)) for k in keys}


# ---------- replay ----------

def _rank_of(ratings, placed, key):
    """1-based position of `key` among placed players; None if not placed."""
    if key not in placed:
        return None
    order = sorted(placed, key=lambda k: (-ratings[k], str(k)))
    return order.index(key) + 1


def _pair(a, b):
    return tuple(sorted((a, b), key=str))


def reason(winner_name, loser_name, note, stocks):
    """One line a person can say out loud about why the points moved."""
    if note["phase"] == "launch":
        return "Placement game. Ratings stay hidden until everyone has played everyone twice."
    w = winner_name + (f" (#{note['rank_w']})" if note["rank_w"] else " (in placement)")
    l = loser_name + (f" (#{note['rank_l']})" if note["rank_l"] else " (in placement)")
    exp = note["exp"]
    if exp < 0.4:
        text = f"Upset: {w} beat {l}, so the win pays more."
    elif exp > 0.6:
        text = f"{w} was the favourite against {l}, so the win pays less."
    else:
        text = f"Even matchup: {w} beat {l}."
    if stocks == 3:
        text += " 3-stock adds 20%."
    elif stocks == 2:
        text += " Two stocks left adds 10%."
    return text


def replay(games, roster=None):
    """Play the log forward from a clean slate.

    roster: keys of the launch players, or None/empty for no launch phase.
    Returns a dict:
      ratings[key]   -> current rating (hidden from people until placed[key])
      placed         -> set of placed keys
      league[key]    -> league index, for placed keys
      stats[key]     -> {games, wins, losses, stocks_kept, last, opponents(set)}
      notes[game_id] -> {phase, delta, w_before, l_before, exp, rank_w, rank_l,
                         w_placed, l_placed, events}
      launch         -> None, or {active, done, total, remaining: [(a, b, games_left)]}
    """
    roster = set(roster or [])
    ratings, stats, notes, league = {}, {}, {}, {}
    placed = set()
    launch_active = len(roster) >= 2
    launch_games, pair_counts = [], {}
    need_pairs = {_pair(a, b) for a in roster for b in roster if str(a) < str(b)}

    def place(k, events):
        placed.add(k)
        league[k] = natural_league(ratings[k])
        events.append({"key": k, "kind": "placed", **standing(league[k], ratings[k])})

    def launch_done():
        return all(pair_counts.get(p, 0) >= LAUNCH_GAMES_PER_PAIR for p in need_pairs)

    for g in sorted(games, key=lambda g: (g["at"], g["id"])):
        w = g["winner"]
        l = g["p2"] if w == g["p1"] else g["p1"]
        for k in (w, l):
            ratings.setdefault(k, START)
            stats.setdefault(k, {"games": 0, "wins": 0, "losses": 0, "stocks_kept": 0,
                                 "last": None, "opponents": set()})
        events = []
        note = {"phase": "ranked", "delta": None, "w_before": None, "l_before": None, "exp": None,
                "rank_w": _rank_of(ratings, placed, w), "rank_l": _rank_of(ratings, placed, l),
                "w_placed": w in placed, "l_placed": l in placed, "events": events}

        for k, o in ((w, l), (l, w)):
            stats[k]["games"] += 1
            stats[k]["last"] = g["at"]
            stats[k]["opponents"].add(o)
        stats[w]["wins"] += 1
        stats[w]["stocks_kept"] += g["stocks"]
        stats[l]["losses"] += 1

        if launch_active:
            note["phase"] = "launch"
            launch_games.append(g)
            pair_counts[_pair(w, l)] = pair_counts.get(_pair(w, l), 0) + 1
            if launch_done():
                fitted = fit(launch_games, list(stats))
                ratings.update(fitted)
                for k in sorted(roster, key=str):
                    place(k, events)
                launch_active = False
        else:
            rw, rl = ratings[w], ratings[l]
            d = points(rw, rl, g["stocks"])
            note.update(delta=d, w_before=rw, l_before=rl, exp=expected(rw, rl))
            ratings[w], ratings[l] = rw + d, rl - d
            for k in (w, l):
                if k in placed:
                    before = standing(league[k], rw if k == w else rl)
                    league[k] = next_league(league[k], ratings[k])
                    after = standing(league[k], ratings[k])
                    if after["league"] != before["league"]:
                        kind = "promoted" if after["league"] > before["league"] else "demoted"
                        events.append({"key": k, "kind": kind, **after})
                    elif after["rank"] != before["rank"]:
                        kind = "rank_up" if after["rank"] > before["rank"] else "rank_down"
                        events.append({"key": k, "kind": kind, **after})

        # Anyone not yet placed (no roster, a latecomer, or a launch that never finished for them).
        if not launch_active:
            for k in (w, l):
                s = stats[k]
                if k not in placed and s["games"] >= PLACE_GAMES and len(s["opponents"]) >= PLACE_OPPONENTS:
                    place(k, events)
        notes[g["id"]] = note

    launch = None
    if roster:
        remaining = sorted(
            [(a, b, LAUNCH_GAMES_PER_PAIR - pair_counts.get((a, b), 0)) for a, b in need_pairs
             if pair_counts.get((a, b), 0) < LAUNCH_GAMES_PER_PAIR], key=lambda t: (str(t[0]), str(t[1])))
        total = len(need_pairs) * LAUNCH_GAMES_PER_PAIR
        launch = {"active": launch_active, "total": total,
                  "done": total - sum(t[2] for t in remaining) if launch_active else total,
                  "remaining": remaining if launch_active else []}
    return {"ratings": ratings, "placed": placed, "league": league, "stats": stats,
            "notes": notes, "launch": launch}


def period_replay(games):
    """A period board: everyone starts level, plain points, no leagues or placement."""
    ratings, stats = {}, {}
    for g in sorted(games, key=lambda g: (g["at"], g["id"])):
        w = g["winner"]
        l = g["p2"] if w == g["p1"] else g["p1"]
        for k in (w, l):
            ratings.setdefault(k, START)
            stats.setdefault(k, {"games": 0, "wins": 0, "losses": 0, "stocks_kept": 0})
            stats[k]["games"] += 1
        d = points(ratings[w], ratings[l], g["stocks"])
        ratings[w] += d
        ratings[l] -= d
        stats[w]["wins"] += 1
        stats[w]["stocks_kept"] += g["stocks"]
        stats[l]["losses"] += 1
    return ratings, stats


def board(ratings, stats, min_games=0, include=None):
    """Ranked rows for the included players with enough games, plus the ones still short."""
    ranked, short = [], []
    for k, s in stats.items():
        if include is not None and k not in include:
            continue
        row = {"key": k, "rating": ratings[k], "games": s["games"], "wins": s["wins"],
               "losses": s["losses"], "stocks_kept": s["stocks_kept"]}
        if s["games"] >= min_games:
            ranked.append(row)
        else:
            row["needs"] = min_games - s["games"]
            short.append(row)
    ranked.sort(key=lambda r: (-r["rating"], -r["wins"], str(r["key"])))
    short.sort(key=lambda r: (r["needs"], -r["rating"], str(r["key"])))
    for i, r in enumerate(ranked):
        r["rank"] = i + 1
    return ranked, short
