"""Atomic single-user preferences shared by the API and scan workers."""

import json
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import SecretStr

from app.core.config import Settings

Section = Literal["model", "zotero"]
FIELDS: dict[Section, tuple[str, ...]] = {
    "model": (
        "llm_provider",
        "ollama_base_url",
        "minicpm_text_model",
        "minicpm_vision_model",
        "openai_base_url",
        "openai_model",
        "openai_api_key",
    ),
    "zotero": ("zotero_mode", "zotero_library_id", "zotero_api_key"),
}
SECRETS = {"openai_api_key", "zotero_api_key"}


def with_workspace_overrides(base: Settings) -> Settings:
    if not base.single_user_mode:
        return base
    updates: dict[str, object] = {}
    for section, names in FIELDS.items():
        path = base.workspace_settings_dir / f"{section}.json"
        try:
            values = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        for name in names:
            if name in values:
                updates[name] = SecretStr(values[name]) if name in SECRETS else values[name]
    return base.model_copy(update=updates) if updates else base


def save_section(settings: Settings, section: Section, values: dict[str, str]) -> None:
    write_workspace_preferences(
        settings, section, {key: values[key] for key in values if key in FIELDS[section]}
    )


def write_workspace_preferences(
    settings: Settings, section: str, values: dict[str, object]
) -> None:
    directory = settings.workspace_settings_dir
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(values, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(filename, directory / f"{section}.json")
    finally:
        Path(filename).unlink(missing_ok=True)
