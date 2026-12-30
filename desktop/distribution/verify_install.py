"""Exercise an installed payload twice with a fresh data directory and no development PATH."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


def request(url, method="GET", data=None):
    req = urllib.request.Request(
        url,
        method=method,
        headers={"Content-Type": "application/json"},
        data=json.dumps(data).encode() if data is not None else None,
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=15) as r:
        return json.load(r)


def _read_state_record(state: Path, fallback: dict | None = None) -> dict:
    """Read launch state JSON, tolerating transient Windows sharing or partial-write races."""
    default = {} if fallback is None else fallback
    if not state.exists():
        return default
    try:
        data = json.loads(state.read_text(encoding="utf-8"))
    except (PermissionError, FileNotFoundError, json.JSONDecodeError):
        return default
    return data if isinstance(data, dict) else default


def run(runtime, workspace, write, private_models=True):
    python = runtime / "python/python.exe"
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "USERNAME",
            "TEMP",
            "TMP",
            "COMSPEC",
            "PATHEXT",
            "HOMEDRIVE",
            "HOMEPATH",
            "PROGRAMDATA",
            "SYSTEMDRIVE",
            "COMPUTERNAME",
        }
    }
    env.update(PATH=str(Path(env["SYSTEMROOT"]) / "System32"))
    if private_models:
        env["PERSONARADAR_PRIVATE_OLLAMA"] = "1"
    flags = subprocess.CREATE_NO_WINDOW
    owner = subprocess.Popen(
        [python, "-I", "-c", "import time; time.sleep(420)"], env=env, creationflags=flags
    )
    state = workspace / f"launch-{owner.pid}.json"
    proc = subprocess.Popen(
        [
            python,
            "-I",
            "-B",
            "-X",
            "utf8",
            runtime / "supervisor.py",
            "--data",
            workspace,
            "--parent",
            str(owner.pid),
            "--state",
            state,
        ],
        env=env,
        creationflags=flags,
    )
    try:
        record: dict = {}
        previous = None
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            record = _read_state_record(state, fallback=record)
            if record.get("detail") != previous:
                previous = record.get("detail")
                print(previous, flush=True)
            if record.get("phase") == "failed" or proc.poll() is not None:
                raise RuntimeError(f"Workspace startup failed. See {workspace}")
            if record.get("phase") == "ready":
                break
            time.sleep(0.4)
        else:
            raise TimeoutError("Workspace did not become ready")
        base = record["base"]
        assert request(base + "/ready")["status"] == "ready"
        assert request(base + "/api/workspace")["single_user_mode"]
        while record.get("background_status") == "starting" and time.monotonic() < deadline:
            time.sleep(0.4)
            record = _read_state_record(state, fallback=record)
            if record.get("phase") == "failed" or proc.poll() is not None:
                raise RuntimeError(f"Workspace stopped during background startup. See {workspace}")
        if record.get("background_status", "ready") != "ready":
            raise RuntimeError(f"Background services did not become ready. See {workspace}")
        models = request(base + "/api/member/workspace-settings/local-models")
        assert models["available"] and len(models["models"]) == 2
        assert models["engine"] == ("bundled" if private_models else "system")
        if private_models:
            assert all(not m["installed"] for m in models["models"])
        route = base + "/api/member/research-directions"
        if write and not any(d["name"] == "独立安装验收" for d in request(route)["items"]):
            created = request(
                route,
                "POST",
                {
                    "name": "独立安装验收",
                    "description": "在隔离资料库中验证安装后编辑资料与再次启动的数据保留。",
                },
            )
            assert created["id"]
        assert any(d["name"] == "独立安装验收" for d in request(route)["items"])
        try:
            request(base.rsplit("/", 1)[0] + "/api/member/profile")
        except urllib.error.HTTPError as error:
            assert error.code == 404
        else:
            raise AssertionError("Unscoped requests reached the personal API")
        print(
            "Verified database, broker, worker, API, bundled Ollama and persisted profile.",
            flush=True,
        )
    finally:
        owner.terminate()
        owner.wait(timeout=10)
        proc.wait(timeout=150)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument(
        "--require-existing-profile",
        action="store_true",
        help="Check an upgraded acceptance workspace without recreating its test direction.",
    )
    parser.add_argument(
        "--system-ollama",
        action="store_true",
        help="Require a compatible running system Ollama and verify reuse.",
    )
    args = parser.parse_args()
    if args.require_existing_profile and (
        not args.workspace or not (args.workspace / ".personaradar-acceptance-v1").is_file()
    ):
        parser.error("Upgrade verification requires a previously verified acceptance workspace.")
    workspace = args.workspace or Path(tempfile.mkdtemp(prefix="PersonaRadar 安装验收 "))
    workspace.mkdir(parents=True, exist_ok=True)
    marker = workspace / ".personaradar-acceptance-v1"
    if not marker.is_file() and any(workspace.iterdir()):
        raise SystemExit(
            "Choose an empty acceptance directory, not an existing personal workspace."
        )
    marker.touch(exist_ok=True)
    print(workspace, flush=True)
    if not args.require_existing_profile:
        run(args.runtime.resolve(), workspace.resolve(), True, not args.system_ollama)
    run(args.runtime.resolve(), workspace.resolve(), False, not args.system_ollama)
