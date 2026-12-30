"""Run the per-user Windows workspace. No Windows service or elevated token is required."""

import argparse
import contextlib
import ctypes
import hashlib
import json
import logging
import msvcrt
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
HIDDEN = subprocess.CREATE_NO_WINDOW
PYTHON = ROOT / "python/python.exe"
PG = ROOT / "postgres/bin"
LOG = logging.getLogger("desktop")

STOP_REQUEST_FILE = "stop.request"
RESTART_WINDOW_SECONDS = 600.0
RESTART_BACKOFF_SECONDS = (2.0, 5.0, 15.0, 30.0, 60.0)
CORE_BACKGROUND_SERVICES = ("worker", "interactive", "news", "beat", "model")
FEISHU_HEARTBEAT_KEY = "research-radar:heartbeat:feishu"
RUNTIME_MODEL_HOST_FILE = "runtime-model-host.txt"
FEISHU_SIGNATURE_UNREADABLE = object()


def _atomic_text(path, payload, *, sync=False, fallback_overwrite=False):
    temp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        with temp.open("w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            if sync:
                os.fsync(stream.fileno())
        for attempt in range(20):
            try:
                os.replace(temp, path)
                return
            except PermissionError:
                if attempt == 19:
                    if fallback_overwrite:
                        with path.open("w", encoding="utf-8") as direct:
                            direct.write(payload)
                            direct.flush()
                            if sync:
                                os.fsync(direct.fileno())
                        return
                    raise
                time.sleep(min(0.4, 0.04 * (attempt + 1)))
    finally:
        temp.unlink(missing_ok=True)


def atomic_json(path, value, *, sync=False, fallback_overwrite=False):
    payload = json.dumps(value, ensure_ascii=False)
    _atomic_text(path, payload, sync=sync, fallback_overwrite=fallback_overwrite)


def pg_safe_path(path):
    """Return an ASCII-safe Windows 8.3 short path when available for PostgreSQL tools.

    PostgreSQL binaries on Windows use the active ANSI code page for CLI paths
    and PGDATA. Using 8.3 short paths (when NTFS short names are enabled) and
    relative paths avoids failures under non-ASCII Windows user profiles.
    """
    raw = str(path)
    if raw.isascii():
        return raw
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetShortPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        kernel.GetShortPathNameW.restype = wintypes.DWORD
        needed = kernel.GetShortPathNameW(raw, None, 0)
        if needed:
            buf = ctypes.create_unicode_buffer(needed)
            written = kernel.GetShortPathNameW(raw, buf, needed)
            if written and buf.value.isascii():
                return buf.value
    except OSError:
        pass
    return raw


def pg_bin(name):
    """Return an ASCII-safe path to a bundled PostgreSQL binary."""
    return pg_safe_path(PG / name)


def _warn_non_ascii_pg_path(pg_cwd, step):
    if not str(pg_cwd).isascii():
        LOG.error(
            "%s failed under non-ASCII workspace path %s and NTFS 8.3 short names appear disabled. "
            "Enable 8.3 short names on this volume (fsutil 8dot3name) or set PERSONARADAR_WORKSPACE "
            "to an ASCII path.",
            step,
            pg_cwd,
        )


def _is_postgres_pid(pid):
    """Return True if ``pid`` belongs to a currently running postgres.exe process."""
    if pid <= 0:
        return False
    process_query_limited_info = 0x1000
    still_active = 259
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]
        kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.OpenProcess(process_query_limited_info, False, pid)
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD(0)
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            if exit_code.value != still_active:
                return False
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if not kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return False
            return Path(buf.value).name.lower() == "postgres.exe"
        finally:
            kernel.CloseHandle(handle)
    except OSError:
        return False


def cleanup_stale_postmaster_pid(cluster):
    """Unlink a leftover postmaster.pid when no live postgres.exe matches its PID.

    Caller must already hold ``workspace.lock`` exclusively so no sibling supervisor
    is launching PostgreSQL concurrently.
    """
    pid_file = cluster / "postmaster.pid"
    if not pid_file.is_file():
        return False
    try:
        first_line = pid_file.read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
        pid = int(first_line)
    except (OSError, IndexError, ValueError):
        LOG.warning("Removing unreadable or malformed stale postmaster.pid in %s", cluster)
        pid_file.unlink(missing_ok=True)
        return True
    if _is_postgres_pid(pid):
        LOG.warning("Existing postmaster.pid refers to running postgres.exe (pid=%s); keeping file", pid)
        return False
    LOG.warning("Removing stale postmaster.pid (pid=%s is not a running postgres.exe)", pid)
    pid_file.unlink(missing_ok=True)
    return True


def _is_windows_admin():
    """Return True if the current process holds an elevated Administrator token."""
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.IsUserAnAdmin.restype = wintypes.BOOL
        return bool(shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


class _ExitedProcess:
    """Minimal Popen-compatible stub representing an already-exited command."""

    def __init__(self, returncode):
        self.returncode = returncode

    def poll(self):
        return self.returncode

    def terminate(self):
        pass

    def kill(self):
        pass

    def wait(self, timeout=None):
        return self.returncode


class _PidProcess:
    """Popen-compatible Windows handle monitor for a daemon started via pg_ctl."""

    def __init__(self, pid):
        self.pid = pid
        self.returncode = None
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self._kernel.OpenProcess.restype = wintypes.HANDLE
        self._kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self._kernel.WaitForSingleObject.restype = wintypes.DWORD
        self._kernel.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD),
        ]
        self._kernel.GetExitCodeProcess.restype = wintypes.BOOL
        self._kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self._kernel.TerminateProcess.restype = wintypes.BOOL
        self._kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel.CloseHandle.restype = wintypes.BOOL
        # SYNCHRONIZE | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION
        self._handle = self._kernel.OpenProcess(0x00101001, False, pid)
        if not self._handle:
            self.returncode = 0

    def _close(self):
        if self._handle:
            with contextlib.suppress(OSError):
                self._kernel.CloseHandle(self._handle)
            self._handle = None

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        if not self._handle:
            self.returncode = 0
            return self.returncode
        wait_timeout = 0x00000102
        if self._kernel.WaitForSingleObject(self._handle, 0) == wait_timeout:
            return None
        code = wintypes.DWORD(0)
        if self._kernel.GetExitCodeProcess(self._handle, ctypes.byref(code)):
            self.returncode = int(code.value)
        else:
            self.returncode = 0
        self._close()
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is not None:
            return self.returncode
        if not self._handle:
            self.returncode = 0
            return self.returncode
        ms = 0xFFFFFFFF if timeout is None else max(0, int(timeout * 1000))
        wait_timeout = 0x00000102
        if self._kernel.WaitForSingleObject(self._handle, ms) == wait_timeout:
            raise subprocess.TimeoutExpired(["postgres.exe"], timeout or 0)
        return self.poll()

    def terminate(self):
        if self.poll() is None and self._handle:
            self._kernel.TerminateProcess(self._handle, 1)

    def kill(self):
        self.terminate()

    def __del__(self):
        self._close()


def _terminate_process(proc, *, timeout=3):
    """Stop a subprocess via terminate -> wait -> kill fallback."""
    if proc is None or proc.poll() is not None:
        return
    with contextlib.suppress(Exception):
        proc.terminate()
        proc.wait(timeout=timeout)
    if proc.poll() is None:
        with contextlib.suppress(Exception):
            proc.kill()
            proc.wait(timeout=timeout)


def _read_live_postgres_pid(cluster, *, expected_port=None):
    """Return the PID in postmaster.pid if it belongs to a live postgres.exe, else None."""
    pid_file = cluster / "postmaster.pid"
    if not pid_file.is_file():
        return None
    try:
        lines = pid_file.read_text(encoding="utf-8", errors="replace").splitlines()
        pid = int(lines[0])
        if expected_port is not None and int(lines[3]) != expected_port:
            return None
    except (OSError, IndexError, ValueError):
        return None
    return pid if _is_postgres_pid(pid) else None


def _stop_orphaned_postgres(cluster, pg_cwd, port, *, ignore_pid=None, wait_for_pid=False):
    """Stop a postgres.exe spawned by an aborted/timed-out pg_ctl start call."""
    pid = _read_live_postgres_pid(cluster, expected_port=port)
    # An interrupted pg_ctl can exit before the server finishes writing its
    # startup file. Never relax the PID and port checks for a partial file.
    if wait_for_pid:
        for _ in range(15):
            if pid is not None:
                break
            time.sleep(0.1)
            pid = _read_live_postgres_pid(cluster, expected_port=port)
    if pid is None or pid == ignore_pid:
        return False
    LOG.warning(
        "Stopping orphaned postgres.exe (pid=%s) left behind by aborted pg_ctl start",
        pid,
    )
    stop_postgres(cluster, pg_cwd, _PidProcess(pid))
    return True


def _spawn_pg_via_pg_ctl(cluster, pg_cwd, port, log_dir, stopping):
    """Start PostgreSQL via pg_ctl.exe so elevated Windows tokens drop admin privileges.

    Direct ``postgres.exe`` refuses to start under an Administrator token, whereas
    ``pg_ctl.exe`` automatically creates a restricted token (matching ``initdb.exe``).
    Output is redirected to a file (never PIPE) so child handle inheritance cannot
    stall ``wait()`` after ``pg_ctl.exe`` exits.
    """
    pg_log = log_dir / "postgres.log"
    if pg_log.exists() and pg_log.stat().st_size > 5_000_000:
        with contextlib.suppress(OSError):
            os.replace(pg_log, pg_log.with_suffix(".old.log"))
    ctl_log = log_dir / "pg_ctl-start.log"
    pg_env = os.environ | {"LC_ALL": "C", "PGCLIENTENCODING": "UTF8"}
    preexisting_pid = _read_live_postgres_pid(cluster)
    args = [
        pg_bin("pg_ctl.exe"),
        "start",
        "-D",
        cluster.name,
        "-l",
        "logs/postgres.log",
        "-w",
        "-t",
        "60",
        "-o",
        f"-h 127.0.0.1 -p {port} -c timezone=UTC",
    ]
    with ctl_log.open("wb") as out:
        ctl = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            cwd=pg_cwd,
            env=pg_env,
            creationflags=HIDDEN,
        )
    deadline = time.monotonic() + 70
    while ctl.poll() is None and time.monotonic() < deadline:
        if stopping():
            _terminate_process(ctl)
            _stop_orphaned_postgres(
                cluster, pg_cwd, port, ignore_pid=preexisting_pid, wait_for_pid=True
            )
            raise InterruptedError("主窗口已退出")
        time.sleep(0.25)
    if ctl.poll() is None:
        _terminate_process(ctl)
        _stop_orphaned_postgres(
            cluster, pg_cwd, port, ignore_pid=preexisting_pid, wait_for_pid=True
        )
        LOG.warning("pg_ctl start timed out on port %s", port)
        return _ExitedProcess(1)
    if ctl.returncode != 0:
        _stop_orphaned_postgres(cluster, pg_cwd, port, ignore_pid=preexisting_pid)
        detail = ""
        with contextlib.suppress(OSError):
            detail = ctl_log.read_text(encoding="utf-8", errors="replace").strip()[-1000:]
        LOG.warning("pg_ctl start failed (code=%s) on port %s: %s", ctl.returncode, port, detail)
        return _ExitedProcess(ctl.returncode)
    pid = _read_live_postgres_pid(cluster, expected_port=port)
    if pid is None or pid == preexisting_pid:
        LOG.warning("pg_ctl returned success without a new PostgreSQL PID on port %s", port)
        return _ExitedProcess(1)
    return _PidProcess(pid)


def stop_postgres(cluster, pg_cwd, proc):
    """Shut down PostgreSQL cleanly via pg_ctl fast -> immediate -> terminate -> kill."""
    if proc.poll() is not None:
        return
    pg_env = os.environ | {"LC_ALL": "C", "PGCLIENTENCODING": "UTF8"}
    for mode, wait_secs, timeout_secs in (("fast", "35", 40), ("immediate", "10", 15)):
        if proc.poll() is not None:
            return
        try:
            res = subprocess.run(
                [pg_bin("pg_ctl.exe"), "stop", "-D", cluster.name, "-m", mode, "-w", "-t", wait_secs],
                cwd=pg_cwd,
                env=pg_env,
                capture_output=True,
                creationflags=HIDDEN,
                timeout=timeout_secs,
            )
            if res.returncode == 0:
                with contextlib.suppress(Exception):
                    proc.wait(timeout=5)
                if proc.poll() is not None:
                    return
                LOG.warning("pg_ctl stop (%s) exited 0 but postgres is still running", mode)
            else:
                err = (res.stderr or b"").decode("utf-8", errors="replace").strip()
                LOG.warning("pg_ctl stop (%s) failed with code %s: %s", mode, res.returncode, err)
        except Exception as exc:
            LOG.warning("pg_ctl stop (%s) failed: %s", mode, exc)
    if proc.poll() is None:
        LOG.warning("pg_ctl stop did not complete cleanly; terminating postgres")
        with contextlib.suppress(Exception):
            proc.terminate()
            proc.wait(timeout=5)
    if proc.poll() is None:
        LOG.warning("postgres did not exit after terminate; killing postgres")
        with contextlib.suppress(Exception):
            proc.kill()
            proc.wait(timeout=5)


def stop_redis(proc, client=None):
    """Shut down Redis cleanly via SHUTDOWN NOSAVE, falling back to terminate/kill."""
    if proc is None or proc.poll() is not None:
        return
    if client is not None:
        with contextlib.suppress(Exception):
            client.shutdown(nosave=True)
        with contextlib.suppress(Exception):
            proc.wait(timeout=10)
    if proc.poll() is None:
        _terminate_process(proc)


LAUNCH_FILES_KEPT = 5


def prune_launch_files(data, *, keep=LAUNCH_FILES_KEPT, protect=None):
    """Remove old launch-*.json status files and leftover temporary files."""
    protected = protect.resolve() if protect is not None else None
    launch_files = [
        path for path in data.glob("launch-*.json")
        if path.is_file() and (protected is None or path.resolve() != protected)
    ]
    for old in _newest_first(launch_files)[keep:]:
        with contextlib.suppress(OSError):
            old.unlink()
    cutoff = time.time() - 300
    for pattern in (".launch-*.tmp", ".startup-preview*.tmp"):
        for stale in data.glob(pattern):
            with contextlib.suppress(OSError):
                if stale.stat().st_mtime < cutoff:
                    stale.unlink()
    logs_dir = data / "logs"
    if logs_dir.is_dir():
        for marker in logs_dir.glob("ready-*.tmp"):
            with contextlib.suppress(OSError):
                if marker.stat().st_mtime < cutoff:
                    marker.unlink()


def signal_ready_file(signal):
    ready_file = os.environ.get("PERSONARADAR_SERVICE_READY")
    if ready_file:
        def ready(**_kwargs):
            Path(ready_file).touch()

        signal.connect(ready, weak=False)


def _remove_beat_schedule_files(schedule_path):
    parent = schedule_path.parent
    prefix = schedule_path.name
    for candidate in parent.glob(f"{prefix}*"):
        with contextlib.suppress(OSError):
            if candidate.is_file():
                candidate.unlink()


def run_beat(celery_app, schedule_path):
    """Start Celery beat, removing corrupted schedule DB files once if startup fails."""
    import dbm
    import pickle

    dbm_errors = dbm.error if isinstance(dbm.error, tuple) else (dbm.error,)
    argv = ["beat", "--loglevel=WARNING", "--schedule", str(schedule_path)]
    try:
        celery_app.start(argv)
    except (*dbm_errors, EOFError, pickle.UnpicklingError, OSError) as exc:
        LOG.warning(
            "Celery beat schedule %s appears corrupted (%s); resetting and retrying once",
            schedule_path,
            exc,
        )
        _remove_beat_schedule_files(schedule_path)
        celery_app.start(argv)


def child(role):
    sys.path.insert(0, str(BACKEND))
    if role == "migrate":
        from alembic import command
        from alembic.config import Config

        config = Config(str(BACKEND / "alembic.ini"))
        config.set_main_option("script_location", str(BACKEND / "alembic"))
        command.upgrade(config, "head")
    elif role == "api":
        imported_at = time.monotonic()
        import uvicorn
        from fastapi import FastAPI
        from starlette.middleware.trustedhost import TrustedHostMiddleware
        from app.main import app

        logging.getLogger("desktop.startup").info(
            "API imports finished in %.3fs", time.monotonic() - imported_at
        )

        # A fresh capability per launch also covers PDF iframe and upload requests.
        # Mount the actual application's lifespan explicitly.
        wrapper = FastAPI(
            docs_url=None, redoc_url=None, openapi_url=None, lifespan=app.router.lifespan_context
        )
        wrapper.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
        wrapper.mount("/" + os.environ["PERSONARADAR_SESSION"], app)

        @wrapper.middleware("http")
        async def no_referrer(request, call_next):
            response = await call_next(request)
            response.headers["Referrer-Policy"] = "no-referrer"
            return response

        uvicorn.run(
            wrapper,
            host="127.0.0.1",
            port=int(os.environ["PERSONARADAR_PORT"]),
            access_log=False,
            log_level="warning",
        )
    elif role == "beat":
        from celery.signals import beat_init

        from app.workers.celery_app import celery_app

        signal_ready_file(beat_init)
        run_beat(celery_app, Path.cwd() / "beat-schedule")
    elif role == "feishu":
        from app.workers.feishu_worker import main as feishu_main

        feishu_main()
        return
    else:
        from celery.signals import worker_ready

        from app.workers.celery_app import celery_app

        signal_ready_file(worker_ready)

        interactive = role == "interactive"
        news = role == "news"
        if news:
            celery_app.conf.include = ("app.workers.radar_tasks",)
        queues = "desktop_news" if news else (
            "desktop_interactive,desktop_maintenance"
            if interactive
            else "core,llm,topic_research"
        )
        node = os.environ["PERSONARADAR_WORKER"]
        if interactive:
            node = "interactive-" + node
        if news:
            node = "news-" + node
        pool_args = (
            ["--pool=threads", "--concurrency=3"]
            if interactive
            else ["--pool=solo"]
        )
        celery_app.worker_main(
            [
                "worker",
                *pool_args,
                "--loglevel=WARNING",
                "--queues=" + queues,
                "--without-gossip",
                "--without-mingle",
                "--hostname=" + node,
            ]
        )


READY_MARKER = "backups/last-ready"
BACKUPS_KEPT = 3
MIGRATION_TIMEOUT = 1800


def _newest_first(paths):
    return sorted(paths, key=lambda path: path.stat().st_mtime_ns, reverse=True)


def reusable_backup(backups, revision, ready_marker):
    """Return a verified dump of ``revision`` that is still current, or None.

    A dump stays current until the workbench has started successfully after it
    was taken, because only a running workbench changes the database. A retry
    after a failed migration therefore reuses the dump instead of adding another.
    """
    last_ready = ready_marker.stat().st_mtime_ns if ready_marker.exists() else 0
    for dump in _newest_first(backups.glob(f"before-{revision}-*.dump")):
        info = dump.stat()
        return dump if info.st_size > 0 and info.st_mtime_ns > last_ready else None
    return None


def prune_backups(backups, *, keep, protect):
    """Keep the newest ``keep`` pre-upgrade dumps and always the one just used."""
    for old in _newest_first(backups.glob("before-*.dump"))[keep:]:
        if old != protect:
            with contextlib.suppress(OSError):
                old.unlink()
                LOG.info("Removed old pre-upgrade backup %s", old.name)


def mark_ready(data):
    marker = data / READY_MARKER
    with contextlib.suppress(OSError):
        marker.parent.mkdir(exist_ok=True)
        marker.touch()


def _run_interruptible(args, *, stdout=None, env=None, stopping=None, timeout=600):
    """Run a child command with bounded timeout and cooperative stopping() cancellation."""
    should_stop = stopping or (lambda: False)
    cmd = [str(a) for a in args]
    with tempfile.TemporaryFile() as stderr_file:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr_file,
            env=env,
            creationflags=HIDDEN,
        )
        deadline = time.monotonic() + timeout
        while proc.poll() is None:
            if should_stop():
                with contextlib.suppress(Exception):
                    proc.terminate()
                    proc.wait(timeout=3)
                if proc.poll() is None:
                    with contextlib.suppress(Exception):
                        proc.kill()
                        proc.wait(timeout=3)
                raise InterruptedError("主窗口已退出")
            if time.monotonic() >= deadline:
                with contextlib.suppress(Exception):
                    proc.terminate()
                    proc.wait(timeout=3)
                if proc.poll() is None:
                    with contextlib.suppress(Exception):
                        proc.kill()
                        proc.wait(timeout=3)
                stderr_file.seek(0)
                raise subprocess.TimeoutExpired(cmd, timeout, stderr=stderr_file.read())
            time.sleep(0.25)
        stderr_file.seek(0)
        err_bytes = stderr_file.read()
        if proc.returncode != 0:
            raise subprocess.CalledProcessError(proc.returncode, cmd, stderr=err_bytes)


def dump_database(backup, pg_port, password, *, stopping=None, timeout=600):
    """Write a pg_dump archive and keep it only after pg_restore can list it."""
    pending = backup.with_suffix(".tmp")
    pg_env = os.environ | {"PGPASSWORD": password, "LC_ALL": "C", "PGCLIENTENCODING": "UTF8"}
    try:
        with pending.open("xb") as stream:
            _run_interruptible(
                [pg_bin("pg_dump.exe"), "-Fc", "-h", "127.0.0.1", "-p", str(pg_port),
                 "-U", "radar", "postgres"],
                stdout=stream,
                env=pg_env,
                stopping=stopping,
                timeout=timeout,
            )
        _run_interruptible(
            [pg_bin("pg_restore.exe"), "-l", pg_safe_path(pending)],
            stdout=subprocess.DEVNULL,
            env=pg_env,
            stopping=stopping,
            timeout=min(timeout, 180),
        )
        pending.replace(backup)
    except InterruptedError:
        raise
    except (OSError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "stderr", b"") or b""
        LOG.error("Pre-upgrade backup failed: %s", detail.decode(errors="replace")[:4096])
        raise RuntimeError("升级前备份未完成，请查看启动日志后重试。") from exc
    finally:
        pending.unlink(missing_ok=True)


_SECRET_ENV_MARKERS = (
    "PASSWORD", "TOKEN", "SECRET", "SESSION", "API_KEY", "DATABASE_URL", "REDIS_URL",
    "BROKER_URL", "RESULT_BACKEND", "PGPASS",
)


def public_env(env):
    """Environment for third-party children such as Ollama, without workspace secrets.

    The model server needs PATH, proxies and GPU settings, but never the database,
    Redis or admin credentials that the backend processes receive.
    """
    return {
        key: value for key, value in env.items()
        if not any(marker in key.upper() for marker in _SECRET_ENV_MARKERS)
    }


SUPERVISOR_MUTEX = "cn.personaradar.standalone-supervisor"


def hold_supervisor_mutex():
    """Create the named mutex that tells installer.nsi the runtime is still in use.

    Windows releases the handle when the process exits, so the installer never
    waits on a supervisor that has already crashed.
    """
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    handle = kernel.CreateMutexW(None, False, SUPERVISOR_MUTEX)
    if not handle:
        LOG.warning("Could not create the supervisor mutex: %s", ctypes.get_last_error())
    return handle


def ports(count, *, exclude=()):
    excluded = set(exclude)
    chosen = []
    with contextlib.ExitStack() as stack:
        attempts = 0
        while len(chosen) < count:
            attempts += 1
            if attempts > count * 20 + 20:
                raise RuntimeError("无法分配可用的本机端口")
            listener = stack.enter_context(socket.socket())
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            if port not in excluded and port not in chosen:
                chosen.append(port)
        return chosen


def start_with_port_retry(
    name, spawn_fn, ready_fn, stopping, *, attempts=3, limit=90, exclude=(), preferred_port=None
):
    """Allocate a fresh port and retry if the service exits early (e.g. TOCTOU port race)."""
    tried = set(exclude)
    last_error = None
    for attempt in range(attempts):
        if attempt == 0 and preferred_port is not None and preferred_port not in tried:
            port = preferred_port
        else:
            port = ports(1, exclude=tried)[0]
        tried.add(port)
        proc = spawn_fn(port)
        try:
            wait_for(lambda: ready_fn(port), proc, stopping, limit=limit)
            return port, proc
        except RuntimeError as exc:
            last_error = exc
            _terminate_process(proc)
            if attempt == attempts - 1 or stopping():
                raise
            LOG.warning(
                "%s failed to bind/start on port %s (attempt %d/%d): %s; retrying on a fresh port",
                name, port, attempt + 1, attempts, exc,
            )
    raise last_error or RuntimeError(f"{name} 启动失败")


def process_tree(parent):
    """The OS reaps private descendants if the supervisor itself terminates abruptly."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    job = kernel.CreateJobObjectW(None, None)

    class Limits(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_int64),
            ("job_time", ctypes.c_int64),
            ("flags", wintypes.DWORD),
            ("min_ws", ctypes.c_size_t),
            ("max_ws", ctypes.c_size_t),
            ("process_limit", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
        ]

    class Extended(ctypes.Structure):
        _fields_ = [
            ("limits", Limits),
            ("io", ctypes.c_uint64 * 6),
            ("memory", ctypes.c_size_t * 4),
        ]

    limits = Extended()
    limits.limits.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (
        not job
        or not kernel.SetInformationJobObject(
            wintypes.HANDLE(job), 9, ctypes.byref(limits), ctypes.sizeof(limits)
        )
        or not kernel.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(-1))
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x00100000, False, parent)
    if not handle:
        raise RuntimeError("主窗口已退出")
    return lambda: kernel.WaitForSingleObject(wintypes.HANDLE(handle), 0) == 0


def wait_for(check, process, stopping, limit=90):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if stopping():
            raise InterruptedError("主窗口已退出")
        if process and process.poll() is not None:
            raise RuntimeError(f"服务进程提前结束（{process.returncode}）")
        if check():
            return
        time.sleep(0.35)
    raise TimeoutError("服务启动超时")


def make_stopping(parent_stopping, data):
    """Return a stopping predicate that also honors data/stop.request."""
    stop_file = data / STOP_REQUEST_FILE
    return lambda: bool(parent_stopping()) or stop_file.exists()


class ServiceRestartTracker:
    """Bounded exponential-backoff restart policy within a sliding time window."""

    def __init__(
        self,
        *,
        backoff=RESTART_BACKOFF_SECONDS,
        window_seconds=RESTART_WINDOW_SECONDS,
    ):
        self._backoff = tuple(backoff)
        self._window = float(window_seconds)
        self._history: dict[str, list[float]] = {}
        self._next_retry: dict[str, float] = {}
        self._exhausted: set[str] = set()

    def record_crash(self, service: str, now: float) -> float | None:
        cutoff = now - self._window
        recent = [ts for ts in self._history.get(service, []) if ts >= cutoff]
        self._history[service] = recent
        if len(recent) >= len(self._backoff):
            self._next_retry.pop(service, None)
            self._exhausted.add(service)
            return None
        self._exhausted.discard(service)
        delay = self._backoff[len(recent)]
        recent.append(now)
        self._next_retry[service] = now + delay
        return delay

    def is_scheduled(self, service: str) -> bool:
        return service in self._next_retry

    def is_exhausted(self, service: str) -> bool:
        return service in self._exhausted

    def due_for_restart(self, service: str, now: float) -> bool:
        retry_at = self._next_retry.get(service)
        return retry_at is not None and now >= retry_at

    def consume_retry(self, service: str) -> None:
        self._next_retry.pop(service, None)

    def reset(self, service: str) -> None:
        self._history.pop(service, None)
        self._next_retry.pop(service, None)
        self._exhausted.discard(service)


def desired_feishu_signature(settings_dir: Path) -> tuple[str, str, str] | object | None:
    """Return ``(app_id, sha256(app_secret), domain)`` when Feishu app mode is configured.

    Returns ``FEISHU_SIGNATURE_UNREADABLE`` on transient file-lock/OS read errors so
    the monitor loop keeps a healthy Feishu worker alive instead of killing it.
    """
    path = Path(settings_dir) / "feishu.json"
    raw_text: str | None = None
    for attempt in range(3):
        try:
            raw_text = path.read_text(encoding="utf-8")
            break
        except FileNotFoundError:
            return None
        except PermissionError:
            if attempt == 2:
                return FEISHU_SIGNATURE_UNREADABLE
            time.sleep(0.02)
        except OSError:
            return FEISHU_SIGNATURE_UNREADABLE
        except UnicodeError:
            return None
    if raw_text is None:
        return FEISHU_SIGNATURE_UNREADABLE
    try:
        data = json.loads(raw_text)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("feishu_notification_mode") != "app":
        return None
    app_id = data.get("feishu_app_id")
    app_secret = data.get("feishu_app_secret")
    if not isinstance(app_id, str) or not isinstance(app_secret, str):
        return None
    app_id = app_id.strip()
    app_secret = app_secret.strip()
    if not app_id or not app_secret:
        return None
    domain_raw = data.get("feishu_domain")
    domain = (
        domain_raw.strip()
        if isinstance(domain_raw, str) and domain_raw.strip() in {"feishu", "lark"}
        else "feishu"
    )
    secret_hash = hashlib.sha256(app_secret.encode("utf-8")).hexdigest()
    return (app_id, secret_hash, domain)


def compute_background_status(
    services: dict[str, str],
    *,
    core_services: tuple[str, ...] = CORE_BACKGROUND_SERVICES,
) -> str:
    """Compute workbench background_status from core local services only."""
    core_values = [services[name] for name in core_services if name in services]
    if "starting" in core_values:
        return "starting"
    if "failed" in core_values:
        return "degraded"
    return "ready"


def _clear_feishu_heartbeat(redis_client) -> None:
    if redis_client is None:
        return
    with contextlib.suppress(Exception):
        redis_client.delete(FEISHU_HEARTBEAT_KEY)


def reconcile_feishu_service(
    settings_dir: Path,
    *,
    handles: dict,
    services: dict[str, str],
    service_markers: dict[str, Path],
    service_deadlines: dict[str, float],
    restart_tracker: ServiceRestartTracker,
    active_sig: tuple[str, str, str] | None,
    start_background,
    now: float,
    stopping,
    stop_process=_terminate_process,
    clear_heartbeat=None,
    on_ready=None,
) -> tuple[str, str, str] | None:
    """Reconcile the optional on-demand Feishu worker against ``feishu.json``."""
    desired = desired_feishu_signature(settings_dir)
    proc = handles.get("feishu")

    if desired is FEISHU_SIGNATURE_UNREADABLE:
        LOG.warning("feishu.json is temporarily unreadable; keeping current Feishu worker state")
        return active_sig

    if desired is None:
        if proc is not None:
            handles.pop("feishu", None)
            if proc.poll() is None:
                LOG.info("Stopping Feishu worker because Feishu app mode is disabled")
                stop_process(proc)
            if clear_heartbeat is not None:
                with contextlib.suppress(Exception):
                    clear_heartbeat()
        marker = service_markers.pop("feishu", None)
        if marker is not None:
            with contextlib.suppress(OSError):
                marker.unlink(missing_ok=True)
        service_deadlines.pop("feishu", None)
        restart_tracker.reset("feishu")
        services["feishu"] = "disabled"
        return None

    if desired != active_sig:
        if proc is not None:
            handles.pop("feishu", None)
            if proc.poll() is None:
                LOG.info("Restarting Feishu worker after credential or domain change")
                stop_process(proc)
            if clear_heartbeat is not None:
                with contextlib.suppress(Exception):
                    clear_heartbeat()
        restart_tracker.reset("feishu")
        if stopping():
            services["feishu"] = "disabled"
            return None
        LOG.info("Starting Feishu long-connection worker (domain=%s)", desired[2])
        services["feishu"] = "starting"
        start_background("feishu")
        return desired

    if proc is not None and proc.poll() is not None:
        code = proc.returncode
        handles.pop("feishu", None)
        if clear_heartbeat is not None:
            with contextlib.suppress(Exception):
                clear_heartbeat()
        services["feishu"] = "failed"
        delay = restart_tracker.record_crash("feishu", now)
        if delay is not None:
            LOG.warning(
                "Feishu worker exited (code=%s); scheduling restart in %.1fs",
                code,
                delay,
            )
        else:
            LOG.error(
                "Feishu worker exited (code=%s) and exceeded max restarts (%d in %.0fs); "
                "leaving Feishu worker failed until credentials change",
                code,
                len(RESTART_BACKOFF_SECONDS),
                RESTART_WINDOW_SECONDS,
            )
        return active_sig

    if proc is None:
        if restart_tracker.due_for_restart("feishu", now) and not stopping():
            restart_tracker.consume_retry("feishu")
            LOG.info("Restarting Feishu long-connection worker")
            services["feishu"] = "starting"
            start_background("feishu")
        elif (
            not restart_tracker.is_scheduled("feishu")
            and not restart_tracker.is_exhausted("feishu")
            and not stopping()
        ):
            services["feishu"] = "failed"
            restart_tracker.record_crash("feishu", now)
        return active_sig

    if services.get("feishu") in ("starting", "failed"):
        marker = service_markers.get("feishu")
        available = marker is not None and marker.is_file()
        if available:
            services["feishu"] = "ready"
            if on_ready is not None:
                on_ready()
        elif now >= service_deadlines.get("feishu", 0):
            services["feishu"] = "failed"
    return active_sig


def resolve_beat_launch(services, roles, restart_tracker, *, recovered, beat_launched):
    """Decide whether Celery beat should launch, mark failed, or wait.

    Beat waits until no worker is in initial ``starting`` state. A transient
    crash (with a backoff retry scheduled) or a slow cold boot that later
    reaches ``ready`` must not permanently abandon beat for the rest of the
    desktop session.
    """
    if not recovered or beat_launched:
        return "noop"
    if any(services[role] == "starting" for role in roles):
        return "noop"
    if any(services[role] == "ready" for role in roles):
        return "launch"
    if any(restart_tracker.is_scheduled(role) for role in roles):
        return "noop"
    return "fail" if services["beat"] == "starting" else "noop"


def broadcast_celery_shutdown(handles, worker_name, *, celery_app=None):
    """Broadcast Celery shutdown only when at least one worker and Redis are alive."""
    worker_roles = ("worker", "interactive", "news")
    if not any(name in handles and handles[name].poll() is None for name in worker_roles):
        return False
    redis_proc = handles.get("redis")
    if redis_proc is None or redis_proc.poll() is not None:
        LOG.warning("Skipping Celery shutdown broadcast because Redis is no longer running")
        return False
    with contextlib.suppress(Exception):
        if celery_app is None:
            from app.workers.celery_app import celery_app as app

            celery_app = app
        celery_app.control.broadcast(
            "shutdown",
            destination=[
                worker_name,
                "interactive-" + worker_name,
                "news-" + worker_name,
            ],
            timeout=2,
        )
        return True
    return False


def start_bundled_ollama(
    start_fn, ready_fn, stopping, storage, used_ports, *, attempts=3, limit=30, preferred_port=None
):
    """Start bundled ollama.exe with port retry before locking OLLAMA_BASE_URL.

    Returns ``(port, proc)`` on success, or ``(None, None)`` if startup fails
    so the API can still boot in degraded ``model: "failed"`` mode.
    """
    last_proc = None

    def spawn_ollama(port):
        nonlocal last_proc
        managed = f"http://127.0.0.1:{port}"
        last_proc = start_fn(
            "ollama",
            [ROOT / "ollama/ollama.exe", "serve"],
            extra={
                "OLLAMA_HOST": managed,
                "OLLAMA_MODELS": str(storage),
                "OLLAMA_NOPRUNE": "true",
                "OLLAMA_MAX_LOADED_MODELS": "1",
                "OLLAMA_NUM_PARALLEL": "1",
            },
            private=True,
        )
        return last_proc

    try:
        port, proc = start_with_port_retry(
            "ollama",
            spawn_ollama,
            ready_fn,
            stopping,
            attempts=attempts,
            limit=limit,
            exclude=used_ports,
            preferred_port=preferred_port,
        )
        used_ports.add(port)
        return port, proc
    except InterruptedError:
        _terminate_process(last_proc)
        raise
    except (RuntimeError, TimeoutError, OSError):
        _terminate_process(last_proc)
        LOG.exception("Could not start the bundled model service; continuing in degraded mode")
        return None, None


def _is_ollama_running(host):
    import httpx

    try:
        return httpx.get(host + "/api/version", timeout=2, trust_env=False).is_success
    except httpx.HTTPError:
        return False


def system_ollama_models(host):
    import httpx
    try:
        import re

        version = (
            httpx.get(host + "/api/version", timeout=2, trust_env=False)
            .raise_for_status()
            .json()["version"]
        )
        match = re.match(r"^(\d+)\.(\d+)\.(\d+)", version)
        if not match or tuple(map(int, match.groups())) < (0, 40, 19):
            return False, set()
        tags = (
            httpx.get(host + "/api/tags", timeout=2, trust_env=False)
            .raise_for_status()
            .json()
        )
        return True, {row["name"] for row in tags["models"]}
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return False, set()


def model_manifests(storage, models):
    import re

    present = set()
    for model in models:
        name, _, tag = model.partition(":")
        parts = name.split("/")
        if len(parts) == 1:
            parts.insert(0, "library")
        parts.append(tag or "latest")
        if all(re.fullmatch(r"[\w.-]+", part) and part not in {".", ".."} for part in parts):
            manifest = storage.joinpath("manifests/registry.ollama.ai", *parts)
            if manifest.is_file():
                present.add(model)
    return present


def choose_ollama(data, text_model, vision_model, *, host):
    """Select system Ollama (None) or a model store directory for bundled Ollama.

    Bundled Ollama must never point at ``system_storage`` while a system Ollama
    daemon is running, to avoid concurrent writes/corruption of the shared store.
    """
    private_storage = data / "models"
    if os.environ.get("PERSONARADAR_PRIVATE_OLLAMA") == "1":
        return private_storage
    names = [model for model in (text_model, vision_model) if model]
    private_models = model_manifests(private_storage, names)

    def coverage(models):
        return (text_model in models, len(models.intersection(names)))

    system_compatible, system_models = system_ollama_models(host)
    if system_compatible:
        # None means use the running service. Otherwise launch with the better local store.
        return None if coverage(system_models) >= coverage(private_models) else private_storage
    if _is_ollama_running(host):
        LOG.warning(
            "System Ollama is running at %s but incompatible; isolating bundled model store to %s",
            host,
            private_storage,
        )
        return private_storage
    system_storage = Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama/models")
    # The system app may be closed even when its models are already on disk.
    if system_storage.is_absolute() and coverage(
        model_manifests(system_storage, names)
    ) > coverage(private_models):
        LOG.info(
            "System Ollama is not running at %s; reusing its on-disk model store %s "
            "with OLLAMA_NOPRUNE=true",
            host,
            system_storage,
        )
        return system_storage
    return private_storage


def recover_workspace(redis):
    from sqlalchemy import select
    from app.db.models import JobRun, JobStatus
    from app.db.models_zotero import ZoteroExport
    from app.db.session import SessionLocal
    from app.services.jobs import mark_job_failed
    from app.services.radar_scan import finish_cancelled_scan
    from app.services.single_user import LOCAL_CHAT

    # The exclusive workspace lock is held and there are no workers yet.
    with SessionLocal.begin() as session:
        cancelled = list(session.scalars(select(JobRun).where(
            JobRun.kind == "radar_scan",
            JobRun.chat_id == LOCAL_CHAT,
            JobRun.status == JobStatus.CANCEL_REQUESTED,
        )))
        for job in cancelled:
            finish_cancelled_scan(session, job)
        interrupted = list(
            session.scalars(
                select(JobRun).where(
                    JobRun.kind == "radar_scan",
                    JobRun.chat_id == LOCAL_CHAT,
                    JobRun.status == JobStatus.RUNNING,
                    JobRun.result["papers"]["status"].as_string().is_distinct_from("prepared"),
                )
            )
        )
        if interrupted:
            children = session.scalars(
                select(JobRun).where(
                    JobRun.parameters["scan_id"]
                    .as_string()
                    .in_([job.id for job in interrupted]),
                    JobRun.chat_id == LOCAL_CHAT,
                    JobRun.status == JobStatus.RUNNING,
                )
            )
            for job in [*interrupted, *children]:
                mark_job_failed(
                    job, "上次工作台退出时扫描中断。已保存的论文可继续阅读，可以重新扫描。"
                )
        # Unconditionally clear ephemeral Redis locks/semaphores persisted by AOF across
        # abrupt exits: zero workers are alive here while holding the exclusive workspace lock.
        from app.services.llm_concurrency import LLM_SEMAPHORE_KEYS
        from app.workers.tasks import personalized_lock_key

        redis.delete(
            personalized_lock_key(LOCAL_CHAT),
            "desktop-news-delivery",
            FEISHU_HEARTBEAT_KEY,
            *LLM_SEMAPHORE_KEYS,
        )
        translations = session.scalars(
            select(JobRun).where(
                JobRun.kind == "abstract_translation",
                JobRun.chat_id == LOCAL_CHAT,
                JobRun.status == JobStatus.RUNNING,
            )
        )
        for job in translations:
            mark_job_failed(job, "上次退出工作台时翻译中断，请重试。")
        interrupted_summaries = session.scalars(
            select(JobRun).where(
                JobRun.kind == "desktop_news_summary",
                JobRun.chat_id == LOCAL_CHAT,
                JobRun.status.in_([JobStatus.PENDING, JobStatus.RUNNING]),
            )
        )
        for job in interrupted_summaries:
            mark_job_failed(job, "上次退出工作台时 AI 全文速览中断，请重试。")
        interrupted_news = session.scalars(select(JobRun).where(
            JobRun.kind.in_(("desktop_news_digest", "desktop_news_realtime")),
            JobRun.status == JobStatus.RUNNING,
            JobRun.result["desktop_stage"].as_string().is_distinct_from("prepared"),
        ))
        for job in interrupted_news:
            mark_job_failed(job, "上次退出时资讯处理中断，将按计划重试。")
        exports = list(session.scalars(select(ZoteroExport).where(
            ZoteroExport.status == "running"
        )))
        if exports:
            from app.services.zotero_export import mark_export_interrupted

            for export in exports:
                mark_export_interrupted(
                    export, "worker_interrupted", "上次退出时 Zotero 入库中断，重试可继续补写。"
                )


def supervise(data, state, parent, restore_backup=None, stopping=None):
    started_at = time.monotonic()
    pg_cwd = pg_safe_path(data)
    os.chdir(data)
    prune_launch_files(data, protect=state)
    base_stopping = stopping or process_tree(parent)
    stopping = make_stopping(base_stopping, data)
    sys.path.insert(0, str(BACKEND))
    config_path = data / "credentials.json"
    if not config_path.exists():
        atomic_json(
            config_path,
            {key: secrets.token_hex(32) for key in ("db", "redis", "admin", "session")},
            sync=True,
        )
    creds = json.loads(config_path.read_text(encoding="utf-8"))
    token = secrets.token_urlsafe(40)
    used_ports = set()
    # Avoid inheriting a developer's remote credentials, DB, PG* libpq vars or workstation .env.
    from app.core.config import Settings

    for key in Settings.model_fields:
        os.environ.pop(key.upper(), None)
    for key in list(os.environ):
        if key.upper().startswith("PG"):
            os.environ.pop(key, None)
    public_proxy = os.environ.get("PERSONARADAR_PUBLIC_PROXY", "").strip()
    if public_proxy:
        try:
            parsed = urlsplit(public_proxy)
            proxy_port = parsed.port
        except ValueError:
            raise RuntimeError("公开来源代理须为带端口且不含凭据的本机 HTTP 地址。") from None
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
            or not proxy_port
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise RuntimeError("公开来源代理须为带端口且不含凭据的本机 HTTP 地址。")
        os.environ["TOPIC_SEARCH_PROXY"] = public_proxy
    os.environ.update(
        SINGLE_USER_MODE="true",
        DESKTOP_MANAGED="true",
        APP_ENV="production",
        LLM_PROVIDER="ollama",
        ARXIV_MAX_CANDIDATES="12",
        DISCOVERY_LLM_SHORTLIST_LIMIT="12",
        LLM_ANALYSIS_CONCURRENCY="1",
        LLM_ENDPOINT_MAX_CONCURRENCY="1",
        TOPIC_SEARCH_MODE="free",
        ADMIN_API_TOKEN=creds["admin"],
        ADMIN_INITIAL_PASSWORD=creds["admin"],
        ADMIN_SESSION_SECRET=creds["session"],
        PERSONARADAR_SESSION=token,
        PERSONARADAR_STANDALONE="1",
        PERSONARADAR_WORKER="reader-"
        + hashlib.sha256(str(data).encode()).hexdigest()[:12]
        + "@desktop",
        PYTHONIOENCODING="utf-8",
        FEISHU_NOTIFICATION_MODE="off",
        OLLAMA_BASE_URL="http://127.0.0.1:11434",
    )
    from redis import Redis
    import httpx

    log_dir = data / "logs"
    log_dir.mkdir(exist_ok=True)
    handles = {}
    timings = {}
    service_markers = {}
    r = None
    redis_holder = {"client": None}

    def checkpoint(name):
        timings[name] = round(time.monotonic() - started_at, 3)
        LOG.info("Startup %s: %.3fs", name, timings[name])

    def start(name, args, cwd=data, extra=None, private=False):
        path = log_dir / (name + ".log")
        if path.exists() and path.stat().st_size > 5_000_000:
            with contextlib.suppress(OSError):
                os.replace(path, path.with_suffix(".old.log"))
        stream = path.open("ab")
        try:
            proc = subprocess.Popen(
                [str(a) for a in args],
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=stream,
                cwd=cwd,
                env=(public_env(os.environ) if private else dict(os.environ)) | (extra or {}),
                creationflags=HIDDEN,
            )
        finally:
            stream.close()
        handles[name] = proc
        return proc

    def write_state(payload, *, fatal=False):
        try:
            atomic_json(state, payload, fallback_overwrite=True)
        except OSError:
            if fatal:
                raise
            LOG.warning("Could not update launch status file %s", state.name, exc_info=True)

    def stage(label):
        write_state({"phase": "starting", "detail": label})

    def run_step(name, args, limit, extra=None, cwd=data):
        proc = start(name, args, cwd=cwd, extra=extra)
        deadline = time.monotonic() + limit
        while proc.poll() is None and time.monotonic() < deadline and not stopping():
            time.sleep(0.25)
        if proc.poll() is None:
            with contextlib.suppress(Exception):
                proc.terminate()
                proc.wait(timeout=5)
            if proc.poll() is None:
                with contextlib.suppress(Exception):
                    proc.kill()
                    proc.wait(timeout=3)
            raise RuntimeError(name + " 未完成，请查看 " + str(log_dir / (name + ".log")))
        if proc.returncode:
            raise RuntimeError(name + " 未完成，请查看 " + str(log_dir / (name + ".log")))

    def pg_ready(port):
        import psycopg

        try:
            with psycopg.connect(
                host="127.0.0.1", port=port, dbname="postgres", user="radar",
                password=creds["db"], connect_timeout=1, sslmode="disable",
            ):
                return True
        except psycopg.OperationalError as exc:
            if exc.sqlstate == "28P01":
                raise
            return False

    http = httpx.Client(timeout=2, trust_env=False)

    def url_ok(url):
        try:
            return http.get(url).is_success
        except httpx.RequestError:
            return False

    preview_path = data / "startup-preview.json"
    workspace_fingerprint = hashlib.sha256(config_path.read_bytes()).hexdigest()

    def refresh_startup_preview(base_url):
        try:
            response = http.get(base_url + "/api/member/radar/delivery/startup-preview", timeout=10)
            if not response.is_success:
                LOG.warning("Startup preview unavailable (HTTP %s)", response.status_code)
                return
            snapshot = response.json()
            if not isinstance(snapshot, dict):
                return
            snapshot["workspace"] = workspace_fingerprint
            atomic_json(preview_path, snapshot, fallback_overwrite=True)
        except (httpx.RequestError, OSError, ValueError, TypeError):
            LOG.warning("Could not refresh the startup preview")

    cluster = data / "postgres"
    broker = data / "broker"
    broker.mkdir(exist_ok=True)
    python = [PYTHON, "-I", "-B", "-X", "utf8", __file__]
    try:
        stage("正在准备个人资料库")
        if not (cluster / "PG_VERSION").exists():
            temp = data / ("init-" + secrets.token_hex(5))
            pw = data / "init-password.tmp"
            pw.write_text(creds["db"] + "\n", encoding="ascii")
            try:
                # Pass relative directory and password file names with cwd=pg_cwd so
                # PostgreSQL does not choke on non-ASCII Windows user profile paths.
                try:
                    run_step(
                        "initdb",
                        [
                            pg_bin("initdb.exe"),
                            "-D",
                            temp.name,
                            "-U",
                            "radar",
                            "--pwfile",
                            pw.name,
                            "-A",
                            "scram-sha-256",
                            "-E",
                            "UTF8",
                            "--no-locale",
                        ],
                        120,
                        extra={"LC_ALL": "C", "PGCLIENTENCODING": "UTF8"},
                        cwd=pg_cwd,
                    )
                except Exception:
                    _warn_non_ascii_pg_path(pg_cwd, "initdb")
                    raise
                if cluster.exists():
                    # A cluster without PG_VERSION may still hold the user's data after a
                    # partial restore or quarantine. Keep it aside instead of deleting it.
                    if any(cluster.iterdir()):
                        kept = data / f"postgres.broken-{time.strftime('%Y%m%d-%H%M%S')}"
                        cluster.rename(kept)
                        LOG.warning("Database folder lacked PG_VERSION; kept it as %s", kept.name)
                    else:
                        cluster.rmdir()
                temp.rename(cluster)
            finally:
                pw.unlink(missing_ok=True)
                if temp.exists():
                    shutil.rmtree(temp, ignore_errors=True)

        cleanup_stale_postmaster_pid(cluster)
        elevated = _is_windows_admin()
        if elevated:
            LOG.info("Elevated Windows token detected; starting PostgreSQL via pg_ctl.exe")

        def spawn_pg(port):
            cleanup_stale_postmaster_pid(cluster)
            if elevated:
                proc = _spawn_pg_via_pg_ctl(cluster, pg_cwd, port, log_dir, stopping)
                handles["postgres"] = proc
                return proc
            return start(
                "postgres",
                [pg_bin("postgres.exe"), "-D", cluster.name, "-h", "127.0.0.1", "-p", str(port),
                 "-c", "timezone=UTC"],
                cwd=pg_cwd,
                extra={"LC_ALL": "C", "PGCLIENTENCODING": "UTF8"},
            )

        try:
            pg_port, _pg = start_with_port_retry(
                "postgres", spawn_pg, pg_ready, stopping, exclude=used_ports
            )
        except Exception:
            _warn_non_ascii_pg_path(pg_cwd, "postgres")
            raise
        used_ports.add(pg_port)
        os.environ["DATABASE_URL"] = (
            f"postgresql+psycopg://radar:{creds['db']}@127.0.0.1:{pg_port}/postgres?sslmode=disable"
        )

        if restore_backup is not None:
            stage("正在将备份恢复到新资料目录")
            run_step(
                "restore",
                [pg_bin("pg_restore.exe"), "--no-owner", "--no-privileges", "--exit-on-error",
                 "--single-transaction", "-h", "127.0.0.1", "-p", str(pg_port),
                 "-U", "radar", "-d", "postgres", pg_safe_path(restore_backup)],
                300,
                extra={"PGPASSWORD": creds["db"], "LC_ALL": "C", "PGCLIENTENCODING": "UTF8"},
                cwd=pg_cwd,
            )
            write_state({"phase": "restored", "detail": "备份恢复成功"}, fatal=True)
            return
        stage("正在启动任务队列")

        def spawn_redis(port):
            (broker / "redis.conf").write_text(
                f"bind 127.0.0.1\nport {port}\nprotected-mode yes\n"
                f'requirepass {creds["redis"]}\nappendonly yes\nsave ""\n',
                encoding="ascii",
            )
            redis_holder["client"] = Redis.from_url(
                f"redis://:{creds['redis']}@127.0.0.1:{port}/0",
                socket_connect_timeout=1, socket_timeout=10,
            )
            return start(
                "redis",
                [ROOT / "redis/redis-server.exe", "redis.conf"],
                cwd=broker,
                extra={"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"},
            )

        def redis_ready(_port):
            from redis.exceptions import ConnectionError, TimeoutError

            try:
                return redis_holder["client"].ping()
            except (ConnectionError, TimeoutError):
                return False

        broker_port, _redis = start_with_port_retry(
            "redis", spawn_redis, redis_ready, stopping, exclude=used_ports
        )
        used_ports.add(broker_port)
        r = redis_holder["client"]
        redis_base = f"redis://:{creds['redis']}@127.0.0.1:{broker_port}"
        os.environ.update(
            REDIS_URL=redis_base + "/0",
            CELERY_BROKER_URL=redis_base + "/1",
            CELERY_RESULT_BACKEND=redis_base + "/2",
        )
        checkpoint("storage_ready")
        stage("正在检查资料库版本")
        import psycopg
        from alembic.script import ScriptDirectory

        with psycopg.connect(
            host="127.0.0.1", port=pg_port, dbname="postgres", user="radar",
            password=creds["db"], connect_timeout=5, sslmode="disable",
        ) as connection:
            exists = connection.execute("SELECT to_regclass('alembic_version')").fetchone()[0]
            revision_row = (
                connection.execute("SELECT version_num FROM alembic_version").fetchone()
                if exists
                else None
            )
            revision = revision_row[0] if revision_row else None
            database_bytes = connection.execute(
                "SELECT pg_database_size(current_database())"
            ).fetchone()[0]
        script = ScriptDirectory(str(BACKEND / "alembic"))
        head = script.get_current_head()
        if revision and revision != head:
            from alembic.util import CommandError

            try:
                script.get_revision(revision)
            except CommandError:
                # A downgraded program cannot migrate a newer schema. Stop before the
                # backup, otherwise every failed launch would add another full dump.
                raise RuntimeError(
                    "资料库来自更新版本的 PersonaRadar，请安装最新版本后再打开。"
                ) from None
            stage("更新前正在备份个人资料库")
            backups = data / "backups"
            backups.mkdir(exist_ok=True)
            backup = reusable_backup(backups, revision, data / READY_MARKER)
            if backup is not None:
                LOG.info("Reusing pre-upgrade backup %s from an earlier attempt", backup.name)
            else:
                if shutil.disk_usage(backups).free < database_bytes + 32 * 1024**2:
                    raise RuntimeError("备份磁盘空间不足，请清理空间后重新启动。")
                backup = backups / f"before-{revision}-{time.time_ns()}.dump"
                dump_database(backup, pg_port, creds["db"], stopping=stopping)
            prune_backups(backups, keep=BACKUPS_KEPT, protect=backup)
        if revision != head:
            # Large workspaces on slow disks can take minutes. run_step still stops
            # early when the user quits, and PostgreSQL rolls back an interrupted run.
            run_step("migration", [*python, "migrate"], MIGRATION_TIMEOUT)
        checkpoint("schema_ready")
        from app.core.config import get_settings

        model_config = get_settings()
        default_ollama_host = os.environ["OLLAMA_BASE_URL"]
        storage = choose_ollama(
            data, model_config.minicpm_text_model, model_config.minicpm_vision_model,
            host=default_ollama_host,
        )
        # Re-check system Ollama right before spawning against a shared system store.
        if storage is not None and storage != data / "models":
            sys_compat, _ = system_ollama_models(default_ollama_host)
            if sys_compat:
                LOG.info(
                    "System Ollama became available at %s before bundled startup; "
                    "using system service instead of shared store %s",
                    default_ollama_host,
                    storage,
                )
                storage = None
            elif _is_ollama_running(default_ollama_host):
                LOG.warning(
                    "Incompatible system Ollama detected at %s before bundled startup; "
                    "isolating bundled model store to %s",
                    default_ollama_host,
                    data / "models",
                )
                storage = data / "models"

        managed = None
        model_host_file = data / RUNTIME_MODEL_HOST_FILE
        if storage is not None:
            ollama_port, _ollama_proc = start_bundled_ollama(
                start,
                lambda p: url_ok(f"http://127.0.0.1:{p}/api/version"),
                stopping,
                storage,
                used_ports,
                attempts=3,
                limit=30,
            )
            os.environ["PERSONARADAR_MODEL_ENGINE"] = "bundled"
            os.environ["PERSONARADAR_MODEL_STORAGE"] = str(storage)
            os.environ["PERSONARADAR_MODEL_HOST_FILE"] = str(model_host_file)
            if ollama_port is not None:
                managed = f"http://127.0.0.1:{ollama_port}"
                os.environ["OLLAMA_BASE_URL"] = managed
                _atomic_text(model_host_file, managed, fallback_overwrite=True)
                initial_model_status = "ready"
                checkpoint("model_ready")
            else:
                _terminate_process(handles.pop("ollama", None))
                fallback_port = ports(1, exclude=used_ports)[0]
                used_ports.add(fallback_port)
                managed = f"http://127.0.0.1:{fallback_port}"
                os.environ["OLLAMA_BASE_URL"] = managed
                _atomic_text(model_host_file, managed, fallback_overwrite=True)
                initial_model_status = "failed"
        else:
            os.environ["PERSONARADAR_MODEL_ENGINE"] = "system"
            os.environ.pop("PERSONARADAR_MODEL_STORAGE", None)
            os.environ.pop("PERSONARADAR_MODEL_HOST_FILE", None)
            with contextlib.suppress(OSError):
                model_host_file.unlink(missing_ok=True)
            initial_model_status = "ready"
        os.environ["PERSONARADAR_MODEL_HOST"] = os.environ["OLLAMA_BASE_URL"]
        stage("正在连接论文工作台")

        def spawn_api(port):
            os.environ["PERSONARADAR_PORT"] = str(port)
            return start("api", [*python, "api"])

        api_port, _api = start_with_port_retry(
            "api",
            spawn_api,
            lambda port: url_ok(f"http://127.0.0.1:{port}/{token}/ready"),
            stopping,
            limit=150,
            exclude=used_ports,
        )
        used_ports.add(api_port)
        base = f"http://127.0.0.1:{api_port}/{token}"
        checkpoint("api_spawned")
        checkpoint("reading_ready")
        mark_ready(data)

        roles = ("worker", "interactive", "news")
        services = dict.fromkeys((*roles, "beat"), "starting")
        services["model"] = initial_model_status
        services["feishu"] = "disabled"
        active_feishu_sig = None
        settings_dir = (data / model_config.workspace_settings_dir).resolve()
        service_deadlines = {}
        restart_tracker = ServiceRestartTracker()
        if storage is not None and initial_model_status == "failed":
            restart_tracker.record_crash("model", time.monotonic())
        beat_launched = False

        def start_background(role):
            try:
                marker = log_dir / f"ready-{api_port}-{role}.tmp"
                marker.unlink(missing_ok=True)
                service_markers[role] = marker
                start(role, [*python, role], extra={"PERSONARADAR_SERVICE_READY": str(marker)})
                service_deadlines[role] = time.monotonic() + (60 if role == "feishu" else 150)
            except OSError:
                LOG.exception("Could not start %s", role)
                services[role] = "failed"

        def restart_bundled_ollama():
            nonlocal managed
            prev_port = urlsplit(managed).port if managed else None
            if prev_port is not None:
                used_ports.discard(prev_port)
            try:
                new_port, _proc = start_bundled_ollama(
                    start,
                    lambda p: url_ok(f"http://127.0.0.1:{p}/api/version"),
                    stopping,
                    storage,
                    used_ports,
                    attempts=3,
                    limit=20,
                    preferred_port=prev_port,
                )
                if new_port is not None:
                    managed = f"http://127.0.0.1:{new_port}"
                    os.environ["OLLAMA_BASE_URL"] = managed
                    os.environ["PERSONARADAR_MODEL_HOST"] = managed
                    with contextlib.suppress(OSError):
                        _atomic_text(model_host_file, managed, fallback_overwrite=True)
                    services["model"] = "ready"
                    return
                services["model"] = "failed"
                restart_tracker.record_crash("model", time.monotonic())
            except OSError:
                LOG.exception("Could not restart the bundled model service")
                services["model"] = "failed"
                restart_tracker.record_crash("model", time.monotonic())

        def publish():
            background = compute_background_status(services)
            detail = {
                "starting": "资料已可阅读，后台任务正在启动",
                "degraded": "资料已可阅读，部分后台服务未就绪",
                "ready": "工作台已就绪",
            }[background]
            write_state({
                "phase": "ready", "detail": detail, "base": base,
                "model_host": os.environ["OLLAMA_BASE_URL"],
                "engine": os.environ["PERSONARADAR_MODEL_ENGINE"],
                "services": services, "background_status": background,
                "startup_timings": timings,
            })

        publish()

        recovered = False
        try:
            # Repair previous tasks before allowing any worker to claim new ones.
            recover_workspace(r)
            recovered = True
        except Exception:
            LOG.exception("Could not recover the desktop task queues")
            services.update(dict.fromkeys((*roles, "beat"), "failed"))
            publish()
        if recovered and not stopping():
            for role in roles:
                start_background(role)
        publish()

        # Give the first live read priority over the optional snapshot.
        next_preview_refresh = time.monotonic() + 2
        while not stopping():
            for name in ("postgres", "redis", "api"):
                if handles[name].poll() is not None:
                    raise RuntimeError(f"{name} 已停止，请重新启动工作台")
            previous = services.copy()
            now = time.monotonic()
            for service in (*roles, "model", "beat"):
                proc_key = "ollama" if service == "model" else service
                proc = handles.get(proc_key)
                if proc is not None and proc.poll() is not None:
                    code = proc.returncode
                    handles.pop(proc_key, None)
                    services[service] = "failed"
                    if service != "model" or (storage is not None and managed is not None):
                        delay = restart_tracker.record_crash(service, now)
                        if delay is not None:
                            LOG.warning(
                                "Background service %s exited (code=%s); scheduling restart in %.1fs",
                                service,
                                code,
                                delay,
                            )
                        else:
                            LOG.error(
                                "Background service %s exited (code=%s) and exceeded max restarts "
                                "(%d in %.0fs); leaving service failed",
                                service,
                                code,
                                len(RESTART_BACKOFF_SECONDS),
                                RESTART_WINDOW_SECONDS,
                            )
                elif proc is None and restart_tracker.due_for_restart(service, now) and not stopping():
                    restart_tracker.consume_retry(service)
                    if service == "model":
                        LOG.info("Restarting bundled model service on %s", managed)
                        restart_bundled_ollama()
                    else:
                        LOG.info("Restarting background service %s", service)
                        services[service] = "starting"
                        start_background(service)
                elif proc is not None and services[service] in ("starting", "failed"):
                    if service == "model":
                        available = url_ok(os.environ["OLLAMA_BASE_URL"] + "/api/version")
                    else:
                        marker = service_markers.get(service)
                        available = marker is not None and marker.is_file()
                    if available:
                        services[service] = "ready"
                        if (service + "_ready") not in timings:
                            checkpoint(service + "_ready")
                    elif now >= service_deadlines.get(service, 0):
                        services[service] = "failed"

            beat_action = resolve_beat_launch(
                services,
                roles,
                restart_tracker,
                recovered=recovered,
                beat_launched=beat_launched,
            )
            if beat_action == "launch":
                beat_launched = True
                services["beat"] = "starting"
                start_background("beat")
            elif beat_action == "fail":
                services["beat"] = "failed"

            active_feishu_sig = reconcile_feishu_service(
                settings_dir,
                handles=handles,
                services=services,
                service_markers=service_markers,
                service_deadlines=service_deadlines,
                restart_tracker=restart_tracker,
                active_sig=active_feishu_sig,
                start_background=start_background,
                now=now,
                stopping=stopping,
                clear_heartbeat=lambda: _clear_feishu_heartbeat(r),
                on_ready=lambda: (
                    checkpoint("feishu_ready") if "feishu_ready" not in timings else None
                ),
            )
            if previous != services:
                if (
                    compute_background_status(services) != "starting"
                    and "background_settled" not in timings
                ):
                    checkpoint("background_settled")
                publish()
            if time.monotonic() >= next_preview_refresh:
                refresh_startup_preview(base)
                next_preview_refresh = time.monotonic() + 300
            time.sleep(0.6)
    finally:
        worker_roles = ("worker", "interactive", "news")
        if broadcast_celery_shutdown(handles, os.environ["PERSONARADAR_WORKER"]):
            grace = time.monotonic() + 8
            while time.monotonic() < grace and any(
                name in handles and handles[name].poll() is None for name in worker_roles
            ):
                time.sleep(0.25)

        to_stop = [
            handles[name]
            for name in ("feishu", "beat", "api", "worker", "interactive", "news", "ollama")
            if name in handles and handles[name].poll() is None
        ]
        for proc in to_stop:
            with contextlib.suppress(Exception):
                proc.terminate()
        stop_deadline = time.monotonic() + 8
        while time.monotonic() < stop_deadline and any(proc.poll() is None for proc in to_stop):
            time.sleep(0.2)
        for proc in to_stop:
            if proc.poll() is None:
                with contextlib.suppress(Exception):
                    proc.kill()
                    proc.wait(timeout=3)
        _clear_feishu_heartbeat(r)

        try:
            if "postgres" in handles and handles["postgres"].poll() is None:
                stop_postgres(cluster, pg_cwd, handles["postgres"])
        finally:
            if "redis" in handles:
                stop_redis(handles["redis"], redis_holder["client"])

        with contextlib.suppress(Exception):
            http.close()
        for marker in service_markers.values():
            with contextlib.suppress(Exception):
                marker.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            (data / STOP_REQUEST_FILE).unlink(missing_ok=True)


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in {
        "migrate",
        "api",
        "worker",
        "interactive",
        "news",
        "beat",
        "feishu",
    }:
        child(sys.argv[1])
    else:
        parser = argparse.ArgumentParser()
        parser.add_argument("--data", required=True, type=Path)
        parser.add_argument("--state", required=True, type=Path)
        parser.add_argument("--parent", required=True, type=int)
        parser.add_argument("--restore-backup", type=Path)
        args = parser.parse_args()
        if args.restore_backup is not None:
            args.restore_backup = args.restore_backup.resolve(strict=True)
            if not args.restore_backup.is_file() or (
                args.data.exists() and any(args.data.iterdir())
            ):
                parser.error("恢复需要一个备份文件和空的资料目录")
            if args.state.resolve().parent != args.data.resolve():
                parser.error("恢复状态文件必须位于新资料目录内")
        args.data.mkdir(parents=True, exist_ok=True)
        (args.data/"logs").mkdir(exist_ok=True)
        log_handler = RotatingFileHandler(
            args.data / "logs/startup.log",
            maxBytes=5_000_000,
            backupCount=2,
            encoding="utf-8",
        )
        logging.basicConfig(handlers=[log_handler], level=logging.INFO)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        # Held until this process exits, including on a crash. The installer and
        # uninstaller wait for it so they never replace runtime files still in use.
        supervisor_mutex = hold_supervisor_mutex()
        try:
            stopping = make_stopping(process_tree(args.parent), args.data.resolve())
            with (args.data / "workspace.lock").open("a+b") as lock:
                lock.seek(0)
                # Allow the previous supervisor time to finish a graceful shutdown.
                for attempt in range(180):
                    if stopping():
                        sys.exit(0)
                    try:
                        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if attempt == 179:
                            raise RuntimeError("此资料库仍被另一个工作台使用")
                        time.sleep(0.5)
                supervise(
                    args.data.resolve(),
                    args.state.resolve(),
                    args.parent,
                    args.restore_backup,
                    stopping=stopping,
                )
        except Exception as exc:
            LOG.exception("Workspace stopped")
            with contextlib.suppress(OSError):
                atomic_json(
                    args.state,
                    {"phase": "failed", "detail": str(exc), "logs": str(args.data / "logs")},
                    fallback_overwrite=True,
                )
            sys.exit(1)
