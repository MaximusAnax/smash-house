"""Check provider payloads and the OBS screenshot contract without live accounts."""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch


def tool(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent.parent / "tools" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class YouTubeTests(unittest.TestCase):
    def setUp(self):
        self.module = tool("youtube_live")
        self.api = object.__new__(self.module.YouTube)

    def test_created_event_is_named_embeddable_and_automatically_archived(self):
        self.api.request = MagicMock(return_value={"id": "demo_vid001"})
        result = self.api.command("create", dict(id="challenge-1", p1="Cobalt", p2="Quill"))
        self.assertEqual(result["youtube_id"], "demo_vid001")
        payload = self.api.request.call_args.args[3]
        self.assertEqual(payload["snippet"]["title"], "Cobalt vs. Quill")
        self.assertEqual(payload["snippet"]["description"], "Smash House challenge challenge-1")
        self.assertEqual(payload["status"]["privacyStatus"], "unlisted")
        for setting in ("enableAutoStart", "enableAutoStop", "enableEmbed", "enableDvr", "recordFromStart"):
            self.assertTrue(payload["contentDetails"][setting])

    def test_lost_create_recovery_searches_the_unique_marker_across_pages(self):
        self.api.request = MagicMock(side_effect=[
            {"items": [], "nextPageToken": "page2"},
            {"items": [{"id": "demo_vid001", "snippet": {"description": "Smash House challenge challenge-1"}}]}])
        self.assertEqual(self.api.find("challenge-1")["youtube_id"], "demo_vid001")
        self.assertEqual(self.api.request.call_args.args[2]["pageToken"], "page2")

    def test_finishing_and_cancelling_are_idempotent(self):
        self.api.request = MagicMock(return_value={"items": [{"status": {"lifeCycleStatus": "complete"}}]})
        self.assertEqual(self.api.command("finish", {"youtube_id": "demo_vid001"})["status"], "complete")
        self.assertEqual(self.api.request.call_count, 1)
        self.api.request = MagicMock(return_value={"items": []})
        self.assertTrue(self.api.command("cancel", {"youtube_id": "demo_vid001"})["cancelled"])


class ObsHelperTests(unittest.TestCase):
    def setUp(self):
        self.module = tool("obs_output")
        self.client = MagicMock()
        self.client.__enter__.return_value = self.client
        self.client.get_stream_status.return_value = SimpleNamespace(output_active=True, output_reconnecting=False)
        self.client.get_record_status.return_value = SimpleNamespace(output_active=False)
        package = SimpleNamespace(ReqClient=MagicMock(return_value=self.client))
        mocked = patch.dict(sys.modules, {"obsws_python": package})
        mocked.start()
        self.addCleanup(mocked.stop)
        environment = patch.dict("os.environ", {"OBS_WEBSOCKET_PASSWORD": "secret", "OBS_CAPTURE_SOURCE": "Switch Capture"})
        environment.start()
        self.addCleanup(environment.stop)

    def run_tool(self, action, body=None):
        output = io.StringIO()
        with patch.object(sys, "argv", ["obs_output", action]), patch.object(
                sys, "stdin", io.StringIO(json.dumps(body or {}))), contextlib.redirect_stdout(output):
            status = self.module.main()
        return status, output.getvalue()

    def test_screenshot_reports_output_state_and_uses_capture_source(self):
        self.client.send.return_value = {"imageData": "data:image/png;base64,aW1hZ2U="}
        status, text = self.run_tool("screenshot")
        self.assertEqual(status, 0)
        self.assertTrue(json.loads(text)["active"])
        self.assertEqual(self.client.send.call_args.args[1]["sourceName"], "Switch Capture")
        self.assertEqual(self.client.send.call_args.args[1]["imageWidth"], 1920)
        self.assertNotIn("secret", text)

    def test_configuration_selects_the_bound_youtube_destination(self):
        self.client.get_stream_status.return_value.output_active = False
        status, text = self.run_tool("configure", {"server": "rtmps://example.test", "key": "stream-secret"})
        self.assertEqual(status, 0)
        self.assertEqual(self.client.send.call_args.args, ("SetStreamServiceSettings", {
            "streamServiceType": "rtmp_custom",
            "streamServiceSettings": {"server": "rtmps://example.test", "key": "stream-secret"},
        }))
        self.assertNotIn("stream-secret", text)
        self.client.start_stream.assert_not_called()

    def test_start_refuses_an_existing_local_recording(self):
        self.client.get_stream_status.return_value.output_active = False
        self.client.get_record_status.return_value.output_active = True
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.run_tool("start")[0], 1)
        self.client.start_stream.assert_not_called()


if __name__ == "__main__":
    unittest.main()
