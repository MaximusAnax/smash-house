#!/usr/bin/env python3
"""Turn text-recognition output for a Smash Ultimate results screen into a game result.

Input: the JSON lines printed by ./ocr (one per image): text items with positions.
Output per image: screen, winner_tag, loser_tag, stocks_left, loser_out_at, plus `missing`
(what the person should be asked to show or type) and `notes`.

Usage:
    ./ocr frame.jpg | python3 read_screen.py                 # read one or more frames
    ./ocr - < frame.jpg | python3 read_screen.py --players   # per-player shape for the leaderboard server
    python3 read_screen.py --image --players < frame.jpg     # full two-step read of one frame (what smash_reader runs)
    python3 read_screen.py --score <folder of frames> key.csv  # score against the answer key

How the screen is laid out (learned from 54 real photos):
  - two player panels side by side; each has a character name, then "P<port> <tag>" under it;
  - a big placement numeral (1 or 2) sits beside the character name;
  - one shared column of row labels on the left: Out at / KOs / Falls / SDs;
  - each panel's numbers sit at that panel's right edge, so a number left of where the
    right-hand panel starts belongs to the left-hand player;
  - only the loser has an "Out at" time (the winner shows dashes);
  - falls and SDs are shown as negatives. Stocks left = 3 - winner falls - winner SDs.
    The loser's KOs equal the winner's falls, which gives a second way to get it.
"""
import difflib, json, re, sys

import os
# Known player tags. The leaderboard server passes its roster as SMASH_TAGS="tag1,tag2,...".
# There is no built-in list: this repository is public and the roster is not.
TAGS = [t.strip() for t in os.environ.get("SMASH_TAGS", "").split(",") if t.strip()]
LABELS = {"out": ["out at", "outat"], "kos": ["kos", "ko s"], "falls": ["falls"], "sds": ["sds", "sd s"]}
ROW_ORDER = ["out", "kos", "falls", "sds"]
TIME_RE = re.compile(r"^\D{0,2}(\d)\s?[:÷;.·]\s?(\d\d)\D{0,2}$")
NUM_RE = re.compile(r"^[^\dA-Za-z]{0,2}?([-–—−~])?\s?(\d)$")


def sim(a, b):
    return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio()


def find_tags(items, tags):
    """Best (tag, item) matches. The tag line reads like 'P1 Tag', 'PZtag' (a misread port number), or just the tag."""
    cands = []
    for it in items:
        raw = it["t"].strip()
        variants = {raw, re.sub(r"^[Pp][\dZzIlAaSs]?\s*", "", raw)}
        variants |= {v.split()[-1] for v in list(variants) if v.split()}
        for tag in tags:
            s = max(sim(v, tag) for v in variants if v)
            # short tags (four letters or fewer) need a closer match than long ones
            need = 0.74 if len(tag) <= 4 else 0.6
            if s >= need:
                cands.append((s, tag, it))
    # The same on-screen tag is usually read several times (whole frame, then magnified), sometimes
    # differently. Group reads by where they sit, so one tag on screen can only ever be one player:
    # within a spot the best match wins, with a small bonus for each further read that agrees.
    spots = []                                        # [x, y, {tag: [scores]}]
    for sc, tag, it in cands:
        for sp in spots:
            if abs(sp[0] - it["x"]) < 0.06 and abs(sp[1] - it["y"]) < 0.035:
                sp[2].setdefault(tag, []).append(sc); break
        else:
            spots.append([it["x"], it["y"], {tag: [sc]}])
    ranked = []
    for x, y, tags_here in spots:
        tag, scores = max(tags_here.items(), key=lambda kv: max(kv[1]) + 0.12 * (len(kv[1]) - 1))
        ranked.append((max(scores) + 0.12 * (len(scores) - 1), tag, x, y, max(scores)))
    ranked.sort(reverse=True)
    chosen, used_tags = [], set()
    for _, tag, x, y, best in ranked:
        if tag in used_tags:
            continue
        chosen.append({"tag": tag, "x": x, "y": y, "score": round(best, 2)})
        used_tags.add(tag)
        if len(chosen) == 2:
            break
    return sorted(chosen, key=lambda c: c["x"])


def find_rows(items):
    """y position of each stat row, from the label column; missing rows are filled in from the spacing."""
    rows = {}
    for it in items:
        t = re.sub(r"[^a-z ]", "", it["t"].lower()).strip()
        for key, names in LABELS.items():
            if any(sim(t, n) >= 0.75 for n in names) and len(t) <= 8:
                rows.setdefault(key, it["y"] + it["h"] / 2)
    found = [(ROW_ORDER.index(k), y) for k, y in rows.items()]
    if len(found) >= 2:
        found.sort()
        step = (found[-1][1] - found[0][1]) / (found[-1][0] - found[0][0])
        if step > 0:
            for i, k in enumerate(ROW_ORDER):
                rows.setdefault(k, found[0][1] + (i - found[0][0]) * step)
            rows["_step"] = step
    return rows


def geometry(d, tags=TAGS):
    """Where the six number cells are (fractions of the image), or None if the stats block was not found.
    Each panel's numbers are right-aligned at that panel's right edge; the "OK" prompt under each panel,
    any number already read there, and the Out-at time all mark that edge."""
    items = d.get("items", [])
    found = find_tags(items, tags)
    rows = find_rows(items)
    step = rows.get("_step")
    if not step or len(found) < 2:
        return None
    left, right = found[0], found[1]
    split = right["x"] - 0.01
    label_x = min((it["x"] for it in items if re.sub(r"[^a-z]", "", it["t"].lower()) in ("kos", "falls", "sds", "outat")), default=left["x"])
    edges = {"L": [], "R": []}; oks = {"L": [], "R": []}
    for it in items:
        t = it["t"].strip(); cx = it["x"] + it["w"] / 2; cy = it["y"] + it["h"] / 2
        sd = "L" if cx < split else "R"
        if cx < label_x + 0.05:
            continue
        if re.search(r"[O0\u041e][K\u041a]$", t) and rows["sds"] < cy < rows["sds"] + step * 2.2 and len(t) <= 5:
            oks[sd].append((it["x"] + it["w"] - 1.6 * it["h"], it["x"] + it["w"], cy))
        elif (NUM_RE.match(t.replace("\u0417", "3")) and rows["kos"] - step < cy < rows["sds"] + step and it["h"] < step * 1.6) or \
                (TIME_RE.match(t) and abs(cy - rows["out"]) <= min(step * 1.2 + 0.15 * abs(cx - label_x), step * 2.5)):
            edges[sd].append(it["x"] + it["w"])
    tilt = 0.0
    if oks["L"] and oks["R"] and abs(oks["R"][0][1] - oks["L"][0][1]) > 0.1:
        tilt = (oks["R"][0][2] - oks["L"][0][2]) / (oks["R"][0][1] - oks["L"][0][1])
    else:
        for it in items:
            if TIME_RE.match(it["t"].strip()) and "out" in rows and abs(it["x"] + it["w"] / 2 - label_x) > 0.08 \
                    and abs(it["y"] + it["h"] / 2 - rows["out"]) <= min(step * 1.2 + 0.15 * abs(it["x"] + it["w"] / 2 - label_x), step * 2.5):
                tilt = (it["y"] + it["h"] / 2 - rows["out"]) / (it["x"] + it["w"] / 2 - label_x)
                break
    cells, strips = [], []
    for sd in ("L", "R"):
        if edges[sd]:
            xr = sorted(edges[sd])[len(edges[sd]) // 2]
        elif oks[sd]:
            xr = oks[sd][0][0]
        else:
            continue
        for key in ("kos", "falls", "sds"):
            cy = rows[key] + tilt * (xr - label_x)
            cells.append({"id": f"{sd}.{key}", "x": round(xr - step * 1.05, 4), "y": round(cy - step * 0.46, 4),
                          "w": round(step * 1.3, 4), "h": round(step * 0.92, 4)})
        top = rows["kos"] + tilt * (xr - label_x) - step * 0.7
        strips.append({"x": round(xr - step * 2.0, 4), "y": round(top, 4), "w": round(step * 2.6, 4), "h": round(step * 3.4, 4)})
    return {"cells": cells, "strips": strips} if cells else None


def read(d, tags=TAGS, cells=None):
    items = d.get("items", [])
    out = {"screen": "other", "winner_tag": None, "loser_tag": None, "stocks_left": None, "loser_out_at": None,
           "missing": [], "notes": []}
    found = find_tags(items, tags)
    rows = find_rows(items)
    labels_seen = len([k for k in rows if not k.startswith("_")])
    times = []
    for it in items:
        m = TIME_RE.match(it["t"].strip())
        if m:
            times.append((f"{m.group(1)}:{m.group(2)}", it["x"] + it["w"] / 2, it["y"] + it["h"] / 2))
    # A match time only counts in the "Out at" row. Elsewhere it is something else that looks like one:
    # a port label such as "P3 tag" has been misread as "P3.00".
    if "out" in rows and rows.get("_step"):
        lx = min((it["x"] for it in items if re.sub(r"[^a-z]", "", it["t"].lower()) in ("kos", "falls", "sds", "outat")), default=0.0)
        in_row = [t for t in times if abs(t[2] - rows["out"]) <= min(rows["_step"] * 1.2 + 0.15 * abs(t[1] - lx), rows["_step"] * 2.5)]
        times = in_row
    if labels_seen < 2 and not times:
        # No stat rows at all: the victory splash (or not a results screen).
        out["screen"] = "victory" if found else "other"
        out["missing"] = ["stats screen"]
        out["notes"].append("no stat rows visible: press A to reach the stats screen")
        return out
    out["screen"] = "stats"
    if len(found) < 2:
        # With one tag we cannot tell which panel it belongs to, so name nobody rather than guess.
        # A computer player shows "CPU" where the tag would be. Those games are not ranked.
        if any(re.fullmatch(r"CPU(\s?\d)?", it["t"].strip(), re.I) for it in items):
            out["missing"].append("human opponent")
            out["notes"].append("one player is a CPU: not a ranked game")
        out["missing"].append("tags")
        out["notes"].append(f"read {len(found)} of 2 tags" + (f" ({found[0]['tag']})" if found else ""))
        if times:
            out["loser_out_at"] = times[0][0]
        return out
    left = found[0]
    right = found[1] if len(found) > 1 else None
    split = (right["x"] - 0.01) if right else 2.0        # numbers left of this belong to the left player

    def side(x):
        return "L" if x < split else "R"

    # Photos are taken at an angle, so a row is not level across the screen. The loser's Out-at time sits in
    # the "Out at" row at its own panel, which tells us how much the rows tilt between the labels and there.
    step = rows.get("_step")
    label_x = min((it["x"] for it in items if re.sub(r"[^a-z]", "", it["t"].lower()) in ("kos", "falls", "sds", "outat")), default=left["x"])
    tilt = 0.0
    if times and "out" in rows and abs(times[0][1] - label_x) > 0.08:
        tilt = (times[0][2] - rows["out"]) / (times[0][1] - label_x)

    def row_y(key, x):
        return rows[key] + tilt * (x - label_x)

    # numbers in the stat rows
    vals = {"L": {}, "R": {}}
    zeros_seen = []
    if step:
        toks = {"L": [], "R": []}
        for it in items:
            m = NUM_RE.match(it["t"].strip().replace("\u0417", "3").replace("\u0437", "3"))   # Cyrillic Ze read for 3
            if not m:
                continue
            cy, cx = it["y"] + it["h"] / 2, it["x"] + it["w"] / 2
            if cx < label_x + 0.05 or it["h"] > step * 1.6:      # label column, or a big placement numeral
                continue
            if not (row_y("kos", cx) - step * 0.8 <= cy <= row_y("sds", cx) + step * 0.8):
                continue
            sd = side(cx)
            if any(abs(cy - t[0]) < step * 0.35 and abs(cx - t[1]) < 0.03 for t in toks[sd]):
                continue                                          # same number seen again in another pass
            toks[sd].append((cy, cx, bool(m.group(1)), int(m.group(2))))
        for sd in ("L", "R"):
            for cy, cx, neg, n in sorted(toks[sd]):
                near = min(("kos", "falls", "sds"), key=lambda k: abs(row_y(k, cx) - cy))
                if neg:                                           # negatives are falls, then SDs
                    key = "falls" if "falls" not in vals[sd] and near != "sds" else "sds"
                    if near == "sds" and "falls" not in vals[sd] and abs(row_y("sds", cx) - cy) > step * 0.3:
                        key = "falls"
                elif n == 0:
                    key = near
                else:                                             # a positive count can only be KOs
                    key = "kos"
                vals[sd].setdefault(key, n)
        # Zeros: text recognition does not see a lone "0", so the second step looks at each number cell and
        # reports a glyph with an enclosed hole. Only fill a cell that text recognition left empty.
        for c in cells or []:
            sd, key = c["id"].split(".")
            if key in vals[sd] or not c.get("ok") or not c.get("glyphs"):
                continue
            if c.get("hole", 0) >= 0.08 and 0.35 <= c.get("aspect", 0) <= 1.0 and c.get("height", 0) >= 0.3 and not c.get("left_glyph"):
                vals[sd][key] = 0
                zeros_seen.append(c["id"])

    # who lost: the panel with an Out-at time; else the placement numeral; else the falls
    loser_side = None
    if times:
        t, tx, _ = times[0]
        loser_side = side(tx)
        out["loser_out_at"] = t
    if loser_side is None:
        for it in items:
            m = re.search(r"(?:^|[^\d:])([12])\1?$", it["t"].strip())
            if m and it["h"] >= 0.03 and it["y"] < min(rows.get("out", 1), rows.get("kos", 1)):
                s = side(it["x"] + it["w"])
                loser_side = s if m.group(1) == "2" else ("R" if s == "L" else "L")
                out["notes"].append("loser taken from the placement numeral")
                break
    if loser_side is None:
        for s in ("L", "R"):
            if vals[s].get("falls") == 3 and vals["R" if s == "L" else "L"].get("falls") != 3:
                loser_side = s
                out["notes"].append("loser taken from falls = 3")
    if loser_side is None:
        out["missing"].append("winner")
        return out
    if not times:
        out["missing"].append("out at")
    by_side = {"L": left["tag"], "R": right["tag"] if right else None}
    win_side = "R" if loser_side == "L" else "L"
    out["loser_tag"], out["winner_tag"] = by_side[loser_side], by_side[win_side]

    # stocks left, two ways
    w, l = vals[win_side], vals[loser_side]
    a = 3 - w["falls"] - w.get("sds", 0) if "falls" in w else None
    b = 3 - l["kos"] if "kos" in l else None
    if a is not None and b is not None and a != b and "sds" not in w:
        out["notes"].append(f"winner falls ({w['falls']}) and loser KOs ({l['kos']}) disagree")
        out["missing"].append("stocks")
    elif a is not None or b is not None:
        stocks = a if a is not None else b
        if 1 <= stocks <= 3:
            out["stocks_left"] = stocks
        else:
            out["missing"].append("stocks")
    else:
        out["missing"].append("stocks")
    if "falls" in l and "sds" in l and l["falls"] + l["sds"] != 3:
        out["notes"].append("loser falls + SDs is not 3")
    out["_vals"] = vals
    out["_sides"] = {"winner": win_side, "loser": loser_side}
    out["_chars"] = {"L": character(items, left, right, "L"), "R": character(items, left, right, "R") if right else None}
    return out


OCR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ocr")


def read_image(img, tags=TAGS, as_players=False, timing=None):
    """Full read of one frame given its bytes: text recognition, then a close look at the number cells."""
    import subprocess, time
    t0 = time.time()
    first = subprocess.run([OCR, "-"], input=img, capture_output=True, timeout=60)
    problems = []
    def relay(done, step):
        """Anything the helper said on stderr, or a non-zero exit, goes to our stderr for the server's log."""
        err = done.stderr.decode(errors="replace").strip()
        if done.returncode != 0 or err:
            line = f"read_screen: {step} exit {done.returncode}: {err[:300] or 'no message'}"
            sys.stderr.write(line + "\n"); problems.append(line)
    relay(first, "text recognition")
    try:
        d = json.loads(first.stdout.decode() or "{}")
    except ValueError:
        d = {}
        sys.stderr.write("read_screen: text recognition printed no usable output\n")
    if d.get("error") or "items" not in d:
        sys.stderr.write(f"read_screen: text recognition returned no items ({d.get('error') or 'empty output'}) after {time.time() - t0:.1f}s\n")
        # The reader itself failed; say so instead of blaming the screen.
        return {"screen": "error", "players": [], "winner_tag": None, "loser_tag": None, "stocks_left": None, "loser_out_at": None,
                "missing": ["reader"], "notes": ["the reader could not process this frame"]}
    cells = None
    geo = geometry(d, tags)
    if geo:
        second_run = subprocess.run([OCR, "--cells", json.dumps(geo), "-"], input=img, capture_output=True, timeout=60)
        relay(second_run, "number cells")
        out = second_run.stdout.decode()
        try:
            second = json.loads(out)
            cells = second.get("cells")
            d = dict(d, items=d.get("items", []) + second.get("items", []))
        except ValueError:
            pass
    if timing is not None:
        timing.append(time.time() - t0)
    return players(d, tags, cells) if as_players else read(d, tags, cells)


def character(items, left, right, sd):
    """Best-effort character name: the capital-letter text just above this player's tag."""
    tag = left if sd == "L" else right
    lo = tag["x"] - 0.03
    hi = (right["x"] - 0.02) if (sd == "L" and right) else tag["x"] + 0.3
    parts = []
    for it in items:
        if it.get("p", 1) != 1:
            continue
        t = re.sub(r"[\s·•]*\d+$", "", it["t"].strip())            # drop a trailing placement numeral
        if lo <= it["x"] < hi and tag["y"] - 0.09 <= it["y"] < tag["y"] - 0.004 and re.fullmatch(r"[A-Z][A-Z .&\-']+", t):
            parts.append((it["y"], t))
    return " ".join(t for _, t in sorted(parts)).title() or None


def players(d, tags=TAGS, cells=None):
    """The same read, in the shape the leaderboard server takes: one entry per player.
    A number that was not seen is null. winner.falls falls back to the loser's KOs (the same count)."""
    r = read(d, tags, cells)
    res = {"screen": r["screen"], "players": [], "missing": r["missing"], "notes": r["notes"]}
    if os.environ.get("SMASH_DEBUG"):          # text and positions only, for diagnosing a live test
        res["debug_text"] = [[it["t"], it["x"], it["y"], it["h"], it.get("p", 1)] for it in d.get("items", [])]
    if not r.get("winner_tag") or "_sides" not in r:
        return res
    v, sides, chars = r["_vals"], r["_sides"], r["_chars"]
    for role, place in (("winner", 1), ("loser", 2)):
        sd = sides[role]; other = v["R" if sd == "L" else "L"]; mine = v[sd]
        falls = mine.get("falls", other.get("kos"))
        sds = mine.get("sds")
        if role == "winner":
            # Only report numbers that agree with the stocks-left this read settled on; otherwise leave them empty.
            if r["stocks_left"] is None:
                falls = sds = None
            else:
                if sds is None and falls is not None and 3 - falls == r["stocks_left"]:
                    sds = 0
                if falls is None or sds is None or 3 - falls - sds != r["stocks_left"]:
                    falls, sds = 3 - r["stocks_left"], 0
                    res["notes"].append("winner falls and SDs filled in from stocks left")
        elif falls is not None and sds is not None and falls + sds != 3:
            sds = None
        # Character names are not reported yet: the best-effort read is right only about two times in three.
        res["players"].append({"tag": r[role + "_tag"], "character": None, "place": place,
                               "kos": mine.get("kos", other.get("falls")), "falls": falls, "sds": sds,
                               "out_at": r["loser_out_at"] if role == "loser" else None})
    res["stocks_left"] = r["stocks_left"]
    return res


def score(dump, key_csv):
    import csv
    key = {"game_%02d" % int(r["game_id"]): r for r in csv.DictReader(open(key_csv))}
    n = ok = honest = wrongsilent = 0
    per = {"winner_tag": 0, "loser_tag": 0, "stocks_left": 0, "loser_out_at": 0}
    bad = []
    if os.path.isdir(dump):
        timing = []
        results = []
        for f in sorted(os.listdir(dump)):
            if f.lower().endswith((".jpg", ".jpeg", ".png")):
                results.append((f, read_image(open(os.path.join(dump, f), "rb").read(), timing=timing)))
        timing.sort()
        print(f"seconds per frame (both steps): median {timing[len(timing)//2]:.2f}, slowest {timing[-1]:.2f}")
    else:
        results = []
        for line in open(dump):
            d = json.loads(line); results.append((d["file"], read(d)))
    for fname, r in results:
        d = {"file": fname}; g = key[fname.rsplit(".", 1)[0]]
        victory = g["winner_stocks_left"] == ""
        exp = {"winner_tag": g["winner_tag"], "loser_tag": g["loser_tag"],
               "stocks_left": None if victory else int(g["winner_stocks_left"]),
               "loser_out_at": g["loser_out_at"] or None}
        n += 1
        if victory:
            good = r["screen"] == "victory"
            wrong = [] if good else ["screen"]
        else:
            wrong = [f for f in per if r[f] != exp[f]]
            good = not wrong
        for f in wrong:
            if f in per:
                per[f] += 1
        ok += good
        # a wrong field that came back empty is an honest "I can't see it"; a wrong value is a silent error
        silent = [f for f in wrong if f in per and r[f] is not None]
        if wrong and not silent:
            honest += 1
        if silent:
            wrongsilent += 1
        if wrong:
            bad.append((d["file"][5:7], wrong, {f: r.get(f) for f in wrong if f in per}, r["missing"], r["notes"]))
    print(f"fully correct: {ok} of {n}" + (f"  -> {'PASS' if ok >= 43 else 'FAIL'} (pass mark 43 of 54)" if n == 54 else ""))
    print(f"not fully read but said so (empty field, would prompt the person): {honest}")
    print(f"wrong value given with no warning: {wrongsilent}")
    for f, c in per.items():
        print(f"  {f:13s} wrong or empty in {c} games")
    for b in bad:
        print("  game", *b)


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "--score":
        score(sys.argv[2], sys.argv[3])
    else:
        as_players = "--players" in sys.argv
        if "--image" in sys.argv:                 # image bytes on stdin -> one JSON object
            r = read_image(sys.stdin.buffer.read(), as_players=as_players)
            print(json.dumps({k: v for k, v in r.items() if not k.startswith("_")}))
            sys.exit(0)
        for line in sys.stdin:
            if line.strip():
                d = json.loads(line)
                r = players(d) if as_players else {k: v for k, v in read(d).items() if not k.startswith("_")}
                print(json.dumps(r))
