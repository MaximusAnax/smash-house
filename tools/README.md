# OBS connection check

Run this helper on the Mac mini where OBS is open. Enable its WebSocket server
under Tools → WebSocket Server Settings and leave authentication enabled.

From the repository folder, with Python 3.9 or newer installed, run:

```sh
python3 -m venv /tmp/smash-obs-check
/tmp/smash-obs-check/bin/python -m pip install -r tools/requirements-obs.txt
/tmp/smash-obs-check/bin/python tools/obs_check.py
```

Enter the WebSocket password at the hidden prompt. The helper connects to
127.0.0.1 on port 4455, then prints the OBS version, WebSocket version, and
whether streaming and recording are active. Use `--port NUMBER` for another port.
The connection times out after five seconds if OBS is unavailable.

The helper sends only status requests. Its output can be shared for setup
checks. Keep the password and YouTube stream key on the Mac mini.

For the YouTube archive workflow, turn off Automatically record when streaming
in OBS settings. An idle check should report both streaming and recording as false.
The optional dependency above is used by this helper. The board server uses
Python's standard library.

## Enable the website controls

For a lasting installation, create the optional environment outside the repo:

```sh
python3 -m venv ~/.local/share/smash-house/obs-venv
~/.local/share/smash-house/obs-venv/bin/python -m pip install -r tools/requirements-obs.txt
~/.local/share/smash-house/obs-venv/bin/python tools/obs_check.py
```

In the board server's environment or its ignored `server/.env`, set
`OBS_PYTHON` to the full path printed by
`echo ~/.local/share/smash-house/obs-venv/bin/python`, `OBS_PORT=4455`, and
`OBS_WEBSOCKET_PASSWORD` to the local password. Restart the existing board
server using its usual launch method. The frontend and server changes both
need installation before the controls appear.

Create a fresh unlisted YouTube encoder event with auto-start and auto-stop
enabled, and select that destination in OBS. An event that has already ended
needs to be replaced with a new one.

Open House stream → Manage broadcast in the site. Enter both tags and the new
event link. Prepare broadcast, then Go live, starts the OBS feed. Watch the
player to confirm YouTube is live. Finish match stops the feed. YouTube's
auto-stop can take about a minute. Log this result then opens the normal result
form with the player tags and video link filled in.

`obs_output.py` is called by the server for streaming status and start/stop.
The WebSocket address stays local to the mini. The public website sends its
requests through the board server with the existing house passcode.
