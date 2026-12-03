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
