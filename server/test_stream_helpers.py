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


class YouTubeSetupTests(unittest.TestCase):
    def setUp(self):
        self.find_stream = tool("youtube_setup").find_stream
        self.api = MagicMock()

    def test_stream_lookup_reads_every_page_and_asks_for_details_one_stream_at_a_time(self):
        self.api.request.side_effect = [
            {"items": [{"id": "old", "snippet": {"title": "Other"}},
                       {"id": "fixed", "snippet": {"title": "Smash House"}}], "nextPageToken": "page2"},
            {"items": [{"id": "fixed", "contentDetails": {"isReusable": False}}]},
            {"items": [{"id": "house", "snippet": {"title": "Smash House"}}]},
            {"items": [{"id": "house", "contentDetails": {"isReusable": True}}]}]
        self.assertEqual(self.find_stream(self.api)["id"], "house")
        calls = [call.args[2] for call in self.api.request.call_args_list]
        # A full page of contentDetails is what YouTube rejects on a channel with many streams.
        self.assertEqual([c["part"] for c in calls if "mine" in c], ["id,snippet", "id,snippet"])
        self.assertEqual(calls[2]["pageToken"], "page2")
        self.assertEqual([c["id"] for c in calls if "id" in c], ["fixed", "house"])

    def test_stream_lookup_reports_none_so_setup_creates_one(self):
        self.api.request.side_effect = [{"items": [{"id": "old", "snippet": {"title": "Other"}}]}]
        self.assertIsNone(self.find_stream(self.api))


class ObsHelperTests(unittest.TestCase):
    def setUp(self):
        self.module = tool("obs_output")
        self.client = MagicMock()
        self.client.__enter__.return_value = self.client
        self.client.get_stream_status.return_value = SimpleNamespace(output_active=True, output_reconnecting=False)
        self.client.get_record_status.return_value = SimpleNamespace(output_active=False)
        self.client.get_profile_parameter.return_value = SimpleNamespace(parameter_value=None)
        package = SimpleNamespace(ReqClient=MagicMock(return_value=self.client))
        mocked = patch.dict(sys.modules, {"obsws_python": package})
        mocked.start()
        self.addCleanup(mocked.stop)
        environment = patch.dict("os.environ", {"OBS_WEBSOCKET_PASSWORD": "secret", "OBS_CAPTURE_SOURCE": "Switch Capture"})
        environment.start()
        self.addCleanup(environment.stop)
        sleeping = patch.object(self.module.time, "sleep")
        sleeping.start()
        self.addCleanup(sleeping.stop)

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

    def test_start_waits_until_obs_is_really_streaming(self):
        idle = SimpleNamespace(output_active=False, output_reconnecting=False)
        live = SimpleNamespace(output_active=True, output_reconnecting=False)
        self.client.get_stream_status.side_effect = [idle, idle, live, live]
        status, text = self.run_tool("start")
        self.assertEqual(status, 0)
        self.assertTrue(json.loads(text)["active"])
        self.client.start_stream.assert_called_once()

    def test_start_reports_obs_that_accepts_the_request_but_never_streams(self):
        self.client.get_stream_status.return_value.output_active = False
        with contextlib.redirect_stderr(io.StringIO()):
            status, text = self.run_tool("start")
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(text), {"reason": "obs_not_started"})
        self.client.start_stream.assert_called_once()

    def test_a_connected_obs_account_stops_configure_and_start_before_any_change(self):
        self.client.get_stream_status.return_value.output_active = False
        self.client.get_profile_parameter.return_value = SimpleNamespace(parameter_value="YouTube - RTMPS")
        for action in ("configure", "start"):
            with contextlib.redirect_stderr(io.StringIO()):
                status, text = self.run_tool(action, {"server": "rtmps://example.test", "key": "stream-secret"})
            self.assertEqual(status, 1)
            self.assertEqual(json.loads(text), {"reason": "obs_account"})
        self.client.get_profile_parameter.assert_called_with("Auth", "Type")
        self.client.send.assert_not_called()
        self.client.start_stream.assert_not_called()


class HelperReasonTests(unittest.TestCase):
    def run_helper(self, stdout):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import broadcast
        done = SimpleNamespace(returncode=1, stdout=stdout, stderr="private detail")
        with patch.dict("os.environ", {"OBS_PYTHON": "python"}), patch.object(
                broadcast.subprocess, "run", return_value=done), self.assertRaises(broadcast.BroadcastError) as caught:
            broadcast.output("start")
        return caught.exception.message

    def test_a_named_obs_failure_tells_the_page_what_to_do(self):
        self.assertIn("Disconnect Account", self.run_helper('{"reason": "obs_account"}'))
        self.assertIn("did not start streaming", self.run_helper('{"reason": "obs_not_started"}'))

    def test_an_unknown_reason_keeps_the_fixed_generic_error(self):
        for stdout in ('{"reason": "private detail"}', '{"reason": ["obs_account"]}', "not json"):
            message = self.run_helper(stdout)
            self.assertEqual(message, "OBS could not complete the request. Check the Mac mini setup.")


class ObsCheckTests(unittest.TestCase):
    def setUp(self):
        self.module = tool("obs_check")
        self.client = MagicMock()
        self.client.__enter__.return_value = self.client
        self.client.get_version.return_value = SimpleNamespace(obs_version="1", obs_web_socket_version="5")
        self.client.get_stream_status.return_value = SimpleNamespace(output_active=False)
        self.client.get_record_status.return_value = SimpleNamespace(output_active=False)
        self.client.get_input_mute.return_value = SimpleNamespace(input_muted=False)
        self.frames = []

        def events(**_):
            client = MagicMock()
            client.callback.register.side_effect = lambda fn: [fn(SimpleNamespace(inputs=frame)) for frame in self.frames]
            return client

        package = SimpleNamespace(ReqClient=MagicMock(return_value=self.client), EventClient=events,
                                  Subs=SimpleNamespace(INPUTVOLUMEMETERS=1))
        for mocked in (patch.dict(sys.modules, {"obsws_python": package}),
                       patch.object(self.module.getpass, "getpass", return_value="secret"),
                       patch.object(self.module.time, "sleep")):
            mocked.start()
            self.addCleanup(mocked.stop)

    def run_tool(self, *arguments):
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["obs_check", *arguments]), contextlib.redirect_stdout(output), \
                contextlib.redirect_stderr(errors):
            status = self.module.main()
        return status, json.loads(output.getvalue()), errors.getvalue()

    def test_game_audio_on_the_capture_card_passes(self):
        self.frames = [[{"inputName": "Card Audio", "inputLevelsMul": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]}],
                       [{"inputName": "Card Audio", "inputLevelsMul": [[0.1, 0.25, 0.25], [0.1, 0.2, 0.2]]}]]
        status, report, errors = self.run_tool()
        self.assertEqual(status, 0)
        self.assertTrue(report["audio_heard"])
        self.assertEqual(report["audio"], [{"input": "Card Audio", "muted": False, "peak_db": -12.0, "silent": False}])
        self.assertEqual(report["audio_source"], "Card Audio")
        self.assertEqual(errors, "")

    def test_a_source_with_its_volume_at_zero_is_silent_whatever_its_raw_peak(self):
        # OBS sends [magnitude, peak after the fader, peak before the fader] per channel.
        self.frames = [[{"inputName": "Card Audio", "inputLevelsMul": [[0, 0, 0.5], [0, 0, 0.5]]}]]
        status, report, errors = self.run_tool()
        self.assertEqual(status, 1)
        self.assertFalse(report["audio_heard"])
        self.assertIsNone(report["audio"][0]["peak_db"])
        self.assertIn("volume is up", errors)

    def test_a_live_microphone_does_not_stand_in_for_silent_game_audio(self):
        self.frames = [[{"inputName": "Mic", "inputLevelsMul": [[0.3, 0.5, 0.5]]},
                        {"inputName": "Switch Audio", "inputLevelsMul": [[0.0, 0.0, 0.0]]}]]
        status, report, errors = self.run_tool("--source", "Switch Audio")
        self.assertEqual((status, report["audio_heard"], report["audio_source"]), (1, False, "Switch Audio"))
        self.assertIn("Microphone", errors)
        self.assertEqual([row["silent"] for row in report["audio"]], [False, True])

    def test_the_named_source_passes_when_it_has_sound(self):
        self.frames = [[{"inputName": "Mic", "inputLevelsMul": [[0.0, 0.0, 0.0]]},
                        {"inputName": "Switch Audio", "inputLevelsMul": [[0.1, 0.25, 0.25]]}]]
        status, report, errors = self.run_tool("--source", "Switch Audio")
        self.assertEqual((status, report["audio_heard"], errors), (0, True, ""))

    def test_several_inputs_and_no_named_source_fails_and_lists_them(self):
        self.frames = [[{"inputName": "Mic", "inputLevelsMul": [[0.3, 0.5, 0.5]]},
                        {"inputName": "Switch Audio", "inputLevelsMul": [[0.3, 0.5, 0.5]]}]]
        status, report, errors = self.run_tool()
        self.assertEqual((status, report["audio_heard"], report["audio_source"]), (1, False, None))
        self.assertIn("--source", errors)
        self.assertIn("Mic, Switch Audio", errors)

    def test_a_named_source_that_obs_does_not_have_fails_and_lists_what_it_has(self):
        self.frames = [[{"inputName": "Mic", "inputLevelsMul": [[0.3, 0.5, 0.5]]}]]
        status, report, errors = self.run_tool("--source", "Switch Audio")
        self.assertEqual((status, report["audio_heard"]), (1, False))
        self.assertIn("no audio input named 'Switch Audio'", errors)
        self.assertIn("Mic", errors)

    def test_an_input_that_macos_blocked_is_reported_as_silence(self):
        self.frames = [[{"inputName": "Card Audio", "inputLevelsMul": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]}]]
        status, report, errors = self.run_tool()
        self.assertEqual(status, 1)
        self.assertFalse(report["audio_heard"])
        self.assertIsNone(report["audio"][0]["peak_db"])
        self.assertIn("Microphone", errors)
        self.assertNotIn("secret", errors)

    def test_a_muted_input_or_no_audio_input_does_not_count(self):
        self.frames = [[{"inputName": "Card Audio", "inputLevelsMul": [[0.5, 0.5, 0.5]]}]]
        self.client.get_input_mute.return_value = SimpleNamespace(input_muted=True)
        self.assertEqual(self.run_tool()[0], 1)
        self.frames = []
        status, report, _ = self.run_tool()
        self.assertEqual((status, report["audio"]), (1, []))


if __name__ == "__main__":
    unittest.main()
