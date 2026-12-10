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

Dec 8, 2026.

- **Automatic challenges are live on the mini**, running `de7df9a`. A challenge between two players streamed, ended by itself when the stats screen came up, logged the game and attached the YouTube replay. The numbers were checked against the screen.
- **Two fixes came out of the first real setup**, both merged:
  - `tools/youtube_setup.py` crashed after sign-in on a channel with more than 50 encoder streams (pull request 5).
  - The watcher never recognised a fight with no timer, because the damage `%` is usually misread (pull request 6).
- **Still unproven:**
  - The fixed `youtube_setup.py` has not been run end to end. Its first run is the next sign-in.
  - The gameplay test rests on frames from one match on one stage, and one challenge that finished by itself.
- **Coming up:** the Google project is in Testing, so the YouTube sign-in expires about seven days after Dec 8. Then run `youtube_setup.py` again and turn challenges back on with the new credentials. Publishing the Google app would end that cycle.
- **Worth knowing:**
  - A challenge only scores when the two challenged players are the ones playing, under their board tags. Anyone else's stats screen is ignored, by design.
  - Installing a new server version restarts it. A live challenge survived that once, but do not count on it.
  - How the server, the challenge secrets and the board publisher are installed on the mini is written up on the mini, not in this repository.
