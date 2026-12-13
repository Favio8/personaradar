import asyncio
import json
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from httpx import ASGITransport, AsyncClient

from app.core.timezone import BEIJING_TZ, BeijingJSONResponse, utc_iso_to_beijing


def test_beijing_tz_offset() -> None:
    assert BEIJING_TZ.utcoffset(None) == timedelta(hours=8)


def test_converter_shifts_utc_iso_to_beijing() -> None:
    text = '{"started_at": "2026-08-17T13:58:08.959503+00:00", "digest_date": "2026-08-17"}'

    converted = utc_iso_to_beijing(text)

    assert '"started_at": "2026-08-17T21:58:08.959503+08:00"' in converted
    assert '"digest_date": "2026-08-17"' in converted


def test_converter_rolls_over_midnight() -> None:
    converted = utc_iso_to_beijing('{"at": "2026-08-17T20:00:00+00:00"}')

    assert '"at": "2026-08-18T04:00:00+08:00"' in converted


def test_converter_handles_z_suffix_and_keeps_local_offsets() -> None:
    text = '{"z": "2026-01-01T00:00:00Z", "local": "2026-01-01T08:00:00+08:00"}'

    converted = utc_iso_to_beijing(text)

    assert '"z": "2026-01-01T08:00:00+08:00"' in converted
    assert '"local": "2026-01-01T08:00:00+08:00"' in converted


def test_render_encodes_beijing_timestamps() -> None:
    payload = {
        "items": [
            {"created_at": datetime(2026, 8, 17, 16, 0, 0, tzinfo=UTC)},
        ],
    }

    encoded = jsonable_encoder(payload)  # FastAPI runs this before render()

    raw = BeijingJSONResponse(content=encoded).body.decode("utf-8")

    assert json.loads(raw)["items"][0]["created_at"] == "2026-08-18T00:00:00+08:00"


def test_api_response_serializes_datetimes_as_beijing() -> None:
    async def request() -> tuple[int, dict[str, object]]:
        application = FastAPI(default_response_class=BeijingJSONResponse)

        @application.get("/stamp")
        async def stamp() -> dict[str, object]:
            return {
                "kind": "manual_member_digest",
                "started_at": datetime(
                    2026, 8, 17, 13, 58, 8, 959503, tzinfo=UTC
                ),
                "created_at": datetime(2026, 8, 17, 13, 55, 29, tzinfo=UTC),
            }

        transport = ASGITransport(app=application)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/stamp")
        return response.status_code, response.json()

    status_code, body = asyncio.run(request())

    assert status_code == 200
    assert body["started_at"] == "2026-08-17T21:58:08.959503+08:00"
    assert body["created_at"] == "2026-08-17T21:55:29+08:00"


def test_invalid_and_overflow_dates_do_not_crash_render() -> None:
    payload = {
        "feb30": "2026-02-30T12:00:00Z",
        "overflow": "9999-12-31T23:00:00Z",
        "month99": "2026-99-99T00:00:00Z",
        "valid": "2026-08-17T16:00:00Z",
    }
    raw = BeijingJSONResponse(content=payload).body.decode("utf-8")
    parsed = json.loads(raw)
    assert parsed["feb30"] == "2026-02-30T12:00:00Z"
    assert parsed["overflow"] == "9999-12-31T23:00:00Z"
    assert parsed["month99"] == "2026-99-99T00:00:00Z"
    assert parsed["valid"] == "2026-08-18T00:00:00+08:00"


def test_prose_escaped_quotes_and_keys_are_not_mutated() -> None:
    payload = {
        "abstract": (
            'Dataset released on 2026-01-01T00:00:00Z and quoted "2026-01-01T00:00:00Z" in text.'
        ),
        "2026-01-01T00:00:00Z": "literal-key",
        "published_at": "2026-01-01T00:00:00Z",
    }
    raw = BeijingJSONResponse(content=payload).body.decode("utf-8")
    parsed = json.loads(raw)
    assert parsed["abstract"] == payload["abstract"]
    assert "2026-01-01T00:00:00Z" in parsed
    assert parsed["2026-01-01T00:00:00Z"] == "literal-key"
    assert parsed["published_at"] == "2026-01-01T08:00:00+08:00"
