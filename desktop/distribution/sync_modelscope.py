"""Verify signed PersonaRadar Windows releases and mirror them to ModelScope.

Every release artifact is verified locally against the Ed25519 public key
embedded in desktop/src-tauri/src/updates.rs before uploading to ModelScope.
Because the desktop updater also verifies the Ed25519 signature and installer
SHA-256 locally, mirroring to ModelScope accelerates downloads in mainland
China without expanding the trust boundary.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from sign_release import embedded_public_key  # noqa: E402

REPO_OWNER = "Favio8"
REPO_NAME = "personaradar"
WEBSITE_URL = f"https://{REPO_OWNER.lower()}.github.io/{REPO_NAME}/"
GITHUB_REPO_URL = f"https://github.com/{REPO_OWNER}/{REPO_NAME}"
MODELSCOPE_HOST = "https://modelscope.cn"
MAX_INSTALLER_BYTES = 512 * 1024 * 1024
MAX_NOTES_CHARS = 4_000

TAG_RE = re.compile(r"^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
DATASET_ID_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
HEX128_RE = re.compile(r"^[0-9a-fA-F]{128}$")


def validate_tag(tag: str) -> str:
    cleaned = tag.strip()
    if not TAG_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid stable release tag: {tag!r}")
    return cleaned


def validate_dataset_id(dataset_id: str) -> str:
    cleaned = dataset_id.strip()
    if not DATASET_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid ModelScope dataset id: {dataset_id!r}")
    owner, name = cleaned.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."} or ".." in owner or ".." in name:
        raise ValueError(f"Invalid ModelScope dataset id path segment: {dataset_id!r}")
    return cleaned


def installer_filename(tag: str) -> str:
    valid_tag = validate_tag(tag)
    version = valid_tag.removeprefix("v")
    return f"PersonaRadar-{version}-Windows-x64-Setup.exe"


def modelscope_resolve_url(dataset_id: str, path_in_repo: str) -> str:
    valid_dataset = validate_dataset_id(dataset_id)
    cleaned_path = path_in_repo.lstrip("/")
    if not cleaned_path or ".." in cleaned_path.split("/"):
        raise ValueError(f"Invalid path_in_repo: {path_in_repo!r}")
    return f"{MODELSCOPE_HOST}/datasets/{valid_dataset}/resolve/master/{cleaned_path}"


def parse_manifest_digest(manifest_text: str, filename: str) -> str:
    matches: list[str] = []
    for raw_line in manifest_text.splitlines():
        fields = raw_line.split()
        if len(fields) != 2:
            continue
        digest, entry_name = fields[0], fields[1].lstrip("*")
        if entry_name == filename and HEX64_RE.fullmatch(digest):
            matches.append(digest.lower())
    if len(matches) != 1:
        raise ValueError(
            f"Expected exactly 1 checksum entry for {filename} in SHA256SUMS.txt, "
            f"found {len(matches)}"
        )
    return matches[0]


def sha256_file(path: Path) -> tuple[str, int]:
    hasher = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_INSTALLER_BYTES:
                raise ValueError(f"Installer exceeds {MAX_INSTALLER_BYTES} bytes: {path}")
            hasher.update(chunk)
    if total <= 0:
        raise ValueError(f"Installer file is empty: {path}")
    return hasher.hexdigest().lower(), total


def verify_manifest_signature(
    manifest_bytes: bytes,
    signature_text: str,
    public_key: bytes | None = None,
) -> None:
    sig_hex = signature_text.strip()
    if not HEX128_RE.fullmatch(sig_hex):
        raise ValueError("SHA256SUMS.txt.sig is not a valid 128-hex Ed25519 signature")
    key_bytes = public_key if public_key is not None else embedded_public_key()
    try:
        Ed25519PublicKey.from_public_bytes(key_bytes).verify(
            bytes.fromhex(sig_hex),
            manifest_bytes,
        )
    except InvalidSignature as exc:
        raise ValueError(
            "SHA256SUMS.txt.sig failed Ed25519 verification against updates.rs public key"
        ) from exc


def verify_signed_release_artifacts(
    *,
    tag: str,
    installer_path: Path,
    manifest_path: Path,
    signature_path: Path,
    public_key: bytes | None = None,
) -> tuple[str, int]:
    valid_tag = validate_tag(tag)
    expected_name = installer_filename(valid_tag)
    if installer_path.name != expected_name:
        raise ValueError(
            f"Installer filename {installer_path.name!r} does not match expected {expected_name!r}"
        )
    manifest_bytes = manifest_path.read_bytes()
    signature_text = signature_path.read_text(encoding="ascii")
    verify_manifest_signature(manifest_bytes, signature_text, public_key=public_key)
    manifest_text = manifest_bytes.decode("utf-8")
    expected_sha256 = parse_manifest_digest(manifest_text, expected_name)
    actual_sha256, size = sha256_file(installer_path)
    if actual_sha256 != expected_sha256:
        raise ValueError(
            f"Installer SHA-256 mismatch: actual={actual_sha256}, manifest={expected_sha256}"
        )
    return expected_sha256, size


def build_release_metadata(
    *,
    tag: str,
    sha256: str,
    installer_size: int,
    notes: str | None = None,
    published_at: str | None = None,
    dataset_id: str | None = None,
    mirror_ready: bool = True,
) -> dict[str, Any]:
    valid_tag = validate_tag(tag)
    if not HEX64_RE.fullmatch(sha256):
        raise ValueError(f"Invalid SHA-256 digest: {sha256!r}")
    if installer_size <= 0 or installer_size > MAX_INSTALLER_BYTES:
        raise ValueError(f"Invalid installer size: {installer_size}")

    version = valid_tag.removeprefix("v")
    filename = installer_filename(valid_tag)
    trimmed_notes = (notes or "").strip()[:MAX_NOTES_CHARS]
    timestamp = (published_at or "").strip() or datetime.now(UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    payload: dict[str, Any] = {
        "schema_version": 1,
        "tag": valid_tag,
        "version": version,
        "published_at": timestamp,
        "installer_name": filename,
        "installer_size": installer_size,
        "sha256": sha256.lower(),
        "notes": trimmed_notes,
        "website_url": WEBSITE_URL,
        "github_release_url": f"{GITHUB_REPO_URL}/releases/tag/{valid_tag}",
        "github_download_url": f"{GITHUB_REPO_URL}/releases/download/{valid_tag}/{filename}",
    }
    if dataset_id and dataset_id.strip():
        valid_dataset = validate_dataset_id(dataset_id)
        payload["mirror_dataset"] = valid_dataset
        payload["mirror_ready"] = bool(mirror_ready)
        if mirror_ready:
            payload["mirror_download_url"] = modelscope_resolve_url(
                valid_dataset, f"releases/{valid_tag}/{filename}"
            )
            payload["mirror_manifest_url"] = modelscope_resolve_url(
                valid_dataset, f"releases/{valid_tag}/SHA256SUMS.txt"
            )
            payload["mirror_signature_url"] = modelscope_resolve_url(
                valid_dataset, f"releases/{valid_tag}/SHA256SUMS.txt.sig"
            )
    else:
        payload["mirror_ready"] = False
    return payload


def build_dataset_readme(metadata: dict[str, Any]) -> str:
    tag = metadata["tag"]
    version = metadata["version"]
    filename = metadata["installer_name"]
    sha256 = metadata["sha256"]
    size_mb = metadata["installer_size"] / (1024 * 1024)
    mirror_url = metadata.get("mirror_download_url") or metadata["github_download_url"]
    return (
        f"# PersonaRadar Windows 官方安装包国内加速镜像\n\n"
        f"本仓库由 [{REPO_OWNER}/{REPO_NAME}]({GITHUB_REPO_URL}) 的 "
        f"GitHub Actions 发布流水线自动同步，"
        f"用于为中国大陆用户提供高速稳定的 Windows x64 安装包下载与桌面端应用内更新加速。\n\n"
        f"- **官方网站**：{WEBSITE_URL}\n"
        f"- **GitHub Releases**：{metadata['github_release_url']}\n"
        f"- **当前最新版本**：`{tag}`（{size_mb:.1f} MB）\n"
        f"- **高速直链**：[{filename}]({mirror_url})\n"
        f"- **SHA-256**：`{sha256}`\n\n"
        f"## 安全校验说明\n\n"
        f"每个版本均附带 `SHA256SUMS.txt` 与离线私钥签发的 `SHA256SUMS.txt.sig`（Ed25519）。\n"
        f"PersonaRadar 桌面更新器只信任通过内置 Ed25519 公钥验签且 SHA-256 严格一致的安装包，"
        f"镜像本身不扩大任何信任边界。\n\n"
        f"```powershell\n"
        f"Get-FileHash .\\{filename} -Algorithm SHA256\n"
        f"# 期望值 ({version}): {sha256}\n"
        f"```\n"
    )


def probe_modelscope_release_ready(
    dataset_id: str,
    tag: str,
    timeout: float = 10.0,
) -> bool:
    """Return True only when manifest, valid signature, and installer exist on ModelScope."""
    valid_dataset = validate_dataset_id(dataset_id)
    valid_tag = validate_tag(tag)
    filename = installer_filename(valid_tag)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _fetch_bounded(rel: str, max_bytes: int) -> bytes | None:
        url = modelscope_resolve_url(valid_dataset, rel)
        req = urllib.request.Request(
            url,
            method="GET",
            headers={"User-Agent": "PersonaRadar-Release-Probe/1.0"},
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                if resp.status not in (200, 206):
                    return None
                data = resp.read(max_bytes + 1)
                if len(data) > max_bytes:
                    return None
                return data
        except (urllib.error.HTTPError, Exception):
            return None

    sig_bytes = _fetch_bounded(f"releases/{valid_tag}/SHA256SUMS.txt.sig", 1024)
    if sig_bytes is None:
        return False
    try:
        sig_text = sig_bytes.decode("ascii").strip()
    except UnicodeDecodeError:
        return False
    if not HEX128_RE.fullmatch(sig_text):
        return False

    manifest_bytes = _fetch_bounded(f"releases/{valid_tag}/SHA256SUMS.txt", 16 * 1024)
    if manifest_bytes is None:
        return False
    try:
        parse_manifest_digest(manifest_bytes.decode("utf-8"), filename)
    except (UnicodeDecodeError, ValueError):
        return False

    installer_url = modelscope_resolve_url(valid_dataset, f"releases/{valid_tag}/{filename}")
    installer_req = urllib.request.Request(
        installer_url,
        method="GET",
        headers={"User-Agent": "PersonaRadar-Release-Probe/1.0", "Range": "bytes=0-0"},
    )
    try:
        with opener.open(installer_req, timeout=timeout) as resp:
            if resp.status not in (200, 206):
                return False
            content_type = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in content_type:
                return False
    except (urllib.error.HTTPError, Exception):
        return False
    return True


def _upload_with_retry(
    api: Any,
    *,
    repo_id: str,
    local_path: Path,
    path_in_repo: str,
    commit_message: str,
    attempts: int = 3,
) -> None:
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            api.upload_file(
                path_or_fileobj=str(local_path),
                path_in_repo=path_in_repo,
                repo_id=repo_id,
                repo_type="dataset",
                commit_message=commit_message,
            )
            print(f"Uploaded {path_in_repo} ({local_path.stat().st_size} bytes)", flush=True)
            return
        except Exception as exc:
            last_error = exc
            print(
                f"Upload attempt {attempt}/{attempts} failed for {path_in_repo}: "
                f"{type(exc).__name__}",
                file=sys.stderr,
                flush=True,
            )
            if attempt < attempts:
                time.sleep(2 * attempt)
    assert last_error is not None
    raise RuntimeError(f"Failed to upload {path_in_repo} to {repo_id}") from last_error


def sync_to_modelscope(
    *,
    dataset_id: str,
    tag: str,
    installer_path: Path,
    manifest_path: Path,
    signature_path: Path,
    notes: str | None = None,
    published_at: str | None = None,
    token: str | None = None,
    update_latest: bool = True,
    public_key: bytes | None = None,
    api: Any | None = None,
) -> dict[str, Any]:
    valid_dataset = validate_dataset_id(dataset_id)
    valid_tag = validate_tag(tag)
    sha256, installer_size = verify_signed_release_artifacts(
        tag=valid_tag,
        installer_path=installer_path,
        manifest_path=manifest_path,
        signature_path=signature_path,
        public_key=public_key,
    )
    metadata = build_release_metadata(
        tag=valid_tag,
        sha256=sha256,
        installer_size=installer_size,
        notes=notes,
        published_at=published_at,
        dataset_id=valid_dataset,
        mirror_ready=True,
    )

    if api is None:
        resolved_token = (token or os.environ.get("MODELSCOPE_TOKEN", "")).strip()
        if not resolved_token:
            raise SystemExit("Set MODELSCOPE_TOKEN before syncing to ModelScope.")
        from modelscope.hub.api import HubApi  # type: ignore[import-not-found]

        api = HubApi()
        api.login(resolved_token)

    filename = metadata["installer_name"]
    with tempfile.TemporaryDirectory(prefix="pr-ms-sync-") as tmp_dir:
        tmp = Path(tmp_dir)
        release_json = tmp / "release.json"
        release_json.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        readme_md = tmp / "README.md"
        readme_md.write_text(build_dataset_readme(metadata), encoding="utf-8")

        # Upload release-scoped artifacts first so latest.json never points to missing files.
        release_uploads = [
            (installer_path, f"releases/{valid_tag}/{filename}", f"Mirror {valid_tag} installer"),
            (
                manifest_path,
                f"releases/{valid_tag}/SHA256SUMS.txt",
                f"Mirror {valid_tag} checksums",
            ),
            (
                signature_path,
                f"releases/{valid_tag}/SHA256SUMS.txt.sig",
                f"Mirror {valid_tag} signature",
            ),
            (release_json, f"releases/{valid_tag}/release.json", f"Mirror {valid_tag} metadata"),
        ]
        for local_file, remote_path, message in release_uploads:
            _upload_with_retry(
                api,
                repo_id=valid_dataset,
                local_path=local_file,
                path_in_repo=remote_path,
                commit_message=message,
            )

        if update_latest:
            _upload_with_retry(
                api,
                repo_id=valid_dataset,
                local_path=release_json,
                path_in_repo="latest.json",
                commit_message=f"Publish {valid_tag} as latest mirror release",
            )
            _upload_with_retry(
                api,
                repo_id=valid_dataset,
                local_path=readme_md,
                path_in_repo="README.md",
                commit_message=f"Update mirror README for {valid_tag}",
            )
    return metadata


def fetch_github_release_json(release_ref: str) -> dict[str, Any]:
    cmd = ["gh", "release", "view"]
    if release_ref != "latest":
        cmd.append(validate_tag(release_ref))
    cmd.extend(["--repo", f"{REPO_OWNER}/{REPO_NAME}", "--json", "tagName,body,publishedAt,assets"])
    raw = subprocess.check_output(cmd, text=True, encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict) or not data.get("tagName"):
        raise RuntimeError("Unexpected response from gh release view")
    return data


def download_github_release_assets(tag: str, dest: Path) -> tuple[Path, Path, Path]:
    valid_tag = validate_tag(tag)
    filename = installer_filename(valid_tag)
    dest.mkdir(parents=True, exist_ok=True)
    for pattern in ("SHA256SUMS.txt", "SHA256SUMS.txt.sig", filename):
        subprocess.run(
            [
                "gh",
                "release",
                "download",
                valid_tag,
                "--repo",
                f"{REPO_OWNER}/{REPO_NAME}",
                "--dir",
                str(dest),
                "--pattern",
                pattern,
                "--clobber",
            ],
            check=True,
        )
    return dest / filename, dest / "SHA256SUMS.txt", dest / "SHA256SUMS.txt.sig"


def export_pages_metadata(
    *,
    release_ref: str,
    output_path: Path,
    dataset_id: str | None = None,
    check_mirror: bool = False,
    public_key: bytes | None = None,
) -> dict[str, Any]:
    release = fetch_github_release_json(release_ref)
    tag = validate_tag(str(release["tagName"]))
    filename = installer_filename(tag)
    assets = {str(a.get("name")): a for a in release.get("assets", []) if isinstance(a, dict)}
    installer_asset = assets.get(filename)
    if not installer_asset:
        raise RuntimeError(f"Release {tag} is missing installer asset {filename}")

    with tempfile.TemporaryDirectory(prefix="pr-pages-meta-") as tmp_dir:
        tmp = Path(tmp_dir)
        for pattern in ("SHA256SUMS.txt", "SHA256SUMS.txt.sig"):
            subprocess.run(
                [
                    "gh",
                    "release",
                    "download",
                    tag,
                    "--repo",
                    f"{REPO_OWNER}/{REPO_NAME}",
                    "--dir",
                    str(tmp),
                    "--pattern",
                    pattern,
                    "--clobber",
                ],
                check=True,
            )
        manifest_bytes = (tmp / "SHA256SUMS.txt").read_bytes()
        signature_text = (tmp / "SHA256SUMS.txt.sig").read_text(encoding="ascii")
        verify_manifest_signature(manifest_bytes, signature_text, public_key=public_key)
        sha256 = parse_manifest_digest(manifest_bytes.decode("utf-8"), filename)

    asset_digest = str(installer_asset.get("digest") or "")
    if (
        asset_digest.startswith("sha256:")
        and asset_digest.removeprefix("sha256:").lower() != sha256
    ):
        raise RuntimeError(
            f"GitHub asset digest {asset_digest} disagrees with signed manifest {sha256}"
        )

    size = int(installer_asset["size"])
    mirror_ready = False
    if dataset_id and dataset_id.strip():
        valid_dataset = validate_dataset_id(dataset_id)
        mirror_ready = (
            probe_modelscope_release_ready(valid_dataset, tag) if check_mirror else True
        )
    metadata = build_release_metadata(
        tag=tag,
        sha256=sha256,
        installer_size=size,
        notes=str(release.get("body") or ""),
        published_at=str(release.get("publishedAt") or ""),
        dataset_id=dataset_id,
        mirror_ready=mirror_ready,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"Exported {output_path} for {tag} (mirror_ready={metadata['mirror_ready']})",
        flush=True,
    )
    return metadata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", default=os.environ.get("MODELSCOPE_DATASET_ID", ""))
    parser.add_argument("--tag", help="Release tag, e.g. v0.2.52")
    parser.add_argument("--installer", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--signature", type=Path)
    parser.add_argument("--notes-file", type=Path)
    parser.add_argument("--published-at")
    parser.add_argument(
        "--from-github-release",
        help="Fetch assets from GitHub Release ('latest' or 'vX.Y.Z')",
    )
    parser.add_argument(
        "--export-pages-metadata",
        type=Path,
        help="Write verified latest.json for the static website without uploading to ModelScope",
    )
    parser.add_argument(
        "--check-mirror",
        action="store_true",
        help="When exporting pages metadata, verify that ModelScope hosts the release files",
    )
    parser.add_argument(
        "--no-update-latest",
        action="store_true",
        help="Upload under releases/<tag>/ without overwriting root latest.json",
    )
    args = parser.parse_args(argv)

    if args.export_pages_metadata:
        export_pages_metadata(
            release_ref=args.from_github_release or args.tag or "latest",
            output_path=args.export_pages_metadata,
            dataset_id=args.dataset or None,
            check_mirror=args.check_mirror,
        )
        return 0

    if not args.dataset:
        parser.error("Provide --dataset or set MODELSCOPE_DATASET_ID.")

    if args.from_github_release:
        release = fetch_github_release_json(args.from_github_release)
        tag = validate_tag(str(release["tagName"]))
        tmp_dir = Path(tempfile.mkdtemp(prefix="pr-gh-mirror-"))
        try:
            installer, manifest, signature = download_github_release_assets(tag, tmp_dir)
            sync_to_modelscope(
                dataset_id=args.dataset,
                tag=tag,
                installer_path=installer,
                manifest_path=manifest,
                signature_path=signature,
                notes=str(release.get("body") or ""),
                published_at=str(release.get("publishedAt") or ""),
                update_latest=not args.no_update_latest,
            )
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return 0

    if not (args.tag and args.installer and args.manifest and args.signature):
        parser.error(
            "Provide --tag, --installer, --manifest, and --signature (or --from-github-release)."
        )
    notes = args.notes_file.read_text(encoding="utf-8") if args.notes_file else ""
    sync_to_modelscope(
        dataset_id=args.dataset,
        tag=args.tag,
        installer_path=args.installer,
        manifest_path=args.manifest,
        signature_path=args.signature,
        notes=notes,
        published_at=args.published_at,
        update_latest=not args.no_update_latest,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
