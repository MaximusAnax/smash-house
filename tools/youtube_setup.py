"""Authorize the house YouTube channel and prepare its reusable encoder stream."""

import argparse
import json
import os
from pathlib import Path
import tempfile


def find_stream(api):
    """Return the channel's reusable stream named Smash House, or None.

    Titles are listed without contentDetails: on a channel with many streams YouTube
    answers a full page of contentDetails with a 500. Every page is read, and only
    the streams with the right title are looked up in detail.
    """
    page = ""
    while True:
        params = {"part": "id,snippet", "mine": "true", "maxResults": 50}
        if page:
            params["pageToken"] = page
        data = api.request("GET", "liveStreams", params)
        for item in data.get("items", []):
            if item.get("snippet", {}).get("title") != "Smash House":
                continue
            detail = api.request("GET", "liveStreams", {"part": "id,contentDetails", "id": item["id"]})
            for stream in detail.get("items", []):
                if stream.get("contentDetails", {}).get("isReusable"):
                    return stream
        page = data.get("nextPageToken")
        if not page:
            return None


def main():
    from google_auth_oauthlib.flow import InstalledAppFlow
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
    stream = find_stream(api)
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
