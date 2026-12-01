"""Paper identity shared by direction counting and seed suppression.

Raw input keys remain untouched for provenance. Identified aliases may overlap
through paper ID, DOI or arXiv; approximate titles never merge identified papers.
"""

from __future__ import annotations

import re

from app.db.models import Paper
from app.db.models_research_directions import DirectionPaperReference


def reference_keys(ref: DirectionPaperReference) -> set[str]:
    keys: set[str] = set()
    if ref.paper_id is not None:
        keys.add(f"paper:{ref.paper_id}")
    if ref.canonical_doi:
        keys.add("doi:" + ref.canonical_doi.strip().casefold())
    if ref.canonical_arxiv:
        keys.add("arxiv:" + re.sub(r"v\d+$", "", ref.canonical_arxiv.casefold()))
    if not keys:
        keys.add(ref.dedupe_key)
    return keys


def paper_keys(paper: Paper) -> set[str]:
    keys = {f"paper:{paper.id}"}
    if paper.doi:
        keys.add("doi:" + paper.doi.strip().casefold())
    if paper.source == "arxiv":
        keys.add("arxiv:" + re.sub(r"v\d+$", "", paper.external_id.casefold()))
    return keys


def duplicate_references(refs: list[DirectionPaperReference]) -> dict[int, int]:
    groups: list[tuple[set[str], list[int]]] = []
    for ref in sorted(refs, key=lambda item: item.id):
        keys = reference_keys(ref)
        connected = [group for group in groups if keys & group[0]]
        ids = [ref.id]
        for group in connected:
            keys |= group[0]
            ids.extend(group[1])
            groups.remove(group)
        groups.append((keys, ids))
    return {ref_id: min(ids) for _, ids in groups for ref_id in ids if ref_id != min(ids)}


def unique_references(refs: list[DirectionPaperReference]) -> list[DirectionPaperReference]:
    duplicates = duplicate_references(refs)
    return [ref for ref in refs if ref.id not in duplicates]
