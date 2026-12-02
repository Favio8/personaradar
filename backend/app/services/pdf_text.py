"""Normalize extracted PDF glyphs for Unicode text and PostgreSQL JSONB."""

import re

_UNSAFE = re.compile(r"[\x00\ud800-\udfff]")


def extracted_text(value: str) -> str:
    if not _UNSAFE.search(value):
        return value
    # Some PDF CMaps emit individual UTF-16 code units. Decode valid pairs
    # together, and mark only malformed glyphs as missing.
    return (
        value.encode("utf-16-le", "surrogatepass")
        .decode("utf-16-le", "replace")
        .replace("\x00", "\ufffd")
    )
