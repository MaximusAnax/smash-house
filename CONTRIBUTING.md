# Working on the Smash House board

This repository is the whole Smash House board: the page at [smash.abaziz.org](https://smash.abaziz.org/) and the server behind it. It is open to the house.

## What you can change

| Part | Files |
| --- | --- |
| The page (layout, screens, behaviour) | `site/index.html`, `site/assets/smash.js`, `site/assets/smash.css` |
| The rules (points, leagues, placement) | `server/rating.py` and its tests in `server/test_rating.py` |
| The server (logging, disputes, the boards it writes) | `server/server.py` |
| Reading the results screen | `server/reader.py`, `server/reader_ocr/` |

How the pieces fit together is written up in `server/README.md`.

## Run it on your own computer

You need Python 3.9 or later and nothing else. Nothing here needs the invite link, the house passcode or any other secret, and nothing you do locally can touch the real board.

1. Make a test board of made-up players and games, once:

   ```bash
   python3 server/dev_seed.py
   ```

2. Start the board server on that test board, and leave it running:

   ```bash
   DATA_DIR=server/data-dev DEV_SERVE_EXPORT=1 HOUSE_CODE=dev python3 server/server.py
   ```

3. In a second terminal, serve the page:

   ```bash
   python3 -m http.server 8080 --directory site
   ```

4. Open <http://localhost:8080/>. The passcode for logging a game on your test board is `dev`.

On localhost the page talks to your own server and nothing else. To start over, run `python3 server/dev_seed.py --reset`.

Scanning with the camera needs a Mac, because the reader uses macOS text recognition. Setting it up is covered in `server/README.md`. Everything else, including typing a result in, works without it.

## Run the tests

```bash
cd server && python3 -m unittest
```

Run them before you send anything that touches `server/`. If you change a rule, change its test in the same pull request.

## Sending a change

1. Make a branch. Do not commit to `main`; it is protected and will refuse the push.
2. Push the branch and open a pull request. Say what changed and how you checked it. A screenshot helps for anything visible.
3. One of the approvers (listed in `.github/CODEOWNERS`) reviews and merges it. Nobody can approve their own pull request. A merged page change is live a minute or two later.

Changes under `server/` are not live when they merge. The server runs on a computer in my room, and it only picks up new code when I install it, so those can take longer.

A change to the rules (points, league lines, placement) changes everyone's rating. Bring it up in the group chat before writing it.

## Keep out of the repository

The repository is public, so none of these may appear in a commit, a pull request, an issue or a screenshot:

- The invite link or the key inside it.
- The house passcode.
- Anyone's real in-game tag or name. Tests and sample data use made-up tags; `server/dev_seed.py` has a list you can reuse.
- Photos of real results screens.

If one of these gets pushed by mistake, tell me straight away. Deleting it in a later commit does not remove it from the history.
