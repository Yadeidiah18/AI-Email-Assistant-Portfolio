"""Download and verify an update without executing it.

Application integration is intentionally not included yet. The release URL
and public signing key must be trusted configuration supplied by the app.
Run directly to exercise a temporary 127.0.0.1 server with dummy data.
"""
import hashlib
import json
import shutil
import threading
from datetime import datetime, timedelta, timezone
from functools import partial
from http.client import HTTPException
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler, ProxyHandler, Request, build_opener
)

from app_version import APP_NAME, APP_VERSION
from update_manager import (
    INSTALLER_NAME, MAX_MANIFEST_SIZE, NoUpdateAvailable,
    UpdateVerificationError, verify_manifest, verify_installer
)
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

MANIFEST_NAME = "update.json"
SIGNATURE_NAME = "update.sig"
REQUEST_TIMEOUT = 20
CHUNK_SIZE = 128 * 1024


class UpdateDownloadError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise UpdateDownloadError("Update redirects are not allowed.")


class UpdateClient:
    def __init__(self, base_url, trusted_public_key, *, allow_local_http=False):
        parts = urlsplit(base_url)
        try:
            port = parts.port
        except ValueError as error:
            raise UpdateDownloadError("Invalid update URL.") from error
        local_test = (
            allow_local_http
            and parts.scheme == "http"
            and parts.hostname == "127.0.0.1"
            and port is not None
        )
        if (
            not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment
            or (parts.scheme != "https" and not local_test)
        ):
            raise UpdateDownloadError("A trusted HTTPS update URL is required.")
        if not isinstance(trusted_public_key, bytes) or len(trusted_public_key) != 32:
            raise UpdateDownloadError("A trusted public signing key is required.")

        self.base_url = base_url.rstrip("/") + "/"
        self.trusted_public_key = trusted_public_key
        # Disable proxy discovery during local tests. The default HTTPS
        # handler retains certificate and hostname verification.
        handlers = [NoRedirect()]
        if local_test:
            handlers.append(ProxyHandler({}))
        self.opener = build_opener(*handlers)

    def _open(self, filename):
        request = Request(
            self.base_url + filename,
            headers={"User-Agent": "AI-Email-Assistant-Updater",
                     "Accept-Encoding": "identity"}
        )
        return self.opener.open(request, timeout=REQUEST_TIMEOUT)

    def _read_small(self, filename, limit):
        try:
            with self._open(filename) as response:
                payload = response.read(limit + 1)
        except (URLError, OSError, HTTPException) as error:
            raise UpdateDownloadError(f"Unable to retrieve {filename}.") from error
        if len(payload) > limit:
            raise UpdateDownloadError(f"{filename} exceeds its allowed size.")
        return payload

    def check_for_update(self):
        payload = self._read_small(MANIFEST_NAME, MAX_MANIFEST_SIZE)
        signature = self._read_small(SIGNATURE_NAME, 64)
        return verify_manifest(payload, signature, self.trusted_public_key)

    def download_verified_update(self, destination, expected_update):
        # Recheck the signature, expiration and version before downloading.
        # A changed release requires a new user approval.
        update = self.check_for_update()
        if update != expected_update:
            raise UpdateDownloadError("Release changed. Check for updates again.")

        destination = Path(destination)
        destination.mkdir(parents=True, exist_ok=True)
        staging = Path(mkdtemp(prefix="update_", dir=destination))
        path = staging / INSTALLER_NAME
        try:
            count = 0
            with self._open(INSTALLER_NAME) as response, path.open("xb") as file:
                while chunk := response.read(CHUNK_SIZE):
                    count += len(chunk)
                    if count > update.size_bytes:
                        raise UpdateVerificationError("Download exceeds signed size.")
                    file.write(chunk)

            verify_installer(path, update)
            return path

        except (URLError, OSError, HTTPException) as error:
            shutil.rmtree(staging, ignore_errors=True)
            raise UpdateDownloadError("Installer download failed.") from error
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise


def run_self_test():
    # The file below is deliberately NOT a real executable.
    sample = b"LOCAL UPDATE TEST DATA - NOT AN EXECUTABLE"
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    major, minor, patch = map(int, APP_VERSION.split("."))

    def expect_rejection(label, fn, expected):
        try:
            fn()
        except expected:
            print(label + ": PASS")
        else:
            raise AssertionError(label + ": FAIL")

    class TestHandler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path.startswith("/redirect/"):
                self.send_response(302)
                self.send_header("Location", "/" + self.path.split("/")[-1])
                self.end_headers()
                return
            super().do_GET()

    with TemporaryDirectory(prefix="AI_Assistant_Download_Test_") as directory:
        root = Path(directory)
        release = root / "release"
        downloads = root / "downloads"
        release.mkdir()
        downloads.mkdir()
        installer = release / INSTALLER_NAME
        installer.write_bytes(sample)

        data = {
            "app": APP_NAME,
            "version": f"{major}.{minor}.{patch + 1}",
            "filename": INSTALLER_NAME,
            "size_bytes": len(sample),
            "sha256": hashlib.sha256(sample).hexdigest(),
            "expires_at": (
                datetime.now(timezone.utc) + timedelta(days=1)
            ).isoformat(),
        }

        def write_manifest(changes=None):
            payload = json.dumps(
                {**data, **(changes or {})}, sort_keys=True
            ).encode("utf-8")
            (release / MANIFEST_NAME).write_bytes(payload)
            (release / SIGNATURE_NAME).write_bytes(key.sign(payload))

        write_manifest()
        handler = partial(TestHandler, directory=str(release))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_port}/"
        try:
            client = UpdateClient(base_url, public, allow_local_http=True)
            update = client.check_for_update()
            assert update.version == data["version"]
            print("Local version check: PASS")

            path = client.download_verified_update(downloads, update)
            assert path.read_bytes() == sample
            print("Verified installer download: PASS")
            shutil.rmtree(path.parent)

            installer.write_bytes(b"X" + sample[1:])
            expect_rejection("Corrupted download blocked", lambda:
                client.download_verified_update(downloads, update),
                UpdateVerificationError)
            assert not list(downloads.iterdir())

            installer.write_bytes(sample[:-1])
            expect_rejection("Incomplete download blocked", lambda:
                client.download_verified_update(downloads, update),
                UpdateVerificationError)
            assert not list(downloads.iterdir())

            installer.write_bytes(sample + b"X")
            expect_rejection("Oversized download blocked", lambda:
                client.download_verified_update(downloads, update),
                UpdateVerificationError)
            assert not list(downloads.iterdir())
            installer.write_bytes(sample)

            (release / MANIFEST_NAME).write_bytes(b'{"tampered":true}')
            expect_rejection("Invalid release signature blocked",
                client.check_for_update, UpdateVerificationError)

            write_manifest({"version": APP_VERSION})
            expect_rejection("Same version download blocked",
                client.check_for_update, NoUpdateAvailable)

            write_manifest({"version": f"{major}.{minor}.{patch + 2}"})
            expect_rejection("Changed release requires new approval", lambda:
                client.download_verified_update(downloads, update),
                UpdateDownloadError)
            assert not list(downloads.iterdir())

            expect_rejection("HTTP disabled outside explicit test mode", lambda:
                UpdateClient(base_url, public), UpdateDownloadError)
            redirect_client = UpdateClient(
                base_url + "redirect/", public, allow_local_http=True
            )
            expect_rejection("Unexpected redirect blocked",
                redirect_client.check_for_update, UpdateDownloadError)

            print("Failed download cleanup: PASS")
            print("All 11 local download tests passed.")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    print("Local server and test files removed.")
    print("No installer executed. No Gmail or personal data accessed.")


if __name__ == "__main__":
    run_self_test()
