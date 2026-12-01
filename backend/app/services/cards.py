from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime


@dataclass(frozen=True, slots=True)
class RecommendedMember:
    open_id: str
    score: int
    reason: str
    joint: bool = False
    combined_evidence: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RelatedPaper:
    paper_id: int
    title: str
    url: str


@dataclass(frozen=True, slots=True)
class DigestItem:
    paper_id: int
    title: str
    url: str
    summary_zh: str
    members: list[RecommendedMember]
    is_explore: bool = False
    keywords: list[str] = field(default_factory=list)
    related_papers: list[RelatedPaper] = field(default_factory=list)
    # Publication venue line: journal/conference name when known, else source metadata.
    venue: str = ""
    source: str = "arxiv"
    categories: list[str] = field(default_factory=list)
    published_at: datetime | None = None
    is_classic: bool = False
    quality_score: float | None = None
    review_url: str = ""
    library_url: str = ""
    citation_note: str = ""
    resource_links: list[tuple[str, str]] = field(default_factory=list)


_MIN_KEYWORD_OVERLAP = 2

_DIGEST_SUMMARY_LIMIT = 200
_REALTIME_SUMMARY_LIMIT = 180


def _keyword_jaccard(a: list[str], b: list[str]) -> float:
    set_a, set_b = set(a), set(b)
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)


def _is_same_topic(a: DigestItem, b: DigestItem) -> bool:
    if a.is_classic or b.is_classic:
        return False
    if not a.keywords or not b.keywords:
        return False
    overlap = len(set(a.keywords) & set(b.keywords))
    return overlap >= _MIN_KEYWORD_OVERLAP


def merge_same_topic(items: list[DigestItem]) -> list[DigestItem]:
    """Cluster items by keyword overlap and merge same-topic items into the first one."""
    if len(items) < 2:
        return items
    merged = list(items)
    changed = True
    while changed:
        changed = False
        i = 0
        while i < len(merged):
            j = i + 1
            while j < len(merged):
                if _is_same_topic(merged[i], merged[j]):
                    primary, secondary = merged[i], merged[j]
                    related = RelatedPaper(
                        paper_id=secondary.paper_id,
                        title=secondary.title,
                        url=secondary.url,
                    )
                    new_item = DigestItem(
                        paper_id=primary.paper_id,
                        title=primary.title,
                        url=primary.url,
                        summary_zh=primary.summary_zh,
                        members=primary.members,
                        is_explore=primary.is_explore,
                        keywords=primary.keywords,
                        related_papers=list(primary.related_papers)
                        + [related]
                        + [r for r in secondary.related_papers if r.paper_id != primary.paper_id],
                        venue=primary.venue,
                        source=primary.source,
                        categories=primary.categories,
                        published_at=primary.published_at,
                        quality_score=primary.quality_score,
                        review_url=primary.review_url,
                        library_url=primary.library_url,
                        citation_note=primary.citation_note,
                        resource_links=primary.resource_links,
                    )
                    merged[i] = new_item
                    merged.pop(j)
                    changed = True
                else:
                    j += 1
            i += 1
    # sort merged items by best member score descending
    merged.sort(key=lambda item: max(m.score for m in item.members), reverse=True)
    return merged


def truncate(value: str, limit: int) -> str:
    clean = " ".join(value.split())
    return clean if len(clean) <= limit else f"{clean[: limit - 1]}…"


def escape_markdown(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("`", "\\`")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )


def markdown_link(title: str, url: str, title_limit: int = 160) -> str:
    from app.services.safe_http import safe_article_url

    label = escape_markdown(truncate(title, title_limit))
    href = safe_article_url(url)
    if not href:
        return label
    return f"[{label}]({href})"


_SOURCE_LABELS = {
    "arxiv": "arXiv",
    "semantic_scholar": "Semantic Scholar",
    "pubmed": "PubMed",
    "crossref": "Crossref",
}


def venue_from_raw(raw: dict[str, object] | None) -> str:
    """Extract the publication venue from a paper ``raw`` payload.

    Discovery sources write ``raw["venue"]`` (Semantic Scholar / PubMed);
    arXiv Search keeps the author-provided ``journal_ref``.
    """
    if not isinstance(raw, dict):
        return ""
    for key in ("venue", "journal_ref"):
        value = raw.get(key)
        if value:
            text = str(value).strip()
            if text:
                return text
    return ""


def _source_line(item: DigestItem) -> str:
    if item.venue:
        return f"出处：{escape_markdown(truncate(item.venue, 80))}"
    parts = [_SOURCE_LABELS.get(item.source, item.source or "arXiv")]
    if item.categories:
        parts.append(item.categories[0])
    if item.published_at is not None:
        parts.append(item.published_at.strftime("%Y-%m"))
    return f"出处：{' · '.join(escape_markdown(part) for part in parts)}"


def _summary_panel(item: DigestItem, visible_limit: int) -> dict[str, object] | None:
    """Collapsible panel with the full summary; None when nothing is hidden."""
    clean = " ".join(item.summary_zh.split())
    if len(clean) <= visible_limit:
        return None
    return {
        "tag": "collapsible_panel",
        "header": {
            "title": {"tag": "plain_text", "content": "展开完整摘要"},
        },
        "elements": [{"tag": "markdown", "content": clean}],
    }


def _feedback_button(
    label: str, action_type: str, paper_id: int, *, primary: bool = False
) -> dict[str, object]:
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": label},
        "type": "primary" if primary else "default",
        "value": {
            "action": "feedback",
            "type": action_type,
            "paper_id": str(paper_id),
        },
    }


def _paper_evidence_lines(item: DigestItem) -> list[str]:
    lines = [item.citation_note] if item.citation_note else []
    if item.review_url:
        score = (
            f"质量分 {item.quality_score:.1f}" if item.quality_score is not None else "综合分待补证"
        )
        lines.append(f"全文评审 · {score} · {markdown_link('查看分项与依据', item.review_url)}")
    if item.resource_links:
        lines.append(
            "公开资源 · "
            + " · ".join(markdown_link(label, url) for label, url in item.resource_links[:3])
        )
    return lines


def _feedback_actions(paper_id: int, library_url: str = "") -> dict[str, object]:
    return {
        "tag": "action",
        "actions": [
            _feedback_button("感兴趣", "interested", paper_id, primary=True),
            _feedback_button("不相关", "not_relevant", paper_id),
            _feedback_button("稍后阅读", "read_later", paper_id),
            _feedback_button("深度解读", "deep_dive", paper_id),
            *(
                [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "加入方向资料库"},
                        "type": "default",
                        "url": library_url,
                    }
                ]
                if library_url
                else []
            ),
        ],
    }


def build_realtime_card(item: DigestItem, *, personal: bool = False) -> dict[str, object]:
    """Single-paper short card for daytime high-score alerts.

    ``personal=True`` renders the direct-message variant: no @mentions since the
    card lands in the member's own chat with the bot.
    """
    mentions = " ".join(f'<at id="{member.open_id}"></at>' for member in item.members)
    best_score = max((member.score for member in item.members), default=0)
    reasons = "；".join(
        escape_markdown(truncate(member.reason, 120))
        for member in item.members[:3]
        if member.reason
    )
    lines = [
        f"**⚡ {markdown_link(item.title, item.url)}**",
        _source_line(item),
        *_paper_evidence_lines(item),
    ]
    if not personal:
        lines.append(f"推荐给：{mentions or '相关成员'}")
    lines.extend(
        [
            f"匹配度：{best_score}%",
            f"摘要：{escape_markdown(truncate(item.summary_zh, _REALTIME_SUMMARY_LIMIT))}",
            f"推荐理由：{reasons or '与成员细方向高度相关'}",
        ]
    )
    content = "\n".join(lines)
    elements: list[dict[str, object]] = [{"tag": "markdown", "content": content}]
    panel = _summary_panel(item, _REALTIME_SUMMARY_LIMIT)
    if panel is not None:
        elements.append(panel)
    elements.append(_feedback_actions(item.paper_id, item.library_url))
    elements.append(
        {
            "tag": "note",
            "elements": [
                {
                    "tag": "plain_text",
                    "content": (
                        "白天高相关即时推送；已推文不会重复占用早间 digest 名额。"
                        "AI 摘要仅依据标题与摘要。"
                    ),
                }
            ],
        }
    )
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "orange",
            "title": {
                "tag": "plain_text",
                "content": "科研雷达｜高相关即时推荐",
            },
        },
        "elements": elements,
    }


def build_digest_card(
    items: list[DigestItem],
    *,
    coverage: dict[str, int] | None = None,
    part: tuple[int, int] | None = None,
    personal: bool = False,
) -> dict[str, object]:
    elements: list[dict[str, object]] = []
    has_classics = any(item.is_classic for item in items)
    if has_classics:
        items = sorted(items, key=lambda item: item.is_classic)
    if coverage is not None:
        elements.append(
            {
                "tag": "markdown",
                "content": (
                    f"**今日覆盖 {coverage.get('covered_members', 0)}/"
                    f"{coverage.get('eligible_members', 0)} 位成员**\n"
                    f"暂无高相关新论文：{coverage.get('no_match_members', 0)} 位 · "
                    f"候选论文：{coverage.get('unique_papers', 0)} 篇"
                ),
            }
        )
        if items:
            elements.append({"tag": "hr"})
    for index, item in enumerate(items, start=1):
        if has_classics and (index == 1 or item.is_classic != items[index - 2].is_classic):
            label = "经典回顾 · 独立周额度" if item.is_classic else "新论文"
            elements.append({"tag": "markdown", "content": f"**{label}**"})
        mentions = " ".join(f'<at id="{member.open_id}"></at>' for member in item.members)
        best_score = max(member.score for member in item.members)
        reasons = "；".join(
            escape_markdown(truncate(member.reason, 120))
            for member in item.members[:3]
            if member.reason
        )
        title_prefix = f"🧭 {index}." if item.is_explore else f"{index}."
        lines = [
            f"**{title_prefix} {markdown_link(item.title, item.url)}**",
            _source_line(item),
            *_paper_evidence_lines(item),
        ]
        if not personal:
            lines.append(f"推荐给：{mentions}")
        lines.extend(
            [
                f"匹配度：{best_score}%",
                f"摘要：{escape_markdown(truncate(item.summary_zh, _DIGEST_SUMMARY_LIMIT))}",
                f"推荐理由：{reasons or '与成员研究画像相关'}",
            ]
        )
        content = "\n".join(lines)
        if item.related_papers:
            related_lines = "\n".join(
                f"  · {markdown_link(rp.title, rp.url, 100)}" for rp in item.related_papers
            )
            content += f"\n**相关论文：**\n{related_lines}"
        elements.append({"tag": "markdown", "content": content})
        panel = _summary_panel(item, _DIGEST_SUMMARY_LIMIT)
        if panel is not None:
            elements.append(panel)
        elements.append(_feedback_actions(item.paper_id, item.library_url))
        if index < len(items):
            elements.append({"tag": "hr"})
    elements.append(
        {
            "tag": "note",
            "elements": [
                {
                    "tag": "plain_text",
                    "content": "AI 摘要，仅依据论文标题和摘要生成；arXiv 内容可能未经同行评审。",
                }
            ],
        }
    )
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "blue",
            "title": {
                "tag": "plain_text",
                "content": (
                    ("科研雷达｜今日为你推荐" if personal else "科研雷达｜今日论文推荐")
                    + (f" {part[0]}/{part[1]}" if part and part[1] > 1 else "")
                ),
            },
        },
        "elements": elements,
    }


@dataclass(frozen=True, slots=True)
class NewsDigestItem:
    news_item_id: int
    title: str
    url: str
    summary_zh: str
    source_name: str
    members: list[RecommendedMember] = field(default_factory=list)
    original_url: str | None = None
    provider: str = ""
    provider_item_id: str = ""
    alternate_count: int = 0
    alternate_item_ids: tuple[int, ...] = ()
    alternate_links: tuple[tuple[str, str], ...] = ()
    fact_id: str = ""


@dataclass(frozen=True, slots=True)
class NewsSearchHit:
    title: str
    url: str
    source_name: str
    published_at: datetime | None = None
    summary: str = ""


def build_news_digest_card(
    items: list[NewsDigestItem],
    *,
    content_date: date,
    mention_threshold: int = 80,
    personal: bool = False,
) -> dict[str, object]:
    date_label = f"{content_date.month}月{content_date.day}日"
    elements: list[dict[str, object]] = []
    for index, item in enumerate(items, start=1):
        mentions = ""
        if not personal:
            mentions = " ".join(
                f'<at id="{member.open_id}"></at>'
                for member in item.members
                if member.score >= mention_threshold
            )
        best_score = max((member.score for member in item.members), default=0)
        reasons = "；".join(
            escape_markdown(truncate(member.reason, 120))
            for member in item.members[:3]
            if member.reason and member.score > 0
        )
        source_label = item.source_name
        if item.provider == "aihot":
            source_label = f"AIHOT · {item.source_name}" if item.source_name else "AIHOT"
        lines = [
            f"**{index}. {markdown_link(item.title, item.url)}**",
            f"来源：{escape_markdown(truncate(source_label, 80))}",
        ]
        if item.original_url and item.original_url != item.url:
            lines.append(f"阅读原文：{markdown_link('原文', item.original_url)}")
        if item.alternate_count > 0:
            lines.append(f"另有 {item.alternate_count} 个来源")
            lines.extend(markdown_link(name, url) for name, url in item.alternate_links[:3])
        lines.append(f"摘要：{escape_markdown(truncate(item.summary_zh, _DIGEST_SUMMARY_LIMIT))}")
        if mentions:
            lines.append(f"相关同学：{mentions}")
        if best_score:
            lines.append(f"相关度：{best_score}%")
        if reasons:
            lines.append(f"推荐理由：{reasons}")
        elements.append({"tag": "markdown", "content": "\n".join(lines)})
        if index < len(items):
            elements.append({"tag": "hr"})
    elements.append(
        {
            "tag": "note",
            "elements": [
                {
                    "tag": "plain_text",
                    "content": "资讯摘要由 AI 根据标题与摘要生成，请以原文为准。",
                }
            ],
        }
    )
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "turquoise",
            "title": {"tag": "plain_text", "content": f"科研雷达｜科研资讯 · {date_label}"},
        },
        "elements": elements,
    }


def news_search_elements(hits: list[NewsSearchHit]) -> list[dict[str, object]]:
    if not hits:
        return []
    parts = ["**相关资讯**"]
    for hit in hits:
        date_bit = ""
        if hit.published_at is not None:
            date_bit = f"（{hit.published_at.date().isoformat()}）"
        snippet = escape_markdown(truncate(hit.summary, 80))
        extra = f"：{snippet}" if snippet else ""
        parts.append(
            f"• {markdown_link(hit.title, hit.url, 120)} · "
            f"{escape_markdown(truncate(hit.source_name, 40))}"
            f"{date_bit}{extra}"
        )
    return [
        {"tag": "markdown", "content": "\n".join(parts)},
        {"tag": "hr"},
    ]
