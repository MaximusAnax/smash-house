"""Control the OBS streaming output from the board server."""

import argparse
import json
import logging
import os
import sys
import time


def fail(reason, message):
    """Stop with a fixed reason the board can turn into its own wording."""
    print(json.dumps({"reason": reason}))
    print(message, file=sys.stderr)
    return 1


def account(client):
    """Name the streaming account connected inside OBS, or None.

    With an account connected, OBS answers a start request by opening a window that
    asks someone to pick a broadcast, and streams nothing until they do.
    """
    return getattr(client.get_profile_parameter("Auth", "Type"), "parameter_value", None) or None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["status", "configure", "start", "stop", "screenshot"])
    args = parser.parse_args()
    try:
        import obsws_python as obs
    except ImportError:
        print("Install tools/requirements-obs.txt in the OBS Python environment.", file=sys.stderr)
        return 1

    logging.getLogger("obsws_python").addHandler(logging.NullHandler())
    logging.getLogger("obsws_python").propagate = False
    password = os.environ.get("OBS_WEBSOCKET_PASSWORD")
    if not password:
        print("Set OBS_WEBSOCKET_PASSWORD in the server environment.", file=sys.stderr)
        return 1
    try:
        with obs.ReqClient(host="127.0.0.1", port=int(os.environ.get("OBS_PORT", "4455")),
                           password=password, timeout=5) as client:
            status = client.get_stream_status()
            recording = client.get_record_status()
            if args.action == "configure":
                if status.output_active or recording.output_active:
                    print("Stop the existing OBS output before starting a challenge.", file=sys.stderr)
                    return 1
                if account(client):
                    return fail("obs_account", "Disconnect the streaming account in OBS: Settings > Stream.")
                settings = json.load(sys.stdin)
                client.send("SetStreamServiceSettings", {
                    "streamServiceType": "rtmp_custom",
                    "streamServiceSettings": {"server": settings["server"], "key": settings["key"]},
                })
            if args.action == "screenshot":
                source = os.environ.get("OBS_CAPTURE_SOURCE") or client.get_current_program_scene().current_program_scene_name
                image = client.send("GetSourceScreenshot", {
                    "sourceName": source, "imageFormat": "png", "imageWidth": 1920,
                }, raw=True)
                print(json.dumps({"image": image["imageData"], "active": status.output_active}))
                return 0
            if args.action == "start" and recording.output_active:
                print("Stop local recording in OBS before starting the match stream.", file=sys.stderr)
                return 1
            if args.action == "start" and not status.output_active:
                if account(client):
                    return fail("obs_account", "Disconnect the streaming account in OBS: Settings > Stream.")
                client.start_stream()
                # OBS accepts the request even when it then waits on a window, so confirm
                # the output really came up before the board starts waiting on YouTube.
                for _ in range(20):
                    time.sleep(0.5)
                    status = client.get_stream_status()
                    if status.output_active or status.output_reconnecting:
                        break
                else:
                    return fail("obs_not_started", "OBS accepted the start request but did not begin streaming.")
            if args.action == "stop" and status.output_active:
                client.stop_stream()
            status = client.get_stream_status()
            print(json.dumps({"active": status.output_active,
                              "reconnecting": status.output_reconnecting,
                              "duration_ms": getattr(status, "output_duration", None),
                              "recording": recording.output_active}))
    except Exception:
        print("OBS connection failed. Check OBS, port 4455, and its WebSocket password.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
