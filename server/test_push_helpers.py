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
            with patch.dict(os.environ, PUSH_PRIVATE_KEY_FILE=str(self.keyfile), PUSH_SUBJECT="mailto:house@example.test",
                            PUSH_SIGNER_URL=""), \
                    patch.object(sys, "stdin", io.StringIO(json.dumps({"targets": {"0": subscription}, "payload": payload}))), \
                    patch("requests.post", return_value=response) as post, contextlib.redirect_stdout(output):
                self.sender.main()
            self.assertEqual(json.loads(output.getvalue()), {"results": {"0": expected}})
            self.assertEqual(post.call_args.kwargs["timeout"], 5)
            self.assertEqual(post.call_args.kwargs["headers"]["Urgency"], "high")
            encrypted = post.call_args.kwargs["data"]
            self.assertNotIn(b"Comet", bytes(encrypted))

    def test_signer_route_sends_with_a_verifiable_header_and_no_key_here(self):
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
        from http.server import ThreadingHTTPServer
        import requests
        import threading
        signer_tool = tool("push_signer")
        private = ec.generate_private_key(ec.SECP256R1())
        pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()).decode()
        der = base64.b64encode(private.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                                     serialization.NoEncryption())).decode()
        signer = signer_tool.Signer(der, "mailto:house@example.test")
        self.assertEqual(signer.public, signer_tool.Signer(pem, "mailto:house@example.test").public)
        with self.assertRaises(ValueError):
            signer_tool.Signer(pem, "house@example.test")
        for audience in ("http://web.push.apple.com", "https://example.test", "https://web.push.apple.com/path",
                         "https://web.push.apple.com.evil.test", "https://user@web.push.apple.com", "https://127.0.0.1"):
            self.assertFalse(signer_tool.audience_ok(audience), audience)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), signer_tool.handler(signer))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        device = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        b64 = lambda value: base64.urlsafe_b64encode(value).decode().rstrip("=")
        unb64 = lambda value: base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        targets = {"0": {"endpoint": "https://web.push.apple.com/test-device", "keys": {"p256dh": b64(device), "auth": b64(os.urandom(16))}},
                   "1": {"endpoint": "https://example.test/not-a-push-service", "keys": {"p256dh": b64(device), "auth": b64(os.urandom(16))}}}
        response = requests.Response()
        response.status_code = 201
        response._content = b""
        output = io.StringIO()
        environment = {key: value for key, value in os.environ.items() if key not in ("PUSH_PRIVATE_KEY_FILE", "PUSH_SUBJECT")}
        environment["PUSH_SIGNER_URL"] = "http://127.0.0.1:%d" % httpd.server_address[1]
        with patch.dict(os.environ, environment, clear=True), \
                patch.object(sys, "stdin", io.StringIO(json.dumps({"targets": targets, "payload": {"body": "Comet vs. Quill"}}))), \
                patch("requests.post", return_value=response) as post, contextlib.redirect_stdout(output):
            self.sender.main()
        self.assertEqual(json.loads(output.getvalue()), {"results": {"0": "sent", "1": "failed"}})
        self.assertEqual(post.call_count, 1)
        self.assertNotIn(b"Comet", bytes(post.call_args.kwargs["data"]))
        # A signer anywhere but this machine is refused, even with a key file also configured.
        for url in ("http://example.test:8643", "https://127.0.0.1:8643", environment["PUSH_SIGNER_URL"] + "/x"):
            with self.subTest(url=url), patch.dict(os.environ, PUSH_SIGNER_URL=url, PUSH_PRIVATE_KEY_FILE=str(self.keyfile),
                                                   PUSH_SUBJECT="mailto:house@example.test"), \
                    patch.object(sys, "stdin", io.StringIO(json.dumps({"targets": targets, "payload": {}}))), \
                    patch("requests.post", return_value=response) as refused, self.assertRaises(ValueError):
                self.sender.main()
            self.assertEqual(refused.call_count, 0)
        header = post.call_args.kwargs["headers"]["Authorization"]
        token, public = header[len("vapid t="):].split(", k=")
        self.assertEqual(public, signer.public)
        head, claims, signature = token.split(".")
        claims = json.loads(unb64(claims))
        self.assertEqual((claims["aud"], claims["sub"]), ("https://web.push.apple.com", "mailto:house@example.test"))
        self.assertLessEqual(claims["exp"] - __import__("time").time(), 86400)
        raw = unb64(signature)
        private.public_key().verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                                    (head + "." + token.split(".")[1]).encode(), ec.ECDSA(hashes.SHA256()))


if __name__ == "__main__":
    unittest.main()
