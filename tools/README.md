# OBS and YouTube setup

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
cannot blindly create another event. Each completed challenge uses its own
YouTube video. Neither videos nor screenshot files are saved on the mini.

The one-time OBS check sends status requests. The board calls `obs_output.py`
for local output control and screenshots and `youtube_live.py` for authenticated
YouTube operations. Images are passed to the existing reader in memory. The
board's Python runtime uses the standard library; optional packages are installed
in the helper environment.

Reference behavior is documented in [YouTube's broadcast lifecycle](https://developers.google.com/youtube/data/live/life-of-a-broadcast),
[Google's desktop OAuth guide](https://developers.google.com/identity/protocols/oauth2/native-app),
and [Google's refresh-token expiration guidance](https://developers.google.com/identity/protocols/oauth2#expiration).
