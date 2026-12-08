"""Create/reuse a local VAPID signing key. Prints public configuration only."""
import argparse
import base64
import os
from pathlib import Path
import re


def main():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subject", required=True, help="Contact URI, e.g. mailto:you@example.com")
    parser.add_argument("--key-file", type=Path,
                        default=Path.home() / "Library/Application Support/SmashHouse/push-private.pem")
    args = parser.parse_args()
    if not re.fullmatch(r"mailto:[^\s@]+@[^\s@]+", args.subject):
        parser.error("Use a mailto: contact email address.")
    path = args.key_file.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.exists():
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
            parser.error("The existing key is not a P-256 VAPID key; keep it and choose another file.")
    else:
        key = ec.generate_private_key(ec.SECP256R1())
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            handle.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    path.chmod(0o600)
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    print("PUSH_PRIVATE_KEY_FILE=" + str(path))
    print("PUSH_PUBLIC_KEY=" + base64.urlsafe_b64encode(public).decode().rstrip("="))
    print("PUSH_SUBJECT=" + args.subject)


if __name__ == "__main__":
    main()
