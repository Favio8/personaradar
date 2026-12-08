"""Sign SHA256SUMS.txt so the desktop updater can trust the installer checksum.

The updater only installs a release whose checksum manifest carries a valid
Ed25519 signature from the key embedded in desktop/src-tauri/src/updates.rs.
The private key must never enter the repository. Provide it as a PEM (PKCS#8)
string in the RELEASE_SIGNING_KEY environment variable, or pass --key-file.

    python desktop/distribution/sign_release.py dist/windows/SHA256SUMS.txt
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

ROOT = Path(__file__).resolve().parents[2]
UPDATER = ROOT / "desktop/src-tauri/src/updates.rs"


def embedded_public_key(source: Path = UPDATER) -> bytes:
    """Read RELEASE_PUBLIC_KEY_HEX from the updater so the two cannot drift apart."""
    match = re.search(r'RELEASE_PUBLIC_KEY_HEX: &str =\s*"([0-9a-f]{64})"', source.read_text("utf-8"))
    if match is None:
        raise SystemExit(f"RELEASE_PUBLIC_KEY_HEX not found in {source}")
    return bytes.fromhex(match.group(1))


def load_private_key(key_file: Path | None) -> Ed25519PrivateKey:
    pem = key_file.read_bytes() if key_file else os.environ.get("RELEASE_SIGNING_KEY", "").encode()
    if not pem.strip():
        raise SystemExit("Set RELEASE_SIGNING_KEY or pass --key-file to sign the release.")
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("The release signing key must be an Ed25519 private key.")
    return key


def sign(manifest: Path, key: Ed25519PrivateKey, public_key: bytes) -> Path:
    body = manifest.read_bytes()
    signature = key.sign(body)
    # Fail before publishing when the secret does not match the key the app trusts.
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, body)
    except InvalidSignature:
        raise SystemExit(
            "RELEASE_SIGNING_KEY does not match RELEASE_PUBLIC_KEY_HEX in updates.rs."
        ) from None
    target = manifest.with_name(manifest.name + ".sig")
    target.write_text(signature.hex() + "\n", encoding="ascii")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--key-file", type=Path)
    args = parser.parse_args(argv)
    target = sign(args.manifest, load_private_key(args.key_file), embedded_public_key())
    print(target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
