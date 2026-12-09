"""Check local OBS WebSocket access, the output status, and whether game audio arrives."""

import argparse
import getpass
import json
import logging
import math
import sys
import time

# Below this peak an input counts as silent. A capture card with the game running
# sits far above it; an input macOS has blocked delivers exact digital silence.
SILENT_BELOW_DB = -60.0

NO_AUDIO = (
    "No sound is reaching OBS. With the game on and making sound, check in order:\n"
    "1. System Settings > Privacy & Security > Microphone: allow OBS, then quit and reopen OBS.\n"
    "   Without it macOS hands OBS silence from the capture card, and OBS shows no error.\n"
    "   The OBS log (Help > Log Files) then starts with 'Permission for audio device access denied'.\n"
    "2. The scene has an Audio Input Capture source set to the capture card's audio device.\n"
    "3. That source is not muted in the Audio Mixer, and the Switch is sending sound over HDMI."
)


def listen(obs, seconds, **connection):
    """Return each audio input's highest peak over a short listen, as a 0 to 1 multiplier."""
    peaks = {}

    def on_input_volume_meters(data):
        for item in data.inputs:
            channels = item.get("inputLevelsMul") or []
            peak = max((max(channel) for channel in channels if channel), default=0.0)
            peaks[item["inputName"]] = max(peaks.get(item["inputName"], 0.0), peak)

    events = obs.EventClient(subs=obs.Subs.INPUTVOLUMEMETERS, **connection)
    try:
        events.callback.register(on_input_volume_meters)
        time.sleep(seconds)
    finally:
        events.disconnect()
    return peaks


def audio_report(peaks, muted):
    """Turn peaks and mute states into printable rows, and say whether anything is audible."""
    rows, heard = [], False
    for name in sorted(peaks):
        level = round(20 * math.log10(peaks[name]), 1) if peaks[name] > 0 else None
        silent = level is None or level < SILENT_BELOW_DB
        rows.append({"input": name, "muted": bool(muted.get(name)), "peak_db": level, "silent": silent})
        heard = heard or not (silent or muted.get(name))
    return rows, heard


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=4455)
    parser.add_argument("--listen", type=float, default=3.0, metavar="SECONDS",
                        help="how long to measure audio levels; 0 skips the audio check")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("The port must be between 1 and 65535.")

    try:
        import obsws_python as obs
    except ImportError:
        print("Install the OBS helper dependencies with pip -r tools/requirements-obs.txt.", file=sys.stderr)
        return 1

    # The SDK can include connection details in its logs. Print only selected fields.
    logging.getLogger("obsws_python").disabled = True
    logging.getLogger("obsws_python").addHandler(logging.NullHandler())
    logging.getLogger("obsws_python").propagate = False
    password = getpass.getpass("OBS WebSocket password: ")
    try:
        connection = dict(host="127.0.0.1", port=args.port, password=password, timeout=5)
        with obs.ReqClient(**connection) as client:
            version = client.get_version()
            stream = client.get_stream_status()
            recording = client.get_record_status()
            report = {
                "connected": True,
                "obs_version": version.obs_version,
                "websocket_version": version.obs_web_socket_version,
                "streaming": stream.output_active,
                "recording": recording.output_active,
            }
            heard = True
            if args.listen > 0:
                peaks = listen(obs, args.listen, **connection)
                muted = {name: client.get_input_mute(name).input_muted for name in peaks}
                report["audio"], heard = audio_report(peaks, muted)
                report["audio_heard"] = heard
            print(json.dumps(report, indent=2))
            if not heard:
                print(NO_AUDIO, file=sys.stderr)
                return 1
    except Exception:
        print(
            "Could not check OBS. Confirm OBS is open, WebSocket server is enabled, "
            "the port matches, and the password is correct.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
