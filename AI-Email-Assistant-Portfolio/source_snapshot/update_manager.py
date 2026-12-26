"""Offline verification foundation for AI Email Assistant updates.

This module never downloads or executes an installer. A future caller must
supply a trusted public key built into the application (not a downloaded key).
Run this file directly for isolated local tests; no personal data is accessed.
"""
import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from app_version import APP_NAME, APP_VERSION, is_update_available
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

INSTALLER_NAME = "AI_Email_Assistant_Setup.exe"
MAX_INSTALLER_SIZE = 512 * 1024 * 1024
MAX_MANIFEST_SIZE = 16 * 1024
VERSION_PATTERN = re.compile(r"(0|[1-9][0-9]{0,5})(\.(0|[1-9][0-9]{0,5})){2}")


class UpdateVerificationError(ValueError):
    """Invalid, expired or untrusted update."""


class NoUpdateAvailable(UpdateVerificationError):
    """The verified manifest does not describe a newer version."""


@dataclass(frozen=True)
class VerifiedUpdate:
    version: str
    filename: str
    size_bytes: int
    sha256: str
    expires_at: datetime


def verify_manifest(payload, signature, trusted_public_key):
    """Verify exact metadata bytes before using any advertised update fields."""
    if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_MANIFEST_SIZE:
        raise UpdateVerificationError("Invalid manifest size.")
    if not isinstance(signature, bytes) or len(signature) != 64:
        raise UpdateVerificationError("Invalid signature format.")
    try:
        key = Ed25519PublicKey.from_public_bytes(trusted_public_key)
        key.verify(signature, payload)
    except (InvalidSignature, ValueError, TypeError) as error:
        raise UpdateVerificationError("Update signature verification failed.") from error

    try:
        data = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeError) as error:
        raise UpdateVerificationError("Invalid update metadata.") from error
    required = {"app", "version", "filename", "size_bytes", "sha256", "expires_at"}
    if not isinstance(data, dict) or set(data) != required:
        raise UpdateVerificationError("Unexpected manifest fields.")
    if data["app"] != APP_NAME or data["filename"] != INSTALLER_NAME:
        raise UpdateVerificationError("Wrong application or installer filename.")
    version = data["version"]
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        raise UpdateVerificationError("Invalid update version.")
    size = data["size_bytes"]
    if type(size) is not int or not 0 < size <= MAX_INSTALLER_SIZE:
        raise UpdateVerificationError("Invalid installer size.")
    digest = data["sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise UpdateVerificationError("Invalid installer hash.")
    try:
        expires = datetime.fromisoformat(data["expires_at"])
        if expires.tzinfo is None or expires <= datetime.now(timezone.utc):
            raise ValueError("Expired or timezone missing.")
    except (ValueError, TypeError) as error:
        raise UpdateVerificationError("Update metadata expired or invalid.") from error
    if not is_update_available(version):
        raise NoUpdateAvailable("No newer version available.")
    return VerifiedUpdate(version, INSTALLER_NAME, size, digest, expires)


def verify_installer(path, update):
    """Verify the exact size and SHA-256 of a candidate file; never execute it."""
    if not isinstance(update, VerifiedUpdate):
        raise UpdateVerificationError("Verified update metadata is required.")
    if update.expires_at <= datetime.now(timezone.utc):
        raise UpdateVerificationError("Update metadata expired.")
    path = Path(path)
    if path.name != update.filename:
        raise UpdateVerificationError("Wrong installer filename.")
    digest = hashlib.sha256()
    count = 0
    try:
        with path.open("rb") as file:
            while chunk := file.read(1024 * 1024):
                count += len(chunk)
                if count > update.size_bytes:
                    raise UpdateVerificationError("Installer size mismatch.")
                digest.update(chunk)
    except OSError as error:
        raise UpdateVerificationError("Cannot read installer.") from error
    if count != update.size_bytes:
        raise UpdateVerificationError("Installer size mismatch.")
    if not hmac.compare_digest(digest.hexdigest(), update.sha256):
        raise UpdateVerificationError("Installer hash mismatch.")
    return True


def run_self_test():
    # Temporary signing key and dummy file only: never a real executable.
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    other_public = Ed25519PrivateKey.generate().public_key().public_bytes(
        Encoding.Raw, PublicFormat.Raw
    )
    major, minor, patch = map(int, APP_VERSION.split("."))
    sample = b"LOCAL TEST DATA - NOT AN EXECUTABLE"
    data = {
        "app": APP_NAME,
        "version": f"{major}.{minor}.{patch + 1}",
        "filename": INSTALLER_NAME,
        "size_bytes": len(sample),
        "sha256": hashlib.sha256(sample).hexdigest(),
        "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
    }

    def sign(changes=None):
        payload = json.dumps({**data, **(changes or {})}, sort_keys=True).encode("utf-8")
        return payload, key.sign(payload)

    def expect_rejection(label, operation, expected=UpdateVerificationError):
        try:
            operation()
        except expected:
            print(label + ": PASS")
        else:
            raise AssertionError(label + ": FAIL (unexpected acceptance)")

    payload, signature = sign()
    update = verify_manifest(payload, signature, public)
    print("Signed newer version accepted: PASS")
    expect_rejection(
        "Tampered metadata blocked",
        lambda: verify_manifest(payload + b" ", signature, public),
    )
    expect_rejection(
        "Wrong signing key blocked",
        lambda: verify_manifest(payload, signature, other_public),
    )
    expect_rejection(
        "Same version blocked",
        lambda: verify_manifest(*sign({"version": APP_VERSION}), public),
        NoUpdateAvailable,
    )
    expect_rejection(
        "Older version blocked",
        lambda: verify_manifest(*sign({"version": "0.0.0"}), public),
        NoUpdateAvailable,
    )
    expect_rejection(
        "Expired manifest blocked",
        lambda: verify_manifest(*sign({
            "expires_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        }), public),
    )
    expect_rejection(
        "Invalid filename blocked",
        lambda: verify_manifest(*sign({"filename": "../other.exe"}), public),
    )
    with TemporaryDirectory(prefix="AI_Assistant_Update_Test_") as directory:
        path = Path(directory) / INSTALLER_NAME
        path.write_bytes(sample)
        assert verify_installer(path, update)
        print("Correct installer hash and size: PASS")
        path.write_bytes(b"X" + sample[1:])
        expect_rejection("Tampered installer blocked", lambda: verify_installer(path, update))
        path.write_bytes(sample + b"X")
        expect_rejection("Incorrect file size blocked", lambda: verify_installer(path, update))

    print("All 10 local verification tests passed.")
    print("No installer executed. No Gmail or personal data accessed.")


if __name__ == "__main__":
    run_self_test()
