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
