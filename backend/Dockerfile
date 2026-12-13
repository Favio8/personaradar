FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

RUN pip install --no-cache-dir uv==0.11.28 \
    && useradd --create-home --uid 10001 appuser

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY README.md /README.md
COPY backend/pyproject.toml backend/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev

COPY backend/alembic ./alembic
COPY backend/alembic.ini ./alembic.ini
COPY --chown=appuser:appuser backend/app ./app
COPY --chown=appuser:appuser backend/scripts ./scripts

RUN install -d -m 0700 -o appuser -g appuser /app/data/workspace_settings \
    && mkdir -p /app/data/topic_knowledge /app/data/paper_reviews /app/data/support /app/data/research_directions /app/data/lab_directions \
    && chown -R appuser:appuser /app/data/topic_knowledge /app/data/paper_reviews /app/data/support /app/data/research_directions /app/data/lab_directions \
    && chown appuser:appuser /app /app/data

USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
