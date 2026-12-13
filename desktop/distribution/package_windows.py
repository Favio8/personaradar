"""Create the current-user Windows installer. Build tools are required only on this machine."""

import argparse
import json
import os
import shutil
import struct
import subprocess
import zipfile
from pathlib import Path

from notices import write_notices
from prepare_runtime import BUILD, HERE, ROOT, digest, download, download_file, prepare

WEBVIEW_URL = (
    "https://msedge.sf.dl.delivery.mp.microsoft.com/filestreamingservice/files/"
    "9b528ab8-af1b-4197-aff0-5f4ef619d36e/MicrosoftEdgeWebview2Setup.exe"
)
WEBVIEW_HASH = "32b9a5803be0d338b20f3faf9bd0932bead82320158c03d3807eddca081494b4"


def runtime_inputs_digest():
    """Hash every source file that ends up in runtime.zip besides pinned downloads.

    --reuse-runtime compares this with the value recorded when runtime.zip was
    built, so a UI-only build can never ship an older supervisor or backend.
    """
    import hashlib

    files = [
        HERE / "supervisor.py",
        HERE / "runtime-assets.json",
        HERE / "source-assets.json",
        HERE / "prepare_runtime.py",
        HERE / "notices.py",
        HERE / "package_windows.py",
        HERE / "README.zh.md",
        HERE / "THIRD-PARTY.md",
        HERE / "DISTRIBUTION.zh.md",
        ROOT / "backend/alembic.ini",
        ROOT / "backend/uv.lock",
        ROOT / "frontend/package.json",
        ROOT / "frontend/pnpm-lock.yaml",
        ROOT / "desktop/src-tauri/Cargo.lock",
    ]
    for folder in ("backend/app", "backend/alembic", "desktop/distribution/notices"):
        files += [
            path for path in (ROOT / folder).rglob("*")
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
            and not path.name.startswith(".env")
        ]
    total = hashlib.sha256()
    for path in sorted(set(files)):
        total.update(path.relative_to(ROOT).as_posix().encode() + b"\0")
        total.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return total.hexdigest()


INPUTS_RECORD = BUILD / "runtime.inputs"


def reusable_runtime():
    path = BUILD / "runtime.zip"
    recorded = INPUTS_RECORD.read_text(encoding="utf-8").strip() if INPUTS_RECORD.is_file() else ""
    if not path.is_file() or recorded != runtime_inputs_digest():
        raise SystemExit(
            "runtime.zip is missing or was built from different backend or supervisor "
            "sources. Run without --reuse-runtime."
        )
    return path


def archive():
    prepare()
    stage = Path((BUILD / "payload-path.txt").read_text(encoding="utf-8"))
    shutil.copytree(HERE / "notices", stage / "notices")
    write_notices(stage / "notices")
    shutil.copy2(HERE / "README.zh.md", stage / "README-zh.md")
    shutil.copy2(HERE / "THIRD-PARTY.md", stage / "THIRD-PARTY.md")
    shutil.copy2(HERE / "DISTRIBUTION.zh.md", stage / "DISTRIBUTION-zh.md")
    # PostgreSQL and some Python extension modules import the Microsoft CRT.
    # Install it app-local so a machine without Visual Studio or an admin-
    # installed redist can load exactly the same binaries as the build machine.
    ollama_archive = download("ollama")
    with zipfile.ZipFile(ollama_archive) as upstream:
        for name in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
            content = upstream.read("lib/ollama/cuda_v12/" + name)
            for directory in ("runtime/python", "runtime/postgres/bin"):
                target = stage / directory / name
                temp = target.with_suffix(".new")
                temp.write_bytes(content)
                temp.replace(target)
    requirements = stage / "runtime/requirements.txt"
    lines = requirements.read_text(encoding="utf-8").splitlines()
    # The cached dependency file is hard-linked. Replace only the staged copy.
    requirements.unlink()
    requirements.write_text(
        "\n".join(line for line in lines if not line.startswith("#")) + "\n", encoding="utf-8"
    )
    path = BUILD / "runtime.zip"
    tmp = BUILD / "runtime.in-progress.zip"
    inputs = runtime_inputs_digest()
    entries = ("runtime", "notices", "README-zh.md", "DISTRIBUTION-zh.md", "THIRD-PARTY.md")
    excluded_prefixes = ("runtime/python/Scripts", "runtime/python/Lib/test")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        for entry in entries:
            target = stage / entry
            if target.is_file():
                bundle.write(target, entry)
                continue
            for item in sorted(target.rglob("*")):
                if item.is_dir():
                    continue
                rel = item.relative_to(stage).as_posix()
                if "__pycache__" in item.parts or any(
                    rel == prefix or rel.startswith(prefix + "/") for prefix in excluded_prefixes
                ):
                    continue
                bundle.write(item, rel)
    tmp.replace(path)
    INPUTS_RECORD.write_text(inputs + "\n", encoding="ascii")
    return path


def build_desktop():
    front = ROOT / "frontend"
    subprocess.run(["node", "node_modules/typescript/bin/tsc", "-b"], cwd=front, check=True)
    subprocess.run(
        ["node", "node_modules/vite/bin/vite.js", "build", "--config", "vite.config.ts"],
        cwd=front,
        check=True,
    )
    subprocess.run(
        [
            "cargo",
            "tauri",
            "build",
            "--no-bundle",
            "--features",
            "standalone",
            "--config",
            "../distribution/tauri.release.json",
        ],
        cwd=ROOT / "desktop/src-tauri",
        check=True,
    )
    return ROOT / "desktop/src-tauri/target/release/personaradar-desktop.exe"


def pe_imported_dlls(executable: Path) -> set[str]:
    """Return lowercased DLL names from a PE executable's import directory."""
    data = executable.read_bytes()
    if len(data) < 0x40 or data[:2] != b"MZ":
        return set()
    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe_offset : pe_offset + 4] != b"PE\0\0":
        return set()
    num_sections = struct.unpack_from("<H", data, pe_offset + 6)[0]
    opt_size = struct.unpack_from("<H", data, pe_offset + 20)[0]
    opt_offset = pe_offset + 24
    magic = struct.unpack_from("<H", data, opt_offset)[0]
    import_dir_offset = opt_offset + (120 if magic == 0x20B else 104)
    import_rva, _import_size = struct.unpack_from("<II", data, import_dir_offset)
    if not import_rva:
        return set()
    sections = []
    sec_offset = opt_offset + opt_size
    for index in range(num_sections):
        entry = sec_offset + index * 40
        vsize, vaddr, rsize, rptr = struct.unpack_from("<IIII", data, entry + 8)
        sections.append((vaddr, max(vsize, rsize), rptr))

    def rva_to_offset(rva: int) -> int | None:
        for vaddr, span, rptr in sections:
            if vaddr <= rva < vaddr + span:
                return rptr + (rva - vaddr)
        return None

    cursor = rva_to_offset(import_rva)
    if cursor is None:
        return set()
    dlls: set[str] = set()
    while cursor + 20 <= len(data):
        orig_first, timestamp, forwarder, name_rva, first_thunk = struct.unpack_from(
            "<IIIII", data, cursor
        )
        if not any((orig_first, timestamp, forwarder, name_rva, first_thunk)):
            break
        name_off = rva_to_offset(name_rva)
        if name_off is not None:
            end = data.find(b"\0", name_off)
            if end != -1:
                dlls.add(data[name_off:end].decode("ascii", errors="ignore").lower())
        cursor += 20
    return dlls


def installer(payload, executable):
    version = json.loads((HERE / "tauri.release.json").read_text(encoding="utf-8"))["version"]
    output = ROOT / "dist/windows" / f"PersonaRadar-{version}-Windows-x64-Setup.exe"
    output.parent.mkdir(parents=True, exist_ok=True)
    webview = download_file(
        WEBVIEW_URL,
        BUILD / "downloads/MicrosoftEdgeWebview2Setup.exe",
        WEBVIEW_HASH,
    )
    nsis = shutil.which("makensis.exe")
    if not nsis:
        for path in (
            Path(os.environ["LOCALAPPDATA"]) / "tauri/NSIS/makensis.exe",
            Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "NSIS/makensis.exe",
        ):
            if path.is_file():
                nsis = str(path)
                break
    if not nsis:
        raise SystemExit("Install NSIS 3 on the build machine or add makensis.exe to PATH.")
    nsis_args = [
        nsis,
        "/V2",
        "/INPUTCHARSET",
        "UTF8",
        f"/DAPP_VERSION={version}",
        f"/DOUTPUT={output}",
        f"/DWEBVIEW={webview}",
        f"/DPAYLOAD={payload}",
        f"/DDESKTOP_EXE={executable}",
    ]
    if "webview2loader.dll" in pe_imported_dlls(executable):
        loader_dll = executable.with_name("WebView2Loader.dll")
        if not loader_dll.is_file():
            raise SystemExit(
                f"{executable.name} dynamically imports WebView2Loader.dll, "
                f"but {loader_dll} was not found."
            )
        nsis_args.append(f"/DWEBVIEW2_LOADER={loader_dll}")
    nsis_args.append(HERE / "installer.nsi")
    subprocess.run(nsis_args, check=True)
    (output.parent / "SHA256SUMS.txt").write_text(
        digest(output) + "  " + output.name + "\n", encoding="ascii"
    )
    print(output, output.stat().st_size, "bytes", flush=True)


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument(
        "--reuse-runtime",
        action="store_true",
        help="Reuse a previously verified runtime.zip for a UI-only change.",
    )
    options = args.parse_args()
    if not (ROOT / "frontend/node_modules/typescript/bin/tsc").is_file():
        pnpm = shutil.which("pnpm.cmd") or shutil.which("pnpm")
        if not pnpm:
            raise SystemExit("Install pnpm on the build machine before packaging.")
        subprocess.run([pnpm, "install", "--frozen-lockfile"], cwd=ROOT/"frontend", check=True)
    installer(reusable_runtime() if options.reuse_runtime else archive(), build_desktop())
