# Contributing to PersonaRadar

Thank you for your interest in contributing to **PersonaRadar**!

## Development Setup

### Prerequisites
- Python 3.11+ with [uv](https://docs.astral.sh/uv/)
- Node.js 20+ with [pnpm](https://pnpm.io/) (`pnpm@11`)
- Docker (for PostgreSQL 16 and Redis 7) or the standalone Windows desktop runtime
- [Ollama](https://ollama.com/download) with `openbmb/minicpm5-2b:2b` and `openbmb/minicpm-v4.7:1b` for local model verification
- Rust + MSVC + Tauri v2 CLI (only required for desktop shell development)

### Backend (`backend/`)
```bash
cd backend
uv sync --frozen --group dev
uv run ruff check .
uv run pytest
```

### Frontend (`frontend/`)
```bash
cd frontend
pnpm install --frozen-lockfile
pnpm test
pnpm build
```

For end-to-end desktop layout verification (uses mocked API responses):
```bash
cd frontend
pnpm test:e2e
```

### Windows Standalone Package (`desktop/`)
```bash
python desktop/distribution/package_windows.py
```
Pass `--reuse-runtime` when iterating only on frontend or Tauri shell changes.

## Contribution Guidelines

1. **Keep secrets and personal data out of Git**: Never commit `.env` files, personal Zotero/Feishu credentials, unredacted logs, model weights, or generated installers.
2. **Evidence-first verification**: Record clearly in your PR whether checks ran with unit mocks, local MiniCPM models, or real desktop Zotero/Feishu connections. Do not treat simulated tests as real-model or lower-memory hardware benchmarks.
3. **Commit message convention**: Write English commit messages using the repository's emoji + type format, e.g.:
   - `✨ feat: add multimodal PDF table evidence viewer`
   - `🐛 fix: keep drawer header actions clear of desktop window controls`
   - `🧪 test: cover cropped PDF evidence image endpoint`
   - `📝 docs: update Spark Program S2 reproduction steps`

## Licensing

By contributing to PersonaRadar, you agree that your contributions will be licensed under the [Apache License 2.0](LICENSE).
