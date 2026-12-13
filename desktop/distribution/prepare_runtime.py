"""Build a clean relocatable runtime from pinned Windows x64 releases and uv.lock."""

import argparse
import concurrent.futures
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BUILD = ROOT / "build" / "windows"
ASSETS = json.loads((HERE / "runtime-assets.json").read_text(encoding="utf-8"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download_file(
    url: str,
    target: Path,
    expected_sha256: str,
    *,
    timeout: int = 90,
    attempts: int = 3,
    cache_bust: bool = False,
) -> Path:
    """Download a verified file atomically via a .part file with retries and timeout."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file() and digest(target) == expected_sha256:
        return target
    tmp = target.with_name(target.name + ".part")
    for attempt in range(attempts):
        try:
            request_url = f"{url}?download={int(time.time())}" if cache_bust else url
            with (
                urllib.request.urlopen(request_url, timeout=timeout) as response,
                tmp.open("wb") as out,
            ):
                shutil.copyfileobj(response, out, length=1024 * 1024)
            if digest(tmp) != expected_sha256:
                raise ValueError(f"Unexpected SHA-256 for {target.name}")
            tmp.replace(target)
            return target
        except (OSError, ValueError):
            tmp.unlink(missing_ok=True)
            if attempt == attempts - 1:
                raise
    return target


def download(name):
    repo, tag, filename, expected = ASSETS[name]
    path = BUILD / "downloads" / filename
    already_cached = path.is_file() and digest(path) == expected
    url = f"https://github.com/{repo}/releases/download/{tag}/{urllib.parse.quote(filename)}"
    result = download_file(url, path, expected, timeout=90, attempts=3, cache_bust=True)
    if not already_cached:
        print("Verified", filename, flush=True)
    return result


def unpack(name, archive, destination):
    destination.mkdir(parents=True, exist_ok=True)
    if name == "python":
        with tarfile.open(archive) as tar:
            tar.extractall(destination, filter="data")
        return
    with zipfile.ZipFile(archive) as bundle:
        for item in bundle.infolist():
            file = Path(item.filename)
            if name == "ollama" and not (file == Path("ollama.exe") or file.parent == Path("lib/ollama")
                                         or "license" in file.name.lower()):
                continue
            if not (destination / file).resolve().is_relative_to(destination.resolve()):
                raise ValueError("Invalid archive path")
            bundle.extract(item, destination)


def dependencies():
    lock = ROOT / "backend" / "uv.lock"
    key = hashlib.sha256(lock.read_bytes() + (HERE / "runtime-assets.json").read_bytes()
                         + Path(__file__).read_bytes()).hexdigest()[:16]
    destination = BUILD / ("deps-" + key)
    if destination.exists():
        return destination
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        archives = dict(zip(ASSETS, pool.map(download, ASSETS), strict=True))
    temp = Path(tempfile.mkdtemp(prefix="dependencies-", dir=BUILD))
    for name, archive in archives.items():
        unpack(name, archive, temp / ("extracted-" + name))
    for name, program in (("python", "python.exe"), ("postgres", "initdb.exe"), ("redis", "redis-server.exe"), ("ollama", "ollama.exe")):
        binary = next((temp / ("extracted-" + name)).rglob(program))
        src = binary.parent.parent if name == "postgres" else binary.parent
        src.rename(temp / name)
    uv = next((temp / "extracted-uv").rglob("uv.exe"))
    requirements = temp / "requirements.txt"
    # GPT Researcher is an optional multi-user provider. The personal workspace
    # searches with the project's own source clients.
    subprocess.run([uv, "export", "--locked", "--no-dev", "--no-emit-project", "--prune", "gpt-researcher",
                    "--format", "requirements-txt", "--output-file", requirements], cwd=ROOT / "backend",
                   stdout=subprocess.DEVNULL, check=True)
    python = temp / "python" / "python.exe"
    subprocess.run([python, "-I", "-m", "pip", "--isolated", "install", "--no-deps", "--no-compile",
                    "--require-hashes", "-r", requirements], check=True)
    for path in temp.glob("extracted-*"):
        shutil.rmtree(path)
    temp.rename(destination)
    return destination


def prepare():
    BUILD.mkdir(parents=True, exist_ok=True)
    deps = dependencies()
    stage = Path(tempfile.mkdtemp(prefix="payload-", dir=BUILD))
    runtime = stage / "runtime"
    # Hard links are only a build optimization; the installer embeds file bytes.
    shutil.copytree(deps, runtime, copy_function=os.link, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    app = runtime / "backend"
    for folder in ("app", "alembic"):
        shutil.copytree(ROOT / "backend" / folder, app / folder, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "data", ".env*"))
    shutil.copy2(ROOT / "backend/alembic.ini", app / "alembic.ini")
    shutil.copy2(HERE / "supervisor.py", runtime)
    shutil.copy2(HERE / "runtime-assets.json", runtime)
    (BUILD / "payload-path.txt").write_text(str(stage), encoding="utf-8")
    print(stage, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--download-only", action="store_true")
    args = parser.parse_args()
    if args.download_only:
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(download, ASSETS))
    else:
        prepare()
