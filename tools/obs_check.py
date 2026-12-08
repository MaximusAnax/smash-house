"""Check local OBS WebSocket access and report the current output status."""

import argparse
import getpass
import json
import logging
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=4455)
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
        with obs.ReqClient(host="127.0.0.1", port=args.port, password=password, timeout=5) as client:
            version = client.get_version()
            stream = client.get_stream_status()
            recording = client.get_record_status()
            print(json.dumps({
                "connected": True,
                "obs_version": version.obs_version,
                "websocket_version": version.obs_web_socket_version,
                "streaming": stream.output_active,
                "recording": recording.output_active,
            }, indent=2))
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
