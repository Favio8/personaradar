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
import time
from ctypes import wintypes
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
HIDDEN = subprocess.CREATE_NO_WINDOW
PYTHON = ROOT / "python/python.exe"
PG = ROOT / "postgres/bin"
LOG = logging.getLogger("desktop")


def atomic_json(path, value, *, sync=False):
    temp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    payload = json.dumps(value, ensure_ascii=False)
    try:
        with temp.open("w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            if sync:
                os.fsync(stream.fileno())
        for attempt in range(10):
            try:
                os.replace(temp, path)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.04 * (attempt + 1))
    finally:
        temp.unlink(missing_ok=True)


def signal_ready_file(signal):
    ready_file = os.environ.get("PERSONARADAR_SERVICE_READY")
    if ready_file:
        def ready(**_kwargs):
            Path(ready_file).touch()

        signal.connect(ready, weak=False)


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
        celery_app.start(
            ["beat", "--loglevel=WARNING", "--schedule", str(Path.cwd() / "beat-schedule")]
        )
    else:
        from celery.signals import worker_ready

        from app.workers.celery_app import celery_app

        signal_ready_file(worker_ready)

        interactive = role == "interactive"
        news = role == "news"
        if interactive or news:
            celery_app.conf.include = ("app.workers.radar_tasks",)
        queues = "desktop_news" if news else (
            "desktop_interactive" if interactive else "core,llm,topic_research"
        )
        node = os.environ["PERSONARADAR_WORKER"]
        if interactive:
            node = "interactive-" + node
        if news:
            node = "news-" + node
        celery_app.worker_main(
            [
                "worker",
                "--pool=solo",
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


def dump_database(backup, pg_port, password):
    """Write a pg_dump archive and keep it only after pg_restore can list it."""
    pending = backup.with_suffix(".tmp")
    try:
        with pending.open("xb") as stream:
            subprocess.run(
                [PG / "pg_dump.exe", "-Fc", "-h", "127.0.0.1", "-p", str(pg_port),
                 "-U", "radar", "postgres"],
                stdout=stream,
                stderr=subprocess.PIPE,
                env=os.environ | {"PGPASSWORD": password},
                creationflags=HIDDEN,
                check=True,
            )
        subprocess.run(
            [PG / "pg_restore.exe", "-l", pending],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=HIDDEN,
            check=True,
        )
        pending.replace(backup)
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


def ports(count):
    with contextlib.ExitStack() as stack:
        listeners = [stack.enter_context(socket.socket()) for _ in range(count)]
        for listener in listeners:
            listener.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in listeners]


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
    system_storage = Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama/models")
    # The system app may be closed even when its models are already on disk.
    if system_storage.is_absolute() and coverage(
        model_manifests(system_storage, names)
    ) > coverage(private_models):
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
        if interrupted or cancelled:
            from app.workers.tasks import personalized_lock_key

            redis.delete(personalized_lock_key(LOCAL_CHAT))
        translations = session.scalars(
            select(JobRun).where(
                JobRun.kind == "abstract_translation",
                JobRun.chat_id == LOCAL_CHAT,
                JobRun.status == JobStatus.RUNNING,
            )
        )
        for job in translations:
            mark_job_failed(job, "上次退出工作台时翻译中断，请重试。")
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
    os.chdir(data)
    stopping = stopping or process_tree(parent)
    sys.path.insert(0, str(BACKEND))
    config_path = data / "credentials.json"
    if not config_path.exists():
        atomic_json(
            config_path,
            {key: secrets.token_hex(32) for key in ("db", "redis", "admin", "session")},
            sync=True,
        )
    creds = json.loads(config_path.read_text(encoding="utf-8"))
    pg_port, broker_port, api_port = ports(3)
    token = secrets.token_urlsafe(40)
    base = f"http://127.0.0.1:{api_port}/{token}"
    redis_base = f"redis://:{creds['redis']}@127.0.0.1:{broker_port}"
    # Avoid inheriting a developer's remote credentials, DB or workstation .env.
    from app.core.config import Settings

    for key in Settings.model_fields:
        os.environ.pop(key.upper(), None)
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
        DATABASE_URL=f"postgresql+psycopg://radar:{creds['db']}@127.0.0.1:{pg_port}/postgres",
        REDIS_URL=redis_base + "/0",
        CELERY_BROKER_URL=redis_base + "/1",
        CELERY_RESULT_BACKEND=redis_base + "/2",
        SINGLE_USER_MODE="true",
        DESKTOP_MANAGED="true",
        APP_ENV="production",
        LLM_PROVIDER="ollama",
        ARXIV_MAX_CANDIDATES="12",
        DISCOVERY_LLM_SHORTLIST_LIMIT="12",
        LLM_ANALYSIS_CONCURRENCY="1",
        TOPIC_SEARCH_MODE="free",
        ADMIN_API_TOKEN=creds["admin"],
        ADMIN_INITIAL_PASSWORD=creds["admin"],
        ADMIN_SESSION_SECRET=creds["session"],
        PERSONARADAR_SESSION=token,
        PERSONARADAR_PORT=str(api_port),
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
    files = []
    timings = {}
    service_markers = {}

    def checkpoint(name):
        timings[name] = round(time.monotonic() - started_at, 3)
        LOG.info("Startup %s: %.3fs", name, timings[name])

    def start(name, args, cwd=data, extra=None, private=False):
        path = log_dir / (name + ".log")
        if path.exists() and path.stat().st_size > 5_000_000:
            os.replace(path, path.with_suffix(".old.log"))
        stream = path.open("ab")
        files.append(stream)
        proc = subprocess.Popen(
            [str(a) for a in args],
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=stream,
            cwd=cwd,
            env=(public_env(os.environ) if private else dict(os.environ)) | (extra or {}),
            creationflags=HIDDEN,
        )
        handles[name] = proc
        return proc

    def stage(label):
        atomic_json(state, {"phase": "starting", "detail": label})

    def run_step(name, args, limit, extra=None):
        proc = start(name, args, extra=extra)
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

    def pg_ready():
        import psycopg

        try:
            with psycopg.connect(
                host="127.0.0.1", port=pg_port, dbname="postgres", user="radar",
                password=creds["db"], connect_timeout=1,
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

    def refresh_startup_preview():
        try:
            response = http.get(base + "/api/member/radar/delivery/startup-preview")
            if not response.is_success:
                LOG.warning("Startup preview unavailable (HTTP %s)", response.status_code)
                return
            snapshot = response.json()
            if not isinstance(snapshot, dict):
                return
            snapshot["workspace"] = workspace_fingerprint
            atomic_json(preview_path, snapshot)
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
                run_step(
                    "initdb",
                    [
                        PG / "initdb.exe",
                        "-D",
                        temp,
                        "-U",
                        "radar",
                        "--pwfile",
                        pw,
                        "-A",
                        "scram-sha-256",
                        "-E",
                        "UTF8",
                        "--no-locale",
                    ],
                    120,
                )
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
        pg = start(
            "postgres", [PG / "postgres.exe", "-D", cluster, "-h", "127.0.0.1", "-p", str(pg_port),
                         "-c", "timezone=UTC"]
        )
        if restore_backup is not None:
            wait_for(pg_ready, pg, stopping)
            stage("正在将备份恢复到新资料目录")
            run_step(
                "restore",
                [PG / "pg_restore.exe", "--no-owner", "--no-privileges", "--exit-on-error",
                 "--single-transaction", "-h", "127.0.0.1", "-p", str(pg_port),
                 "-U", "radar", "-d", "postgres", restore_backup],
                300, extra={"PGPASSWORD": creds["db"]},
            )
            atomic_json(state, {"phase": "restored", "detail": "备份恢复成功"})
            return
        stage("正在启动任务队列")
        (broker / "redis.conf").write_text(
            f"bind 127.0.0.1\nport {broker_port}\nprotected-mode yes\n"
            f'requirepass {creds["redis"]}\nappendonly yes\nsave ""\n',
            encoding="ascii",
        )
        redis = start("redis", [ROOT / "redis/redis-server.exe", "redis.conf"], cwd=broker)
        r = Redis.from_url(redis_base + "/0", socket_connect_timeout=1, socket_timeout=3)

        def redis_ready():
            from redis.exceptions import ConnectionError, TimeoutError

            try:
                return r.ping()
            except (ConnectionError, TimeoutError):
                return False

        wait_for(pg_ready, pg, stopping)
        wait_for(redis_ready, redis, stopping)
        checkpoint("storage_ready")
        stage("正在检查资料库版本")
        import psycopg
        from alembic.script import ScriptDirectory

        with psycopg.connect(
            host="127.0.0.1", port=pg_port, dbname="postgres", user="radar", password=creds["db"]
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
                dump_database(backup, pg_port, creds["db"])
            prune_backups(backups, keep=BACKUPS_KEPT, protect=backup)
        if revision != head:
            # Large workspaces on slow disks can take minutes. run_step still stops
            # early when the user quits, and PostgreSQL rolls back an interrupted run.
            run_step("migration", [*python, "migrate"], MIGRATION_TIMEOUT)
        checkpoint("schema_ready")
        from app.core.config import get_settings

        model_config = get_settings()
        storage = choose_ollama(
            data, model_config.minicpm_text_model, model_config.minicpm_vision_model,
            host=os.environ["OLLAMA_BASE_URL"],
        )
        if storage is not None:
            port = ports(1)[0]
            managed = f"http://127.0.0.1:{port}"
            os.environ["OLLAMA_BASE_URL"] = managed
            os.environ["PERSONARADAR_MODEL_ENGINE"] = "bundled"
            os.environ["PERSONARADAR_MODEL_STORAGE"] = str(storage)
        else:
            os.environ["PERSONARADAR_MODEL_ENGINE"] = "system"
            os.environ.pop("PERSONARADAR_MODEL_STORAGE", None)
        os.environ["PERSONARADAR_MODEL_HOST"] = os.environ["OLLAMA_BASE_URL"]
        stage("正在连接论文工作台")
        api = start("api", [*python, "api"])
        checkpoint("api_spawned")
        wait_for(lambda: url_ok(base + "/ready"), api, stopping, 150)
        checkpoint("reading_ready")
        mark_ready(data)

        roles = ("worker", "interactive", "news")
        services = dict.fromkeys((*roles, "model", "beat"), "starting")
        service_deadlines = {}

        def start_background(role):
            try:
                marker = log_dir / f"ready-{api_port}-{role}.tmp"
                marker.unlink(missing_ok=True)
                service_markers[role] = marker
                start(role, [*python, role], extra={"PERSONARADAR_SERVICE_READY": str(marker)})
                service_deadlines[role] = time.monotonic() + 150
            except OSError:
                LOG.exception("Could not start %s", role)
                services[role] = "failed"

        def publish():
            background = "starting" if "starting" in services.values() else (
                "degraded" if "failed" in services.values() else "ready"
            )
            detail = {
                "starting": "资料已可阅读，后台任务正在启动",
                "degraded": "资料已可阅读，部分后台服务未就绪",
                "ready": "工作台已就绪",
            }[background]
            atomic_json(state, {
                "phase": "ready", "detail": detail, "base": base,
                "model_host": os.environ["OLLAMA_BASE_URL"],
                "engine": os.environ["PERSONARADAR_MODEL_ENGINE"],
                "services": services, "background_status": background,
                "startup_timings": timings,
            })

        publish()
        if storage is None:
            services["model"] = "ready"
        else:
            try:
                start("ollama", [ROOT / "ollama/ollama.exe", "serve"], extra={
                    "OLLAMA_HOST": managed, "OLLAMA_MODELS": str(storage), "OLLAMA_NOPRUNE": "true",
                    "OLLAMA_MAX_LOADED_MODELS": "1", "OLLAMA_NUM_PARALLEL": "1",
                }, private=True)
                service_deadlines["model"] = time.monotonic() + 150
            except OSError:
                LOG.exception("Could not start the bundled model service")
                services["model"] = "failed"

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
            for service in (*roles, "model", "beat"):
                proc = handles.get("ollama" if service == "model" else service)
                if proc and proc.poll() is not None:
                    services[service] = "failed"
                elif proc and services[service] in ("starting", "failed"):
                    if service == "model":
                        available = url_ok(os.environ["OLLAMA_BASE_URL"] + "/api/version")
                    else:
                        marker = service_markers.get(service)
                        available = marker is not None and marker.is_file()
                    if available:
                        services[service] = "ready"
                        checkpoint(service + "_ready")
                    elif time.monotonic() >= service_deadlines[service]:
                        services[service] = "failed"

            if ("beat" not in handles and services["beat"] == "starting"
                and all(services[role] != "starting" for role in roles)):
                if any(services[role] == "ready" for role in roles):
                    start_background("beat")
                else:
                    services["beat"] = "failed"
            if previous != services:
                if "starting" not in services.values() and "background_settled" not in timings:
                    checkpoint("background_settled")
                publish()
            if time.monotonic() >= next_preview_refresh:
                refresh_startup_preview()
                next_preview_refresh = time.monotonic() + 60
            time.sleep(0.6)
    finally:
        worker_roles = ("worker", "interactive", "news")
        if any(name in handles and handles[name].poll() is None for name in worker_roles):
            with contextlib.suppress(Exception):
                from app.workers.celery_app import celery_app

                celery_app.control.broadcast(
                    "shutdown", destination=[
                        os.environ["PERSONARADAR_WORKER"],
                        "interactive-" + os.environ["PERSONARADAR_WORKER"],
                        "news-" + os.environ["PERSONARADAR_WORKER"],
                    ]
                )
            grace = time.monotonic() + 8
            while time.monotonic() < grace and any(
                name in handles and handles[name].poll() is None for name in worker_roles
            ):
                time.sleep(0.25)

        to_stop = [
            handles[name]
            for name in ("beat", "api", "worker", "interactive", "news", "ollama")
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

        if "redis" in handles and handles["redis"].poll() is None:
            with contextlib.suppress(Exception):
                r.shutdown(nosave=True)
            with contextlib.suppress(Exception):
                handles["redis"].wait(timeout=3)
            if handles["redis"].poll() is None:
                with contextlib.suppress(Exception):
                    handles["redis"].terminate()
                    handles["redis"].wait(timeout=3)

        if "postgres" in handles and handles["postgres"].poll() is None:
            try:
                subprocess.run(
                    [PG / "pg_ctl.exe", "stop", "-D", cluster, "-m", "fast", "-w", "-t", "20"],
                    capture_output=True,
                    creationflags=HIDDEN,
                    timeout=25,
                )
            except Exception:
                LOG.warning("pg_ctl stop did not complete cleanly; terminating postgres")
                with contextlib.suppress(Exception):
                    handles["postgres"].terminate()
                    handles["postgres"].wait(timeout=5)

        for stream in files:
            with contextlib.suppress(Exception):
                stream.close()
        with contextlib.suppress(Exception):
            http.close()
        for marker in service_markers.values():
            with contextlib.suppress(Exception):
                marker.unlink(missing_ok=True)


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in {"migrate", "api", "worker", "interactive", "news", "beat"}:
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
        logging.basicConfig(
            filename=args.data / "logs/startup.log", level=logging.INFO, encoding="utf-8"
        )
        logging.getLogger("httpx").setLevel(logging.WARNING)
        # Held until this process exits, including on a crash. The installer and
        # uninstaller wait for it so they never replace runtime files still in use.
        supervisor_mutex = hold_supervisor_mutex()
        try:
            stopping = process_tree(args.parent)
            with (args.data / "workspace.lock").open("a+b") as lock:
                lock.seek(0)
                # Allow the previous supervisor time to finish a graceful shutdown.
                for attempt in range(80):
                    if stopping():
                        sys.exit(0)
                    try:
                        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if attempt == 79:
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
            atomic_json(
                args.state, {"phase": "failed", "detail": str(exc), "logs": str(args.data / "logs")}
            )
            sys.exit(1)
