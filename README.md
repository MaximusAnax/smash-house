# Smash House

A leaderboard for 1v1 Super Smash Bros. Ultimate games in our house. You scan the results screen with your phone, the game is logged, and everyone's rating, league and rank update.

With the optional OBS and YouTube setup, players can create one challenge at a
time from Players. Challenges can get their own livestream, or join an ongoing
manual house stream without interrupting it. The capture-card results screen is
read automatically at the end; recovery controls are available to anyone with
the house code. Manual sessions warn after ten hours to help protect replays. Setup is covered
in [tools/README.md](tools/README.md).

Challenge banners appear across the website, with optional device push alerts
for new and live challenges. House stream includes desktop YouTube chat and a
YouTube chat link for phones. Push needs a one-time signing-key setup on the
mini and opt-in on each device; see the same setup guide.

The board is at [smash.abaziz.org](https://smash.abaziz.org/). It only shows anything if you have the invite link.

## How it fits together

| Part | Where | What it does |
| --- | --- | --- |
| The page | `site/` | Three plain files, no build step. Published to smash.abaziz.org by GitHub Pages whenever `main` changes. |
| The server | `server/` | Python, standard library only. Stores every game, works out ratings and leagues, reads results screens, and writes the boards as a file. Runs on one computer and is installed by hand. |
| The boards | not in this repository | The file the server writes, copied to storage at an address that contains a long random key. The page reads it from there. |

Ratings are never stored. They are worked out again from the full list of games every time, so a rule change or a corrected game updates everything.

The rules, the leagues and every setting are written up in [`server/README.md`](server/README.md).

## Working on it

[`CONTRIBUTING.md`](CONTRIBUTING.md) covers running it on your own computer with made-up data, running the tests, sending a change, and what must stay out of the repository.

## Licence

MIT. See [`LICENSE`](LICENSE).

## Where we left off

Dec 11, 2026.

- **The mini runs `b7c4f34`**, installed Dec 11. It reports challenges and manual house streams as available.
- **Go live is back, as a continuous house stream** (pull request 13). House stream → Go live starts one YouTube broadcast that runs until someone presses End stream. A challenge created while it is live joins the same broadcast, is scored, and leaves the stream running. With no house stream, a challenge still gets its own broadcast, as before.
- **Also merged since Dec 8:** challenge banners, push alerts and YouTube chat (pull request 8), a local signer for push (9), an audio check in `tools/obs_check.py` (10), and refusing an OBS that has a YouTube account connected (11).
- **Standalone challenges keep working.** One was live during the Dec 11 install. It survived the restart, ended by itself and logged its game with the replay.
- **Still unproven:**
  - No house stream has been run on the mini yet. The first one, with a challenge inside it, is the real test: notifications, the result read, YouTube staying live, and whether the replay start and end line up. Replay positions come from OBS's clock, not YouTube's, so expect them to be approximate.
  - The service-worker tests have not been run on the mini (no `node` there).
  - The fixed `youtube_setup.py` has not been run end to end. Its first run is the next sign-in.
  - The gameplay test still rests on few real matches.
- **Coming up:** the Google project is in Testing, so the YouTube sign-in expires about seven days after Dec 8, around Dec 15. Then run `youtube_setup.py` again and turn challenges back on with the new credentials. Publishing the Google app would end that cycle.
- **Worth knowing:**
  - A house stream has no time limit. The page warns at ten hours; YouTube may not keep the replay of a stream longer than twelve.
  - Anyone with the house code can end a house stream, and finish or cancel any challenge.
  - A challenge only scores when the two challenged players are the ones playing, under their board tags. Anyone else's stats screen is ignored, by design.
  - The page shows Go live only when the server reports `manual_streams`, and only while no challenge is active.
  - Installing a new server version restarts it. A live challenge has survived that twice, but do not count on it.
  - How the server, the challenge secrets and the board publisher are installed on the mini is written up on the mini, not in this repository.
