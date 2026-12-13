"""Beijing-time presentation for API JSON responses.

Storage and internal logic stay in UTC; timestamps are converted to
UTC+8 only at the JSON serialization boundary so admin/portal payloads
(and raw-JSON debugging views) read in Beijing time by default.
"""

import json
import re
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from starlette.responses import JSONResponse

BEIJING_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")

# Match only standalone JSON string value tokens representing UTC ISO datetimes
# (ending with +00:00 or Z), avoiding prose timestamps inside abstracts/notes and
# JSON object keys.
_UTC_ISO_RE = re.compile(
    r'(?<![^:,\[\s])"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?)(?:\+00:00|Z)"(?!\s*:)'
)


def _shift_to_beijing(match: re.Match[str]) -> str:
    try:
        moment = datetime.fromisoformat(match.group(1)).replace(tzinfo=UTC)
        converted = moment.astimezone(BEIJING_TZ).isoformat()
    except (ValueError, OverflowError):
        return match.group(0)
    return f'"{converted}"'


def utc_iso_to_beijing(text: str) -> str:
    """Rewrite UTC ISO datetimes embedded in serialized JSON to +08:00."""

    return _UTC_ISO_RE.sub(_shift_to_beijing, text)


class BeijingJSONResponse(JSONResponse):
    """JSONResponse whose rendered datetimes are Beijing time (+08:00)."""

    def render(self, content: Any) -> bytes:
        text = json.dumps(
            content,
            ensure_ascii=False,
            allow_nan=False,
            indent=None,
            separators=(",", ":"),
        )
        return utc_iso_to_beijing(text).encode("utf-8")
