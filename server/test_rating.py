"""Run with:  python3 -m unittest  (from inside server/)"""
import itertools
import unittest

import rating
import reader


def game(i, p1, p2, winner, stocks=1):
    return {"id": i, "at": f"2026-12-01T00:{i // 60:02d}:{i % 60:02d}Z", "p1": p1, "p2": p2,
            "winner": winner, "stocks": stocks}


def round_robin(players, wins, start=1):
    """Every pair plays twice; the earlier-listed player wins unless `wins` says otherwise."""
    games, i = [], start
    for a, b in itertools.combinations(players, 2):
        for n in range(2):
            games.append(game(i, a, b, wins.get((a, b, n), a)))
            i += 1
    return games


class PointsTest(unittest.TestCase):
    def test_equal_players_move_half_of_k(self):
        self.assertEqual(rating.points(1500, 1500, 1), 16)

    def test_close_win_over_first_beats_three_stock_on_last(self):
        # The rule the whole design rests on: who you beat outweighs how you beat them.
        self.assertGreater(rating.points(1450, 1650, 1), rating.points(1600, 1350, 3))

    def test_stock_bonus_is_ten_and_twenty_percent(self):
        self.assertEqual([rating.points(1500, 1500, s) for s in (1, 2, 3)], [16, 18, 19])

    def test_points_are_zero_sum_and_farming_pays_less_each_time(self):
        rp = rating.replay([game(i, "strong", "weak", "strong") for i in range(1, 11)])
        self.assertEqual(sum(rp["ratings"].values()), 2 * rating.START)
        deltas = [rp["notes"][i]["delta"] for i in range(1, 11)]
        self.assertEqual(deltas, sorted(deltas, reverse=True))
        self.assertLess(deltas[-1], deltas[0])


class LeagueTest(unittest.TestCase):
    def test_bands(self):
        names = [rating.LEAGUES[rating.natural_league(r)] for r in (1250, 1399, 1400, 1500, 1699, 1700, 1900)]
        self.assertEqual(names, ["Stage Hazard", "Stage Hazard", "Gangstah", "Monstah", "Moissanite Dahmins", "True Elijah", "True Elijah"])

    def test_promote_on_the_line_demote_only_past_the_buffer(self):
        self.assertEqual(rating.next_league(2, 1600), 3)          # crossing the line promotes
        self.assertEqual(rating.next_league(3, 1576), 3)          # 24 below: stays
        self.assertEqual(rating.next_league(3, 1575), 3)          # exactly 25 below: stays
        self.assertEqual(rating.next_league(3, 1574), 2)          # past the buffer: drops
        self.assertEqual(rating.next_league(1, 1375), 1)
        self.assertEqual(rating.next_league(1, 1374), 0)

    def test_ranks_three_is_best_goat_has_none(self):
        self.assertEqual([rating.league_rank(2, r) for r in (1500, 1532, 1533, 1566, 1567, 1599)], [1, 1, 2, 2, 3, 3])
        self.assertEqual([rating.league_rank(0, r) for r in (1100, 1300, 1340, 1399)], [1, 1, 2, 3])
        self.assertEqual(rating.league_rank(3, 1580), 1)          # kept in the league by the buffer
        self.assertIsNone(rating.league_rank(4, 1750))

    def test_promotion_and_demotion_are_reported_on_the_game(self):
        placed = [game(i, "a", f"o{i % 5}", "a") for i in range(1, 11)]
        rp = rating.replay(placed + [game(20 + i, "a", "o0", "a") for i in range(12)])
        kinds = [e["kind"] for n in rp["notes"].values() for e in n["events"] if e["key"] == "a"]
        self.assertEqual(kinds[0], "placed")
        self.assertIn("promoted", kinds)


class PlacementTest(unittest.TestCase):
    def test_latecomer_needs_ten_games_against_five_opponents(self):
        nine = [game(i, "new", f"o{i % 5}", "new") for i in range(1, 10)]
        self.assertNotIn("new", rating.replay(nine)["placed"])
        self.assertIn("new", rating.replay(nine + [game(10, "new", "o0", "new")])["placed"])
        four_opps = [game(i, "new", f"o{i % 4}", "new") for i in range(1, 13)]
        self.assertNotIn("new", rating.replay(four_opps)["placed"])

    def test_launch_hides_everything_until_every_pair_has_played_twice(self):
        roster = ["a", "b", "c", "d"]
        games = round_robin(roster, {})
        partial = rating.replay(games[:-1], roster)
        self.assertEqual(partial["placed"], set())
        self.assertTrue(partial["launch"]["active"])
        self.assertEqual((partial["launch"]["done"], partial["launch"]["total"]), (11, 12))
        self.assertEqual(partial["launch"]["remaining"], [("c", "d", 1)])
        self.assertTrue(all(n["delta"] is None for n in partial["notes"].values()))

        full = rating.replay(games, roster)
        self.assertEqual(full["placed"], set(roster))
        self.assertFalse(full["launch"]["active"])
        reveal = full["notes"][games[-1]["id"]]["events"]
        self.assertEqual(sorted(e["key"] for e in reveal if e["kind"] == "placed"), roster)
        r = full["ratings"]
        self.assertTrue(r["a"] > r["b"] > r["c"] > r["d"])

    def test_launch_fit_ignores_the_order_games_were_played_in(self):
        roster = ["a", "b", "c"]
        games = round_robin(roster, {("a", "b", 1): "b", ("b", "c", 0): "c"})
        shuffled = [dict(g, id=100 - g["id"], at=f"2026-12-02T00:00:{60 - g['id']:02d}Z") for g in games]
        self.assertEqual(rating.replay(games, roster)["ratings"], rating.replay(shuffled, roster)["ratings"])

    def test_fit_is_centred_and_finite_for_a_perfect_record(self):
        fitted = rating.fit(round_robin(["a", "b", "c"], {}), ["a", "b", "c"])
        self.assertAlmostEqual(sum(fitted.values()) / 3, rating.START, delta=1)
        self.assertLess(fitted["a"], rating.START + 500)

    def test_points_move_normally_after_the_launch(self):
        roster = ["a", "b", "c"]
        games = round_robin(roster, {})
        rp = rating.replay(games + [game(50, "c", "a", "c")], roster)
        note = rp["notes"][50]
        self.assertEqual(note["phase"], "ranked")
        self.assertGreater(note["delta"], 16)     # the fitted underdog beat the fitted favourite


class ReaderTest(unittest.TestCase):
    def raw(self, **over):
        players = [{"tag": "Natu", "character": "Ganondorf", "place": 1, "kos": 3, "falls": -2, "sds": 0, "out_at": None},
                   {"tag": "tchegnon", "character": "Bowser", "place": 2, "kos": 2, "falls": -3, "sds": 0, "out_at": "2:49"}]
        return dict({"screen": "stats", "players": players}, **over)

    def test_stocks_left_is_three_minus_falls_minus_self_destructs(self):
        out = reader.normalize(self.raw())
        self.assertEqual((out["winner"], out["stocks"], out["duration_s"]), ("Natu", 1, 169))
        raw = self.raw()
        raw["players"][0].update(falls=-1, sds=1, kos=4)   # an extra KO must not change the answer
        self.assertEqual(reader.normalize(raw)["stocks"], 1)

    def test_winner_falls_back_to_the_side_without_an_out_at_time(self):
        raw = self.raw()
        for p in raw["players"]:
            p["place"] = None
        self.assertEqual(reader.normalize(raw)["winner"], "Natu")

    def test_unreadable_screens_are_refused_with_a_reason(self):
        for screen, word in (("splash", "victory"), ("detail", "detail"), ("other", "results screen")):
            with self.assertRaises(reader.ReadError) as ctx:
                reader.normalize(self.raw(screen=screen))
            self.assertIn(word, ctx.exception.message)

    def test_text_recognition_reader_output_is_accepted(self):
        with self.assertRaises(reader.ReadError):
            reader.normalize({"screen": "victory", "players": [], "missing": ["stats screen"]})
        empty = reader.normalize({"screen": "stats", "players": [], "missing": ["tags"]})
        self.assertEqual(empty["missing"], ["p1", "p2", "winner", "stocks", "duration_s"])
        raw = self.raw(stocks_left=1)
        for p in raw["players"]:
            p["character"] = None
        out = reader.normalize(raw)
        self.assertEqual((out["stocks"], out["char1"], out["missing"]), (1, None, []))

    def test_a_cpu_opponent_is_refused_as_not_ranked(self):
        with self.assertRaises(reader.ReadError) as ctx:
            reader.normalize({"screen": "stats", "players": [], "missing": ["human opponent", "tags"]})
        self.assertEqual(ctx.exception.code, "cpu")
        self.assertIn("CPU games aren't ranked", ctx.exception.message)

    def test_the_readers_own_reason_is_passed_on_for_the_hint(self):
        out = reader.normalize({"screen": "stats", "players": [], "missing": ["tags"]})
        self.assertEqual((out["screen"], out["why"]), ("stats", "tags"))

    def test_a_broken_reader_is_reported_as_the_reader_not_the_screen(self):
        with self.assertRaises(reader.ReadError) as ctx:
            reader.normalize({"screen": "error", "players": [], "missing": ["reader"], "notes": ["the reader could not process this frame"]})
        self.assertEqual((ctx.exception.status, ctx.exception.code), (503, "reader"))
        self.assertIn("Type the result in", ctx.exception.message)
        self.assertNotIn("screen", ctx.exception.message)

    def test_missing_fields_are_listed_not_guessed(self):
        raw = self.raw()
        raw["players"][0]["falls"] = None
        out = reader.normalize(raw)
        self.assertIsNone(out["stocks"])
        self.assertIn("stocks", out["missing"])


class ScreenTextTest(unittest.TestCase):
    """The text-recognition reader's own rules, tested on recognised text alone (no image).
    The layout is from a real results screen; the tags are made up."""

    TAGS = ["Alpha", "Bravo", "Alpine"]
    #        text, x, y, width, height (fractions of the frame, from the top-left corner)
    SCREEN = [("GANONDORF", 0.288, 0.265, 0.097, 0.018), ("P1 Alpha", 0.285, 0.284, 0.061, 0.023),
              ("BOWSER 2", 0.512, 0.267, 0.167, 0.035), ("P2 Bravo", 0.514, 0.291, 0.078, 0.017),
              ("Out at", 0.288, 0.387, 0.047, 0.012), ("KOs", 0.291, 0.408, 0.021, 0.009),
              ("Falls", 0.290, 0.425, 0.026, 0.009), ("SDs", 0.291, 0.443, 0.023, 0.008),
              ("-2", 0.413, 0.430, 0.016, 0.009), ("OK", 0.424, 0.465, 0.019, 0.007),
              ("2:49", 0.581, 0.390, 0.076, 0.025), ("2", 0.632, 0.419, 0.017, 0.013),
              ("-3", 0.630, 0.439, 0.016, 0.010), ("OK", 0.638, 0.472, 0.023, 0.010)]

    def read(self, change=None):
        import importlib.util, os
        spec = importlib.util.spec_from_file_location(
            "read_screen", os.path.join(os.path.dirname(os.path.abspath(__file__)), "reader_ocr", "read_screen.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rows = list(self.SCREEN)
        if change:
            change(rows)
        items = [{"t": t, "x": x, "y": y, "w": w, "h": h, "c": 1.0, "p": 1} for t, x, y, w, h in rows]
        return mod.read({"items": items}, self.TAGS)

    def test_the_plain_screen_reads_correctly(self):
        r = self.read()
        self.assertEqual((r["winner_tag"], r["loser_tag"], r["stocks_left"], r["loser_out_at"]), ("Alpha", "Bravo", 1, "2:49"))

    def test_a_misread_port_label_is_not_taken_as_the_match_time(self):
        # Real case: "P3 tag" was read as "P3.00", accepted as the time 3:00, and that decided who lost.
        def swap_label(rows):
            rows[1] = ("P3.00", 0.285, 0.284, 0.061, 0.023)      # the winner's tag line, misread
            rows.append(("Alpha", 0.289, 0.286, 0.055, 0.017))   # a second, good read of the same tag
        r = self.read(swap_label)
        self.assertEqual((r["winner_tag"], r["loser_tag"], r["loser_out_at"]), ("Alpha", "Bravo", "2:49"))

        def and_no_real_time(rows):
            swap_label(rows)
            rows[:] = [x for x in rows if x[0] != "2:49"]
        r = self.read(and_no_real_time)
        self.assertIsNone(r["loser_out_at"])
        self.assertNotEqual(r["winner_tag"], "Bravo")            # never the wrong way round

    def test_one_spot_on_screen_is_only_ever_one_player(self):
        # Real case: two reads of one tag disagreed and were counted as two different players.
        def two_reads_disagree(rows):
            rows.append(("P1 Alpine", 0.289, 0.286, 0.055, 0.017))    # same spot as "P1 Alpha"
            rows.append(("Alpha", 0.287, 0.285, 0.058, 0.020))        # a further read that agrees with the first
            rows[3] = ("PZBrqvo", 0.514, 0.291, 0.078, 0.017)         # the other tag, read poorly
        r = self.read(two_reads_disagree)
        self.assertEqual({r["winner_tag"], r["loser_tag"]}, {"Alpha", "Bravo"})


if __name__ == "__main__":
    unittest.main()


class DuplicateRuleTest(unittest.TestCase):
    """Runs the server's own submit path against a throwaway database."""

    def setUp(self):
        import os, tempfile
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.update(HOUSE_CODE="test", DATA_DIR=self.tmp.name)
        import importlib, server
        self.server = importlib.reload(server)
        self.server.init()
        self.conn = self.server.db()
        self.n = 0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def submit(self, winner="A", out_at=150, stats=True, minutes_ago=0, **over):
        self.n += 1
        at = self.server.now_utc() - __import__("datetime").timedelta(minutes=minutes_ago)
        body = {"p1": "A", "p2": "B", "winner": winner, "stocks": 2, "client_id": f"c{self.n}",
                "played_at": self.server.iso(at)}
        if stats:
            body.update(duration_s=out_at, stats={"p1": {"kos": 3, "falls": 1, "sds": 0}, "p2": {"kos": 1, "falls": 3, "sds": 0}})
        body.update(over)
        return self.server.add_game(self.conn, body)

    def test_same_tags_out_at_and_stats_is_the_same_game(self):
        first = self.submit(minutes_ago=4)
        swapped = {"p1": {"kos": 1, "falls": 3, "sds": 0}, "p2": {"kos": 3, "falls": 1, "sds": 0}}
        again = self.server.add_game(self.conn, {"p1": "B", "p2": "A", "winner": "A", "stocks": 2, "client_id": "swap",
                                                 "duration_s": 150, "stats": swapped})
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["game_id"], first["game_id"])

    def test_a_different_out_at_is_a_new_game_with_no_prompt(self):
        # Real case: the same two players, three games in 15 minutes, same stock count.
        ids = {self.submit(out_at=t, minutes_ago=m)["game_id"] for t, m in ((150, 10), (171, 5), (140, 0))}
        self.assertEqual(len(ids), 3)

    def test_typed_entry_asks_only_for_same_winner_within_three_minutes(self):
        self.submit(minutes_ago=2)
        with self.assertRaises(self.server.ApiError) as ctx:
            self.submit(stats=False)
        self.assertEqual(ctx.exception.extra["code"], "possible_duplicate")
        self.assertFalse(self.submit(stats=False, not_duplicate=True)["duplicate"])

    def test_typed_entry_does_not_ask_for_another_winner_or_after_three_minutes(self):
        self.submit(minutes_ago=2)
        self.assertFalse(self.submit(stats=False, winner="B")["duplicate"])
        self.conn.execute("DELETE FROM games")
        self.submit(minutes_ago=5)
        self.assertFalse(self.submit(stats=False)["duplicate"])


class ScanLogTest(DuplicateRuleTest):
    def test_known_tags_reach_the_reader_but_create_no_players(self):
        self.server.KNOWN_TAGS, self.server.LAUNCH_ROSTER = ["Newbie", "a"], ["Rost"]
        self.submit()
        self.assertEqual(self.server.reader_tags(self.conn), ["A", "B", "Rost", "Newbie"])
        self.assertEqual([r["tag"] for r in self.conn.execute("SELECT tag FROM players ORDER BY id")], ["A", "B"])
        self.assertEqual(self.server.roster_ids(self.server.load(self.conn)[0]), ["tag:rost"])   # KNOWN_TAGS are not on the roster

    def test_read_limit_is_120_a_minute_per_caller_and_300_overall(self):
        self.assertEqual(self.server.LIMITS["read"], (120, 60, 300))

    def test_game_line_records_what_the_person_changed_from_the_read(self):
        body = {"p1": "A", "p2": "B", "winner": "B", "stocks": 2, "duration_s": 150,
                "scan": {"id": "abc123", "outcome": "partial", "frames": 40, "seconds": 45.0, "image": "x" * 50,
                         "read": {"winner": "a", "loser": "B", "stocks": None, "duration_s": 150}}}
        entry = self.server.game_log_entry(body, {"game_id": 7, "duplicate": False})
        self.assertEqual(entry["changed"], {"winner": ["a", "B"], "loser": ["B", "A"], "stocks": [None, 2]})
        self.assertEqual((entry["scan"], entry["outcome"], entry["frames"]), ("abc123", "partial", 40))
        self.assertNotIn("x" * 50, __import__("json").dumps(entry))     # nothing unexpected is copied through

    def test_typed_game_has_no_read_and_log_lines_are_appended_as_text(self):
        entry = self.server.game_log_entry({"p1": "A", "p2": "B", "winner": "A", "stocks": 1}, {"game_id": 1})
        self.assertIsNone(entry["read"])
        self.server.scan_log(entry)
        self.server.scan_log({"kind": "read", "scan": None})
        files = list(self.server.LOG_DIR.glob("scans-*.jsonl"))
        self.assertEqual(len(files), 1)
        self.assertEqual(len(files[0].read_text().splitlines()), 2)
