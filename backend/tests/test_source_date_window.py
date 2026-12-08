from datetime import UTC, datetime

import pytest

from app.services.sources.base import PaperCandidate, published_since

CUTOFF = datetime(2026, 6, 20, tzinfo=UTC)


def paper(published: datetime | None, precision: str | None = None) -> PaperCandidate:
    raw: dict[str, object] = {} if precision is None else {"date_precision": precision}
    return PaperCandidate(
        source="crossref", external_id="10.1/x", title="T", authors=[], abstract="",
        url="https://doi.org/10.1/x", published_at=published, raw=raw,
    )


@pytest.mark.parametrize(
    ("published", "precision", "expected"),
    [
        (datetime(2026, 6, 21, tzinfo=UTC), "day", True),
        (datetime(2026, 6, 20, tzinfo=UTC), "day", True),
        (datetime(2026, 6, 19, tzinfo=UTC), "day", False),
        (datetime(2026, 6, 19, tzinfo=UTC), None, False),
        # A June-only date is stored as June 1 but may fall inside the window.
        (datetime(2026, 6, 1, tzinfo=UTC), "month", True),
        (datetime(2026, 5, 1, tzinfo=UTC), "month", False),
        (datetime(2025, 12, 1, tzinfo=UTC), "month", False),
        (datetime(2026, 1, 1, tzinfo=UTC), "year", True),
        (datetime(2025, 1, 1, tzinfo=UTC), "year", False),
        (None, None, True),
    ],
)
def test_published_since_compares_the_end_of_coarse_dates(published, precision, expected):
    assert published_since(paper(published, precision), CUTOFF) is expected


def test_december_month_rolls_into_next_year():
    cutoff = datetime(2026, 12, 25, tzinfo=UTC)
    assert published_since(paper(datetime(2026, 12, 1, tzinfo=UTC), "month"), cutoff)
    assert not published_since(
        paper(datetime(2026, 12, 1, tzinfo=UTC), "month"), datetime(2027, 1, 1, tzinfo=UTC)
    )


def test_crossref_records_month_precision():
    import httpx

    from app.services.sources.crossref import CrossrefSource

    items = [
        {"DOI": f"10.1/{len(parts)}", "title": ["T"], "issued": {"date-parts": [parts]}}
        for parts in ([2026, 6, 3], [2026, 6], [2026])
    ]
    response = httpx.Response(
        200, json={"message": {"items": items}},
        request=httpx.Request("GET", "https://api.crossref.org/works"),
    )
    candidates = CrossrefSource()._parse_works(response)
    assert [c.raw["date_precision"] for c in candidates] == ["day", "month", "year"]
