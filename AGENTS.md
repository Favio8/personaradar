# PersonaRadar repository guide

Read README.md and README_zh.md before changing the application. docs/PRD.md describes the product and acceptance criteria. Where a historical expectation diverges from implementation, verify the current behavior and update the relevant guide.

## Repository layout

- backend/ contains FastAPI, PostgreSQL migrations, Celery jobs and model-assisted paper selection.
- frontend/ contains the React workbench and tests.
- desktop/ contains the Tauri shell, Windows supervisor, packaging scripts and independent installer checks.
- docs/demo-guide.zh.md explains reproducible MiniCPM, Zotero and notification checks.

## Development and verification

- Keep personal workspaces, credentials, unredacted logs, model caches and generated packages outside Git.
- Preserve existing recommendation and export receipts. Run database and desktop validation in a disposable workspace.
- Exercise the normal application entry points when changing a workflow. Record whether each check uses local models, test doubles, or a real desktop connection.
- Run backend tests from backend/ and frontend tests with the dependencies in frontend/pnpm-lock.yaml. For a Windows installer, use desktop/distribution/package_windows.py.
- Do not treat a simulated or package-only check as a real-model or lower-memory hardware result.
- Write Git commit messages in English using the repository's emoji, type and description format.

## Engineering guardrails (learned from past audits)

- **Transactions & locks**: Never perform outbound HTTP calls inside `SELECT ... FOR UPDATE`; never open nested `SessionLocal()` inside `Depends(get_db)` routes; lock `MemberProfile` rows before mutating `profile_data` JSONB; wrap every `pypdfium2` call in `PDFIUM_LOCK`; keep Redis rate-limit/semaphore checks atomic (single Lua/ZSET) and match lock acquire/release tokens.
- **Security (fail-closed)**: Validate DNS (`resolve=True`) before opening connections on user-supplied URLs and fail closed on peer verification errors; cap all external HTTP response reads; enforce credential-URL binding on both save and test endpoints; scope every multi-user ID lookup by visibility/ownership; sanitize all external links with `safe_article_url` / `safeHttpUrl` + `rel="noopener noreferrer"` and preserve Tauri/Nginx CSP and window-label guards.
- **LLM & profile boundaries**: Keep hard exclusions explicit-only (never merge `inferred.negative_topics` into hard substring blocks); reject unclosed `<think>` blocks and top-level-only JSON extraction; use boundary-aware regex for numeric grounding; test decay math for fixed points.
- **Cross-platform Windows/Linux**: Never assume `Path.iterdir()` order—catch `OSError` per child, not around the whole loop; always pass explicit `encoding="utf-8"` and configure UTF-8 stdout/stderr in CLI scripts run on non-CJK Windows (`cp1252`); check `returncode` on graceful shutdown helpers (`pg_ctl stop`) and avoid `tar.exe` with non-ASCII zip entries.
- **Frontend & releases**: Batch list queries instead of N+1 polling, forward `AbortSignal`, and use SPA router events instead of `location.assign()` from Tauri; keep Alembic single-head tests in sync (`test_zotero_migration_head`), keep `--features standalone` in CI, and never share `RELEASE_SIGNING_KEY` with unpinned dependency installs.
- See `docs/engineering-lessons.zh.md` for full root-cause analyses and checklists.
