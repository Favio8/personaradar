"""Unit checks for supervisor helpers that protect workspace data. Windows only.

    python -m pytest desktop/distribution/test_supervisor.py
"""

import ctypes
import importlib.util
import os
import sys
from ctypes import wintypes
from pathlib import Path

import pytest

if sys.platform != "win32":
    pytest.skip("The supervisor runs on Windows only", allow_module_level=True)

_spec = importlib.util.spec_from_file_location(
    "personaradar_supervisor", Path(__file__).with_name("supervisor.py")
)
supervisor = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(supervisor)


def _dump(folder: Path, name: str, mtime_ns: int, size: int = 8) -> Path:
    path = folder / name
    path.write_bytes(b"x" * size)
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


def _touch(path: Path, mtime_ns: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


SECOND = 1_000_000_000


def test_backup_is_reused_until_the_workbench_starts_again(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    marker = tmp_path / supervisor.READY_MARKER

    assert supervisor.reusable_backup(backups, "abc", marker) is None

    _touch(marker, 100 * SECOND)
    dump = _dump(backups, "before-abc-1.dump", 200 * SECOND)
    # A failed migration retry finds the dump taken after the last successful start.
    assert supervisor.reusable_backup(backups, "abc", marker) == dump
    # Another revision never matches.
    assert supervisor.reusable_backup(backups, "abcd", marker) is None

    # Once the workbench ran again, the data may have changed, so a new dump is needed.
    _touch(marker, 300 * SECOND)
    assert supervisor.reusable_backup(backups, "abc", marker) is None


def test_empty_dump_is_not_reused(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    _dump(backups, "before-abc-1.dump", 200 * SECOND, size=0)
    assert supervisor.reusable_backup(backups, "abc", tmp_path / "missing") is None


def test_prune_keeps_newest_and_the_protected_dump(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    dumps = [_dump(backups, f"before-r{i}-{i}.dump", (i + 1) * SECOND) for i in range(6)]
    marker = _touch(tmp_path / supervisor.READY_MARKER, 1)
    unrelated = backups / "manual-copy.dump"
    unrelated.write_bytes(b"keep")

    supervisor.prune_backups(backups, keep=3, protect=dumps[0])

    remaining = sorted(path.name for path in backups.iterdir())
    assert remaining == sorted(
        [dumps[0].name, dumps[3].name, dumps[4].name, dumps[5].name, unrelated.name,
         marker.name]
    )


def test_supervisor_mutex_is_visible_to_the_installer() -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenMutexW.restype = wintypes.HANDLE
    kernel.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    synchronize = 0x00100000

    handle = supervisor.hold_supervisor_mutex()
    try:
        assert handle
        opened = kernel.OpenMutexW(synchronize, False, supervisor.SUPERVISOR_MUTEX)
        assert opened, "installer.nsi opens this name with OpenMutexW"
        kernel.CloseHandle(wintypes.HANDLE(opened))
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))
    assert not kernel.OpenMutexW(synchronize, False, supervisor.SUPERVISOR_MUTEX)


def test_model_server_environment_drops_workspace_secrets() -> None:
    env = {
        "PATH": r"C:\Windows", "HTTPS_PROXY": "http://127.0.0.1:7890", "CUDA_VISIBLE_DEVICES": "0",
        "DATABASE_URL": "postgresql://radar:pw@127.0.0.1/postgres",
        "REDIS_URL": "redis://:pw@127.0.0.1/0", "CELERY_BROKER_URL": "redis://:pw@/1",
        "CELERY_RESULT_BACKEND": "redis://:pw@/2", "ADMIN_API_TOKEN": "t",
        "ADMIN_INITIAL_PASSWORD": "p", "ADMIN_SESSION_SECRET": "s",
        "PERSONARADAR_SESSION": "x", "OPENAI_API_KEY": "k", "PGPASSWORD": "pw",
    }
    assert supervisor.public_env(env) == {
        "PATH": r"C:\Windows", "HTTPS_PROXY": "http://127.0.0.1:7890", "CUDA_VISIBLE_DEVICES": "0",
    }


def test_installer_waits_for_the_supervisor_mutex() -> None:
    script = Path(__file__).with_name("installer.nsi").read_text(encoding="utf-8")
    assert f'w "{supervisor.SUPERVISOR_MUTEX}"' in script


def test_dump_database_against_real_postgres(tmp_path: Path, monkeypatch) -> None:
    """Set PERSONARADAR_PG_BIN to a PostgreSQL bin folder, e.g. an installed runtime."""
    import socket
    import subprocess

    bin_dir = os.environ.get("PERSONARADAR_PG_BIN")
    if not bin_dir:
        pytest.skip("PERSONARADAR_PG_BIN is not set")
    pg = Path(bin_dir)
    monkeypatch.setattr(supervisor, "PG", pg)
    cluster = tmp_path / "cluster"
    password = tmp_path / "pw"
    password.write_text("secret\n", encoding="ascii")
    subprocess.run(
        [pg / "initdb.exe", "-D", cluster, "-U", "radar", "--pwfile", password,
         "-A", "scram-sha-256", "-E", "UTF8", "--no-locale"],
        check=True, capture_output=True,
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    subprocess.run(
        [pg / "pg_ctl.exe", "-D", cluster, "-o", f"-p {port} -h 127.0.0.1",
         "-l", tmp_path / "pg.log", "-w", "start"],
        # postgres inherits pg_ctl's handles, so a captured pipe would never close.
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
    )
    try:
        backups = tmp_path / "backups"
        backups.mkdir()
        target = backups / "before-abc-1.dump"
        supervisor.dump_database(target, port, "secret")
        assert target.stat().st_size > 0
        assert not target.with_suffix(".tmp").exists()
        assert supervisor.reusable_backup(backups, "abc", tmp_path / "none") == target

        with pytest.raises(RuntimeError):
            supervisor.dump_database(backups / "before-abc-2.dump", port, "wrong")
        assert not (backups / "before-abc-2.dump").exists()
        assert not (backups / "before-abc-2.tmp").exists()
    finally:
        subprocess.run(
            [pg / "pg_ctl.exe", "-D", cluster, "-m", "fast", "-w", "stop"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
        )
