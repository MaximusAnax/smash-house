"""Optional real encryption checks; HTTP is intercepted, no notification is sent.

Run with the interpreter containing tools/requirements-push.txt. Stdlib runs skip these.
"""
import base64
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


def tool(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent.parent / "tools" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(importlib.util.find_spec("pywebpush"), "install optional push requirements for crypto checks")
class PushHelperTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.keyfile = Path(directory.name) / "private.pem"
        self.setup = tool("push_setup")
        self.sender = tool("web_push")

    def setup_key(self):
        output = io.StringIO()
        with patch.object(sys, "argv", ["push_setup.py", "--subject", "mailto:house@example.test", "--key-file", str(self.keyfile)]), contextlib.redirect_stdout(output):
            self.setup.main()
        return output.getvalue()

    def test_setup_reuses_private_key_and_only_prints_public_settings(self):
        first = self.setup_key()
        private = self.keyfile.read_bytes()
        self.assertEqual(first, self.setup_key())
        self.assertEqual(private, self.keyfile.read_bytes())
        self.assertEqual(self.keyfile.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("PRIVATE KEY", first)
        public = next(line.split("=", 1)[1] for line in first.splitlines() if line.startswith("PUSH_PUBLIC_KEY="))
        self.assertEqual(len(base64.urlsafe_b64decode(public + "=")), 65)

    def test_sender_encrypts_payload_and_classifies_expired_devices(self):
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives import serialization
        import requests
        self.setup_key()
        key = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        b64 = lambda value: base64.urlsafe_b64encode(value).decode().rstrip("=")
        subscription = {"endpoint": "https://web.push.apple.com/test-device", "keys": {"p256dh": b64(key), "auth": b64(os.urandom(16))}}
        payload = {"kind": "live", "challenge_id": "test", "body": "Comet vs. Quill"}
        for code, expected in ((201, "sent"), (410, "expired"), (503, "failed")):
            response = requests.Response()
            response.status_code = code
            response._content = b""
            output = io.StringIO()
            with patch.dict(os.environ, PUSH_PRIVATE_KEY_FILE=str(self.keyfile), PUSH_SUBJECT="mailto:house@example.test"), \
                    patch.object(sys, "stdin", io.StringIO(json.dumps({"targets": {"0": subscription}, "payload": payload}))), \
                    patch("requests.post", return_value=response) as post, contextlib.redirect_stdout(output):
                self.sender.main()
            self.assertEqual(json.loads(output.getvalue()), {"results": {"0": expected}})
            self.assertEqual(post.call_args.kwargs["timeout"], 5)
            self.assertEqual(post.call_args.kwargs["headers"]["Urgency"], "high")
            encrypted = post.call_args.kwargs["data"]
            self.assertNotIn(b"Comet", bytes(encrypted))


if __name__ == "__main__":
    unittest.main()
