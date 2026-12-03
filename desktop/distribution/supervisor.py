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

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
HIDDEN = subprocess.CREATE_NO_WINDOW
PYTHON = ROOT / "python/python.exe"
PG = ROOT / "postgres/bin"
LOG = logging.getLogger("desktop")


def atomic_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def child(role):
    sys.path.insert(0, str(BACKEND))
    if role == "migrate":
        from alembic import command
        from alembic.config import Config

        config = Config(str(BACKEND / "alembic.ini"))
        config.set_main_option("script_location", str(BACKEND / "alembic"))
        command.upgrade(config, "head")
    elif role == "api":
        import uvicorn
        from fastapi import FastAPI
        from starlette.middleware.trustedhost import TrustedHostMiddleware
        from app.main import app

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
        from app.workers.celery_app import celery_app

        celery_app.start(
            ["beat", "--loglevel=WARNING", "--schedule", str(Path.cwd() / "beat-schedule")]
        )
    else:
        from app.workers.celery_app import celery_app

        interactive = role == "interactive"
        news = role == "news"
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


def supervise(data, state, parent, restore_backup=None):
    os.chdir(data)
    stopping = process_tree(parent)
    sys.path.insert(0, str(BACKEND))
    config_path = data / "credentials.json"
    if not config_path.exists():
        atomic_json(
            config_path, {key: secrets.token_hex(32) for key in ("db", "redis", "admin", "session")}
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

    def start(name, args, cwd=data, extra=None):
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
            env=os.environ | (extra or {}),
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
        if proc.poll() is None or proc.returncode:
            raise RuntimeError(name + " 未完成，请查看 " + str(log_dir / (name + ".log")))

    def pg_ready():
        return (
            subprocess.run(
                [
                    PG / "pg_isready.exe",
                    "-h",
                    "127.0.0.1",
                    "-p",
                    str(pg_port),
                    "-U",
                    "radar",
                    "-d",
                    "postgres",
                ],
                capture_output=True,
                creationflags=HIDDEN,
            ).returncode
            == 0
        )

    def url_ok(url):
        try:
            return httpx.get(url, timeout=2, trust_env=False).is_success
        except httpx.RequestError:
            return False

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
                temp.rename(cluster)
            finally:
                pw.unlink(missing_ok=True)
                if temp.exists():
                    shutil.rmtree(temp)
        pg = start(
            "postgres", [PG / "postgres.exe", "-D", cluster, "-h", "127.0.0.1", "-p", str(pg_port),
                         "-c", "timezone=UTC"]
        )
        wait_for(pg_ready, pg, stopping)
        if restore_backup is not None:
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
        r = Redis.from_url(redis_base + "/0", socket_connect_timeout=1)

        def redis_ready():
            from redis.exceptions import ConnectionError, TimeoutError

            try:
                return r.ping()
            except (ConnectionError, TimeoutError):
                return False

        wait_for(redis_ready, redis, stopping)
        stage("正在检查资料库版本")
        import psycopg
        from alembic.script import ScriptDirectory

        with psycopg.connect(
            host="127.0.0.1", port=pg_port, dbname="postgres", user="radar", password=creds["db"]
        ) as connection:
            exists = connection.execute("SELECT to_regclass('alembic_version')").fetchone()[0]
            revision = (
                connection.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                if exists
                else None
            )
            database_bytes = connection.execute(
                "SELECT pg_database_size(current_database())"
            ).fetchone()[0]
        head = ScriptDirectory(str(BACKEND / "alembic")).get_current_head()
        if revision and revision != head:
            stage("更新前正在备份个人资料库")
            backups = data / "backups"
            backups.mkdir(exist_ok=True)
            if shutil.disk_usage(backups).free < database_bytes + 32 * 1024**2:
                raise RuntimeError("备份磁盘空间不足，请清理空间后重新启动。")
            backup = backups / f"before-{revision}-{time.time_ns()}.dump"
            pending = backup.with_suffix(".tmp")
            try:
                with pending.open("xb") as stream:
                    subprocess.run(
                        [
                            PG / "pg_dump.exe",
                            "-Fc",
                            "-h",
                            "127.0.0.1",
                            "-p",
                            str(pg_port),
                            "-U",
                            "radar",
                            "postgres",
                        ],
                        stdout=stream,
                        stderr=subprocess.PIPE,
                        env=os.environ | {"PGPASSWORD": creds["db"]},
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
        if revision != head:
            run_step("migration", [*python, "migrate"], 240)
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
            # Keep the model storage outside the install directory through upgrades.
            ollama = start(
                "ollama",
                [ROOT / "ollama/ollama.exe", "serve"],
                extra={
                    "OLLAMA_HOST": managed,
                    "OLLAMA_MODELS": str(storage),
                    "OLLAMA_NOPRUNE": "true",
                    "OLLAMA_MAX_LOADED_MODELS": "1",
                    "OLLAMA_NUM_PARALLEL": "1",
                },
            )
            wait_for(lambda: url_ok(managed + "/api/version"), ollama, stopping)
            os.environ["PERSONARADAR_MODEL_ENGINE"] = "bundled"
            os.environ["PERSONARADAR_MODEL_STORAGE"] = str(storage)
        else:
            os.environ["PERSONARADAR_MODEL_ENGINE"] = "system"
            os.environ.pop("PERSONARADAR_MODEL_STORAGE", None)
        os.environ["PERSONARADAR_MODEL_HOST"] = os.environ["OLLAMA_BASE_URL"]
        from sqlalchemy import select
        from app.db.models import JobRun, JobStatus
        from app.db.models_zotero import ZoteroExport
        from app.db.session import SessionLocal
        from app.services.jobs import mark_job_failed
        from app.services.single_user import LOCAL_CHAT
        from app.services.zotero_export import mark_export_interrupted

        # The exclusive workspace lock is held and there are no workers yet.
        with SessionLocal.begin() as session:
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
                from app.workers.tasks import personalized_lock_key

                r.delete(personalized_lock_key(LOCAL_CHAT))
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
            for export in session.scalars(select(ZoteroExport).where(
                ZoteroExport.status == "running"
            )):
                mark_export_interrupted(
                    export, "worker_interrupted", "上次退出时 Zotero 入库中断，重试可继续补写。"
                )
        stage("正在连接论文工作台")
        api = start("api", [*python, "api"])
        worker = start("worker", [*python, "worker"])
        interactive_worker = start("interactive", [*python, "interactive"])
        news_worker = start("news", [*python, "news"])
        wait_for(lambda: url_ok(base + "/ready"), api, stopping, 150)
        from app.workers.celery_app import celery_app

        target = os.environ["PERSONARADAR_WORKER"]
        wait_for(
            lambda: (celery_app.control.inspect(destination=[target], timeout=1).ping() or {}).get(
                target
            ),
            worker,
            stopping,
            150,
        )
        interactive_target = "interactive-" + target
        wait_for(
            lambda: (celery_app.control.inspect(destination=[interactive_target], timeout=1)
                     .ping() or {}).get(interactive_target),
            interactive_worker, stopping, 150,
        )
        news_target = "news-" + target
        wait_for(
            lambda: (celery_app.control.inspect(destination=[news_target], timeout=1)
                     .ping() or {}).get(news_target),
            news_worker, stopping, 150,
        )
        start("beat", [*python, "beat"])
        atomic_json(
            state,
            {
                "phase": "ready",
                "detail": "工作台已就绪",
                "base": base,
                "model_host": os.environ["OLLAMA_BASE_URL"],
                "engine": os.environ["PERSONARADAR_MODEL_ENGINE"],
            },
        )
        while not stopping():
            for name in ("postgres", "redis", "api", "worker", "interactive", "news", "beat", "ollama"):
                if name in handles and handles[name].poll() is not None:
                    raise RuntimeError(f"{name} 已停止，请重新启动工作台")
            time.sleep(0.6)
    finally:
        if "beat" in handles and handles["beat"].poll() is None:
            handles["beat"].terminate()
            handles["beat"].wait(timeout=8)
        if "worker" in handles and handles["worker"].poll() is None:
            with contextlib.suppress(Exception):
                from app.workers.celery_app import celery_app

                celery_app.control.broadcast(
                    "shutdown", destination=[
                        os.environ["PERSONARADAR_WORKER"],
                        "interactive-" + os.environ["PERSONARADAR_WORKER"],
                        "news-" + os.environ["PERSONARADAR_WORKER"],
                    ]
                )
                handles["worker"].wait(timeout=10)
        for name in ("api", "worker", "interactive", "news", "ollama"):
            p = handles.get(name)
            if p and p.poll() is None:
                p.terminate()
                p.wait(timeout=8)
        if "redis" in handles and handles["redis"].poll() is None:
            with contextlib.suppress(Exception):
                r.shutdown(nosave=True)
        if "postgres" in handles and handles["postgres"].poll() is None:
            subprocess.run(
                [PG / "pg_ctl.exe", "stop", "-D", cluster, "-m", "fast", "-w", "-t", "20"],
                capture_output=True,
                creationflags=HIDDEN,
                timeout=25,
            )
        for stream in files:
            stream.close()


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
        try:
            with (args.data / "workspace.lock").open("a+b") as lock:
                lock.seek(0)
                # Allow the previous supervisor time to finish a graceful shutdown.
                for attempt in range(80):
                    try:
                        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if attempt == 79:
                            raise RuntimeError("此资料库仍被另一个工作台使用")
                        time.sleep(0.5)
                supervise(
                    args.data.resolve(), args.state.resolve(), args.parent, args.restore_backup,
                )
        except Exception as exc:
            LOG.exception("Workspace stopped")
            atomic_json(
                args.state, {"phase": "failed", "detail": str(exc), "logs": str(args.data / "logs")}
            )
            sys.exit(1)
