"""Collect the shipped dependency notices from installed packages and locked crate sources."""

import hashlib
import json
import subprocess
import urllib.request
from collections import defaultdict
from pathlib import Path

from prepare_runtime import BUILD, HERE, ROOT, digest


def write_notices(destination: Path) -> None:
    groups = defaultdict(list)
    texts = {}

    def add(label, folder, license_id):
        files = sorted(
            p
            for p in folder.iterdir()
            if p.is_file()
            and p.name.lower().startswith(("license", "licence", "copying", "notice"))
        )
        contents = "\n\n".join(p.read_text(encoding="utf-8", errors="replace") for p in files)
        body = contents or f"License declared in the package manifest: {license_id}"
        key = hashlib.sha256(body.encode()).hexdigest()
        groups[key].append(label)
        texts[key] = body

    front = ROOT / "frontend"
    visited = set()

    def package(name, parent):
        for directory in (parent, *parent.parents):
            candidate = directory / "node_modules" / name
            if (candidate / "package.json").is_file():
                break
        else:
            return
        path = candidate.resolve()
        if path in visited:
            return
        visited.add(path)
        manifest = json.loads((path / "package.json").read_text(encoding="utf-8"))
        add(f"npm {name} {manifest['version']}", path, manifest.get("license", "See upstream"))
        for dep in manifest.get("dependencies", {}):
            package(dep, path)

    for name in json.loads((front / "package.json").read_text())["dependencies"]:
        package(name, front)
    metadata = subprocess.check_output(
        [
            "cargo",
            "metadata",
            "--locked",
            "--format-version",
            "1",
            "--filter-platform",
            "x86_64-pc-windows-msvc",
            "--features",
            "standalone",
        ],
        cwd=ROOT / "desktop/src-tauri",
    )
    for crate in json.loads(metadata)["packages"]:
        if crate["source"]:
            add(
                f"crate {crate['name']} {crate['version']}",
                Path(crate["manifest_path"]).parent,
                crate["license"],
            )
    with (destination / "desktop-dependencies.txt").open("w", encoding="utf-8") as out:
        for key in sorted(groups, key=lambda k: sorted(groups[k])[0]):
            out.write("\n".join(sorted(groups[key])) + "\n\n" + texts[key] + "\n\n")
    records = json.loads((HERE / "source-assets.json").read_text())
    sources = destination / "sources"
    sources.mkdir()
    import shutil

    for name, (url, checksum) in records.items():
        cache = BUILD / "downloads" / (name + "-sources.tar.gz")
        if not cache.exists() or digest(cache) != checksum:
            urllib.request.urlretrieve(url, cache)
        if digest(cache) != checksum:
            raise ValueError(f"Unexpected {name} source hash")
        shutil.copy2(cache, sources / cache.name)
    shutil.copy2(HERE / "source-assets.json", sources)
