# Smash house leaderboard server

The server behind [smash.abaziz.org](https://smash.abaziz.org/). It stores every game, works out ratings, leagues and boards, and reads results screens. It uses only the Python standard library (Python 3.9 or newer).

The page is three plain files with no build step: `site/index.html`, `site/assets/smash.css`, `site/assets/smash.js`.

## Shape: a small public tool

The server is built to the "public tools" rule for the Mac mini.

- **Reading is static.** After every change the server writes the boards to `data/export/public/<EXPORT_KEY>/state.json`. The page reads that file from a static host. Phones never ask the mini for a board.
- **Reads are public but unguessable.** There is no passcode on reading. The address contains `EXPORT_KEY`, a long random value that is never committed. Players get it inside their invite link, `https://smash.abaziz.org/#k=<key>`, and their phone remembers it. Anyone who is given the link can read the boards; changing the key cuts everyone off until they get the new link.
- **Narrow endpoints**, each rate limited and each checking the house passcode:

| Endpoint | In | Out |
| --- | --- | --- |
| `POST /read` | one camera frame | the fields read from it; the image is never stored |
| `POST /games` | one game record | an acknowledgement with that game's result |
| `POST /resolve` | one game id and an action | an acknowledgement |
| `POST /broadcast` | prepare, status, start or stop for one broadcast | the broadcast and OBS output status |

- **Local settings.** Board files live under `server/`. The passcode is kept as a SHA-256 hash. Optional streaming controls use the local OBS WebSocket password from the server environment. The publishing account holds the storage credentials.
- **No image is ever written to disk.** The text the reader recognised in each frame is logged (see "Scan log"), so the reader can be improved from real scans.
- **It binds to one address** (`127.0.0.1` by default) and refuses to bind to all interfaces.

Publishing `data/export/public/` to the static host is a separate job, `publish_export.py`, run from a different account because it holds the storage credential and the server must not. See "Publishing the boards". The host is Cloudflare R2, and it is set up. The boards on the site update once the server and the publish job are running on the mini.

## Match broadcasts and replays

The Board's House stream link opens the current match. Manage broadcast requires
the house code. For this first version, prepare a new unlisted event in YouTube
Studio for each match, enable automatic start and automatic stop, and select it
in OBS. The program uses OBS's existing YouTube destination settings.

Enter both player tags and that event's link on the stream page, then choose
Prepare broadcast and Go live. The page reports Sending video when it has asked
OBS to stream. Check the YouTube player before starting the fight. This status
describes the OBS feed. YouTube's player shows whether the broadcast is live.

Finish match stops OBS streaming. YouTube ends the event after its auto-stop
delay and processes the replay. Log this result fills in both tags and the replay
link. Ordinary scanned and typed results also accept an optional YouTube replay
link. The database and public export store the video ID alongside the result.
Video remains hosted by YouTube.

Broadcast IDs are unique so an ended event cannot be reused. Start and stop
requests include the selected ID so an old page cannot control a different
match. Repeated requests check OBS status, and only one broadcast is prepared at
a time. OBS disconnections show an error and allow recovery. Live commands are
sent immediately and require the server to be reachable.

Install and check the optional OBS environment as described in
[`tools/README.md`](../tools/README.md). Set `OBS_PYTHON` to its absolute Python
path, `OBS_PORT=4455`, and `OBS_WEBSOCKET_PASSWORD` in the server's local
environment or ignored `.env`, then restart the board server. Keep automatically
recording while streaming disabled in OBS. A start request refuses to proceed
if OBS is already recording. The existing publishing job exports the broadcast
metadata with the board.

## Scoring

- Everyone starts at 1500. A game moves points from the loser to the winner: more for beating someone rated above you, less for beating someone below (Elo, K = 32).
- The winner's stocks left add 10% for two and 20% for three.
- Ratings are never stored. They are replayed from the game log.

## Leagues

On the ongoing rating, worst to best, 100 points each:

| League | Rating |
| --- | --- |
| Stage Hazard | under 1400 |
| Gangstah | 1400 to 1499 |
| Monstah | 1500 to 1599 |
| Moissanite Dahmins | 1600 to 1699 |
| True Elijah | 1700 and up |

- Each league has three ranks of about 33 points; 3 is best. True Elijah has no ranks. Stage Hazard's ranks cover 1300 to 1399.
- You promote on crossing a line and drop a league only 25 points below it. Ranks have no buffer.

## Placement

Nobody has a visible rating or league until placed.

- **Launch:** set `LAUNCH_ROSTER` to the starting tags. Everyone on it plays everyone else twice. No points move during that phase. When the last pair finishes, ratings are fitted from all of those games at once (order does not matter, and only who won counts) and everyone is revealed together.
- **Otherwise, and for anyone who joins later:** 10 games against at least 5 opponents. Points move normally but stay hidden until then.
- If the launch round is not finished within two weeks, clear `LAUNCH_ROSTER` and everyone falls back to the 10-game rule. That deadline is not enforced by the code; clearing the setting is a manual step.

## Boards

| Board | What it counts |
| --- | --- |
| Now | Ongoing rating, placed players with a game in the last 14 days |
| Week | Only that week's games, everyone starting level, 3 games to appear |
| Month | Only that month's games, everyone starting level, 5 games to appear |
| All time | Ongoing rating, every placed player |

Week and Month count only games played after the launch placement.

## Logging, disputes and duplicates

- A game counts as soon as it is submitted.
- The player who lost has 24 hours to dispute it. A disputed game is frozen and off the boards until both players agree to keep it, correct it or remove it.
- At any time, either player can propose a correction or removal; it applies when the other agrees.
- Same tags, same "Out at" time and same stats within 10 minutes is the same game, and the second copy is dropped.
- A different "Out at" time or different stats is a new game, with no question asked.
- The page asks only when it cannot tell: an entry with no stats, between the same two players with the same winner, within 3 minutes of another.

## Reading the results screen

`reader.py` is the one interface: image in, fields out. `READER` picks what sits behind it: `none`, or `command` (any program that takes image bytes on stdin and prints JSON). Local vision models were tried on 54 real photos and failed, so there is no model reader.

The reader in use is in `reader_ocr/`. It uses the text recognition built into macOS, in two steps: read the whole frame, then look closely at each number cell (text recognition alone never returns a lone "0", and every three-stock win needs zeros).

| File | What it is |
| --- | --- |
| `ocr.swift` | The text-recognition helper. Build it on the machine that runs it: `swiftc -O ocr.swift -o ocr`. The built `ocr` is not committed. |
| `read_screen.py` | Turns the recognised text into a result. |
| `smash_reader` | The command to set as `READER_CMD`. |

The reader must not depend on AppKit. On the mini it runs as a background service in an account nobody is logged in to, where there is no window server: AppKit's image loading waited about 30 seconds there and returned nothing. Images are decoded with ImageIO instead. When the reader itself fails, it says why on standard error, the server logs one `reader:` line, and the page is told the reader is not working (a 503) instead of being told the screen was wrong.

The reader has no built-in list of tags, and it can name only tags it is given. The server passes them as `SMASH_TAGS`: players already on the board, plus `LAUNCH_ROSTER`, plus `KNOWN_TAGS`.

- `KNOWN_TAGS` is only ever handed to the reader. It adds no players and does not start launch placement, so it is the way to make scanning work on an empty board without a launch round.
- A newcomer who is in none of those lists has their first game typed in. After that they are on the board and scans name them.
- If the server starts with scanning on and no tags at all, it says so in its log: `reader has no known tags: set LAUNCH_ROSTER or KNOWN_TAGS`.

A single frame is not trusted. The page works like this, with settings taken from a live test on a phone:

- It asks the camera for its sharpest picture, sends only what the preview shows (the 16:9 box), scaled to 1920 wide. Held upright, most of a phone's frame is wall around the TV.
- It locks a result when the same complete result (winner, loser, stocks, "Out at" time) has been read 3 times and is at least 3 times as common as any other complete result. A frame that misses a field resets nothing.
- There is a Stop button and a 45-second limit. After either, the page offers the best partial read: per field, the most common value, only if seen at least twice and at least twice as often as the runner-up.
- The clock starts when the person starts scanning, which is often before the stats are up.

Rules built in from real screens:

- Stocks left = 3 minus the winner's falls minus the winner's self-destructs, never from KOs.
- Match length is the loser's "Out at" time.
- The victory screen is refused with a message telling the player what to do.
- A game against a CPU is refused: CPU games aren't ranked.
- The reader never guesses: anything it did not see comes back empty for the person to fill in.

## Scan log

For tuning the reader, the server appends plain text lines to `data/logs/scans-YYYY-MM.jsonl`. It never holds an image.

- One line per frame read: time, the scan id and frame number from the page, frame size, reader seconds, the reader's JSON (with the recognised text and its positions) and the fields sent back.
- One line per submitted game: what the scan read, what was submitted, and which fields the person changed.

The log holds player tags, so it stays on the mini and is never published. A busy scan writes about 60 lines. Set `SCAN_LOG=0` to turn it off. Old months are not deleted automatically.

## Limits

| Endpoint | Per caller | Overall |
| --- | --- | --- |
| `/read` | 120 a minute | 300 a minute |
| `/games`, `/resolve` | 20 per 10 minutes | 100 per 10 minutes |
| Wrong passcode | 10 per 10 minutes | 50 per 10 minutes |

## Publishing the boards

`publish_export.py` copies the public export to the static host the page reads. Standard library only.

- It uploads only `state.json`, `recap-week.txt` and `recap-month.txt`, and only when they changed.
- It deletes anything else under its prefix on the host, so the folder of a rotated key disappears.
- It never reads `export/private/` or the scan log, and never prints the key or a credential.
- It refuses links in the source and leaves the host alone if the source is empty.

**Why not GitHub Pages:** the site repository is public, so a folder named by `EXPORT_KEY` would be listed for anyone browsing it. The boards go to object storage with listing off instead: Cloudflare R2, on a subdomain of the site's domain.

**Where it runs:** in a different macOS account from the server. The server makes `export/public/` readable by other accounts and keeps the database, the private export, the scan log and the backups to itself. The folders above `DATA_DIR` must let the publishing account pass through.

Settings, from the environment only, never a file:

| Name | Meaning |
| --- | --- |
| `DEST` | `s3` for R2 (or any S3-compatible bucket), or `dir:/path` for a local folder |
| `S3_ENDPOINT`, `S3_BUCKET` | Where the bucket is. For R2 the endpoint is `https://<account id>.r2.cloudflarestorage.com` |
| `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | A token limited to that one bucket |
| `S3_REGION` | Default `auto`, which is right for R2 |
| `PUBLISH_SOURCE` | The `export/public` folder |
| `PUBLISH_PREFIX` | Folder on the host, default `smash` |
| `PUBLISH_STATE` | This job's own folder for `publish_state.json` and `publish.log` |
| `PUBLISH_MAX_AGE` | Seconds a browser may reuse a board file, default 10 |

```bash
python3 publish_export.py --selftest
```

```bash
python3 publish_export.py --check
```

```bash
python3 publish_export.py --once
```

```bash
python3 publish_export.py --watch 5
```

`--selftest` checks the request signing and needs no settings. `--check` shows what would be published. `--watch` reconciles the host once at start, then uploads changes; if the host is unreachable it keeps the last good boards up and retries.

The host is set up and a real publish has passed end to end:

- The boards are served at `https://boards.abdoulndiongue.com/smash/{key}/state.json`, which is `data-state` on the `<body>` tag of `site/index.html`.
- The bucket does not list folders, and a wrong key gets a 404.
- CORS allows `GET` and `HEAD` from the page's own address only.
- Files are served with a 10-second cache.
- The publish job uses `DEST=s3`, `S3_REGION=auto` and `PUBLISH_PREFIX=smash`. The bucket name, endpoint and token are set on the mini and are not written in this repository.

**Scripts reading the public address must send their own `User-Agent`.** Cloudflare refuses Python's default one on the boards subdomain with a 403 ("error code: 1010"). Browsers are not affected, and neither is the publish job, which only talks to the R2 endpoint. Nothing in this repository fetches the public address; anything added later (a health check, a test) must set a `User-Agent`.

## Settings

Copy `.env.example` to `.env`. Each setting is explained there.

## Data

Everything is under `DATA_DIR` (default `server/data/`, ignored by git):

| Path | What it is |
| --- | --- |
| `smash.db` | The database: players, games, proposals. |
| `export/public/<EXPORT_KEY>/` | `state.json` and the weekly and monthly recap text. Publish `export/public/` as it is. |
| `export/private/log.json` | The whole log as plain JSON. For backup only; never publish it. |
| `logs/` | The scan log, one file per month. Text only. Never publish it. |
| `backups/` | One database copy per day, the last 30 kept. |

## Tests

```bash
cd server && python3 -m unittest
```

This includes the publish checks in `test_publish.py`, which use a stand-in storage server on this machine and touch nothing real.
