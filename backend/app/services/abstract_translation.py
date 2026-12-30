"""Persist source-specific translations without replacing a paper's short summary."""

import hashlib
import logging
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import JobRun, JobStatus, Paper
from app.services.jobs import create_job, mark_job_completed, mark_job_failed, mark_job_running
from app.services.llm_service import LlmService, LlmUnavailableError
from app.services.single_user import LOCAL_CHAT

logger = logging.getLogger(__name__)
KIND = "abstract_translation"
ABSTRACT_QUEUE_TIMEOUT = 900
ABSTRACT_RUN_TIMEOUT = 900
TEXT_LIMIT = 1400
MODEL_ERROR = "中文翻译未完成。请检查模型连接后重试。"
TRANSLATION_TOKENS = re.compile(
    r"(?P<formula>\\\[[\s\S]*?\\\]|\\\([^\r\n]*?\\\)|\$\$[\s\S]*?\$\$|"
    r"(?<!\\)\$[^$\r\n]+?\$)|\s+|\S+?(?=\s|\\[([]|\$|$)"
)


_SENTENCE_BREAK_RE = re.compile(
    r"(?<=[.!?。！？])\s+(?=[A-Z0-9\u4e00-\u9fff\\$])"
)
_URL_LINE_RE = re.compile(r"https?://[^\s<>\"'\)\]]+", re.I)


def _split_sentences_preserving_urls(text: str) -> list[str]:
    """Split text into sentence-sized spans without breaking URLs or LaTeX formulas."""
    spans: list[tuple[int, int]] = [
        (m.start(), m.end())
        for m in re.finditer(
            r"https?://[^\s<>\"']+|\\\[[\s\S]*?\\\]|\\\([^\r\n]*?\\\)|"
            r"\$\$[\s\S]*?\$\$|(?<!\\)\$[^$\r\n]+?\$",
            text,
            re.I,
        )
    ]

    def _inside_protected(pos: int) -> bool:
        return any(start < pos < end for start, end in spans)

    cuts = [0]
    for match in _SENTENCE_BREAK_RE.finditer(text):
        if not _inside_protected(match.start()):
            cuts.append(match.end())
    cuts.append(len(text))
    return [text[a:b].strip() for a, b in zip(cuts, cuts[1:], strict=False) if text[a:b].strip()]


def _split_oversized_sentence(sentence: str) -> list[str]:
    parts: list[str] = []
    part = ""
    cursor = 0
    for match in TRANSLATION_TOKENS.finditer(sentence):
        token = sentence[cursor : match.end()]
        if part.strip() and len(part) + len(token) > TEXT_LIMIT:
            parts.append(part.strip())
            part = ""
        while match.lastgroup != "formula" and len(token) > TEXT_LIMIT:
            parts.append(token[:TEXT_LIMIT].strip())
            token = token[TEXT_LIMIT:]
        part += token
        cursor = match.end()
    tail = (part + sentence[cursor:]).strip()
    if tail:
        parts.append(tail)
    return parts


def translation_parts(source: str) -> list[str]:
    """Chunk an abstract at paragraph/sentence boundaries up to TEXT_LIMIT, never splitting URLs."""
    text = source.strip()
    if not text:
        return []
    if len(text) <= TEXT_LIMIT:
        return [text]
    parts: list[str] = []
    current = ""
    for sentence in _split_sentences_preserving_urls(text):
        if len(sentence) > TEXT_LIMIT:
            if current:
                parts.append(current)
                current = ""
            parts.extend(_split_oversized_sentence(sentence))
            continue
        candidate = f"{current} {sentence}" if current else sentence
        if len(candidate) <= TEXT_LIMIT:
            current = candidate
        else:
            if current:
                parts.append(current)
            current = sentence
    if current:
        parts.append(current)
    return parts


def abstract_source(paper: Paper) -> str:
    return (paper.abstract or "").strip()


def source_hash(source: str) -> str:
    return hashlib.sha256(source.encode()).hexdigest()


def cache_key(paper: Paper) -> str:
    return f"{KIND}:zh:v2:{paper.id}:{source_hash(abstract_source(paper))}"


def find_translation(session: Session, paper: Paper) -> JobRun | None:
    return session.scalar(select(JobRun).where(JobRun.dedupe_key == cache_key(paper)))


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def translation_status(job: JobRun, now: datetime) -> str:
    now_utc = _as_utc(now)
    if job.status == JobStatus.PENDING:
        return (
            "failed"
            if job.created_at is not None
            and now_utc - _as_utc(job.created_at) >= timedelta(seconds=ABSTRACT_QUEUE_TIMEOUT)
            else "queued"
        )
    if job.status == JobStatus.RUNNING:
        anchor = job.started_at or job.created_at
        return (
            "failed"
            if anchor is not None
            and now_utc - _as_utc(anchor) >= timedelta(seconds=ABSTRACT_RUN_TIMEOUT)
            else "running"
        )
    if job.status == JobStatus.COMPLETED and job.result.get("translation"):
        return "completed"
    return "failed"


def translation_payload(paper: Paper, job: JobRun | None, now: datetime) -> dict[str, object]:
    source = abstract_source(paper)
    status = (
        "unavailable" if not source else translation_status(job, now) if job else "not_requested"
    )
    return {
        "original": source,
        "source_hash": source_hash(source) if source else None,
        "status": status,
        "translation": job.result.get("translation") if job and status == "completed" else None,
        "error": (
            (job.error or "翻译任务响应超时，请重试。") if job and status == "failed" else None
        ),
    }


def request_translation(
    session: Session, paper: Paper, now: datetime
) -> tuple[JobRun | None, str | None]:
    source = abstract_source(paper)
    if not source:
        return None, None
    key = cache_key(paper)
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
    job = find_translation(session, paper)
    if job and translation_status(job, now) != "failed":
        return job, None
    attempt = str(uuid4())
    parameters = {"paper_id": paper.id, "source_hash": source_hash(source), "attempt": attempt}
    if job is None:
        job = create_job(session, KIND, LOCAL_CHAT, dedupe_key=key, parameters=parameters)
    else:
        job.created_at = now
        job.status = JobStatus.PENDING
        job.started_at = job.finished_at = None
        job.progress = 0
        job.error = None
        job.result = {}
        job.parameters = parameters
    job.celery_task_id = attempt
    return job, attempt


def _locked_attempt(session: Session, job_id: str, attempt: str) -> JobRun | None:
    job = session.scalar(
        select(JobRun)
        .where(JobRun.id == job_id, JobRun.kind == KIND)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return job if job and job.parameters.get("attempt") == attempt else None


def translation_dispatch_failed(session: Session, job_id: str, attempt: str) -> None:
    job = _locked_attempt(session, job_id, attempt)
    if job and job.status == JobStatus.PENDING:
        mark_job_failed(job, "翻译任务未能排队，请检查工作台任务服务后重试。")
    session.commit()


def run_translation(session: Session, settings: Settings, job_id: str, attempt: str) -> None:
    job = _locked_attempt(session, job_id, attempt)
    if not job or job.status != JobStatus.PENDING:
        return
    paper_id = job.parameters.get("paper_id")
    paper = session.get(Paper, paper_id) if isinstance(paper_id, int) else None
    source = abstract_source(paper) if paper else ""
    if not source or source_hash(source) != job.parameters.get("source_hash"):
        mark_job_failed(job, "来源摘要已更新，请重新打开摘要。")
        session.commit()
        return
    mark_job_running(job)
    session.commit()

    translation = None
    failure_message = MODEL_ERROR
    try:
        model = LlmService(settings, priority="interactive")
        parts = translation_parts(source)
        translation = "\n\n".join(model.translate_abstract_part(part) for part in parts)
    except LlmUnavailableError as exc:
        logger.warning("Abstract translation unavailable job=%s error=%s", job_id, exc)
        failure_message = MODEL_ERROR
    except Exception as exc:
        logger.warning(
            "Abstract translation failed job=%s error=%s detail=%s",
            job_id,
            type(exc).__name__,
            exc,
        )
        failure_message = "中文翻译未完成：模型未能生成有效中文译文，请重试。"

    current = _locked_attempt(session, job_id, attempt)
    if not current or current.status != JobStatus.RUNNING:
        return
    if translation:
        mark_job_completed(current, {"translation": translation})
    else:
        mark_job_failed(current, failure_message)
    session.commit()
