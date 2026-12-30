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


def test_managed_pg_ctl_detects_real_pid_and_stops_cluster(tmp_path, monkeypatch):
    import socket
    import subprocess

    bin_dir = os.environ.get("PERSONARADAR_PG_BIN")
    if not bin_dir:
        pytest.skip("PERSONARADAR_PG_BIN is not set")
    pg = Path(bin_dir)
    monkeypatch.setattr(supervisor, "PG", pg)
    cluster = tmp_path / "postgres"
    logs = tmp_path / "logs"
    logs.mkdir()
    subprocess.run(
        [pg / "initdb.exe", "-D", cluster, "-U", "radar", "-A", "trust",
         "-E", "UTF8", "--no-locale", "--no-sync"],
        check=True, capture_output=True, timeout=60,
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    try:
        proc = supervisor._spawn_pg_via_pg_ctl(cluster, tmp_path, port, logs, lambda: False)
        assert proc.poll() is None
        assert supervisor._read_live_postgres_pid(cluster, expected_port=port) == proc.pid
        assert supervisor._read_live_postgres_pid(cluster, expected_port=port + 1) is None
        supervisor.stop_postgres(cluster, tmp_path, proc)
        assert proc.poll() is not None
        assert not (cluster / "postmaster.pid").exists()
    finally:
        if (cluster / "postmaster.pid").is_file():
            subprocess.run(
                [pg / "pg_ctl.exe", "stop", "-D", cluster, "-m", "fast", "-w"],
                check=True, capture_output=True, timeout=65,
            )


def test_cleanup_stale_postmaster_pid_removes_non_postgres_and_keeps_live_postgres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = tmp_path / "postgres"
    cluster.mkdir()
    pid_file = cluster / "postmaster.pid"

    # Nothing to clean when absent.
    assert supervisor.cleanup_stale_postmaster_pid(cluster) is False

    # Current Python process PID is alive, but is NOT postgres.exe -> stale (PID recycled).
    pid_file.write_text(f"{os.getpid()}\nC:/data/postgres\n", encoding="utf-8")
    assert supervisor.cleanup_stale_postmaster_pid(cluster) is True
    assert not pid_file.exists()

    # Malformed postmaster.pid -> removed.
    pid_file.write_text("not-a-pid\n", encoding="utf-8")
    assert supervisor.cleanup_stale_postmaster_pid(cluster) is True
    assert not pid_file.exists()

    # Live postgres.exe matching PID -> preserved.
    pid_file.write_text("424242\nC:/data/postgres\n", encoding="utf-8")
    monkeypatch.setattr(supervisor, "_is_postgres_pid", lambda pid: pid == 424242)
    assert supervisor.cleanup_stale_postmaster_pid(cluster) is False
    assert pid_file.is_file()


def test_stop_postgres_escalates_fast_immediate_terminate_kill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    cluster = tmp_path / "postgres"
    cluster.mkdir()

    class _FakeProc:
        def __init__(self, *, exit_on_terminate: bool = True) -> None:
            self.code: int | None = None
            self.terminated = False
            self.killed = False
            self.exit_on_terminate = exit_on_terminate

        def poll(self) -> int | None:
            return self.code

        def wait(self, timeout: float | None = None) -> int:
            if self.code is None:
                raise subprocess.TimeoutExpired(cmd="postgres", timeout=timeout or 5)
            return self.code

        def terminate(self) -> None:
            self.terminated = True
            if self.exit_on_terminate:
                self.code = 1

        def kill(self) -> None:
            self.killed = True
            self.code = 9

    # Case 1: fast fails with non-zero exit code, immediate succeeds.
    calls: list[tuple[list[str], dict[str, str], int]] = []
    proc1 = _FakeProc()

    def _run_immediate_ok(cmd, *, cwd, env, capture_output, creationflags, timeout):
        calls.append(([str(part) for part in cmd], env, timeout))
        if "-m" in cmd and cmd[cmd.index("-m") + 1] == "fast":
            return subprocess.CompletedProcess(cmd, 1, b"", b"pg_ctl: server does not shut down\n")
        proc1.code = 0
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(supervisor.subprocess, "run", _run_immediate_ok)
    supervisor.stop_postgres(cluster, str(tmp_path), proc1)
    assert len(calls) == 2
    assert "-m" in calls[0][0] and calls[0][0][calls[0][0].index("-m") + 1] == "fast"
    assert calls[0][0][calls[0][0].index("-t") + 1] == "35"
    assert calls[0][2] == 40
    assert calls[0][1]["LC_ALL"] == "C" and calls[0][1]["PGCLIENTENCODING"] == "UTF8"
    assert calls[1][0][calls[1][0].index("-m") + 1] == "immediate"
    assert calls[1][0][calls[1][0].index("-t") + 1] == "10"
    assert not proc1.terminated and not proc1.killed

    # Case 2: fast times out and immediate fails -> falls back to terminate then kill.
    proc2 = _FakeProc(exit_on_terminate=False)

    def _run_both_fail(cmd, *, cwd, env, capture_output, creationflags, timeout):
        if "-m" in cmd and cmd[cmd.index("-m") + 1] == "fast":
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)
        return subprocess.CompletedProcess(cmd, 1, b"", b"immediate failed\n")

    monkeypatch.setattr(supervisor.subprocess, "run", _run_both_fail)
    supervisor.stop_postgres(cluster, str(tmp_path), proc2)
    assert proc2.terminated is True
    assert proc2.killed is True


def test_installer_extracts_ascii_runtime_via_powershell_zipfile() -> None:
    nsi = Path(__file__).with_name("installer.nsi").read_text(encoding="utf-8")
    pkg = Path(__file__).with_name("package_windows.py").read_text(encoding="utf-8")
    assert "tar.exe" not in nsi
    assert "[System.IO.Compression.ZipFile]::ExtractToDirectory" in nsi
    assert "使用说明.md" not in pkg
    assert "分发说明.md" not in pkg
    assert "README-zh.md" in pkg
    assert "DISTRIBUTION-zh.md" in pkg


def test_installer_checks_webview2_zero_version_and_retries_rmdir() -> None:
    nsi = Path(__file__).with_name("installer.nsi").read_text(encoding="utf-8")
    assert '"0.0.0.0"' in nsi
    assert '!macro RemoveDirRetry dir' in nsi
    assert '!insertmacro RemoveDirRetry "$INSTDIR\\app.previous"' in nsi
    assert '!insertmacro RemoveDirRetry "$INSTDIR\\app.new"' in nsi


def test_service_restart_tracker_backoff_and_sliding_window() -> None:
    tracker = supervisor.ServiceRestartTracker(
        backoff=(2.0, 5.0, 15.0, 30.0, 60.0),
        window_seconds=600.0,
    )
    t = 1000.0
    expected_delays = [2.0, 5.0, 15.0, 30.0, 60.0]
    for delay in expected_delays:
        got = tracker.record_crash("worker", t)
        assert got == delay
        assert tracker.is_scheduled("worker")
        assert not tracker.due_for_restart("worker", t + delay - 0.1)
        assert tracker.due_for_restart("worker", t + delay)
        tracker.consume_retry("worker")
        assert not tracker.is_scheduled("worker")
        t += delay + 1.0

    # 6th crash inside the 10-minute window exhausts restarts.
    assert tracker.record_crash("worker", t) is None
    assert tracker.is_exhausted("worker")
    assert not tracker.is_scheduled("worker")

    # Once the entire window slides past the recorded crashes, restarts resume from 2.0s.
    t += 601.0
    assert tracker.record_crash("worker", t) == 2.0
    assert not tracker.is_exhausted("worker")


def test_run_beat_recovers_from_corrupted_schedule_files(tmp_path: Path) -> None:
    import pickle

    schedule = tmp_path / "beat-schedule"
    sidecars = [
        tmp_path / "beat-schedule",
        tmp_path / "beat-schedule.dat",
        tmp_path / "beat-schedule.dir",
        tmp_path / "beat-schedule.bak",
    ]
    for path in sidecars:
        path.write_bytes(b"corrupted-bytes")
    unrelated = tmp_path / "other.db"
    unrelated.write_bytes(b"keep")

    calls: list[list[str]] = []

    class _FakeCelery:
        def start(self, argv: list[str]) -> None:
            calls.append(argv)
            if len(calls) == 1:
                raise pickle.UnpicklingError("corrupt schedule")

    supervisor.run_beat(_FakeCelery(), schedule)
    assert len(calls) == 2
    assert all(not path.exists() for path in sidecars)
    assert unrelated.is_file()


def test_broadcast_celery_shutdown_skips_when_redis_is_dead() -> None:
    class _Proc:
        def __init__(self, code: int | None) -> None:
            self._code = code

        def poll(self) -> int | None:
            return self._code

    broadcasts: list[tuple[str, list[str], int]] = []

    class _Control:
        def broadcast(self, command: str, *, destination: list[str], timeout: int) -> None:
            broadcasts.append((command, destination, timeout))

    class _FakeApp:
        control = _Control()

    # Redis has exited -> must skip broadcast.
    handles_dead_redis = {"worker": _Proc(None), "redis": _Proc(1)}
    assert (
        supervisor.broadcast_celery_shutdown(
            handles_dead_redis, "reader-abc@desktop", celery_app=_FakeApp()
        )
        is False
    )
    assert broadcasts == []

    # Redis is alive and worker is alive -> broadcasts with timeout=2.
    handles_alive = {"worker": _Proc(None), "redis": _Proc(None)}
    assert (
        supervisor.broadcast_celery_shutdown(
            handles_alive, "reader-abc@desktop", celery_app=_FakeApp()
        )
        is True
    )
    assert broadcasts == [
        (
            "shutdown",
            [
                "reader-abc@desktop",
                "interactive-reader-abc@desktop",
                "news-reader-abc@desktop",
            ],
            2,
        )
    ]


def test_make_stopping_honors_stop_request_file(tmp_path: Path) -> None:
    parent_dead = False
    stopping = supervisor.make_stopping(lambda: parent_dead, tmp_path)
    assert stopping() is False

    stop_file = tmp_path / supervisor.STOP_REQUEST_FILE
    stop_file.write_text("restart\n", encoding="utf-8")
    assert stopping() is True

    stop_file.unlink()
    assert stopping() is False

    parent_dead = True
    assert stopping() is True


def test_start_bundled_ollama_retries_port_and_handles_degraded_failure(
    tmp_path: Path,
) -> None:
    seen_hosts: list[str] = []

    class _Proc:
        def __init__(self, code: int | None) -> None:
            self.returncode = code

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.returncode = 1

        def wait(self, timeout: float | None = None) -> int:
            return self.returncode or 0

    def fake_start(name, args, *, extra=None, private=False):
        assert name == "ollama"
        assert private is True
        assert extra is not None
        seen_hosts.append(extra["OLLAMA_HOST"])
        # First attempt simulates port conflict (exits immediately with code 1).
        return _Proc(1 if len(seen_hosts) == 1 else None)

    used_ports: set[int] = set()
    port, proc = supervisor.start_bundled_ollama(
        fake_start,
        lambda p: f"http://127.0.0.1:{p}" == seen_hosts[-1],
        lambda: False,
        tmp_path / "models",
        used_ports,
        attempts=3,
        limit=5,
    )
    assert len(seen_hosts) == 2
    assert seen_hosts[0] != seen_hosts[1]
    assert port is not None and port in used_ports
    assert proc is not None and proc.poll() is None

    # All attempts failing returns (None, None) so API can still boot degraded.
    def always_fail(name, args, *, extra=None, private=False):
        return _Proc(1)

    fail_port, fail_proc = supervisor.start_bundled_ollama(
        always_fail,
        lambda _p: False,
        lambda: False,
        tmp_path / "models",
        used_ports,
        attempts=2,
        limit=2,
    )
    assert fail_port is None
    assert fail_proc is None


def test_choose_ollama_isolates_store_when_incompatible_system_ollama_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PERSONARADAR_PRIVATE_OLLAMA", raising=False)
    system_store = tmp_path / "system-ollama"
    manifest = system_store / "manifests/registry.ollama.ai/openbmb/minicpm5-2b/2b"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("OLLAMA_MODELS", str(system_store))
    monkeypatch.setattr(supervisor, "system_ollama_models", lambda _h: (False, set()))

    # Incompatible system Ollama running -> must NOT share system_store.
    monkeypatch.setattr(supervisor, "_is_ollama_running", lambda _h: True)
    chosen_running = supervisor.choose_ollama(
        tmp_path / "ws",
        "openbmb/minicpm5-2b:2b",
        "openbmb/minicpm-v4.7:1b",
        host="http://127.0.0.1:11434",
    )
    assert chosen_running == tmp_path / "ws" / "models"

    # System Ollama stopped -> reusing on-disk system_store is allowed.
    monkeypatch.setattr(supervisor, "_is_ollama_running", lambda _h: False)
    chosen_stopped = supervisor.choose_ollama(
        tmp_path / "ws",
        "openbmb/minicpm5-2b:2b",
        "openbmb/minicpm-v4.7:1b",
        host="http://127.0.0.1:11434",
    )
    assert chosen_stopped == system_store


def test_dump_database_honors_stopping_and_cleans_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backup = tmp_path / "before-r1-1.dump"
    started = []

    class _HangingProc:
        def __init__(self) -> None:
            self.returncode: int | None = None
            self.terminated = False

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.terminated = True
            self.returncode = 1

        def kill(self) -> None:
            self.returncode = 9

        def wait(self, timeout: float | None = None) -> int:
            return self.returncode or 0

    proc = _HangingProc()

    def fake_popen(cmd, **kwargs):
        started.append((cmd, kwargs.get("env")))
        return proc

    monkeypatch.setattr(supervisor.subprocess, "Popen", fake_popen)
    with pytest.raises(InterruptedError):
        supervisor.dump_database(backup, 5432, "secret", stopping=lambda: True, timeout=5)
    assert proc.terminated is True
    assert not backup.exists()
    assert not backup.with_suffix(".tmp").exists()
    assert started[0][1]["LC_ALL"] == "C"
    assert started[0][1]["PGCLIENTENCODING"] == "UTF8"


def test_download_file_uses_atomic_part_with_retries_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib
    import io

    dist_dir = str(Path(__file__).resolve().parent)
    if dist_dir not in sys.path:
        sys.path.insert(0, dist_dir)
    import prepare_runtime

    payload = b"verified-installer-payload"
    expected = hashlib.sha256(payload).hexdigest()
    target = tmp_path / "nested" / "downloads" / "asset.bin"
    calls = 0

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.close()

    def flaky_urlopen(url: str, timeout: int = 0):
        nonlocal calls
        calls += 1
        assert timeout == 15
        if calls == 1:
            raise OSError("transient network reset")
        return _Resp(payload)

    monkeypatch.setattr(prepare_runtime.urllib.request, "urlopen", flaky_urlopen)
    result = prepare_runtime.download_file(
        "https://example.invalid/asset.bin", target, expected, timeout=15, attempts=3
    )
    assert result == target
    assert target.read_bytes() == payload
    assert calls == 2
    assert not target.with_name(target.name + ".part").exists()

    # Checksum mismatch removes .part and raises ValueError.
    bad_target = tmp_path / "nested" / "bad.bin"
    monkeypatch.setattr(
        prepare_runtime.urllib.request, "urlopen", lambda _u, timeout=0: _Resp(b"corrupt")
    )
    with pytest.raises(ValueError, match="Unexpected SHA-256"):
        prepare_runtime.download_file(
            "https://example.invalid/bad.bin", bad_target, expected, attempts=1
        )
    assert not bad_target.exists()
    assert not bad_target.with_name(bad_target.name + ".part").exists()


def test_packaging_scripts_harden_inputs_downloads_and_utf8_reads() -> None:
    dist_dir = Path(__file__).resolve().parent
    if str(dist_dir) not in sys.path:
        sys.path.insert(0, str(dist_dir))
    import package_windows

    digest_hex = package_windows.runtime_inputs_digest()
    assert len(digest_hex) == 64

    pkg_text = (dist_dir / "package_windows.py").read_text(encoding="utf-8")
    for expected_input in (
        "prepare_runtime.py",
        "notices.py",
        "source-assets.json",
        "package_windows.py",
        "frontend/package.json",
        "frontend/pnpm-lock.yaml",
        "desktop/src-tauri/Cargo.lock",
        'download("ollama")',
    ):
        assert expected_input in pkg_text

    for filename in ("package_windows.py", "prepare_runtime.py", "notices.py"):
        text = (dist_dir / filename).read_text(encoding="utf-8")
        assert "urlretrieve" not in text
        assert ".read_text()" not in text


def test_pid_process_monitors_and_terminates_live_child() -> None:
    import subprocess

    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(10)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=supervisor.HIDDEN,
    )
    try:
        monitor = supervisor._PidProcess(child.pid)
        assert monitor.poll() is None
        monitor.terminate()
        code = monitor.wait(timeout=5)
        assert code == 1
        assert monitor.poll() == 1
        child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)


def test_spawn_pg_via_pg_ctl_returns_pid_monitor_and_handles_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cluster = tmp_path / "postgres"
    cluster.mkdir()
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    captured: list[tuple[list[str], dict[str, str]]] = []

    class _FakeCtl:
        def __init__(self, code: int) -> None:
            self.returncode = code

        def poll(self) -> int:
            return self.returncode

    def fake_popen_ok(args, **kwargs):
        captured.append((list(args), dict(kwargs["env"])))
        (cluster / "postmaster.pid").write_text(
            f"{os.getpid()}\n{cluster}\n0\n54399\n", encoding="utf-8"
        )
        return _FakeCtl(0)

    monkeypatch.setattr(supervisor.subprocess, "Popen", fake_popen_ok)
    monkeypatch.setattr(supervisor, "_is_postgres_pid", lambda pid: pid == os.getpid())
    proc = supervisor._spawn_pg_via_pg_ctl(
        cluster, str(tmp_path), 54399, log_dir, stopping=lambda: False
    )
    assert isinstance(proc, supervisor._PidProcess)
    assert proc.pid == os.getpid()
    assert proc.poll() is None
    assert "start" in captured[0][0]
    assert "-h 127.0.0.1 -p 54399 -c timezone=UTC" in captured[0][0]
    assert captured[0][1]["LC_ALL"] == "C"
    assert captured[0][1]["PGCLIENTENCODING"] == "UTF8"
    proc._close()

    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *_a, **_kw: _FakeCtl(1))
    failed = supervisor._spawn_pg_via_pg_ctl(
        cluster, str(tmp_path), 54399, log_dir, stopping=lambda: False
    )
    assert isinstance(failed, supervisor._ExitedProcess)
    assert failed.poll() == 1


def test_spawn_pg_via_pg_ctl_stops_orphaned_postgres_on_abort_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    cluster = tmp_path / "postgres"
    cluster.mkdir()
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    pid_file = cluster / "postmaster.pid"

    class _StubbornCtl:
        def __init__(self) -> None:
            self.returncode: int | None = None
            self.terminated = False
            self.killed = False

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.killed = True
            self.returncode = 9

        def wait(self, timeout: float | None = None) -> int:
            if self.returncode is None:
                raise subprocess.TimeoutExpired(cmd="pg_ctl", timeout=timeout or 3)
            return self.returncode

    class _ExitedCtl:
        def __init__(self, code: int) -> None:
            self.returncode = code

        def poll(self) -> int:
            return self.returncode

    stopped_pids: list[int] = []

    class _FakePidProcess:
        def __init__(self, pid: int) -> None:
            self.pid = pid

    monkeypatch.setattr(supervisor, "_PidProcess", _FakePidProcess)
    monkeypatch.setattr(
        supervisor,
        "stop_postgres",
        lambda _cluster, _cwd, proc: stopped_pids.append(proc.pid),
    )

    # Case 1: stopping() fires while pg_ctl is waiting, after postgres.exe wrote postmaster.pid.
    ctl1 = _StubbornCtl()

    def fake_popen_abort(_args, **_kwargs):
        pid_file.write_text(f"424201\n{cluster}\n0\n54399\n", encoding="utf-8")
        return ctl1

    monkeypatch.setattr(supervisor.subprocess, "Popen", fake_popen_abort)
    monkeypatch.setattr(supervisor, "_is_postgres_pid", lambda pid: pid == 424201)
    with pytest.raises(InterruptedError):
        supervisor._spawn_pg_via_pg_ctl(
            cluster, str(tmp_path), 54399, log_dir, stopping=lambda: True
        )
    assert ctl1.terminated is True and ctl1.killed is True
    assert stopped_pids == [424201]

    # Case 2: pg_ctl -w -t 60 exits non-zero after spawning postgres.exe -> stops orphan.
    pid_file.unlink(missing_ok=True)
    stopped_pids.clear()

    def fake_popen_nonzero(_args, **_kwargs):
        pid_file.write_text(f"424202\n{cluster}\n0\n54399\n", encoding="utf-8")
        return _ExitedCtl(1)

    monkeypatch.setattr(supervisor.subprocess, "Popen", fake_popen_nonzero)
    monkeypatch.setattr(supervisor, "_is_postgres_pid", lambda pid: pid == 424202)
    failed = supervisor._spawn_pg_via_pg_ctl(
        cluster, str(tmp_path), 54399, log_dir, stopping=lambda: False
    )
    assert isinstance(failed, supervisor._ExitedProcess)
    assert failed.poll() == 1
    assert stopped_pids == [424202]

    # Case 3: pre-existing live postgres.exe PID is untouched when pg_ctl fails.
    stopped_pids.clear()
    pid_file.write_text(f"424203\n{cluster}\n0\n54399\n", encoding="utf-8")
    monkeypatch.setattr(supervisor, "_is_postgres_pid", lambda pid: pid == 424203)
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *_a, **_kw: _ExitedCtl(1))
    failed_existing = supervisor._spawn_pg_via_pg_ctl(
        cluster, str(tmp_path), 54399, log_dir, stopping=lambda: False
    )
    assert failed_existing.poll() == 1
    assert stopped_pids == []
    # A competing startup using a different port must never be stopped.
    assert not supervisor._stop_orphaned_postgres(cluster, str(tmp_path), 54400)
    assert stopped_pids == []

    # Abort can race the initial PID file write. Wait for a matching port.
    pid_file.write_text(f"424204\n{cluster}\n0\n", encoding="utf-8")
    monkeypatch.setattr(supervisor, "_is_postgres_pid", lambda pid: pid == 424204)
    monkeypatch.setattr(supervisor.time, "sleep", lambda _delay: pid_file.write_text(
        f"424204\n{cluster}\n0\n54399\n", encoding="utf-8"
    ))
    assert supervisor._stop_orphaned_postgres(cluster, str(tmp_path), 54399, wait_for_pid=True)
    assert stopped_pids == [424204]


def test_start_bundled_ollama_terminates_live_process_on_timeout_and_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    class _HungProc:
        def __init__(self, *, exit_on_terminate: bool = False) -> None:
            self.returncode: int | None = None
            self.terminated = False
            self.killed = False
            self._exit_on_terminate = exit_on_terminate

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.terminated = True
            if self._exit_on_terminate:
                self.returncode = 1

        def kill(self) -> None:
            self.killed = True
            self.returncode = 9

        def wait(self, timeout: float | None = None) -> int:
            if self.returncode is None:
                raise subprocess.TimeoutExpired(cmd="ollama", timeout=timeout or 3)
            return self.returncode

    # Case 1: wait_for times out while ollama.exe is still alive -> must terminate/kill it.
    spawned: list[_HungProc] = []

    def spawn_hung(_name, _args, *, extra=None, private=False):
        proc = _HungProc(exit_on_terminate=False)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(supervisor.time, "sleep", lambda _s: None)
    port, proc = supervisor.start_bundled_ollama(
        spawn_hung,
        lambda _p: False,
        lambda: False,
        tmp_path / "models",
        set(),
        attempts=2,
        limit=0,
    )
    assert port is None and proc is None
    assert len(spawned) == 1
    assert spawned[0].terminated is True
    assert spawned[0].killed is True

    # Case 2: stopping() interrupts while ollama.exe is still alive -> cleans up before re-raising.
    spawned.clear()
    with pytest.raises(InterruptedError):
        supervisor.start_bundled_ollama(
            spawn_hung,
            lambda _p: False,
            lambda: True,
            tmp_path / "models",
            set(),
            attempts=2,
            limit=5,
        )
    assert len(spawned) == 1
    assert spawned[0].terminated is True
    assert spawned[0].killed is True


def test_stop_redis_handles_missing_client_and_escalates_to_kill() -> None:
    import subprocess

    class _FakeRedisProc:
        def __init__(self, *, exit_on_terminate: bool = True) -> None:
            self.returncode: int | None = None
            self.terminated = False
            self.killed = False
            self._exit_on_terminate = exit_on_terminate

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.terminated = True
            if self._exit_on_terminate:
                self.returncode = 1

        def kill(self) -> None:
            self.killed = True
            self.returncode = 9

        def wait(self, timeout: float | None = None) -> int:
            if self.returncode is None:
                raise subprocess.TimeoutExpired(cmd="redis-server", timeout=timeout or 3)
            return self.returncode

    # Case 1: client is None (aborted during startup before ready) -> terminate then kill.
    early_proc = _FakeRedisProc(exit_on_terminate=False)
    supervisor.stop_redis(early_proc, client=None)
    assert early_proc.terminated is True
    assert early_proc.killed is True

    # Case 2: graceful SHUTDOWN NOSAVE succeeds -> no terminate/kill needed.
    graceful_proc = _FakeRedisProc()
    shutdown_calls: list[bool] = []

    class _OkClient:
        def shutdown(self, *, nosave: bool = False) -> None:
            shutdown_calls.append(nosave)
            graceful_proc.returncode = 0

    supervisor.stop_redis(graceful_proc, client=_OkClient())
    assert shutdown_calls == [True]
    assert graceful_proc.terminated is False
    assert graceful_proc.killed is False

    # Case 3: SHUTDOWN fails -> escalates to terminate/kill.
    stuck_proc = _FakeRedisProc(exit_on_terminate=False)

    class _FailingClient:
        def shutdown(self, *, nosave: bool = False) -> None:
            raise OSError("connection refused")

    supervisor.stop_redis(stuck_proc, client=_FailingClient())
    assert stuck_proc.terminated is True
    assert stuck_proc.killed is True


def test_resolve_beat_launch_survives_transient_worker_crash_and_late_recovery() -> None:
    roles = ("worker", "interactive", "news")
    tracker = supervisor.ServiceRestartTracker()

    # Case 1: All workers crash on initial startup and have retries scheduled.
    services = {"worker": "failed", "interactive": "failed", "news": "failed", "beat": "starting"}
    for role in roles:
        assert tracker.record_crash(role, 100.0) is not None
    assert (
        supervisor.resolve_beat_launch(
            services, roles, tracker, recovered=True, beat_launched=False
        )
        == "noop"
    )
    # Once workers restart and become ready, beat launches.
    for role in roles:
        tracker.consume_retry(role)
        services[role] = "ready"
    assert (
        supervisor.resolve_beat_launch(
            services, roles, tracker, recovered=True, beat_launched=False
        )
        == "launch"
    )
    # Already launched -> noop.
    assert (
        supervisor.resolve_beat_launch(
            services, roles, tracker, recovered=True, beat_launched=True
        )
        == "noop"
    )

    # Case 2: All workers exceed startup deadline without scheduled retries -> beat marks failed,
    # then a slow worker finishes booting and transitions to ready -> beat still launches.
    empty_tracker = supervisor.ServiceRestartTracker()
    slow_services = {
        "worker": "failed",
        "interactive": "failed",
        "news": "failed",
        "beat": "starting",
    }
    assert (
        supervisor.resolve_beat_launch(
            slow_services, roles, empty_tracker, recovered=True, beat_launched=False
        )
        == "fail"
    )
    slow_services["beat"] = "failed"
    assert (
        supervisor.resolve_beat_launch(
            slow_services, roles, empty_tracker, recovered=True, beat_launched=False
        )
        == "noop"
    )
    slow_services["worker"] = "ready"
    assert (
        supervisor.resolve_beat_launch(
            slow_services, roles, empty_tracker, recovered=True, beat_launched=False
        )
        == "launch"
    )

    # Case 3: Queue recovery failed -> beat never launches.
    assert (
        supervisor.resolve_beat_launch(
            services, roles, empty_tracker, recovered=False, beat_launched=False
        )
        == "noop"
    )


def test_desired_feishu_signature_validates_mode_credentials_and_hashing(tmp_path: Path) -> None:
    import hashlib
    import json

    settings_dir = tmp_path / "workspace_settings"
    settings_dir.mkdir()
    feishu_json = settings_dir / "feishu.json"

    # Missing file -> None
    assert supervisor.desired_feishu_signature(settings_dir) is None

    # Malformed JSON or non-dict -> None
    feishu_json.write_text("{not-json", encoding="utf-8")
    assert supervisor.desired_feishu_signature(settings_dir) is None
    feishu_json.write_text("[]", encoding="utf-8")
    assert supervisor.desired_feishu_signature(settings_dir) is None

    # Disabled or webhook mode -> None
    for mode in ("off", "webhook"):
        feishu_json.write_text(
            json.dumps(
                {
                    "feishu_notification_mode": mode,
                    "feishu_app_id": "cli_demo",
                    "feishu_app_secret": "sec_demo",
                }
            ),
            encoding="utf-8",
        )
        assert supervisor.desired_feishu_signature(settings_dir) is None

    # App mode with missing or blank credentials -> None
    for bad_creds in (
        {"feishu_notification_mode": "app", "feishu_app_id": "", "feishu_app_secret": "sec"},
        {"feishu_notification_mode": "app", "feishu_app_id": "cli", "feishu_app_secret": "   "},
        {"feishu_notification_mode": "app", "feishu_app_id": "cli"},
    ):
        feishu_json.write_text(json.dumps(bad_creds), encoding="utf-8")
        assert supervisor.desired_feishu_signature(settings_dir) is None

    # Valid app mode -> stable (app_id, sha256(secret), domain), never exposes raw secret
    feishu_json.write_text(
        json.dumps(
            {
                "feishu_notification_mode": "app",
                "feishu_app_id": "cli_demo",
                "feishu_app_secret": "super_secret_1",
                "feishu_recipient_open_id": "ou_1",
            }
        ),
        encoding="utf-8",
    )
    sig1 = supervisor.desired_feishu_signature(settings_dir)
    expected_hash_1 = hashlib.sha256(b"super_secret_1").hexdigest()
    assert sig1 == ("cli_demo", expected_hash_1, "feishu")
    assert "super_secret_1" not in str(sig1)

    # Updating only recipient open_id preserves signature (no unnecessary restart)
    feishu_json.write_text(
        json.dumps(
            {
                "feishu_notification_mode": "app",
                "feishu_app_id": "cli_demo",
                "feishu_app_secret": "super_secret_1",
                "feishu_recipient_open_id": "ou_2",
            }
        ),
        encoding="utf-8",
    )
    assert supervisor.desired_feishu_signature(settings_dir) == sig1

    # Changing secret changes signature
    feishu_json.write_text(
        json.dumps(
            {
                "feishu_notification_mode": "app",
                "feishu_app_id": "cli_demo",
                "feishu_app_secret": "super_secret_2",
                "feishu_domain": "feishu",
            }
        ),
        encoding="utf-8",
    )
    sig2 = supervisor.desired_feishu_signature(settings_dir)
    assert sig2 is not None and sig2 != sig1
    assert sig2[0] == "cli_demo" and sig2[2] == "feishu"

    # Changing domain to lark changes signature
    feishu_json.write_text(
        json.dumps(
            {
                "feishu_notification_mode": "app",
                "feishu_app_id": "cli_demo",
                "feishu_app_secret": "super_secret_2",
                "feishu_domain": "lark",
            }
        ),
        encoding="utf-8",
    )
    sig3 = supervisor.desired_feishu_signature(settings_dir)
    assert sig3 == ("cli_demo", sig2[1], "lark")
    assert sig3 != sig2


def test_supervisor_feishu_on_demand_lifecycle_and_core_readiness_isolation(tmp_path: Path) -> None:
    import json

    settings_dir = tmp_path / "workspace_settings"
    settings_dir.mkdir()
    feishu_json = settings_dir / "feishu.json"
    markers_dir = tmp_path / "logs"
    markers_dir.mkdir()

    class _FakeProc:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.returncode: int | None = None
            self.stopped = False

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.stopped = True
            self.returncode = 0

        def kill(self) -> None:
            self.stopped = True
            self.returncode = 9

        def wait(self, timeout: float | None = None) -> int:
            return self.returncode or 0

    handles: dict[str, _FakeProc] = {}
    services: dict[str, str] = {
        "worker": "ready",
        "interactive": "ready",
        "news": "ready",
        "beat": "ready",
        "model": "ready",
        "feishu": "disabled",
    }
    service_markers: dict[str, Path] = {}
    service_deadlines: dict[str, float] = {}
    tracker = supervisor.ServiceRestartTracker(backoff=(2.0, 5.0), window_seconds=600.0)
    spawned: list[_FakeProc] = []
    heartbeat_clears = 0
    ready_events = 0

    def start_background(role: str) -> None:
        assert role == "feishu"
        marker = markers_dir / f"ready-{len(spawned) + 1}-feishu.tmp"
        marker.unlink(missing_ok=True)
        service_markers[role] = marker
        proc = _FakeProc(len(spawned) + 1)
        spawned.append(proc)
        handles[role] = proc
        service_deadlines[role] = now + 60.0

    def clear_hb() -> None:
        nonlocal heartbeat_clears
        heartbeat_clears += 1

    def on_ready() -> None:
        nonlocal ready_events
        ready_events += 1

    def write_feishu(payload: dict[str, str]) -> None:
        feishu_json.write_text(json.dumps(payload), encoding="utf-8")

    now = 100.0
    active_sig: tuple[str, str, str] | None = None

    # 1. Absent feishu.json -> disabled, zero process spawned, workbench stays ready.
    active_sig = supervisor.reconcile_feishu_service(
        settings_dir,
        handles=handles,
        services=services,
        service_markers=service_markers,
        service_deadlines=service_deadlines,
        restart_tracker=tracker,
        active_sig=active_sig,
        start_background=start_background,
        now=now,
        stopping=lambda: False,
        clear_heartbeat=clear_hb,
        on_ready=on_ready,
    )
    assert active_sig is None
    assert services["feishu"] == "disabled"
    assert spawned == []
    assert supervisor.compute_background_status(services) == "ready"

    # 2. User enables Feishu app mode -> starts feishu worker without degrading workbench.
    write_feishu(
        {
            "feishu_notification_mode": "app",
            "feishu_domain": "feishu",
            "feishu_app_id": "cli_1",
            "feishu_app_secret": "sec_1",
            "feishu_recipient_open_id": "ou_1",
        }
    )
    now += 1.0
    active_sig = supervisor.reconcile_feishu_service(
        settings_dir,
        handles=handles,
        services=services,
        service_markers=service_markers,
        service_deadlines=service_deadlines,
        restart_tracker=tracker,
        active_sig=active_sig,
        start_background=start_background,
        now=now,
        stopping=lambda: False,
        clear_heartbeat=clear_hb,
        on_ready=on_ready,
    )
    assert active_sig is not None
    assert len(spawned) == 1
    assert services["feishu"] == "starting"
    assert supervisor.compute_background_status(services) == "ready"

    # 3. Ready marker appears -> transitions to ready.
    service_markers["feishu"].write_text("ready", encoding="utf-8")
    now += 1.0
    active_sig = supervisor.reconcile_feishu_service(
        settings_dir,
        handles=handles,
        services=services,
        service_markers=service_markers,
        service_deadlines=service_deadlines,
        restart_tracker=tracker,
        active_sig=active_sig,
        start_background=start_background,
        now=now,
        stopping=lambda: False,
        clear_heartbeat=clear_hb,
        on_ready=on_ready,
    )
    assert services["feishu"] == "ready"
    assert ready_events == 1

    # 4. Credential or domain change -> stops old process and starts a new one.
    first_proc = spawned[0]
    write_feishu(
        {
            "feishu_notification_mode": "app",
            "feishu_domain": "lark",
            "feishu_app_id": "cli_1",
            "feishu_app_secret": "sec_2",
            "feishu_recipient_open_id": "ou_1",
        }
    )
    now += 1.0
    active_sig = supervisor.reconcile_feishu_service(
        settings_dir,
        handles=handles,
        services=services,
        service_markers=service_markers,
        service_deadlines=service_deadlines,
        restart_tracker=tracker,
        active_sig=active_sig,
        start_background=start_background,
        now=now,
        stopping=lambda: False,
        clear_heartbeat=clear_hb,
        on_ready=on_ready,
    )
    assert first_proc.stopped is True
    assert len(spawned) == 2
    assert services["feishu"] == "starting"
    assert heartbeat_clears == 1

    # 5. Repeated crashes exhaust backoff -> services["feishu"] == "failed", workbench stays ready.
    for crash_step, delay in enumerate((2.0, 5.0)):
        handles["feishu"].returncode = 1
        now += 0.5
        active_sig = supervisor.reconcile_feishu_service(
            settings_dir,
            handles=handles,
            services=services,
            service_markers=service_markers,
            service_deadlines=service_deadlines,
            restart_tracker=tracker,
            active_sig=active_sig,
            start_background=start_background,
            now=now,
            stopping=lambda: False,
            clear_heartbeat=clear_hb,
            on_ready=on_ready,
        )
        assert services["feishu"] == "failed"
        assert supervisor.compute_background_status(services) == "ready"
        now += delay
        active_sig = supervisor.reconcile_feishu_service(
            settings_dir,
            handles=handles,
            services=services,
            service_markers=service_markers,
            service_deadlines=service_deadlines,
            restart_tracker=tracker,
            active_sig=active_sig,
            start_background=start_background,
            now=now,
            stopping=lambda: False,
            clear_heartbeat=clear_hb,
            on_ready=on_ready,
        )
        assert len(spawned) == 3 + crash_step
        assert services["feishu"] == "starting"

    # 3rd crash exhausts 2-slot backoff.
    handles["feishu"].returncode = 1
    now += 0.5
    active_sig = supervisor.reconcile_feishu_service(
        settings_dir,
        handles=handles,
        services=services,
        service_markers=service_markers,
        service_deadlines=service_deadlines,
        restart_tracker=tracker,
        active_sig=active_sig,
        start_background=start_background,
        now=now,
        stopping=lambda: False,
        clear_heartbeat=clear_hb,
        on_ready=on_ready,
    )
    assert services["feishu"] == "failed"
    assert tracker.is_exhausted("feishu")
    assert supervisor.compute_background_status(services) == "ready"

    # 6. Fixing credentials resets backoff exhaustion and restarts immediately.
    write_feishu(
        {
            "feishu_notification_mode": "app",
            "feishu_domain": "lark",
            "feishu_app_id": "cli_fixed",
            "feishu_app_secret": "sec_fixed",
        }
    )
    now += 1.0
    active_sig = supervisor.reconcile_feishu_service(
        settings_dir,
        handles=handles,
        services=services,
        service_markers=service_markers,
        service_deadlines=service_deadlines,
        restart_tracker=tracker,
        active_sig=active_sig,
        start_background=start_background,
        now=now,
        stopping=lambda: False,
        clear_heartbeat=clear_hb,
        on_ready=on_ready,
    )
    assert not tracker.is_exhausted("feishu")
    assert len(spawned) == 5
    assert services["feishu"] == "starting"
    live_proc = spawned[-1]

    # 7. Switching back to "off" stops the running worker and marks disabled.
    write_feishu({"feishu_notification_mode": "off"})
    now += 1.0
    active_sig = supervisor.reconcile_feishu_service(
        settings_dir,
        handles=handles,
        services=services,
        service_markers=service_markers,
        service_deadlines=service_deadlines,
        restart_tracker=tracker,
        active_sig=active_sig,
        start_background=start_background,
        now=now,
        stopping=lambda: False,
        clear_heartbeat=clear_hb,
        on_ready=on_ready,
    )
    assert active_sig is None
    assert live_proc.stopped is True
    assert "feishu" not in handles
    assert services["feishu"] == "disabled"
    assert supervisor.compute_background_status(services) == "ready"

    # Verify CLI dispatch includes "feishu".
    sup_src = Path(__file__).with_name("supervisor.py").read_text(encoding="utf-8")
    assert 'elif role == "feishu":' in sup_src
    assert '"feishu",' in sup_src


def test_start_bundled_ollama_prefers_previous_port_then_falls_back(tmp_path: Path) -> None:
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

    def spawn_ok(name, args, *, extra=None, private=False):
        port = int(extra["OLLAMA_HOST"].rsplit(":", 1)[1])
        seen_ports.append(port)
        return _Proc(None)

    used_ports: set[int] = set()
    port, proc = supervisor.start_bundled_ollama(
        spawn_ok,
        lambda _p: True,
        lambda: False,
        tmp_path / "models",
        used_ports,
        attempts=3,
        limit=5,
        preferred_port=49152,
    )
    assert port == 49152
    assert seen_ports == [49152]
    assert proc is not None and 49152 in used_ports

    # When preferred_port fails to bind, retries on a fresh port.
    fallback_ports: list[int] = []

    def spawn_fail_first(name, args, *, extra=None, private=False):
        p = int(extra["OLLAMA_HOST"].rsplit(":", 1)[1])
        fallback_ports.append(p)
        return _Proc(1 if p == 49152 else None)

    used_ports.discard(49152)
    port2, proc2 = supervisor.start_bundled_ollama(
        spawn_fail_first,
        lambda p: p == fallback_ports[-1],
        lambda: False,
        tmp_path / "models",
        used_ports,
        attempts=3,
        limit=5,
        preferred_port=49152,
    )
    assert fallback_ports[0] == 49152
    assert len(fallback_ports) == 2
    assert port2 != 49152
    assert proc2 is not None and port2 in used_ports


def test_reconcile_feishu_preserves_running_worker_on_transient_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_dir = tmp_path / "workspace_settings"
    settings_dir.mkdir()
    feishu_json = settings_dir / "feishu.json"
    feishu_json.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(supervisor.time, "sleep", lambda _s: None)
    original_read_text = Path.read_text

    def fail_feishu_read(self: Path, *args, **kwargs):
        if self == feishu_json:
            raise PermissionError(13, "Sharing violation")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_feishu_read)
    assert (
        supervisor.desired_feishu_signature(settings_dir)
        is supervisor.FEISHU_SIGNATURE_UNREADABLE
    )

    class _AliveProc:
        returncode = None
        stopped = False

        def poll(self):
            return None

        def terminate(self):
            self.stopped = True

    proc = _AliveProc()
    handles = {"feishu": proc}
    services = {"feishu": "ready"}
    sig = ("cli_demo", "hash", "feishu")
    next_sig = supervisor.reconcile_feishu_service(
        settings_dir,
        handles=handles,
        services=services,
        service_markers={},
        service_deadlines={},
        restart_tracker=supervisor.ServiceRestartTracker(),
        active_sig=sig,
        start_background=lambda _r: (_ for _ in ()).throw(AssertionError("should not restart")),
        now=100.0,
        stopping=lambda: False,
    )
    assert next_sig == sig
    assert proc.stopped is False
    assert handles.get("feishu") is proc
    assert services["feishu"] == "ready"


def test_supervisor_source_enforces_pg_env_scrubbing_sslmode_and_feishu_hb_cleanup() -> None:
    sup_src = Path(__file__).with_name("supervisor.py").read_text(encoding="utf-8")
    assert 'if key.upper().startswith("PG"):' in sup_src
    assert 'sslmode="disable"' in sup_src
    assert "?sslmode=disable" in sup_src
    assert "FEISHU_HEARTBEAT_KEY" in sup_src
    assert "RUNTIME_MODEL_HOST_FILE" in sup_src
    assert "PERSONARADAR_MODEL_HOST_FILE" in sup_src
