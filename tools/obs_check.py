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
    "No game sound is reaching the stream. With the game on and making sound, check in order:\n"
    "1. System Settings > Privacy & Security > Microphone: allow OBS, then quit and reopen OBS.\n"
    "   Without it macOS hands OBS silence from the capture card, and OBS shows no error.\n"
    "   The OBS log (Help > Log Files) then starts with 'Permission for audio device access denied'.\n"
    "2. The scene has an Audio Input Capture source set to the capture card's audio device.\n"
    "3. That source is not muted and its volume is up in the Audio Mixer, and the Switch is\n"
    "   sending sound over HDMI."
)
WHICH_SOURCE = (
    "OBS has more than one audio input, and sound on another input (a microphone, say) must not\n"
    "be taken for the game. Run the check again naming the capture card's audio source:\n"
    "  --source \"NAME\"\n"
    "Audio inputs found: {names}"
)
NO_SUCH_SOURCE = "OBS has no audio input named {source!r}. Audio inputs found: {names}"


def listen(obs, seconds, **connection):
    """Return each audio input's highest peak over a short listen, as a 0 to 1 multiplier.

    OBS sends three numbers per channel: the magnitude and the peak after the input's volume
    fader, then the peak before it. The middle one is what reaches the stream, so that is the
    one measured. An input with its volume at zero has a raw peak and still sends silence.
    """
    peaks = {}

    def on_input_volume_meters(data):
        for item in data.inputs:
            channels = item.get("inputLevelsMul") or []
            peak = max((channel[1] for channel in channels if len(channel) > 1), default=0.0)
            peaks[item["inputName"]] = max(peaks.get(item["inputName"], 0.0), peak)

    events = obs.EventClient(subs=obs.Subs.INPUTVOLUMEMETERS, **connection)
    try:
        events.callback.register(on_input_volume_meters)
        time.sleep(seconds)
    finally:
        events.disconnect()
    return peaks


def audio_report(peaks, muted):
    """Turn peaks and mute states into printable rows, one per audio input."""
    rows = []
    for name in sorted(peaks):
        level = round(20 * math.log10(peaks[name]), 1) if peaks[name] > 0 else None
        silent = level is None or level < SILENT_BELOW_DB
        rows.append({"input": name, "muted": bool(muted.get(name)), "peak_db": level, "silent": silent})
    return rows


def game_audio(rows, source):
    """Say which input carries the game, whether it is audible, and what to print if it is not.

    Only that one input counts. With no --source it is the only audio input OBS has; with
    several inputs and no --source there is no telling which is the game, so the check fails
    and asks for the name instead of letting a live microphone stand in for a silent game.
    """
    names = ", ".join(row["input"] for row in rows) or "none"
    if source:
        chosen = [row for row in rows if row["input"] == source]
        if not chosen:
            return source, False, NO_SUCH_SOURCE.format(source=source, names=names)
    elif len(rows) > 1:
        return None, False, WHICH_SOURCE.format(names=names)
    else:
        chosen = rows
    if not chosen:
        return None, False, NO_AUDIO
    heard = not (chosen[0]["silent"] or chosen[0]["muted"])
    return chosen[0]["input"], heard, "" if heard else NO_AUDIO


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=4455)
    parser.add_argument("--listen", type=float, default=3.0, metavar="SECONDS",
                        help="how long to measure audio levels; 0 skips the audio check")
    parser.add_argument("--source", metavar="NAME",
                        help="the OBS audio input that carries the game (the capture card's audio); "
                             "needed when OBS has more than one audio input")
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
            heard, problem = True, ""
            if args.listen > 0:
                peaks = listen(obs, args.listen, **connection)
                muted = {name: client.get_input_mute(name).input_muted for name in peaks}
                report["audio"] = audio_report(peaks, muted)
                report["audio_source"], heard, problem = game_audio(report["audio"], args.source)
                report["audio_heard"] = heard
            print(json.dumps(report, indent=2))
            if not heard:
                print(problem, file=sys.stderr)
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
