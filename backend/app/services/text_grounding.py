"""Deterministic bilingual text-grounding checks for paper summaries, concepts, and claims."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_ASCII_WORD_RE = re.compile(r"[a-z0-9]+(?:[-'][a-z0-9]+)*", re.I)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?。！？;；])\s+")
_STEM_SUFFIX_RE = re.compile(
    r"(?:管理|机制|系统|技术|方法|框架|架构|设计|策略|研究|构建|组织|控制|优化|评估|分析)$"
)
# Concrete decimals, percentages, and 3+ digit counts (avoids small counts like "3种").
_CONCRETE_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?:\d+(?:\.\d+)?%|\d+\.\d+|\d{3,})(?![A-Za-z0-9.])"
)

_EN_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "approach",
        "architecture",
        "based",
        "by",
        "design",
        "driven",
        "evaluation",
        "for",
        "framework",
        "from",
        "in",
        "into",
        "management",
        "mechanism",
        "method",
        "methods",
        "model",
        "models",
        "of",
        "on",
        "or",
        "research",
        "study",
        "system",
        "systems",
        "the",
        "to",
        "using",
        "via",
        "vs",
        "with",
    }
)

# Each entry maps a Chinese concept morpheme (matched longest-first) to alternative
# groups of English regexes; a group succeeds when EVERY regex in the group matches
# the same sentence/unit.
_CJK_FACETS: tuple[tuple[str, tuple[tuple[re.Pattern[str], ...], ...]], ...] = tuple(
    (
        label,
        tuple(tuple(re.compile(pat, re.I) for pat in group) for group in groups),
    )
    for label, groups in (
        (
            "记忆增强生成",
            (
                (r"\bmemory[- ]?augment\w*",),
                (
                    r"\bmemor\w*",
                    r"(?:retrieval[- ]?augment\w*|\brag\b"
                    r"|response\s+generat\w*|answer\s+generat\w*)",
                ),
            ),
        ),
        (
            "记忆增强",
            (
                (r"\bmemory[- ]?augment\w*",),
                (r"\bmemor\w*", r"(?:retrieval[- ]?augment\w*|\brag\b)"),
            ),
        ),
        ("检索增强生成", ((r"(?:retrieval[- ]?augment\w*|\brag\b)",),)),
        ("检索增强", ((r"(?:retrieval[- ]?augment\w*|\brag\b)",),)),
        (
            "分层记忆",
            (
                (r"\bhierarch\w*", r"\bmemor\w*"),
                (r"\b(?:multi[- ]?tier\w*|multi[- ]?level\w*|tiered|layered)\b", r"\bmemor\w*"),
                (r"\bshort[- ]?term\b", r"\blong[- ]?term\b", r"\bmemor\w*"),
                (r"\bworking\s+memory\b", r"\blong[- ]?term\b"),
                (r"\bsensory\s+memory\b", r"\bmemor\w*"),
            ),
        ),
        (
            "层次记忆",
            (
                (r"\bhierarch\w*", r"\bmemor\w*"),
                (r"\b(?:multi[- ]?tier\w*|multi[- ]?level\w*|tiered|layered)\b", r"\bmemor\w*"),
                (r"\bshort[- ]?term\b", r"\blong[- ]?term\b", r"\bmemor\w*"),
            ),
        ),
        (
            "层次化记忆",
            (
                (r"\bhierarch\w*", r"\bmemor\w*"),
                (r"\b(?:multi[- ]?tier\w*|multi[- ]?level\w*|tiered|layered)\b", r"\bmemor\w*"),
            ),
        ),
        (
            "轻量级记忆",
            (
                (
                    r"\b(?:light[- ]?weight|low[- ]?overhead|minimal\s+overhead"
                    r"|compact|small\s+footprint)\b",
                    r"\bmemor\w*",
                ),
            ),
        ),
        (
            "轻量记忆",
            (
                (
                    r"\b(?:light[- ]?weight|low[- ]?overhead|minimal\s+overhead"
                    r"|compact|small\s+footprint)\b",
                    r"\bmemor\w*",
                ),
            ),
        ),
        ("遗忘机制", ((r"\b(?:forget\w*|decay\w*|evict\w*|prun\w*|oblivion|obsolesc\w*)\b",),)),
        ("遗忘", ((r"\b(?:forget\w*|decay\w*|evict\w*|prun\w*|oblivion|obsolesc\w*)\b",),)),
        ("衰减", ((r"\b(?:decay\w*|forget\w*|evict\w*|attenuat\w*)\b",),)),
        (
            "长上下文",
            (
                (
                    r"\b(?:long[- ]?context|long[- ]?horizon|long[- ]?term"
                    r"|extended\s+context|context\s+window\w*|multi[- ]?session)\b",
                ),
            ),
        ),
        (
            "对话",
            (
                (
                    r"\b(?:conversation\w*|dialog\w*|chat(?:bot)?"
                    r"|multi[- ]?turn|message\s+histor\w*)\b",
                ),
            ),
        ),
        ("知识图谱", ((r"\b(?:knowledge\s+graph\w*|kg|pkg)\b",),)),
        (
            "知识库",
            ((r"\b(?:knowledge\s+base\w*|external\s+knowledge|knowledge\s+graph\w*|kb|pkb|pkg)\b",),),
        ),
        (
            "向量数据库",
            ((r"\b(?:vector\s+database\w*|vector\s+store\w*|faiss|chromadb|chroma)\b",),),
        ),
        ("多智能体", ((r"\bmulti[- ]?agent\w*\b",),)),
        ("多代理", ((r"\bmulti[- ]?agent\w*\b",),)),
        ("智能体", ((r"\bagent\w*\b",),)),
        ("代理", ((r"\bagent\w*\b",),)),
        ("重排序", ((r"\b(?:rerank\w*|re[- ]?rank\w*|cross[- ]?encoder)\b",),)),
        ("检索", ((r"\b(?:retriev\w*|rag|bm25|rerank\w*|search)\b",),)),
        ("压缩", ((r"\b(?:compress\w*|condens\w*)\b",),)),
        ("记忆", ((r"\bmemor\w*",),)),
        ("轻量级", ((r"\b(?:light[- ]?weight|low[- ]?overhead|minimal\s+overhead|compact)\b",),)),
        ("分层", ((r"\b(?:hierarch\w*|multi[- ]?tier\w*|multi[- ]?level\w*|tiered|layered)\b",),)),
        (
            "个性化",
            ((r"\b(?:personaliz\w*|user[- ]?centric|user[- ]?aligned|individual[- ]?level)\b",),),
        ),
        ("自进化", ((r"\b(?:self[- ]?evolv\w*|self[- ]?improv\w*|recursive\w*)\b",),)),
        ("情感", ((r"\b(?:emotion\w*|affective|sentiment)\b",),)),
        ("情绪", ((r"\b(?:emotion\w*|affective|sentiment)\b",),)),
        ("联邦学习", ((r"\bfederated\b",),)),
        ("差分隐私", ((r"\bdifferential\s+privacy\b",),)),
        ("隐私", ((r"\bprivac\w*\b",),)),
        ("访问控制", ((r"\b(?:access\s+control|authorization|permission\w*)\b",),)),
        ("可解释", ((r"\b(?:interpretab\w*|explainab\w*|auditab\w*)\b",),)),
        ("低秩", ((r"\b(?:low[- ]?rank|lora)\b",),)),
        ("微调", ((r"\b(?:fine[- ]?tun\w*|lora|peft)\b",),)),
        ("量化", ((r"\bquantiz\w*\b",),)),
        ("事件相机", ((r"\b(?:event[- ]?based|event\s+camera\w*|neuromorphic)\b",),)),
        ("多模态", ((r"\b(?:multimodal|multi[- ]?modal|vision[- ]?language|vlm\w*)\b",),)),
        ("机器人", ((r"\b(?:robot\w*|embodied|manipulat\w*)\b",),)),
        ("具身", ((r"\b(?:embodied|robot\w*|manipulat\w*)\b",),)),
        ("临床", ((r"\b(?:clinic\w*|patient\w*|hospital\w*)\b",),)),
        ("医学", ((r"\b(?:medic\w*|clinic\w*|biomedic\w*|pediatric)\b",),)),
        ("医疗", ((r"\b(?:medic\w*|clinic\w*|healthcare|patient\w*)\b",),)),
        ("贝叶斯", ((r"\bbayesian\b",),)),
    )
)

# English token synonym patterns for multi-word English direction keywords.
_EN_TOKEN_PATTERNS: dict[str, re.Pattern[str]] = {
    "lightweight": re.compile(
        r"\b(?:light[- ]?weight|low[- ]?overhead|minimal\s+overhead|compact|small\s+footprint)\b",
        re.I,
    ),
    "memory": re.compile(r"\bmemor\w*", re.I),
    "augmented": re.compile(r"\b(?:augment\w*|rag)\b", re.I),
    "generation": re.compile(r"\b(?:generat\w*|rag|response\w*|answer\w*)\b", re.I),
    "hierarchical": re.compile(
        r"\b(?:hierarch\w*|multi[- ]?tier\w*|multi[- ]?level\w*|tiered|layered)\b", re.I
    ),
    "forgetting": re.compile(r"\b(?:forget\w*|decay\w*|evict\w*|prun\w*|oblivion)\b", re.I),
    "decay": re.compile(r"\b(?:decay\w*|forget\w*|evict\w*)\b", re.I),
    "agent": re.compile(r"\bagent\w*\b", re.I),
    "agents": re.compile(r"\bagent\w*\b", re.I),
    "retrieval": re.compile(r"\b(?:retriev\w*|rag)\b", re.I),
    "conversational": re.compile(r"\b(?:conversation\w*|dialog\w*|chat(?:bot)?)\b", re.I),
    "compression": re.compile(r"\b(?:compress\w*|condens\w*)\b", re.I),
}

# Specific technical peripheral overlaps (never generic umbrella words like "LLM" or "AI").
_PERIPHERAL_OVERLAPS: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    (
        "检索增强生成（RAG）",
        re.compile(r"(?:retrieval[- ]?augment\w*|\brag\b)", re.I),
        re.compile(r"(?:检索增强|(?<![a-z])rag(?![a-z])|retrieval[- ]?augment)", re.I),
    ),
    (
        "外部知识库与向量检索",
        re.compile(
            r"\b(?:vector\s+database\w*|vector\s+store\w*|knowledge\s+base\w*|external\s+knowledge|knowledge\s+graph\w*)\b",
            re.I,
        ),
        re.compile(r"(?:知识库|向量数据库|知识图谱|knowledge\s+base|knowledge\s+graph)", re.I),
    ),
    (
        "大模型记忆机制",
        re.compile(r"\bmemor\w*", re.I),
        re.compile(r"(?:记忆|\bmemor\w*)", re.I),
    ),
    (
        "长上下文处理",
        re.compile(r"\b(?:long[- ]?context|long[- ]?horizon|context\s+window\w*)\b", re.I),
        re.compile(r"(?:长上下文|长期交互|long[- ]?context|long[- ]?horizon)", re.I),
    ),
    (
        "多智能体协作",
        re.compile(r"\bmulti[- ]?agent\w*\b", re.I),
        re.compile(r"(?:多智能体|多代理|multi[- ]?agent|\bagent\b)", re.I),
    ),
)

# Guard against "lightweight <non-memory noun>" falsely matching 轻量级记忆.
_LIGHTWEIGHT_MEMORY_PAIR = re.compile(
    r"\b(?:light[- ]?weight|low[- ]?overhead|compact)\b.{0,45}\bmemor\w*"
    r"|\bmemor\w*.{0,45}\b(?:light[- ]?weight|low[- ]?overhead|compact)\b",
    re.I,
)


def normalize_grounding_text(value: str | None) -> str:
    """Normalize Unicode compatibility forms, light LaTeX wrappers, and collapse whitespace."""
    text = unicodedata.normalize("NFKC", value or "")
    text = re.sub(r"\\(?:textbf|textit|emph)\{([^}]*)\}", r"\1", text)
    text = text.replace(r"\%", "%")
    return " ".join(text.split())


def quote_in_source(quote: str | None, source: str | None, *, min_chars: int = 3) -> bool:
    """Return True iff normalized quote appears verbatim inside normalized source."""
    norm_quote = normalize_grounding_text(quote)
    norm_source = normalize_grounding_text(source)
    if len(norm_quote) < min_chars or not norm_source:
        return False
    return norm_quote.casefold() in norm_source.casefold()


def _source_sentences(title: str, abstract: str) -> list[str]:
    units: list[str] = []
    norm_title = normalize_grounding_text(title)
    if norm_title:
        units.append(norm_title)
    norm_abs = normalize_grounding_text(abstract)
    if norm_abs:
        units.extend(part.strip() for part in _SENTENCE_SPLIT_RE.split(norm_abs) if part.strip())
    return units


def _containing_sentence(quote: str, title: str, abstract: str) -> str:
    norm_quote = normalize_grounding_text(quote).casefold()
    if not norm_quote:
        return ""
    for sentence in _source_sentences(title, abstract):
        if norm_quote in sentence.casefold():
            return sentence
    return normalize_grounding_text(quote)


def _ascii_token_pattern(token: str) -> re.Pattern[str]:
    low = token.casefold()
    if low in _EN_TOKEN_PATTERNS:
        return _EN_TOKEN_PATTERNS[low]
    escaped = re.escape(low).replace(r"\-", r"[- ]?")
    if len(low) <= 4:
        return re.compile(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", re.I)
    return re.compile(rf"(?<![a-z0-9]){escaped}\w*", re.I)


def _extract_term_facets(
    term: str,
) -> tuple[list[tuple[tuple[re.Pattern[str], ...], ...]], bool]:
    """Decompose a Chinese, English, or mixed term into required regex facet groups.

    Returns (facets, requires_lightweight_memory_proximity).
    Empty facets means the term is unmapped CJK (handled by literal / quote-only fallback).
    """
    clean = normalize_grounding_text(term)
    if not clean:
        return [], False

    facets: list[tuple[tuple[re.Pattern[str], ...], ...]] = []
    needs_light_mem = False

    # Special compound English phrases first.
    folded = clean.casefold().replace("-", " ")
    if folded == "memory augmented generation":
        return [
            (
                (re.compile(r"\bmemory[- ]?augment\w*", re.I),),
                (
                    re.compile(r"\bmemor\w*", re.I),
                    re.compile(r"(?:retrieval[- ]?augment\w*|\brag\b|response\s+generat\w*)", re.I),
                ),
            )
        ], False
    if folded == "lightweight memory":
        return [
            (
                (
                    _EN_TOKEN_PATTERNS["lightweight"],
                    _EN_TOKEN_PATTERNS["memory"],
                ),
            )
        ], True
    if folded == "decay driven forgetting":
        return [((_EN_TOKEN_PATTERNS["forgetting"],),)], False
    if folded == "hierarchical memory":
        return [
            (
                (_EN_TOKEN_PATTERNS["hierarchical"], _EN_TOKEN_PATTERNS["memory"]),
                (
                    re.compile(r"\bshort[- ]?term\b", re.I),
                    re.compile(r"\blong[- ]?term\b", re.I),
                    _EN_TOKEN_PATTERNS["memory"],
                ),
            )
        ], False

    has_cjk = bool(_CJK_RE.search(clean))
    if has_cjk:
        remaining = clean
        for label, groups in _CJK_FACETS:
            if label in remaining:
                facets.append(groups)
                if label in ("轻量级记忆", "轻量记忆"):
                    needs_light_mem = True
                remaining = remaining.replace(label, " ")
        # Any ASCII technical token embedded in a CJK term (e.g. "Agent" in "长上下文对话Agent").
        for word in _ASCII_WORD_RE.findall(clean):
            low = word.casefold()
            if len(low) < 2 or low in _EN_STOPWORDS:
                continue
            facets.append(((_ascii_token_pattern(low),),))
        return facets, needs_light_mem

    # Pure ASCII/English term.
    raw_words = [
        w
        for token in _ASCII_WORD_RE.findall(clean)
        for w in token.split("-")
        if w and w.casefold() not in _EN_STOPWORDS
    ]
    if not raw_words:
        raw_words = _ASCII_WORD_RE.findall(clean)
    low_words = [w.casefold() for w in raw_words]
    if "lightweight" in low_words and any(w.startswith("memor") for w in low_words):
        needs_light_mem = True
    for word in dict.fromkeys(low_words):
        if len(word) < 2:
            continue
        facets.append(((_ascii_token_pattern(word),),))
    return facets, needs_light_mem


def _facets_match_unit(
    facets: Sequence[tuple[tuple[re.Pattern[str], ...], ...]],
    unit: str,
    *,
    needs_light_mem: bool = False,
) -> bool:
    if not facets or not unit:
        return False
    if needs_light_mem and not _LIGHTWEIGHT_MEMORY_PAIR.search(unit):
        return False
    for facet_alternatives in facets:
        if not any(all(pattern.search(unit) for pattern in group) for group in facet_alternatives):
            return False
    return True


def _literal_term_in_text(term: str, text: str) -> bool:
    norm_term = normalize_grounding_text(term)
    norm_text = normalize_grounding_text(text)
    if not norm_term or not norm_text:
        return False
    if _CJK_RE.search(norm_term):
        return norm_term.casefold() in norm_text.casefold()
    escaped = re.escape(norm_term.casefold()).replace(r"\-", r"[- ]?").replace(r"\ ", r"[- ]+")
    return bool(re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", norm_text, re.I))


def is_term_grounded_in_paper(
    term: str,
    title: str,
    abstract: str,
    *,
    quote: str | None = None,
) -> bool:
    """Deterministically verify whether a direction term is evidenced in title/abstract.

    When ``quote`` is supplied (from Step 2 model output), ``quote`` must first appear
    verbatim in ``title + abstract`` and the term must be evidenced in the sentence
    containing ``quote`` (or verbatim in ``title + abstract`` when quote is omitted).
    """
    clean_term = normalize_grounding_text(term)
    if not clean_term:
        return False
    full_source = f"{title}\n{abstract}"
    if not normalize_grounding_text(full_source):
        return False

    if quote is not None and not quote_in_source(quote, full_source, min_chars=3):
        return False

    # Literal match in the quote's containing sentence (or whole source if no quote).
    check_units = (
        [_containing_sentence(quote, title, abstract)]
        if quote is not None
        else _source_sentences(title, abstract)
    )

    facets, needs_light_mem = _extract_term_facets(clean_term)
    if facets:
        # Check sentence-by-sentence first (prevents cross-sentence modifier leakage like
        # "lightweight Commander agent" in sent 2 + "episodic memory" in sent 6).
        if any(
            _facets_match_unit(facets, unit, needs_light_mem=needs_light_mem)
            for unit in check_units
        ):
            return True
        # For pure literal matches (e.g. exact multi-word phrase or CJK abstract), allow if
        # literal matches the sentence/unit.
        if any(_literal_term_in_text(clean_term, unit) for unit in check_units):
            return True
        # If quote was a short phrase from a valid sentence, also verify against title+quote
        # ONLY for non-modifier pairs (e.g. title has Multi-Agent, sentence has episodic memory).
        if not needs_light_mem and len(facets) >= 2 and quote is not None:
            combined_unit = f"{normalize_grounding_text(title)}. {check_units[0]}"
            if _facets_match_unit(facets, combined_unit, needs_light_mem=False):
                return True
        # For non-modifier general English terms (e.g. "agent memory"), allow whole title+abstract
        # match when quote is omitted, while keeping modifier pairs (lightweight/hierarchical
        # memory) strictly same-sentence.
        is_modifier_compound = needs_light_mem or any(
            w in clean_term.casefold() for w in ("hierarch", "分层", "层次", "轻量", "lightweight")
        )
        return bool(
            quote is None
            and not is_modifier_compound
            and not _CJK_RE.search(clean_term)
            and _facets_match_unit(facets, normalize_grounding_text(full_source))
        )

    # Unmapped CJK term (arbitrary domain not in _CJK_FACETS):
    # - On Chinese source: require literal appearance in source.
    # - On English source: require a non-trivial verbatim quote (len >= 6) from the model.
    if _CJK_RE.search(full_source):
        return any(_literal_term_in_text(clean_term, unit) for unit in check_units)
    return quote is not None and len(normalize_grounding_text(quote)) >= 6


def extract_grounded_term_evidence(
    direction_terms: Sequence[str],
    title: str,
    abstract: str,
) -> tuple[dict[str, str], list[str]]:
    """Deterministically find checkable direction terms evidenced in title/abstract.

    Returns:
        verified_evidence: grounded term -> verbatim supporting sentence from title/abstract.
        unmapped_terms: direction terms outside our bilingual lexicon (quote-checked via LLM).
    """
    sentences = _source_sentences(title, abstract)
    verified: dict[str, str] = {}
    unmapped: list[str] = []
    seen: set[str] = set()
    for raw in direction_terms:
        term = raw.strip()
        if not term or len(term) > 28:
            continue
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        facets, needs_light_mem = _extract_term_facets(term)
        if not facets:
            if _CJK_RE.search(f"{title}\n{abstract}"):
                for sent in sentences:
                    if _literal_term_in_text(term, sent):
                        verified[term] = sent[:200]
                        break
            else:
                unmapped.append(term)
            continue
        found_sent = ""
        for sent in sentences:
            if _facets_match_unit(
                facets, sent, needs_light_mem=needs_light_mem
            ) or _literal_term_in_text(term, sent):
                found_sent = sent[:200]
                break
        if not found_sent:
            is_modifier_compound = needs_light_mem or any(
                w in term.casefold() for w in ("hierarch", "分层", "层次", "轻量", "lightweight")
            )
            full_norm = normalize_grounding_text(f"{title}. {abstract}")
            if (
                not is_modifier_compound
                and not _CJK_RE.search(term)
                and _facets_match_unit(facets, full_norm)
            ):
                found_sent = sentences[0][:200] if sentences else full_norm[:200]
        if found_sent:
            verified[term] = found_sent
    return verified, unmapped


def is_term_checkable(term: str) -> bool:
    """True when our deterministic verifier can positively/negatively test this term."""
    clean = normalize_grounding_text(term)
    if not clean:
        return False
    facets, _ = _extract_term_facets(clean)
    return bool(facets)


def verify_grounded_hits(
    raw_hits: Sequence[object],
    direction_terms: Sequence[str],
    title: str,
    abstract: str,
) -> tuple[list[str], dict[str, str]]:
    """Validate model-returned grounded hits (or legacy term list) against title/abstract.

    Returns (verified_terms, verified_quotes_by_term).
    """
    term_lookup = {
        normalize_grounding_text(t).casefold(): t.strip()
        for t in direction_terms
        if t and t.strip()
    }
    verified: list[str] = []
    quotes: dict[str, str] = {}
    used_quotes_for_unmapped: set[str] = set()

    for entry in raw_hits:
        raw_term = ""
        raw_quote: str | None = None
        if isinstance(entry, dict):
            raw_term = str(entry.get("term") or "").strip()
            q = entry.get("quote")
            raw_quote = str(q).strip() if isinstance(q, str) else ""
        elif isinstance(entry, str):
            raw_term = entry.strip()
            raw_quote = None
        else:
            continue
        if not raw_term:
            continue

        folded = normalize_grounding_text(raw_term).casefold()
        canonical = term_lookup.get(folded)
        if canonical is None and term_lookup:
            # Allow compact containment match only against declared direction terms.
            canonical = next(
                (
                    label
                    for key, label in term_lookup.items()
                    if len(folded) <= 24 and key in folded
                ),
                None,
            )
        if canonical is None or canonical in verified:
            continue

        if raw_quote is not None:
            if not is_term_grounded_in_paper(canonical, title, abstract, quote=raw_quote):
                continue
            # Prevent reusing the exact same quote across multiple unmapped CJK terms.
            if not is_term_checkable(canonical):
                qkey = normalize_grounding_text(raw_quote).casefold()
                if qkey in used_quotes_for_unmapped:
                    continue
                used_quotes_for_unmapped.add(qkey)
            verified.append(canonical)
            quotes[canonical] = normalize_grounding_text(raw_quote)
        else:
            if is_term_grounded_in_paper(canonical, title, abstract):
                verified.append(canonical)

    return verified, quotes


def ground_direction_terms_in_paper(
    direction_terms: Sequence[str],
    title: str,
    abstract: str,
) -> tuple[list[str], list[str]]:
    """Partition concise direction terms into (grounded, ungrounded) against title/abstract."""
    grounded: list[str] = []
    ungrounded: list[str] = []
    seen: set[str] = set()
    for raw in direction_terms:
        term = raw.strip()
        if not term or len(term) > 28:
            continue
        key = term.casefold()
        if key in seen:
            continue
        seen.add(key)
        if not is_term_checkable(term):
            continue
        if is_term_grounded_in_paper(term, title, abstract):
            grounded.append(term)
        else:
            ungrounded.append(term)
    return grounded, ungrounded


def _term_probe_variants(term: str) -> list[str]:
    """Generate stem variants of an ungrounded term (e.g. 分层记忆管理 -> 分层记忆)."""
    clean = normalize_grounding_text(term)
    if not clean:
        return []
    variants = [clean]
    if _CJK_RE.search(clean):
        stripped = _STEM_SUFFIX_RE.sub("", clean).strip()
        if len(stripped) >= 2 and stripped != clean:
            variants.append(stripped)
        if clean.endswith("Agent") or clean.endswith("agent"):
            base = re.sub(r"\s*agent$", "", clean, flags=re.I).strip()
            if len(base) >= 3:
                variants.append(base)
        if "轻量级记忆" in clean or "轻量记忆" in clean:
            variants.extend(["轻量级记忆", "轻量化记忆", "轻量记忆"])
        if "分层记忆" in clean:
            variants.extend(["分层记忆", "层次化记忆", "层次记忆"])
    return list(dict.fromkeys(variants))


def dedupe_grounded_topic_fit(
    items: Sequence[str],
    *,
    title: str,
    abstract: str,
    direction_terms: Sequence[str],
    limit: int = 6,
) -> list[str]:
    """Deduplicate topic_fit and drop items referencing ungrounded direction or technical terms."""
    kept: list[str] = []
    seen: set[str] = set()
    for raw in items:
        item = normalize_grounding_text(raw)
        if not item:
            continue
        key = item.casefold()
        if key in seen:
            continue
        if direction_terms and find_ungrounded_terms_in_text(
            item, title=title, abstract=abstract, direction_terms=direction_terms
        ):
            continue
        # Also reject short checkable English/technical phrases (e.g. "long-context dialogue agent")
        # that are absent from the paper's title/abstract.
        if (
            len(item) <= 32
            and not _CJK_RE.search(item)
            and is_term_checkable(item)
            and not is_term_grounded_in_paper(item, title, abstract)
        ):
            continue
        seen.add(key)
        kept.append(item)
        if len(kept) >= limit:
            break
    return kept


def find_ungrounded_terms_in_text(
    text: str | None,
    *,
    title: str,
    abstract: str,
    direction_terms: Sequence[str],
) -> list[str]:
    """Return ungrounded direction terms (including stem variants) mentioned in ``text``."""
    norm_text = normalize_grounding_text(text)
    if not norm_text or not direction_terms:
        return []
    _grounded, ungrounded = ground_direction_terms_in_paper(direction_terms, title, abstract)
    if not ungrounded:
        return []
    folded_text = norm_text.casefold()
    found: list[str] = []
    for term in ungrounded:
        matched = False
        for variant in _term_probe_variants(term):
            if _CJK_RE.search(variant):
                if variant.casefold() in folded_text:
                    matched = True
                    break
            else:
                if _literal_term_in_text(variant, norm_text):
                    matched = True
                    break
        if matched and term not in found:
            found.append(term)
    return found


def find_shared_overlap_concepts(
    title: str,
    abstract: str,
    direction_context_text: str,
) -> list[str]:
    """Find specific technical concepts shared by BOTH paper abstract and direction context."""
    paper_text = normalize_grounding_text(f"{title}\n{abstract}")
    dir_text = normalize_grounding_text(direction_context_text)
    if not paper_text or not dir_text:
        return []
    overlaps: list[str] = []
    for label, paper_pat, dir_pat in _PERIPHERAL_OVERLAPS:
        if paper_pat.search(paper_text) and dir_pat.search(dir_text):
            overlaps.append(label)
    return overlaps


def is_invalid_chinese_summary(
    summary: str | None,
    *,
    title: str = "",
    abstract: str = "",
) -> bool:
    """Detect empty summaries, punctuation/JSON junk, title echoes, or untranslated English."""
    clean = normalize_grounding_text(summary)
    if not clean:
        return True
    if clean.startswith("摘要原文摘录"):
        return False
    cjk_count = len(_CJK_RE.findall(clean))
    latin_count = len(re.findall(r"[A-Za-z]", clean))
    # Reject punctuation/JSON syntax junk like "}, {" or "[]".
    if cjk_count == 0 and latin_count < 4:
        return True
    norm_title = normalize_grounding_text(title)
    if norm_title and clean.casefold() == norm_title.casefold():
        return True
    if norm_title and cjk_count < 4:
        # Reject near-exact title copy (e.g. trailing period or minor whitespace difference).
        stripped_clean = clean.rstrip(".。:： ").casefold()
        stripped_title = norm_title.rstrip(".。:： ").casefold()
        if stripped_clean == stripped_title or (
            len(stripped_title) >= 16
            and stripped_title in stripped_clean
            and len(stripped_clean) <= len(stripped_title) + 12
        ):
            return True
    norm_abs = normalize_grounding_text(abstract)
    return bool(cjk_count == 0 and norm_abs and latin_count >= 12)


def fallback_untranslated_summary(abstract: str | None, *, max_chars: int = 240) -> str:
    """Honest fallback when Chinese summary fails: quote abstract verbatim as untranslated."""
    cleaned = normalize_grounding_text(abstract)
    if not cleaned:
        return "摘要暂未提供中文翻译，请展开原文查看。"
    snippet = cleaned[:max_chars].strip()
    for sep in (". ", "。", "; "):
        pos = cleaned.find(sep)
        if 24 <= pos <= max_chars:
            snippet = cleaned[: pos + len(sep.strip())].strip()
            break
    else:
        if len(cleaned) > max_chars:
            cut = cleaned[:max_chars].rsplit(" ", 1)[0].strip()
            snippet = f"{cut}…" if cut else f"{snippet}…"
    return f"摘要原文摘录（未翻译）：{snippet}"


def ungrounded_numbers(claim_text: str | None, source_text: str | None) -> list[str]:
    """Return concrete decimals/percentages/3+ digit numbers absent from source_text."""
    norm_claim = normalize_grounding_text(claim_text)
    norm_source = normalize_grounding_text(source_text)
    if not norm_claim or not norm_source:
        return []
    source_nums = set(_CONCRETE_NUMBER_RE.findall(norm_source))
    source_bare = {n.rstrip("%") for n in source_nums}
    missing: list[str] = []
    for num in _CONCRETE_NUMBER_RE.findall(norm_claim):
        bare = num.rstrip("%")
        if num in source_nums or bare in source_bare:
            continue
        # Also allow bare integer match inside source (e.g. "82.5%" vs "82.5%").
        if bare in norm_source:
            continue
        if num not in missing:
            missing.append(num)
    return missing


def concise_direction_terms(
    keywords: Sequence[str],
    methods: Sequence[str] = (),
    tasks: Sequence[str] = (),
    *,
    limit: int = 24,
) -> list[str]:
    """Return concise direction concept terms, avoiding verbose task/method sentences."""
    terms: list[str] = []
    seen: set[str] = set()
    for item in keywords:
        clean = item.strip()
        if clean and clean.casefold() not in seen:
            seen.add(clean.casefold())
            terms.append(clean)
    # Only fall back to short method/task tags when the direction has no explicit keywords,
    # because methods/tasks are usually long goal sentences rather than concept terms.
    if not terms:
        for item in (*methods, *tasks):
            clean = item.strip()
            if not clean or len(clean) > 16 or clean.casefold() in seen:
                continue
            seen.add(clean.casefold())
            terms.append(clean)
    return terms[:limit]
