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


def test_supervisor_mutex_is_visible_to_the_installer(monkeypatch: pytest.MonkeyPatch) -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenMutexW.restype = wintypes.HANDLE
    kernel.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    synchronize = 0x00100000
    # Use a unique name so the test remains isolated even while a live desktop instance runs.
    mutex_name = f"{supervisor.SUPERVISOR_MUTEX}-test-{os.getpid()}"
    monkeypatch.setattr(supervisor, "SUPERVISOR_MUTEX", mutex_name)

    handle = supervisor.hold_supervisor_mutex()
    try:
        assert handle
        opened = kernel.OpenMutexW(synchronize, False, mutex_name)
        assert opened, "installer.nsi opens this name with OpenMutexW"
        kernel.CloseHandle(wintypes.HANDLE(opened))
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))
    assert not kernel.OpenMutexW(synchronize, False, mutex_name)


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


def test_atomic_json_falls_back_to_overwrite_on_winerror_5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "launch-123.json"
    target.write_text('{"phase":"starting"}', encoding="utf-8")
    monkeypatch.setattr(supervisor.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        supervisor.os,
        "replace",
        lambda *_a, **_kw: (_ for _ in ()).throw(PermissionError(13, "Access is denied")),
    )
    with pytest.raises(PermissionError):
        supervisor.atomic_json(target, {"phase": "ready"})

    supervisor.atomic_json(target, {"phase": "ready"}, fallback_overwrite=True)
    assert target.read_text(encoding="utf-8") == '{"phase": "ready"}'
    assert not list(tmp_path.glob(".launch-*.tmp"))


def test_prune_launch_files_keeps_newest_and_protected(tmp_path: Path) -> None:
    files = [_touch(tmp_path / f"launch-{i}.json", (i + 1) * SECOND) for i in range(10)]
    current = files[0]
    stale_tmp = _touch(tmp_path / ".launch-99.json.1.abcd.tmp", 1 * SECOND)
    unrelated = _touch(tmp_path / "credentials.json", 1 * SECOND)

    supervisor.prune_launch_files(tmp_path, keep=3, protect=current)

    remaining = sorted(path.name for path in tmp_path.iterdir())
    assert remaining == sorted(
        [current.name, files[7].name, files[8].name, files[9].name, unrelated.name]
    )
    assert not stale_tmp.exists()


def test_pg_safe_path_handles_ascii_and_chinese_paths(tmp_path: Path) -> None:
    ascii_dir = tmp_path / "ascii_dir"
    ascii_dir.mkdir()
    assert supervisor.pg_safe_path(ascii_dir) == str(ascii_dir)

    cn_dir = tmp_path / "测试用户" / "postgres"
    cn_dir.mkdir(parents=True)
    resolved = supervisor.pg_safe_path(cn_dir)
    assert Path(resolved).resolve() == cn_dir.resolve()


def test_start_with_port_retry_recovers_from_port_conflict() -> None:
    seen_ports: list[int] = []

    class _Proc:
        def __init__(self, code: int | None) -> None:
            self.returncode = code

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.returncode = 1

        def wait(self, timeout: float | None = None) -> int:
            return self.returncode or 0

    def spawn(port: int) -> _Proc:
        seen_ports.append(port)
        # First port simulates bind failure (process exits immediately with code 1).
        return _Proc(1 if len(seen_ports) == 1 else None)

    port, proc = supervisor.start_with_port_retry(
        "api",
        spawn,
        lambda p: p == seen_ports[-1],
        lambda: False,
        attempts=3,
        limit=5,
    )
    assert len(seen_ports) == 2
    assert seen_ports[0] != seen_ports[1]
    assert port == seen_ports[1]
    assert proc.poll() is None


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


def test_real_postgres_initializes_and_starts_under_chinese_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify relative -D + pg_safe_path works under a non-ASCII (Chinese) workspace path."""
    import socket
    import subprocess

    bin_dir = os.environ.get("PERSONARADAR_PG_BIN")
    if not bin_dir:
        pytest.skip("PERSONARADAR_PG_BIN is not set")
    pg = Path(bin_dir)
    monkeypatch.setattr(supervisor, "PG", pg)

    workspace = tmp_path / "测试用户" / "工作区"
    workspace.mkdir(parents=True)
    pg_cwd = supervisor.pg_safe_path(workspace)
    pw = workspace / "init-password.tmp"
    pw.write_text("secret\n", encoding="ascii")
    subprocess.run(
        [pg / "initdb.exe", "-D", "postgres", "-U", "radar", "--pwfile", pw.name,
         "-A", "scram-sha-256", "-E", "UTF8", "--no-locale"],
        cwd=pg_cwd,
        check=True,
        capture_output=True,
    )
    assert (workspace / "postgres" / "PG_VERSION").is_file()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    proc = subprocess.Popen(
        [pg / "postgres.exe", "-D", "postgres", "-h", "127.0.0.1", "-p", str(port),
         "-c", "timezone=UTC"],
        cwd=pg_cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=supervisor.HIDDEN,
    )
    try:
        # Wait for postgres to accept TCP connections on the chosen port.
        def tcp_ready() -> bool:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    return True
            except OSError:
                return False

        supervisor.wait_for(tcp_ready, proc, lambda: False, limit=30)
        backup = workspace / "before-cn-1.dump"
        supervisor.dump_database(backup, port, "secret")
        assert backup.is_file() and backup.stat().st_size > 0
    finally:
        subprocess.run(
            [pg / "pg_ctl.exe", "stop", "-D", "postgres", "-m", "fast", "-w", "-t", "20"],
            cwd=pg_cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)
