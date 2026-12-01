"""Serve the built portal and the real API together for local acceptance.

No source/model adapters are replaced here. No scheduler or Feishu listener is
started. The caller supplies the normal environment and the worker separately.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import uvicorn  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from app.main import app  # noqa: E402

DIST = BACKEND.parent / "frontend/dist"
if not (DIST / "index.html").is_file():
    raise RuntimeError("Build the frontend with pnpm build before starting local preview")
app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="preview-assets")


@app.get("/{path:path}", include_in_schema=False)
def frontend(path: str) -> FileResponse:
    if path.startswith(("api/", "data/", "assets/")):
        raise HTTPException(status_code=404)
    return FileResponse(DIST / "index.html")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("RR_PREVIEW_PORT", "8000")))
