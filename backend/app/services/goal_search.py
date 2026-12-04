"""Explicit source constraints for personal literature searches."""

import re

from app.schemas.llm import GoalPlan

_SOURCE = r"(arxiv|pubmed|crossref|semantic[ _-]+scholar)(?![a-z0-9_])"
_ONLY = re.compile(
    r"(?:\b(?:use\s+)?(?:only|exclusively)\s+(?:search\s+)?(?:in\s+)?|(?:仅用|只用|只查|仅查询|限定在)\s*)"
    + _SOURCE,
    re.I,
)
_FIRST = re.compile(
    r"(?:\b(?:start\s+with\s+(?:a\s+)?(?:recent\s+)?|first\s+(?:search|use)\s+(?:in\s+)?"
    r"|search\s+(?:in\s+|on\s+)|(?<!not )(?<!n't )use\s+)|(?:先用|先查|优先查询|优先使用|从)\s*)"
    + _SOURCE,
    re.I,
)


def goal_source_constraint(goal: str) -> tuple[str | None, bool]:
    exclusive = _ONLY.search(goal)
    match = exclusive or _FIRST.search(goal)
    return (
        re.sub(r"[ _-]+", "_", match[1].casefold()) if match else None,
        exclusive is not None,
    )


def respect_goal_source(plan: GoalPlan, goal: str, *, single_source: bool = False) -> GoalPlan:
    source, exclusive = goal_source_constraint(goal)
    sources = list(dict.fromkeys([source, *plan.sources])) if source else plan.sources
    return GoalPlan.model_validate({
        **plan.model_dump(),
        "sources": sources[:1] if exclusive or single_source else sources,
    })
