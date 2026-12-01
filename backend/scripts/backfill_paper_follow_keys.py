"""Backfill papers.authors_norm / venue_key for followed-source matching.

Run after M2, before enabling MEMBER_FOLLOWS_ENABLED:

    .venv/Scripts/python.exe scripts/backfill_paper_follow_keys.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db.models import Paper  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.services.follow_service import (  # noqa: E402
    extract_venue_key,
    normalize_authors,
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    updated = 0
    scanned = 0
    last_id = 0
    with SessionLocal() as session:
        while True:
            rows = list(
                session.scalars(
                    select(Paper)
                    .where(Paper.id > last_id)
                    .order_by(Paper.id)
                    .limit(max(1, args.batch_size))
                )
            )
            if not rows:
                break
            for paper in rows:
                scanned += 1
                last_id = paper.id
                authors_norm = normalize_authors(list(paper.authors or [])) or list(
                    paper.authors_norm or []
                )
                venue_key = extract_venue_key(paper.raw) or paper.venue_key
                if authors_norm != list(paper.authors_norm or []) or venue_key != paper.venue_key:
                    updated += 1
                    if not args.dry_run:
                        paper.authors_norm = authors_norm
                        paper.venue_key = venue_key
            if not args.dry_run:
                session.commit()
            print(f"scanned={scanned} updated={updated} last_id={last_id}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
