#!/usr/bin/env python3
"""Fill a local test board with made-up games, so the page has something to show.

    python3 dev_seed.py          # writes server/data-dev/ (git ignores it)
    python3 dev_seed.py --reset  # start again from nothing

Then run the server on the same folder (see CONTRIBUTING.md at the top of the repository).
The players are invented. Do not put real tags in this file: the repository is public.
It never touches the real board, which lives on another machine.
"""
import os
import random
import shutil
import sys
from datetime import timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data-dev"

# Invented players, strongest first. Their order decides who tends to win.
TAGS = ["Comet", "Marble", "Pixel", "Quill", "Tundra", "Velvet", "Wicket"]
LATER_GAMES = 40      # played after placement, so points move and leagues spread out


def main():
    if "--reset" in sys.argv and DATA.exists():
        shutil.rmtree(DATA)
    if (DATA / "smash.db").exists():
        sys.exit(f"{DATA} already has a board. Use --reset to replace it.")

    os.environ.update(DATA_DIR=str(DATA), DEV_SERVE_EXPORT="1", HOUSE_CODE="dev",
                      LAUNCH_ROSTER="", SCAN_LOG="0")
    sys.path.insert(0, str(HERE))
    import server

    rng = random.Random(7)                       # the same board every time
    strength = {t: len(TAGS) - i for i, t in enumerate(TAGS)}

    # Everyone plays everyone twice (enough to place each player), then some more.
    pairs = [(a, b) for i, a in enumerate(TAGS) for b in TAGS[i + 1:]] * 2
    rng.shuffle(pairs)
    pairs += [tuple(rng.sample(TAGS, 2)) for _ in range(LATER_GAMES)]

    server.init()
    start = server.now_utc() - timedelta(days=20)
    step = timedelta(days=19) / len(pairs)
    conn = server.db()
    try:
        for n, (a, b) in enumerate(pairs):
            p_a = strength[a] ** 2 / (strength[a] ** 2 + strength[b] ** 2)
            winner = a if rng.random() < p_a else b
            stocks = rng.choice([1, 1, 2, 2, 2, 3])
            won, lost = {"kos": 3, "falls": 3 - stocks, "sds": 0}, {"kos": 3 - stocks, "falls": 3, "sds": 0}
            server.add_game(conn, {
                "p1": a, "p2": b, "winner": winner, "stocks": stocks,
                "duration_s": rng.randint(95, 320),
                "stats": {"p1": won if winner == a else lost, "p2": won if winner == b else lost},
                "played_at": server.iso(start + step * n),
                "client_id": f"seed-{n}", "not_duplicate": True,
            })
    finally:
        conn.close()
    server.export()
    print(f"{len(pairs)} made-up games written to {DATA}")


if __name__ == "__main__":
    main()
