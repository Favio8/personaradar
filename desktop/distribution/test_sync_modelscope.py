"""Tests for Ed25519-verified ModelScope mirror syncing and website metadata export."""

from __future__ import annotations

import hashlib
import json
import sys
import urllib.error
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import sync_modelscope  # noqa: E402


def _make_signed_release(tmp_path: Path, tag: str = "v0.2.52", payload: bytes = b"installer-bytes"):
    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes_raw()
    filename = sync_modelscope.installer_filename(tag)
    installer = tmp_path / filename
    installer.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    manifest = tmp_path / "SHA256SUMS.txt"
    manifest_bytes = f"{digest}  {filename}\n".encode("ascii")
    manifest.write_bytes(manifest_bytes)
    sig = tmp_path / "SHA256SUMS.txt.sig"
    sig.write_text(key.sign(manifest_bytes).hex() + "\n", encoding="ascii")
    return installer, manifest, sig, pub, digest


class FakeHubApi:
    def __init__(self, fail_once_paths: set[str] | None = None) -> None:
        self.uploads: list[tuple[str, str, bytes]] = []
        self.fail_once_paths = set(fail_once_paths or ())

    def upload_file(
        self,
        *,
        path_or_fileobj: str,
        path_in_repo: str,
        repo_id: str,
        repo_type: str,
        commit_message: str,
    ) -> None:
        assert repo_type == "dataset"
        assert commit_message
        if path_in_repo in self.fail_once_paths:
            self.fail_once_paths.remove(path_in_repo)
            raise OSError("transient upload glitch")
        self.uploads.append((repo_id, path_in_repo, Path(path_or_fileobj).read_bytes()))


def test_validators_reject_unsafe_tags_and_dataset_ids():
    assert sync_modelscope.validate_tag("v0.2.52") == "v0.2.52"
    for bad_tag in ("0.2.52", "v0.2.52-beta", "v01.2.3", "../v0.2.52", "v1.2"):
        with pytest.raises(ValueError):
            sync_modelscope.validate_tag(bad_tag)

    assert sync_modelscope.validate_dataset_id("Favio2046/PersonaRadar-Releases") == (
        "Favio2046/PersonaRadar-Releases"
    )
    for bad_ds in ("Favio2046", "a/b/c", "../evil/repo", "user/..", "bad space/repo"):
        with pytest.raises(ValueError):
            sync_modelscope.validate_dataset_id(bad_ds)


def test_sync_verifies_signature_and_uploads_release_before_latest(tmp_path: Path):
    installer, manifest, sig, pub, digest = _make_signed_release(tmp_path)
    api = FakeHubApi(fail_once_paths={"releases/v0.2.52/SHA256SUMS.txt"})

    metadata = sync_modelscope.sync_to_modelscope(
        dataset_id="Favio2046/PersonaRadar-Releases",
        tag="v0.2.52",
        installer_path=installer,
        manifest_path=manifest,
        signature_path=sig,
        notes="Release notes body",
        published_at="2026-12-14T08:00:00Z",
        public_key=pub,
        api=api,
    )

    uploaded_paths = [path for _, path, _ in api.uploads]
    assert uploaded_paths == [
        "releases/v0.2.52/PersonaRadar-0.2.52-Windows-x64-Setup.exe",
        "releases/v0.2.52/SHA256SUMS.txt",
        "releases/v0.2.52/SHA256SUMS.txt.sig",
        "releases/v0.2.52/release.json",
        "latest.json",
        "README.md",
    ]
    assert metadata["sha256"] == digest
    assert metadata["mirror_ready"] is True
    assert metadata["mirror_download_url"] == (
        "https://modelscope.cn/datasets/Favio2046/PersonaRadar-Releases/resolve/master/"
        "releases/v0.2.52/PersonaRadar-0.2.52-Windows-x64-Setup.exe"
    )
    latest_bytes = dict((p, b) for _, p, b in api.uploads)["latest.json"]
    assert json.loads(latest_bytes.decode("utf-8"))["tag"] == "v0.2.52"


def test_sync_fails_closed_on_forged_signature_or_tampered_installer(tmp_path: Path):
    installer, manifest, sig, pub, _ = _make_signed_release(tmp_path)
    other_pub = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    api = FakeHubApi()

    with pytest.raises(ValueError, match="Ed25519"):
        sync_modelscope.sync_to_modelscope(
            dataset_id="Favio2046/PersonaRadar-Releases",
            tag="v0.2.52",
            installer_path=installer,
            manifest_path=manifest,
            signature_path=sig,
            public_key=other_pub,
            api=api,
        )
    assert api.uploads == []

    installer.write_bytes(b"tampered-bytes")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        sync_modelscope.sync_to_modelscope(
            dataset_id="Favio2046/PersonaRadar-Releases",
            tag="v0.2.52",
            installer_path=installer,
            manifest_path=manifest,
            signature_path=sig,
            public_key=pub,
            api=api,
        )
    assert api.uploads == []


def test_build_release_metadata_omits_mirror_urls_when_not_ready():
    meta = sync_modelscope.build_release_metadata(
        tag="v0.2.52",
        sha256="a" * 64,
        installer_size=123456,
        notes="test",
        published_at="2026-12-14T08:00:00Z",
        dataset_id="Favio2046/PersonaRadar-Releases",
        mirror_ready=False,
    )
    assert meta["mirror_dataset"] == "Favio2046/PersonaRadar-Releases"
    assert meta["mirror_ready"] is False
    assert "mirror_download_url" not in meta


class _FakeProbeResponse:
    def __init__(self, status: int, body: bytes, content_type: str = "application/octet-stream"):
        self.status = status
        self._body = body
        self.headers = {"Content-Type": content_type}

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_probe_modelscope_release_ready_checks_sig_manifest_and_installer(monkeypatch):
    tag = "v0.2.54"
    filename = sync_modelscope.installer_filename(tag)
    valid_sig = ("ab" * 64 + "\n").encode("ascii")
    valid_manifest = f"{'c' * 64}  {filename}\n".encode("ascii")

    def _install_opener(responses: dict[str, _FakeProbeResponse]):
        class _Opener:
            def open(self, req, timeout=10.0):
                for suffix, resp in responses.items():
                    if req.full_url.endswith(suffix):
                        return resp
                raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

        monkeypatch.setattr(sync_modelscope.urllib.request, "build_opener", lambda *_: _Opener())

    # All 3 artifacts valid -> True
    _install_opener(
        {
            "SHA256SUMS.txt.sig": _FakeProbeResponse(200, valid_sig, "text/plain"),
            "SHA256SUMS.txt": _FakeProbeResponse(200, valid_manifest, "text/plain"),
            filename: _FakeProbeResponse(206, b"M", "application/octet-stream"),
        }
    )
    assert sync_modelscope.probe_modelscope_release_ready("Favio2046/PersonaRadar-Releases", tag)

    # HTML error page returned with HTTP 200 for SHA256SUMS.txt.sig -> False
    _install_opener(
        {
            "SHA256SUMS.txt.sig": _FakeProbeResponse(
                200, b"<html>Login required</html>", "text/html"
            ),
            "SHA256SUMS.txt": _FakeProbeResponse(200, valid_manifest, "text/plain"),
            filename: _FakeProbeResponse(206, b"M", "application/octet-stream"),
        }
    )
    assert not sync_modelscope.probe_modelscope_release_ready(
        "Favio2046/PersonaRadar-Releases", tag
    )

    # Missing SHA256SUMS.txt -> False
    _install_opener(
        {
            "SHA256SUMS.txt.sig": _FakeProbeResponse(200, valid_sig, "text/plain"),
            filename: _FakeProbeResponse(206, b"M", "application/octet-stream"),
        }
    )
    assert not sync_modelscope.probe_modelscope_release_ready(
        "Favio2046/PersonaRadar-Releases", tag
    )

    # HTML soft-404 for installer -> False
    _install_opener(
        {
            "SHA256SUMS.txt.sig": _FakeProbeResponse(200, valid_sig, "text/plain"),
            "SHA256SUMS.txt": _FakeProbeResponse(200, valid_manifest, "text/plain"),
            filename: _FakeProbeResponse(
                200, b"<html>Not Found</html>", "text/html; charset=utf-8"
            ),
        }
    )
    assert not sync_modelscope.probe_modelscope_release_ready(
        "Favio2046/PersonaRadar-Releases", tag
    )
