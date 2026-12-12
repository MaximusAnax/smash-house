# OBS and YouTube setup

## Challenge alerts and chat

The page shows a Watch banner across all sections while a challenge is starting
or live. Open pages refresh its status about every ten seconds while visible;
the normal board publishing delay still applies. No permission is needed for
this in-app banner. Offline copies are labeled as the last known match.

House stream embeds the current event's YouTube live chat on desktop. YouTube
does not support chat embeds on mobile web, so phones show an Open YouTube chat
link for that same match. Enable live chat in the channel's broadcast defaults
if it was disabled. Replays keep the video player, without a live chat iframe.
See [YouTube's chat embed requirements](https://support.google.com/youtube/answer/2524549?hl=en).

Push alerts also work when the site is closed, after each device opts in. They
need one additional setup on the mini, as the macOS account running the board.
The push helper needs Python 3.10 or newer (the board itself still supports 3.9).
Check the helper environment's version first; if older, create a separate venv
with a newer Python, install the push requirements there, run setup with that
interpreter, and set `PUSH_PYTHON` to its absolute `bin/python` path.

```sh
cd "INSERT_REPO_FOLDER_PATH"
~/.local/share/smash-house/obs-venv/bin/python --version
~/.local/share/smash-house/obs-venv/bin/python -m pip install -r tools/requirements-push.txt
~/.local/share/smash-house/obs-venv/bin/python tools/push_setup.py \
  --subject "mailto:INSERT_CONTACT_EMAIL"
```

The contact email is the VAPID contact for push services; it need not be the
Google/YouTube account. No new Google Cloud API, paid notification service, or
Apple Developer membership is required. The helper creates/reuses a private
signing key outside the repository with owner-only permissions and prints:

```dotenv
PUSH_PRIVATE_KEY_FILE=INSERT_PRINTED_PATH
PUSH_PUBLIC_KEY=INSERT_PRINTED_PUBLIC_KEY
PUSH_SUBJECT=mailto:INSERT_CONTACT_EMAIL
```

Add these three values to the existing `server/.env` or service environment,
preserving all OBS/YouTube/reader settings. `OBS_PYTHON` is reused for push; set
`PUSH_PYTHON` only if using a separate helper environment. Restart the existing
board service and let its public export publish. Deploy the frontend too.

### Keeping the signing key out of the board's account

Where the account running the board must not hold secrets, run
`tools/push_signer.py` as a different local account instead of saving a key
file. It takes the key (the PEM, or one line of base64 PKCS8 DER, for example
out of a password manager) on standard input with `--key-stdin`, or from
`PUSH_PRIVATE_KEY` in its environment, with `PUSH_SUBJECT`, keeps it in memory only, and listens on `127.0.0.1` (port 8643,
or `PUSH_SIGNER_PORT`). It needs only the `cryptography` package. On the board,
set `PUSH_PUBLIC_KEY` to what `GET /public-key` answers and
`PUSH_SIGNER_URL=http://127.0.0.1:8643`, and leave `PUSH_PRIVATE_KEY_FILE` and
`PUSH_SUBJECT` empty. For each alert the push helper asks the signer for a
one-hour signed header for that push service; the signer signs only for the
Apple, Google, Mozilla and Windows push services. Alerts are not sent while the
signer is down; pending ones retry and expire as usual.

Each housemate opens the bell button → Challenge alerts → Enable push alerts
and approves the browser/device permission. The house code is required to
register a device. On iPhone/iPad, add the board through its existing Add to
Home Screen flow, open that icon, then enable alerts there (iOS/iPadOS 16.4+).
The manifest omits `start_url`, preserving the invite-bearing document URL at
installation; the existing invite recovery screen still works if storage is
lost. Test installation and push on the actual phone before rollout.

Two event types are sent: challenge created and YouTube confirmed live. A live
alert replaces the starting alert for the same challenge on supporting devices.
Tap an alert to open House stream. Turn alerts off from the same bell screen;
the browser subscription is disabled even if the mini is offline. If server
cleanup could not run, an expired-subscription response removes the old record.

Subscriptions and their keys remain in the private SQLite database. Only the
public VAPID key and availability are exported to the page. Delivery uses a
separate worker, so push network failures do not hold the OBS/result lock.
Pending alerts expire after three minutes; finished/cancelled matches and
superseded starting alerts are skipped. Temporary failures retry up to three
times. Delivery is best effort, and an uncertain network response can result in
the same tagged alert being sent again. Browser/OS settings, Focus modes, and
connectivity affect when it appears. Do not rotate the VAPID key casually:
existing devices must disable/re-enable alerts after a key change.

Test with two opted-in devices: start a challenge on one; check the other's
starting and live alerts, tap to open the match, then disable alerts and confirm
the next challenge does not notify that device. No real house pushes are sent
by the automated tests.

Developer checks: run `python3 -m unittest discover -s server`,
`node --test tools/test_service_worker.cjs`, and the optional crypto checks with
the push environment's Python using `-m unittest discover -s server -p test_push_helpers.py`.
The crypto checks intercept HTTP and verify encryption, key reuse, private-file
permissions, and expired-device handling without sending any notifications.

References: [Apple Web Push](https://developer.apple.com/documentation/usernotifications/sending-web-push-notifications-in-web-apps-and-browsers),
[manifest launch URL fallback](https://developer.mozilla.org/en-US/docs/Web/Progressive_web_apps/Manifest/Reference/start_url),
[pywebpush](https://github.com/web-push-libs/pywebpush).

Run the setup on the Mac mini that runs OBS and the board server. Use Python 3.9
or newer. From the repository folder, create the optional helper environment:

```sh
python3 -m venv ~/.local/share/smash-house/obs-venv
~/.local/share/smash-house/obs-venv/bin/python -m pip install -r tools/requirements-obs.txt
```

## Check OBS

In OBS, enable Tools → WebSocket Server Settings, leave authentication enabled,
and use port 4455. Under General, turn off Automatically record when streaming.
Set up the capture-card video and game audio in a scene. A challenge will switch
OBS's streaming destination to the house's YouTube encoder stream.

```sh
~/.local/share/smash-house/obs-venv/bin/python tools/obs_check.py
```

Enter the WebSocket password at the hidden prompt. The helper prints the OBS
version, WebSocket version, and output status. Keep the password on the mini.

### Game audio

Run the check with the Switch on and the game making sound. It listens for three
seconds and prints each audio input's peak level, measured after the input's
volume fader, which is what reaches the stream. It fails, and says what to look
at, when the game's input is silent, muted or turned all the way down.

Only the game's input counts. If OBS has one audio input, that is the one. If it
has more, such as a microphone as well, name the capture card's audio source so
that sound on another input cannot hide a silent game:

```sh
~/.local/share/smash-house/obs-venv/bin/python tools/obs_check.py --source "INSERT_AUDIO_SOURCE_NAME_FROM_OBS"
```

Without `--source` and with more than one input, the check fails and lists the
input names to choose from.

The usual cause of a silent stream on a Mac is that OBS was never allowed to use
the microphone. macOS treats the capture card's audio as a microphone. Without
the permission it gives OBS silence: the source is listed, nothing is muted, the
stream has an audio track, and there is no error. The only sign is the first
line of the OBS log (Help → Log Files), `Permission for audio device access
denied`.

1. Open System Settings → Privacy & Security → Microphone and turn OBS on.
2. Quit OBS and open it again. The permission is read once, at launch.
3. Run the check again.

In the scene, game audio needs one Audio Input Capture source set to the capture
card's audio device, such as `USB2.0 Audio`. Leave its Audio Monitoring on
Monitor Off unless people listen through the mini. Do not add macOS Audio
Capture: it records the mini's own sound, not the game, and doubles the game
audio when monitoring is on.

## Authorize YouTube once

1. Enable livestreaming on the house YouTube channel. Confirm that an unlisted
   test can be played inside the website's embedded player.
2. In Google Cloud Console, create a project and enable YouTube Data API v3.
3. Configure Google Auth Platform's consent settings. For a personal channel,
   choose an external audience and add the channel's Google account as a test
   user while the app is in Testing.
4. Create an OAuth client of type Desktop app and download its client JSON.
   Keep the downloaded file outside this public repository.
5. Run the following as the macOS account that runs the board server. Replace
   the client-file placeholder with the downloaded file's actual path:

```sh
~/.local/share/smash-house/obs-venv/bin/python tools/youtube_setup.py \
  --client-secrets "INSERT_DOWNLOADED_CLIENT_JSON_PATH"
```

Sign into the intended YouTube channel in the browser and approve access. The
script stores its refresh credentials with owner-only permissions under
`~/Library/Application Support/SmashHouse/youtube.json`. It creates or reuses a
reusable encoder stream named Smash House, then prints the credentials path
and stream ID to use below. Keep this credentials file outside Git.

For an external app left in Testing, Google can expire refresh tokens after
seven days. Re-run authorization when needed, or configure the app's publishing
status for ongoing use according to Google's OAuth guidance.

## Configure the board server

Add the following to the server's local environment or ignored `server/.env`.
Use the full Python and reader paths on this mini. Keep all existing board
settings, including its data directory and publishing setup.

```text
OBS_PYTHON=INSERT_FULL_PATH_TO_OBS_VENV/bin/python
OBS_PORT=4455
OBS_WEBSOCKET_PASSWORD=INSERT_LOCAL_OBS_PASSWORD
OBS_CAPTURE_SOURCE=INSERT_CAPTURE_SOURCE_NAME_FROM_OBS
YOUTUBE_CREDENTIALS_FILE=INSERT_PATH_PRINTED_BY_YOUTUBE_SETUP
YOUTUBE_STREAM_ID=INSERT_STREAM_ID_PRINTED_BY_YOUTUBE_SETUP
READER=command
READER_CMD=INSERT_FULL_PATH_TO/server/reader_ocr/smash_reader
```

`OBS_CAPTURE_SOURCE` can be empty to use the current program scene. A direct
capture-card source is useful when scene overlays could cover the stats.
Build the existing OCR helper once on the mini if it has not been built:

```sh
cd server/reader_ocr
swiftc -O ocr.swift -o ocr
```

Restart the existing board server using its usual launch method. Install the
frontend changes too. Challenge creation becomes available once OBS, YouTube,
and the reader are configured.

## Hands-off streaming

A challenge should need nobody at the mini: the board tells OBS where to stream
and starts it. Three things in OBS make that true.

- **No account connected in OBS.** Under Settings → Stream, the service must not
  show a connected YouTube account. If it does, choose Disconnect Account. With
  an account connected, OBS answers every start request by asking someone to
  pick a broadcast under Manage Broadcast, and streams nothing until they do.
  The board has its own YouTube sign-in from `youtube_setup.py` and gives OBS
  the stream address itself, so OBS needs none. The board refuses to start a
  challenge while an account is connected and says so on the page.
- **OBS is open.** Add OBS to System Settings → General → Login Items for the
  account that runs it, so it is back after a restart.
- **The Smash House profile and the capture scene are selected** when OBS
  opens. OBS reopens with whatever was selected when it was last quit.

The board waits up to ten seconds for OBS to report that it is streaming. If it
never does, the page says OBS did not start instead of waiting on YouTube.

## Test one match

Open Players → Challenge, choose an opponent, and create the challenge. The
page opens House stream, titled with the two players. Wait for Live before
starting the fight. OBS streams only for this active challenge.

When the match ends, press A to show both players' stats panels and leave them
visible for a few seconds. The worker recognizes gameplay first, then requires
two matching reads of the stats. It stops OBS, finishes the YouTube event, and
submits complete results to the existing leaderboard. View result opens the
saved result and YouTube replay. YouTube may need processing time before replay
playback is ready.

An incomplete read ends the stream and offers Review result. Finish manually,
Retry connection, and Cancel challenge provide recovery controls. A failed
YouTube create request is looked up using its challenge marker, so a retry
cannot blindly create another event. Each standalone challenge uses its own
YouTube video; challenges inside a house stream share its video. Neither videos nor screenshot files are saved on the mini.

The one-time OBS check sends status requests. The board calls `obs_output.py`
for local output control and screenshots and `youtube_live.py` for authenticated
YouTube operations. Images are passed to the existing reader in memory. The
board's Python runtime uses the standard library; optional packages are installed
in the helper environment.

Reference behavior is documented in [YouTube's broadcast lifecycle](https://developers.google.com/youtube/data/live/life-of-a-broadcast),
[Google's desktop OAuth guide](https://developers.google.com/identity/protocols/oauth2/native-app),
and [Google's refresh-token expiration guidance](https://developers.google.com/identity/protocols/oauth2#expiration).

## Manual house streams

House stream → **Go live** starts a new unlisted YouTube broadcast without choosing
players. The house code is required. **End stream** stops OBS and finishes the
YouTube broadcast; its replay remains on YouTube. Manual streams do not scan
results or log games. Once YouTube confirms the stream is live, subscribed devices
receive “House stream is live” and the site shows a watch banner. No notification
is sent while a manual stream is still starting.

Creating a challenge during a **live** manual stream attaches the challenge to the
same OBS/YouTube broadcast. There is no stop/start, rebind, or new YouTube event.
The site heading becomes the players' names and normal created/live push alerts
are queued. YouTube's broadcast title stays House stream. Only one challenge can
run at a time. Wait for a starting stream to become live before challenging.

During an attached challenge, End stream is hidden and the server rejects stop
requests, including stale requests carrying the house session's ID. Anyone with
the house code can use the recovery controls, even if neither player is around:

- **Finish challenge** keeps the house stream live and offers Review result.
- **Cancel challenge** abandons the challenge and keeps the house stream live.
- A standalone challenge retains **Finish manually**, which ends that match's
  broadcast, preserves its replay, and offers Review result if OCR fails.

Cancellation does not contact OBS. Missing OBS replay timing cannot prevent
scoring or manual review; the replay range may be unavailable in that case.
A result needing review still blocks a new challenge until reviewed or cancelled.

The page warns once a manual session reaches ten hours, including while a
challenge is running. End the stream between challenges before twelve hours:
[YouTube may not archive streams exceeding twelve hours](https://support.google.com/youtube/answer/6247592).
There is no automatic time or idle cutoff; a warning never interrupts a challenge.

After scoring, the main player returns to House stream and Results / Replay tabs
appear below it. Challenges save approximate start/end positions from the OBS
output clock (including five seconds before the challenge starts). They play a
bounded section of the same YouTube video; this is not an extracted video. Live
DVR, ingest delay, reconnects, and archive processing can affect availability or
timing. A channel owner can use YouTube Studio → Create highlight with these
positions to create a separate video while the stream continues. YouTube's
public Data API does not expose that Studio operation, so this PR does not
promise automatic standalone highlight videos or record locally.

The live Mac mini runs an **installed copy**, not the Git checkout. After merging,
update its checkout and run the mini's existing installer, following the local
installation notes on that machine; pulling and restarting alone does not update
the installed server. Schedule the merge when the installer can follow promptly.
Do this between streams, since installation restarts the server.

Startup migrates challenge metadata/indexes transactionally and preserves results.
The installed server exports `config.manual_streams` only when manual streaming
is configured. The new site hides Go live when that capability is absent, so it
can coexist with an older server while installation and export publishing catch
up. After installing, check that the published config enables manual streams
and the button appears. No new credentials or OBS settings are needed.
