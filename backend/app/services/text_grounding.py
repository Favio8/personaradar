"""Deterministic domain-agnostic bilingual term grounding and summary checks."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence

from app.services.claim_grounding import (
    find_duplicate_parallel_terms,
    find_numeric_binding_issues,
    find_polarity_flips,
    find_unsupported_assertions,
    repair_duplicate_parallel_terms,
    repair_polarity_flips,
    sanitize_numeric_sentences,
    strip_unsupported_assertions,
    ungrounded_numbers,
)

__all__ = [
    "concise_direction_terms",
    "dedupe_grounded_topic_fit",
    "extract_grounded_term_evidence",
    "fallback_untranslated_summary",
    "find_duplicate_parallel_terms",
    "find_numeric_binding_issues",
    "find_polarity_flips",
    "find_shared_overlap_concepts",
    "find_ungrounded_terms_in_text",
    "find_unsupported_assertions",
    "ground_direction_terms_in_paper",
    "is_invalid_chinese_summary",
    "is_term_checkable",
    "is_term_grounded_in_paper",
    "is_valid_english_alias",
    "normalize_grounding_text",
    "quote_in_source",
    "repair_duplicate_parallel_terms",
    "repair_polarity_flips",
    "sanitize_numeric_sentences",
    "strip_unsupported_assertions",
    "ungrounded_numbers",
    "verify_grounded_hits",
]

_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_ASCII_WORD_RE = re.compile(r"[a-z0-9]+(?:[-'][a-z0-9]+)*", re.I)
_EN_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?。！？;；])\s+")
_STEM_SUFFIX_RE = re.compile(
    r"(?:管理|机制|系统|技术|方法|框架|架构|设计|策略|研究|构建|组织|"
    r"控制|优化|评估|分析|模型|网络|算法|任务|问题|应用)$"
)

_EN_STOPWORDS = frozenset(
    {
        "a", "algorithm", "algorithms", "an", "analysis", "and", "approach", "approaches",
        "architecture", "architectures", "based", "by", "design", "driven", "evaluation",
        "for", "framework", "frameworks", "from", "in", "into", "management", "mechanism",
        "mechanisms", "method", "methods", "model", "models", "of", "on", "or", "paper",
        "research", "study", "system", "systems", "task", "tasks", "technique", "techniques",
        "the", "to", "using", "via", "vs", "with",
    }
)
_GENERIC_UMBRELLA_TERMS = frozenset(
    {
        "ai", "artificial intelligence", "computer vision", "data", "deep learning",
        "deep neural network", "large language model", "large language models", "learning",
        "llm", "llms", "machine learning", "natural language processing", "neural network",
        "neural networks", "nlp", "optimization", "performance", "representation", "training",
    }
)
_MODIFIER_ADJECTIVES = frozenset(
    {
        "adaptive", "compact", "dynamic", "efficient", "fast", "hierarchical",
        "lightweight", "low", "minimal", "real", "robust", "scalable", "sparse", "weakly",
    }
)
_GENERIC_OVERLAP_WORDS = _EN_STOPWORDS | _MODIFIER_ADJECTIVES | frozenset(
    {
        "agent", "agents", "control", "controlled", "generation", "image", "images",
        "information", "knowledge", "language", "large", "learning", "memory", "neural",
        "network", "networks", "prediction", "processing", "representation", "retrieval",
        "text", "vision", "visual",
    }
)

_LIGHT_PAT = (
    r"\b(?:light[- ]?weight|low[- ]?overhead|minimal\s+overhead|compact|small\s+footprint)\b"
)
_HIER_PAT = r"\b(?:hierarch\w*|multi[- ]?tier\w*|multi[- ]?level\w*|tiered|layered)\b"
_FORGET_PAT = r"\b(?:forget\w*|decay\w*|evict\w*|prun\w*|oblivion|obsolesc\w*)\b"
_CONV_PAT = r"\b(?:conversation\w*|dialog\w*|chat(?:bot)?|multi[- ]?turn)\b"
_RAG_PAT = r"(?:retrieval[- ]?augment\w*|\brag\b)"

_EN_SYNONYM_PATTERNS: dict[str, re.Pattern[str]] = {
    k: re.compile(v, re.I)
    for k, v in {
        "lightweight": _LIGHT_PAT,
        "hierarchical": _HIER_PAT,
        "forgetting": _FORGET_PAT,
        "decay": r"\b(?:decay\w*|forget\w*|evict\w*)\b",
        "conversational": _CONV_PAT,
        "dialogue": _CONV_PAT,
        "rag": _RAG_PAT,
        "snn": r"(?:\bspiking\s+neural\b|\bsnns?\b)",
        "gnn": r"(?:\bgraph\s+neural\b|\bgnns?\b)",
        "t2i": r"(?:\btext[- ]to[- ]image\b|\bt2i\b)",
        "vision": r"\b(?:vision|visual\w*)\b",
        "visual": r"\b(?:vision|visual\w*)\b",
        "image": r"\b(?:imag(?:e|es|ing))\b",
        "imaging": r"\b(?:imag(?:e|es|ing))\b",
        "medical": r"\b(?:bio)?medic\w*\b",
        "biomedical": r"\b(?:bio)?medic\w*\b",
        "3d": r"\b(?:3d|3-d|three[- ]dimensional|volumetric)\b",
        "voxel": r"\b(?:voxel\w*|volumetric|3d)\b",
        "tumor": r"\b(?:tumou?r\w*|lesion\w*)\b",
        "spectral": r"\bspectr\w*\b",
        "heterophilic": r"\bheterophil\w*\b",
        "heterophily": r"\bheterophil\w*\b",
        "conformation": r"\bconform\w*\b",
        "conformer": r"\bconform\w*\b",
        "memory": r"\bmemor\w*",
    }.items()
}

# Fast-path CJK lexicon (preserved for existing coverage; aliases handle all other domains).
_CJK_FACET_GROUPS: tuple[tuple[tuple[str, ...], tuple[tuple[str, ...], ...]], ...] = (
    (
        ("记忆增强生成",),
        (
            (r"\bmemory[- ]?augment\w*",),
            (r"\bmemor\w*", rf"(?:{_RAG_PAT}|response\s+generat\w*|answer\s+generat\w*)"),
        ),
    ),
    (("记忆增强",), ((r"\bmemory[- ]?augment\w*",), (r"\bmemor\w*", _RAG_PAT))),
    (("检索增强生成", "检索增强"), ((_RAG_PAT,),)),
    (
        ("分层记忆", "层次记忆", "层次化记忆"),
        (
            (_HIER_PAT, r"\bmemor\w*"),
            (r"\bshort[- ]?term\b", r"\blong[- ]?term\b", r"\bmemor\w*"),
            (r"\bworking\s+memory\b", r"\blong[- ]?term\b"),
            (r"\bsensory\s+memory\b", r"\bmemor\w*"),
        ),
    ),
    (("轻量级记忆", "轻量记忆"), ((_LIGHT_PAT, r"\bmemor\w*"),)),
    (("遗忘机制", "遗忘"), ((_FORGET_PAT,),)),
    (("衰减",), ((r"\b(?:decay\w*|forget\w*|evict\w*|attenuat\w*)\b",),)),
    (
        ("长上下文",),
        (
            (
                r"\b(?:long[- ]?context|long[- ]?horizon|long[- ]?term|"
                r"extended\s+context|context\s+window\w*|multi[- ]?session)\b",
            ),
        ),
    ),
    (("对话",), ((rf"(?:{_CONV_PAT}|\bmessage\s+histor\w*\b)",),)),
    (("知识图谱",), ((r"\b(?:knowledge\s+graph\w*|kg|pkg)\b",),)),
    (
        ("知识库",),
        ((r"\b(?:knowledge\s+base\w*|external\s+knowledge|knowledge\s+graph\w*|kb|pkb|pkg)\b",),),
    ),
    (
        ("向量数据库",),
        ((r"\b(?:vector\s+database\w*|vector\s+store\w*|faiss|chromadb|chroma)\b",),),
    ),
    (("多智能体", "多代理"), ((r"\bmulti[- ]?agent\w*\b",),)),
    (("智能体", "代理"), ((r"\bagent\w*\b",),)),
    (("重排序",), ((r"\b(?:rerank\w*|re[- ]?rank\w*|cross[- ]?encoder)\b",),)),
    (("检索",), ((r"\b(?:retriev\w*|rag|bm25|rerank\w*|search)\b",),)),
    (("压缩",), ((r"\b(?:compress\w*|condens\w*)\b",),)),
    (("记忆",), ((r"\bmemor\w*",),)),
    (("轻量级",), ((_LIGHT_PAT,),)),
    (("分层",), ((_HIER_PAT,),)),
    (
        ("个性化",),
        ((r"\b(?:personaliz\w*|user[- ]?centric|user[- ]?aligned|individual[- ]?level)\b",),),
    ),
    (("自进化",), ((r"\b(?:self[- ]?evolv\w*|self[- ]?improv\w*|recursive\w*)\b",),)),
    (("情感", "情绪"), ((r"\b(?:emotion\w*|affective|sentiment)\b",),)),
    (("联邦学习",), ((r"\bfederated\b",),)),
    (("差分隐私",), ((r"\bdifferential\s+privacy\b",),)),
    (("隐私",), ((r"\bprivac\w*\b",),)),
    (("访问控制",), ((r"\b(?:access\s+control|authorization|permission\w*)\b",),)),
    (("可解释",), ((r"\b(?:interpretab\w*|explainab\w*|auditab\w*)\b",),)),
    (("低秩",), ((r"\b(?:low[- ]?rank|lora)\b",),)),
    (("微调",), ((r"\b(?:fine[- ]?tun\w*|lora|peft)\b",),)),
    (("量化",), ((r"\bquantiz\w*\b",),)),
    (("事件相机",), ((r"\b(?:event[- ]?based|event\s+camera\w*|neuromorphic)\b",),)),
    (("多模态",), ((r"\b(?:multimodal|multi[- ]?modal|vision[- ]?language|vlm\w*)\b",),)),
    (("机器人", "具身"), ((r"\b(?:robot\w*|embodied|manipulat\w*)\b",),)),
    (("临床",), ((r"\b(?:clinic\w*|patient\w*|hospital\w*)\b",),)),
    (("医学", "医疗"), ((r"\b(?:medic\w*|clinic\w*|biomedic\w*|healthcare|patient\w*)\b",),)),
    (("贝叶斯",), ((r"\bbayesian\b",),)),
)

_CJK_FACETS: tuple[tuple[str, tuple[tuple[re.Pattern[str], ...], ...]], ...] = tuple(
    (label, tuple(tuple(re.compile(pat, re.I) for pat in group) for group in groups))
    for labels, groups in _CJK_FACET_GROUPS
    for label in labels
)

_KB_PAPER_PAT = (
    r"\b(?:vector\s+database\w*|vector\s+store\w*|knowledge\s+base\w*|"
    r"external\s+knowledge|knowledge\s+graph\w*)\b"
)
_PERIPHERAL_OVERLAPS: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = tuple(
    (label, re.compile(pp, re.I), re.compile(dp, re.I))
    for label, pp, dp in (
        (
            "检索增强生成（RAG）",
            _RAG_PAT,
            r"(?:检索增强|(?<![a-z])rag(?![a-z])|retrieval[- ]?augment)",
        ),
        (
            "外部知识库与向量检索",
            _KB_PAPER_PAT,
            r"(?:知识库|向量数据库|知识图谱|knowledge\s+base|knowledge\s+graph)",
        ),
        ("大模型记忆机制", r"\bmemor\w*", r"(?:记忆|\bmemor\w*)"),
        (
            "长上下文处理",
            r"\b(?:long[- ]?context|long[- ]?horizon|context\s+window\w*)\b",
            r"(?:长上下文|长期交互|long[- ]?context|long[- ]?horizon)",
        ),
        (
            "多智能体协作",
            r"\bmulti[- ]?agent\w*\b",
            r"(?:多智能体|多代理|multi[- ]?agent|\bagent\b)",
        ),
    )
)


def normalize_grounding_text(value: str | None) -> str:
    """Normalize Unicode compatibility forms, light LaTeX wrappers, and collapse whitespace."""
    text = unicodedata.normalize("NFKC", value or "")
    text = re.sub(r"\\(?:textbf|textit|emph)\{([^}]*)\}", r"\1", text)
    text = text.replace(r"\%", "%")
    return " ".join(text.split())


def quote_in_source(quote: str | None, source: str | None, *, min_chars: int = 3) -> bool:
    """Return True iff normalized quote appears verbatim inside normalized source."""
    nq = normalize_grounding_text(quote)
    ns = normalize_grounding_text(source)
    return len(nq) >= min_chars and bool(ns) and nq.casefold() in ns.casefold()


def _source_sentences(title: str, abstract: str) -> list[str]:
    units: list[str] = []
    norm_title = normalize_grounding_text(title)
    if norm_title:
        units.append(norm_title)
    norm_abs = normalize_grounding_text(abstract)
    if norm_abs:
        units.extend(p.strip() for p in _EN_SENTENCE_SPLIT_RE.split(norm_abs) if p.strip())
    return units


def _containing_sentence(quote: str, title: str, abstract: str) -> str:
    norm_quote = normalize_grounding_text(quote).casefold()
    if not norm_quote:
        return ""
    for sentence in _source_sentences(title, abstract):
        if norm_quote in sentence.casefold():
            return sentence
    return normalize_grounding_text(quote)


def _english_stem(word: str) -> str:
    """Lightweight deterministic Porter-lite stemmer for academic English morphology."""
    w = word.casefold().strip()
    if len(w) <= 4:
        return w
    for suffix, repl in (
        ("ational", "at"), ("tional", "t"), ("ization", "iz"), ("isation", "is"),
        ("ation", ""), ("ition", ""), ("tion", ""), ("sion", ""), ("ment", ""),
        ("ness", ""), ("able", ""), ("ible", ""), ("ical", ""), ("ular", ""),
        ("ious", ""), ("eous", ""), ("ous", ""), ("ive", ""), ("ing", ""),
        ("ied", ""), ("ies", ""), ("ed", ""), ("al", ""), ("ic", ""),
        ("er", ""), ("es", ""), ("s", ""),
    ):
        if w.endswith(suffix) and len(w) - len(suffix) + len(repl) >= 4:
            w = w[: -len(suffix)] + repl
            break
    if len(w) >= 5 and w[-1] == w[-2] and w[-1].isalpha():
        w = w[:-1]
    if len(w) >= 5 and w.endswith(("e", "y")) and not w.endswith(("ee", "ye")):
        w = w[:-1]
    return w


def _ascii_token_pattern(token: str) -> re.Pattern[str]:
    low = token.casefold()
    if low in _EN_SYNONYM_PATTERNS:
        return _EN_SYNONYM_PATTERNS[low]
    if len(low) <= 4:
        escaped = re.escape(token if token.isupper() else low).replace(r"\-", r"[- ]?")
        if token.isupper():
            plural = "s?" if len(low) >= 3 else ""
            return re.compile(rf"(?<![A-Za-z0-9]){escaped}{plural}(?![A-Za-z0-9])")
        return re.compile(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])", re.I)
    escaped = re.escape(_english_stem(low)).replace(r"\-", r"[- ]?")
    return re.compile(rf"(?<![a-z0-9]){escaped}[a-z]*", re.I)


def _tokens_within_distance(
    p0: re.Pattern[str], p1: re.Pattern[str], unit: str, *, max_chars: int = 55
) -> bool:
    spans0 = [m.span() for m in p0.finditer(unit)]
    spans1 = [m.span() for m in p1.finditer(unit)]
    return any(
        abs(s0[0] - s1[0]) <= max_chars
        or abs(s0[1] - s1[0]) <= max_chars
        or abs(s1[1] - s0[0]) <= max_chars
        for s0 in spans0
        for s1 in spans1
    )


def _english_phrase_content_words(phrase: str) -> list[str]:
    raw = [
        w if (w.isupper() and len(w) <= 4) else w.casefold()
        for token in _ASCII_WORD_RE.findall(normalize_grounding_text(phrase))
        for w in token.split("-")
        if w and w.casefold() not in _EN_STOPWORDS
    ]
    return [w for w in dict.fromkeys(raw) if len(w) >= 2]


_GENERIC_PROCESS_NOUNS = frozenset(
    {"generation", "learning", "modeling", "modelling", "processing", "reasoning"}
)


def _english_phrase_matches_unit(phrase: str, unit: str) -> bool:
    words = _english_phrase_content_words(phrase)
    if not words or not unit:
        return False
    low_words = [w.casefold() for w in words]
    patterns = [_ascii_token_pattern(w) for w in words]
    if all(pat.search(unit) for pat in patterns):
        if len(words) == 2 and any(w in _MODIFIER_ADJECTIVES for w in low_words):
            return _tokens_within_distance(patterns[0], patterns[1], unit)
        return True
    # Domain-general hyphenated compound rule: e.g. "memory-augmented generation" or
    # "text-to-image generation" is evidenced when the exact hyphenated compound
    # ("memory-augmented" / "text-to-image") appears verbatim and only generic process
    # nouns ("generation"/"learning") are omitted in that sentence.
    tokens = _ASCII_WORD_RE.findall(normalize_grounding_text(phrase))
    hyphenated = [t for t in tokens if "-" in t and len(t) >= 6]
    if hyphenated:
        non_hyphen = [
            w.casefold()
            for t in tokens
            if "-" not in t
            for w in [t]
            if w.casefold() not in _EN_STOPWORDS and w.casefold() not in _GENERIC_PROCESS_NOUNS
        ]
        if not non_hyphen and all(_literal_term_in_text(h, unit) for h in hyphenated):
            return True
    return False


def is_valid_english_alias(alias: str, *, source_cjk_term: str = "") -> bool:
    """Validate an English alias so generic umbrella words or 2-letter stopwords are rejected."""
    clean = normalize_grounding_text(alias)
    if not clean or len(clean) < 3 or len(clean) > 64 or _CJK_RE.search(clean):
        return False
    if not re.search(r"[A-Za-z]", clean):
        return False
    words = _ASCII_WORD_RE.findall(clean)
    if not words or len(words) > 6 or (len(words) == 1 and len(words[0]) <= 2):
        return False
    if not _english_phrase_content_words(clean):
        return False
    if clean.casefold() in _GENERIC_UMBRELLA_TERMS:
        cjk = normalize_grounding_text(source_cjk_term)
        allowed = (
            "大语言模型", "人工智能", "深度学习", "机器学习",
            "神经网络", "计算机视觉", "自然语言处理",
        )
        if cjk not in allowed:
            return False
    return True


def _aliases_for_term(
    term: str, term_aliases: Mapping[str, Sequence[str]] | None
) -> list[str]:
    if not term_aliases:
        return []
    norm = normalize_grounding_text(term)
    direct = term_aliases.get(term) or term_aliases.get(norm)
    if direct is None:
        folded = norm.casefold()
        direct = next(
            (
                v
                for k, v in term_aliases.items()
                if normalize_grounding_text(k).casefold() == folded
            ),
            None,
        )
    if not direct:
        return []
    return [
        normalize_grounding_text(v)
        for v in direct
        if isinstance(v, str) and is_valid_english_alias(v, source_cjk_term=norm)
    ]


def _extract_cjk_lexicon_facets(
    clean: str,
) -> tuple[list[tuple[tuple[re.Pattern[str], ...], ...]], bool]:
    """Match fast-path CJK facets ONLY when they cover the full term (<2 leftover CJK chars)."""
    facets: list[tuple[tuple[re.Pattern[str], ...], ...]] = []
    needs_proximity = False
    remaining = clean
    for label, groups in _CJK_FACETS:
        if label in remaining:
            facets.append(groups)
            if label in ("轻量级记忆", "轻量记忆"):
                needs_proximity = True
            remaining = remaining.replace(label, " ")
    leftover = "".join(_CJK_RE.findall(remaining))
    while leftover:
        stripped = _STEM_SUFFIX_RE.sub("", leftover)
        if stripped == leftover:
            break
        leftover = stripped
    if len(leftover) >= 2:
        return [], False
    for word in _ASCII_WORD_RE.findall(clean):
        low = word.casefold()
        if len(low) >= 2 and low not in _EN_STOPWORDS:
            token = word if (word.isupper() and len(word) <= 4) else low
            facets.append(((_ascii_token_pattern(token),),))
    return facets, needs_proximity


def _facets_match_unit(
    facets: Sequence[tuple[tuple[re.Pattern[str], ...], ...]],
    unit: str,
    *,
    needs_proximity: bool = False,
) -> bool:
    if not facets or not unit:
        return False
    for facet_alternatives in facets:
        matched = False
        for group in facet_alternatives:
            if all(p.search(unit) for p in group):
                if (
                    needs_proximity
                    and len(group) == 2
                    and not _tokens_within_distance(group[0], group[1], unit, max_chars=45)
                ):
                    continue
                matched = True
                break
        if not matched:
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


def _is_modifier_compound_en(phrase: str) -> bool:
    words = [w.casefold() for w in _english_phrase_content_words(phrase)]
    return len(words) >= 2 and any(w in _MODIFIER_ADJECTIVES for w in words)


def _match_english_term_in_units(
    phrase: str,
    units: Sequence[str],
    *,
    full_source: str,
    allow_whole_source: bool,
) -> str:
    for unit in units:
        if _english_phrase_matches_unit(phrase, unit) or _literal_term_in_text(phrase, unit):
            return unit
    words = _english_phrase_content_words(phrase)
    if len(words) >= 3 and not _is_modifier_compound_en(phrase):
        patterns = [_ascii_token_pattern(w) for w in words]
        norm_full = normalize_grounding_text(full_source)
        if all(pat.search(norm_full) for pat in patterns):
            for unit in units:
                if sum(1 for pat in patterns if pat.search(unit)) >= 2:
                    return unit
    if allow_whole_source and not _is_modifier_compound_en(phrase):
        norm_full = normalize_grounding_text(full_source)
        if _english_phrase_matches_unit(phrase, norm_full):
            return units[0] if units else norm_full
    return ""


def _find_term_evidence_unit(
    term: str,
    units: Sequence[str],
    *,
    title: str,
    full_source: str,
    term_aliases: Mapping[str, Sequence[str]] | None,
    quote_mode: bool,
) -> tuple[str, bool]:
    clean = normalize_grounding_text(term)
    if not clean:
        return "", False
    for unit in units:
        if _literal_term_in_text(clean, unit):
            return unit, False
    if _CJK_RE.search(clean):
        facets, needs_prox = _extract_cjk_lexicon_facets(clean)
        if facets:
            for unit in units:
                if _facets_match_unit(facets, unit, needs_proximity=needs_prox):
                    return unit, False
            if not needs_prox and len(facets) >= 2 and quote_mode and units:
                combined = f"{normalize_grounding_text(title)}. {units[0]}"
                if _facets_match_unit(facets, combined):
                    return units[0], False
            return "", False
        aliases = _aliases_for_term(clean, term_aliases)
        if aliases:
            for alias in aliases:
                short_alias = len(_english_phrase_content_words(alias)) <= 2
                hit = _match_english_term_in_units(
                    alias,
                    units,
                    full_source=full_source,
                    allow_whole_source=(not quote_mode and short_alias),
                )
                if hit:
                    return hit, False
            return "", False
        return "", not bool(_CJK_RE.search(full_source))
    hit = _match_english_term_in_units(
        clean, units, full_source=full_source, allow_whole_source=(not quote_mode)
    )
    return hit, False


def is_term_checkable(
    term: str, *, term_aliases: Mapping[str, Sequence[str]] | None = None
) -> bool:
    """True when our deterministic verifier can positively/negatively test this term."""
    clean = normalize_grounding_text(term)
    if not clean:
        return False
    if not _CJK_RE.search(clean):
        return bool(_english_phrase_content_words(clean))
    facets, _ = _extract_cjk_lexicon_facets(clean)
    return bool(facets or _aliases_for_term(clean, term_aliases))


def is_term_grounded_in_paper(
    term: str,
    title: str,
    abstract: str,
    *,
    quote: str | None = None,
    term_aliases: Mapping[str, Sequence[str]] | None = None,
) -> bool:
    """Deterministically verify whether a direction term is evidenced in title/abstract."""
    full_source = f"{title}\n{abstract}"
    if not normalize_grounding_text(term) or not normalize_grounding_text(full_source):
        return False
    if quote is not None and not quote_in_source(quote, full_source, min_chars=3):
        return False
    units = (
        [_containing_sentence(quote, title, abstract)]
        if quote is not None
        else _source_sentences(title, abstract)
    )
    hit, _ = _find_term_evidence_unit(
        term,
        units,
        title=title,
        full_source=full_source,
        term_aliases=term_aliases,
        quote_mode=(quote is not None),
    )
    return bool(hit)


def extract_grounded_term_evidence(
    direction_terms: Sequence[str],
    title: str,
    abstract: str,
    *,
    term_aliases: Mapping[str, Sequence[str]] | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Deterministically find checkable direction terms evidenced in title/abstract."""
    sentences = _source_sentences(title, abstract)
    full_source = f"{title}\n{abstract}"
    verified: dict[str, str] = {}
    unmapped: list[str] = []
    seen: set[str] = set()
    for raw in direction_terms:
        term = raw.strip()
        if not term or len(term) > 28 or term.casefold() in seen:
            continue
        seen.add(term.casefold())
        hit, is_unmapped = _find_term_evidence_unit(
            term,
            sentences,
            title=title,
            full_source=full_source,
            term_aliases=term_aliases,
            quote_mode=False,
        )
        if hit:
            verified[term] = hit[:200]
        elif is_unmapped:
            unmapped.append(term)
    return verified, unmapped


def verify_grounded_hits(
    raw_hits: Sequence[object],
    direction_terms: Sequence[str],
    title: str,
    abstract: str,
    *,
    term_aliases: Mapping[str, Sequence[str]] | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Validate model-returned grounded hits (or legacy term list) against title/abstract."""
    term_lookup = {
        normalize_grounding_text(t).casefold(): t.strip()
        for t in direction_terms
        if t and t.strip()
    }
    verified: list[str] = []
    quotes: dict[str, str] = {}
    for entry in raw_hits:
        if isinstance(entry, dict):
            raw_term = str(entry.get("term") or "").strip()
            q = entry.get("quote")
            raw_quote: str | None = str(q).strip() if isinstance(q, str) else ""
        elif isinstance(entry, str):
            raw_term, raw_quote = entry.strip(), None
        else:
            continue
        if not raw_term:
            continue
        folded = normalize_grounding_text(raw_term).casefold()
        canonical = term_lookup.get(folded)
        if canonical is None and len(folded) <= 24:
            candidates = [
                (key, lbl)
                for key, lbl in term_lookup.items()
                if (
                    key in folded
                    if _CJK_RE.search(key)
                    else _literal_term_in_text(key, folded)
                )
            ]
            if candidates:
                canonical = max(candidates, key=lambda item: len(item[0]))[1]
        if canonical is None or canonical in verified:
            continue
        if is_term_grounded_in_paper(
            canonical, title, abstract, quote=raw_quote, term_aliases=term_aliases
        ):
            verified.append(canonical)
            if raw_quote is not None:
                quotes[canonical] = normalize_grounding_text(raw_quote)
    return verified, quotes


def ground_direction_terms_in_paper(
    direction_terms: Sequence[str],
    title: str,
    abstract: str,
    *,
    term_aliases: Mapping[str, Sequence[str]] | None = None,
) -> tuple[list[str], list[str]]:
    """Partition concise direction terms into (grounded, ungrounded) against title/abstract."""
    grounded: list[str] = []
    ungrounded: list[str] = []
    seen: set[str] = set()
    for raw in direction_terms:
        term = raw.strip()
        if not term or len(term) > 28 or term.casefold() in seen:
            continue
        seen.add(term.casefold())
        if not is_term_checkable(term, term_aliases=term_aliases):
            continue
        if is_term_grounded_in_paper(term, title, abstract, term_aliases=term_aliases):
            grounded.append(term)
        else:
            ungrounded.append(term)
    return grounded, ungrounded


def _term_probe_variants(term: str) -> list[str]:
    clean = normalize_grounding_text(term)
    if not clean:
        return []
    variants = [clean]
    if _CJK_RE.search(clean):
        stripped = _STEM_SUFFIX_RE.sub("", clean).strip()
        if len(stripped) >= 2 and stripped != clean:
            variants.append(stripped)
        if clean.casefold().endswith("agent"):
            base = re.sub(r"\s*agent$", "", clean, flags=re.I).strip()
            if len(base) >= 3:
                variants.append(base)
        if "轻量级记忆" in clean or "轻量记忆" in clean:
            variants.extend(["轻量级记忆", "轻量化记忆", "轻量记忆"])
        if "分层记忆" in clean:
            variants.extend(["分层记忆", "层次化记忆", "层次记忆"])
    return list(dict.fromkeys(variants))


def find_ungrounded_terms_in_text(
    text: str | None,
    *,
    title: str,
    abstract: str,
    direction_terms: Sequence[str],
    term_aliases: Mapping[str, Sequence[str]] | None = None,
) -> list[str]:
    """Return ungrounded direction terms (including stem variants) mentioned in ``text``."""
    norm_text = normalize_grounding_text(text)
    if not norm_text or not direction_terms:
        return []
    _, ungrounded = ground_direction_terms_in_paper(
        direction_terms, title, abstract, term_aliases=term_aliases
    )
    folded_text = norm_text.casefold()
    found: list[str] = []
    for term in ungrounded:
        for variant in _term_probe_variants(term):
            hit = (
                variant.casefold() in folded_text
                if _CJK_RE.search(variant)
                else _literal_term_in_text(variant, norm_text)
            )
            if hit and term not in found:
                found.append(term)
                break
    return found


def dedupe_grounded_topic_fit(
    items: Sequence[str],
    *,
    title: str,
    abstract: str,
    direction_terms: Sequence[str],
    limit: int = 6,
    term_aliases: Mapping[str, Sequence[str]] | None = None,
) -> list[str]:
    """Deduplicate topic_fit and drop items referencing ungrounded direction or technical terms."""
    kept: list[str] = []
    seen: set[str] = set()
    for raw in items:
        item = normalize_grounding_text(raw)
        if not item or item.casefold() in seen:
            continue
        if direction_terms and find_ungrounded_terms_in_text(
            item,
            title=title,
            abstract=abstract,
            direction_terms=direction_terms,
            term_aliases=term_aliases,
        ):
            continue
        if (
            len(item) <= 32
            and not _CJK_RE.search(item)
            and is_term_checkable(item, term_aliases=term_aliases)
            and not is_term_grounded_in_paper(item, title, abstract, term_aliases=term_aliases)
        ):
            continue
        seen.add(item.casefold())
        kept.append(item)
        if len(kept) >= limit:
            break
    return kept


def find_shared_overlap_concepts(
    title: str,
    abstract: str,
    direction_context_text: str,
    *,
    term_aliases: Mapping[str, Sequence[str]] | None = None,
) -> list[str]:
    """Find specific technical concepts shared by BOTH paper abstract and direction context."""
    paper_text = normalize_grounding_text(f"{title}\n{abstract}")
    dir_text = normalize_grounding_text(direction_context_text)
    if not paper_text or not dir_text:
        return []
    overlaps = [
        label
        for label, paper_pat, dir_pat in _PERIPHERAL_OVERLAPS
        if paper_pat.search(paper_text) and dir_pat.search(dir_text)
    ]
    if term_aliases:
        sentences = _source_sentences(title, abstract)
        folded_dir = dir_text.casefold()
        for zh_term, aliases in term_aliases.items():
            clean_zh = normalize_grounding_text(zh_term)
            if not clean_zh or clean_zh in overlaps:
                continue
            in_dir = clean_zh.casefold() in folded_dir or any(
                isinstance(a, str) and _literal_term_in_text(a, dir_text) for a in aliases
            )
            if not in_dir:
                continue
            for alias in aliases:
                if not is_valid_english_alias(alias, source_cjk_term=clean_zh):
                    continue
                words = [
                    w
                    for w in _english_phrase_content_words(alias)
                    if w.casefold() not in _GENERIC_OVERLAP_WORDS
                ]
                if any(
                    len(w) >= 6 and _ascii_token_pattern(w).search(sent)
                    for w in words
                    for sent in sentences
                ):
                    overlaps.append(clean_zh)
                    break
            if len(overlaps) >= 3:
                break
    return overlaps


def is_invalid_chinese_summary(
    summary: str | None, *, title: str = "", abstract: str = ""
) -> bool:
    """Detect empty summaries, punctuation/JSON junk, title echoes, or untranslated English."""
    clean = normalize_grounding_text(summary)
    if not clean:
        return True
    if clean.startswith(("摘要原文摘录", "原文定量结果")):
        return False
    cjk_count = len(_CJK_RE.findall(clean))
    latin_count = len(re.findall(r"[A-Za-z]", clean))
    if cjk_count == 0 and latin_count < 4:
        return True
    norm_title = normalize_grounding_text(title)
    if norm_title and clean.casefold() == norm_title.casefold():
        return True
    if norm_title and cjk_count < 4:
        s_clean = clean.rstrip(".。:： ").casefold()
        s_title = norm_title.rstrip(".。:： ").casefold()
        if s_clean == s_title or (
            len(s_title) >= 16 and s_title in s_clean and len(s_clean) <= len(s_title) + 12
        ):
            return True
    return bool(cjk_count == 0 and normalize_grounding_text(abstract) and latin_count >= 12)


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
    if not terms:
        for item in (*methods, *tasks):
            clean = item.strip()
            if clean and len(clean) <= 16 and clean.casefold() not in seen:
                seen.add(clean.casefold())
                terms.append(clean)
    return terms[:limit]
