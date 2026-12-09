"""Optional local signer, for hosts where the board's account must not hold the push key.

Run it as a different local account from the board. It takes the VAPID private key (PEM, or
one line of base64 PKCS8 DER) from standard input with --key-stdin, or from the environment
(PUSH_PRIVATE_KEY), keeps it in memory only,
and answers on 127.0.0.1 with short-lived signed headers for the standard push services.
The board sets PUSH_SIGNER_URL and never sees the key.

  GET /sign?aud=https://push-service-host   {"authorization": "vapid t=..., k=..."}
  GET /public-key                           {"public_key": "..."}  (the board's PUSH_PUBLIC_KEY)
  GET /health                               {"ok": true}
"""
import base64
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

LIFETIME = 3600


def b64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def audience_ok(value):
    """The same push services the board accepts subscriptions for; nothing else gets a signature."""
    if not isinstance(value, str) or len(value) > 300:
        return False
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        allowed = host in ("fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com")
        allowed = allowed or (host.endswith(".push.apple.com") and host != ".push.apple.com")
        allowed = allowed or (host.endswith(".notify.windows.com") and host != ".notify.windows.com")
        return (allowed and url.scheme == "https" and url.port in (None, 443) and not url.username
                and not url.password and not url.query and not url.fragment and url.path == "")
    except ValueError:
        return False


class Signer:
    def __init__(self, secret, subject):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        if not re.fullmatch(r"mailto:[^\s@]+@[^\s@]+", subject or ""):
            raise ValueError("PUSH_SUBJECT must be a mailto: contact address.")
        text = (secret or "").strip()
        if "BEGIN" in text:
            key = serialization.load_pem_private_key(text.encode(), password=None)
        else:
            key = serialization.load_der_private_key(base64.b64decode(text + "=" * (-len(text) % 4)), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
            raise ValueError("The key is not a P-256 VAPID key.")
        self.key, self.subject = key, subject
        self.public = b64(key.public_key().public_bytes(serialization.Encoding.X962,
                                                         serialization.PublicFormat.UncompressedPoint))

    def authorization(self, audience, now=None):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
        claims = {"aud": audience, "exp": int(now or time.time()) + LIFETIME, "sub": self.subject}
        unsigned = (b64(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode()) + "."
                    + b64(json.dumps(claims, separators=(",", ":")).encode()))
        r, s = decode_dss_signature(self.key.sign(unsigned.encode(), ec.ECDSA(hashes.SHA256())))
        return "vapid t=" + unsigned + "." + b64(r.to_bytes(32, "big") + s.to_bytes(32, "big")) + ", k=" + self.public


def handler(signer):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/health":
                return self.reply(200, {"ok": True})
            if url.path == "/public-key":
                return self.reply(200, {"public_key": signer.public})
            audience = (parse_qs(url.query).get("aud") or [""])[0]
            if url.path != "/sign" or not audience_ok(audience):
                return self.reply(400, {"error": "Not a supported push service."})
            self.reply(200, {"authorization": signer.authorization(audience)})
    return Handler


def main():
    try:
        # "--key-stdin" keeps the key out of this process's environment as well.
        secret = sys.stdin.read() if "--key-stdin" in sys.argv[1:] else os.environ.pop("PUSH_PRIVATE_KEY", "")
        signer = Signer(secret, os.environ.get("PUSH_SUBJECT", ""))
        port = int(os.environ.get("PUSH_SIGNER_PORT", "8643"))
    except Exception:
        sys.exit("Push signer could not start. Check PUSH_PRIVATE_KEY, PUSH_SUBJECT and PUSH_SIGNER_PORT.")
    server = ThreadingHTTPServer(("127.0.0.1", port), handler(signer))
    print("push signer on 127.0.0.1:%d" % port, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
