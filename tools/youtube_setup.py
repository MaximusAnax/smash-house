"""Authorize the house YouTube channel and prepare its reusable encoder stream."""

import argparse
import json
import os
from pathlib import Path
import tempfile

from google_auth_oauthlib.flow import InstalledAppFlow


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client-secrets", required=True, type=Path)
    parser.add_argument("--output", type=Path,
                        default=Path.home() / "Library/Application Support/SmashHouse/youtube.json")
    args = parser.parse_args()
    flow = InstalledAppFlow.from_client_secrets_file(
        str(args.client_secrets), scopes=["https://www.googleapis.com/auth/youtube.force-ssl"])
    credentials = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    if not credentials.refresh_token:
        raise SystemExit("YouTube did not grant offline access. Run setup again and approve it.")
    args.output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=args.output.parent, delete=False) as handle:
        os.chmod(handle.name, 0o600)
        handle.write(credentials.to_json())
    os.replace(handle.name, args.output)
    os.environ["YOUTUBE_CREDENTIALS_FILE"] = str(args.output.resolve())
    from youtube_live import YouTube
    api = YouTube()
    existing = api.request("GET", "liveStreams", {"part": "id,snippet,contentDetails", "mine": "true", "maxResults": 50})
    stream = next((item for item in existing.get("items", [])
                   if item["snippet"]["title"] == "Smash House"
                   and item.get("contentDetails", {}).get("isReusable")), None)
    if stream is None:
        stream = api.request("POST", "liveStreams", {"part": "snippet,cdn,contentDetails"}, {
            "snippet": {"title": "Smash House"},
            "cdn": {"frameRate": "variable", "resolution": "variable", "ingestionType": "rtmp"},
            "contentDetails": {"isReusable": True},
        })
    print("Add these settings to the board server's local environment:")
    print("YOUTUBE_CREDENTIALS_FILE=" + str(args.output.resolve()))
    print("YOUTUBE_STREAM_ID=" + stream["id"])


if __name__ == "__main__":
    main()
