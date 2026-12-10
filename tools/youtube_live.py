"""YouTube operations for one house challenge. JSON goes through stdin/stdout."""

import argparse
from datetime import datetime, timezone
import json
import os
import sys
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class YouTubeError(Exception):
    def __init__(self, message, rejected=False):
        super().__init__(message)
        self.rejected = rejected


class YouTube:
    def __init__(self):
        from google.auth.transport.requests import Request as AuthRequest
        from google.oauth2.credentials import Credentials
        self.credentials = Credentials.from_authorized_user_file(
            os.environ["YOUTUBE_CREDENTIALS_FILE"])
        self.auth_request = AuthRequest()

    def request(self, method, resource, params, body=None):
        url = "https://www.googleapis.com/youtube/v3/" + resource + "?" + urlencode(params)
        headers = {"Content-Type": "application/json"}
        self.credentials.before_request(self.auth_request, method, url, headers)
        request = Request(url, data=json.dumps(body).encode() if body is not None else None,
                          headers=headers, method=method)
        try:
            with urlopen(request, timeout=15) as response:
                return json.load(response) if response.status != 204 else {}
        except HTTPError as exc:
            try:
                reason = json.load(exc).get("error", {}).get("errors", [{}])[0].get("reason", "")
            except (ValueError, IndexError):
                reason = ""
            messages = {
                "liveStreamingNotEnabled": "Enable livestreaming for the connected YouTube channel.",
                "quotaExceeded": "The YouTube API quota has been reached. Try again after it resets.",
                "insufficientLivePermissions": "The YouTube channel needs permission to livestream.",
                "livePermissionBlocked": "YouTube has restricted livestreaming on this channel.",
            }
            raise YouTubeError(
                messages.get(reason, "YouTube could not complete the request. Check the channel setup."),
                rejected=400 <= exc.code < 500 and exc.code != 408)

    def find(self, challenge_id):
        marker = "Smash House challenge " + challenge_id
        page = ""
        while True:
            params = {"part": "snippet,status", "mine": "true", "maxResults": 50}
            if page:
                params["pageToken"] = page
            data = self.request("GET", "liveBroadcasts", params)
            for item in data.get("items", []):
                if item.get("snippet", {}).get("description") == marker:
                    return {"youtube_id": item["id"]}
            page = data.get("nextPageToken")
            if not page:
                return {"youtube_id": None}

    def command(self, action, body):
        if action == "find":
            return self.find(body["id"])
        if action == "create":
            event = self.request("POST", "liveBroadcasts", {"part": "snippet,status,contentDetails"}, {
                "snippet": {"title": ("House stream" if body.get("mode") == "manual" else body["p1"] + " vs. " + body["p2"]),
                            "description": "Smash House challenge " + body["id"],
                            "scheduledStartTime": datetime.now(timezone.utc).isoformat()},
                "status": {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": False},
                "contentDetails": {"enableAutoStart": True, "enableAutoStop": True,
                                   "enableEmbed": True, "enableDvr": True, "recordFromStart": True,
                                   "latencyPreference": "low",
                                   "monitorStream": {"enableMonitorStream": False}},
            })
            return {"youtube_id": event["id"]}
        if action == "stream":
            data = self.request("GET", "liveStreams",
                                {"part": "cdn,contentDetails", "id": os.environ["YOUTUBE_STREAM_ID"]})
            if not data.get("items"):
                raise YouTubeError("The configured YouTube stream was not found on this channel.")
            stream = data["items"][0]
            if not stream.get("contentDetails", {}).get("isReusable"):
                raise YouTubeError("Choose a reusable YouTube stream for house challenges.")
            # The key stays in the local helper/server process and OBS.
            return {"server": "rtmps://a.rtmps.youtube.com/live2",
                    "key": stream["cdn"]["ingestionInfo"]["streamName"]}
        if action == "bind":
            self.request("POST", "liveBroadcasts/bind",
                         {"part": "id", "id": body["youtube_id"], "streamId": os.environ["YOUTUBE_STREAM_ID"]}, {})
            return {"bound": True}
        data = self.request("GET", "liveBroadcasts", {"part": "status", "id": body["youtube_id"]})
        if not data.get("items"):
            if action == "cancel":
                return {"cancelled": True}
            if action == "finish" and body.get("mode") == "manual":
                return {"status": "complete"}
            raise YouTubeError("The challenge's YouTube event could not be found.")
        status = data["items"][0]["status"]["lifeCycleStatus"]
        if action == "status":
            return {"status": status}
        if action == "finish":
            if body.get("mode") == "manual" and status in ("created", "ready"):
                # A manual session ended before ever going live has no replay to save.
                self.request("DELETE", "liveBroadcasts", {"id": body["youtube_id"]})
                return {"status": "complete"}
            if status == "complete":
                return {"status": status}
            if status in ("live", "testing"):
                self.request("POST", "liveBroadcasts/transition",
                             {"part": "status", "id": body["youtube_id"], "broadcastStatus": "complete"}, {})
            # Ready events may still be starting on YouTube. Poll until complete or cancel.
            return {"status": status}
        if action == "cancel":
            if status in ("created", "ready"):
                self.request("DELETE", "liveBroadcasts", {"id": body["youtube_id"]})
            elif status in ("live", "testing"):
                self.request("POST", "liveBroadcasts/transition",
                             {"part": "status", "id": body["youtube_id"], "broadcastStatus": "complete"}, {})
            return {"cancelled": True}
        raise YouTubeError("Unknown YouTube action.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["create", "find", "stream", "bind", "status", "finish", "cancel"])
    args = parser.parse_args()
    try:
        result = YouTube().command(args.action, json.load(sys.stdin))
        print(json.dumps(result))
    except YouTubeError as exc:
        print(json.dumps({"rejected": exc.rejected}))
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:
        print("YouTube connection failed. Check the credentials file and channel authorization.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
