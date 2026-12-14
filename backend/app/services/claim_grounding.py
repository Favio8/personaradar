"""Deterministic numeric-metric binding, polarity, parallel-term, and assertion checks."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence

_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；;])\s*|(?<=[.!?])\s+(?=[A-Z\u4e00-\u9fff])")
_EN_SENTENCE_SPLIT_RE = re.compile(
    r"(?<!\bvs\.)(?<!\be\.g\.)(?<!\bi\.e\.)(?<!\bal\.)"
    r"(?<!\bfig\.)(?<!\beq\.)(?<!\bno\.)(?<!\btab\.)"
    r"(?<=[.!?。！？;；])\s+",
    re.I,
)
# Concrete decimals, percentages, and 3+ digit counts (avoids small counts like "3种"),
# including thousands-separated numbers like "1,200" without matching "200" inside "1,200".
_CONCRETE_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?<!\d,)"
    r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?%?|\d+(?:\.\d+)?%|\d+\.\d+|\d{3,})"
    r"(?![A-Za-z0-9]|\.\d)(?!,\d{3}(?!\d))"
)

_EN_MISMATCH_METRIC_RE = re.compile(r"\b(?:cross[- ]context\s+)?mismatch(?:es)?\b", re.I)
_EN_NEG_METRIC_RE = re.compile(
    r"\b(?:mismatch|error|failure|false\s+(?:positive|negative|alarm)|"
    r"hallucination|violation|timeout)\s*(?:rate|ratio|percentage)?\b",
    re.I,
)
_EN_DEGRADE_RE = re.compile(r"\b(?:degrad\w*|drop\w*|fell|falls|decreas\w*|reduc\w*)\b", re.I)
_EN_IMPROVE_RE = re.compile(
    r"\b(?:improv\w*|increas\w*|boost\w*|rais\w*|gain\w*|achiev\w*)\b", re.I
)
_EN_POS_METRIC_RE = re.compile(
    r"\b(?:accurac\w*|precision|recall|f1(?:-score)?|evacuation\s+rate|success\s+rate|"
    r"match\s+rate|bleu|rouge|auc|dice|iou|mrr|psnr|ssim|pass@\d+)\b",
    re.I,
)
_EN_DELTA_BEFORE_NUM_RE = re.compile(
    r"\b(?:by|gain(?:s|ed)?\s+of|improv\w*\s+(?:over\s+[\w -]+\s+)?by|reduc\w*\s+(?:by|of))\b",
    re.I,
)
_EN_PAIRED_DELTA_RE = re.compile(
    r"\bby\s+(\d+(?:\.\d+)?%?)\s+and\s+(\d+(?:\.\d+)?%?)\s*(?:percentage\s+points|points|pp|%)",
    re.I,
)
_METRIC_TOKEN = (
    r"precision|recall|f1(?:-score)?|accuracy|mrr|bleu|rouge|auc|dice|iou|mae|rmse|psnr|ssim"
)
_EN_RESPECTIVELY_RE = re.compile(
    rf"\b({_METRIC_TOKEN})\s+and\s+({_METRIC_TOKEN})"
    r"[^.]{0,55}?(\d+(?:\.\d+)?%?)\s+and\s+(\d+(?:\.\d+)?%?),?\s*respectively",
    re.I,
)
_ZH_NEG_MISMATCH_RE = re.compile(r"(?:不匹配|错配|误匹配|失配|mismatch)", re.I)
_ZH_POS_MATCH_RE = re.compile(r"匹配率")
_ZH_NEG_ERROR_RE = re.compile(
    r"(?:不匹配|错配|误匹配|失配|mismatch|错误|失败|误判|幻觉|误差|漏检|误检|超时|error|failure)",
    re.I,
)
_ZH_POS_ACCURACY_RE = re.compile(r"(?:准确率|正确率|成功率|精确率)")
_ZH_GAIN_VERB_RE = re.compile(r"(?:提升|提高|增长|增加|改善|增益)")
_ZH_REDUCE_VERB_RE = re.compile(r"(?:降低|减少|下降|降至|最低|低至|减少至|缩减)")

_METRIC_FAMILIES: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    (
        "precision",
        re.compile(r"\bprecision\b", re.I),
        re.compile(r"(?:精确率|查准率|precision|精度)", re.I),
    ),
    (
        "recall",
        re.compile(r"\brecall\b", re.I),
        re.compile(r"(?:召回率|查全率|recall)", re.I),
    ),
    ("f1", re.compile(r"\bf1(?:-score)?\b", re.I), re.compile(r"\bf1\b", re.I)),
    (
        "accuracy",
        re.compile(r"\baccurac\w*\b", re.I),
        re.compile(r"(?:准确率|正确率|accuracy|精度)", re.I),
    ),
    (
        "mrr",
        re.compile(r"\bmrr\b|mean\s+reciprocal\s+rank", re.I),
        re.compile(r"(?:\bmrr\b|平均倒数排名)", re.I),
    ),
)

_ZH_PARALLEL_ENUM_RE = re.compile(r"([（(])([^（）()]{3,40})([）)])")
_EN_PARALLEL_LIST_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9-]{1,22}(?:\s+[A-Za-z][A-Za-z0-9-]{1,18})?"
    r"(?:,\s*[A-Za-z][A-Za-z0-9-]{1,22}(?:\s+[A-Za-z][A-Za-z0-9-]{1,18})?){1,5}"
    r",?\s+and\s+[A-Za-z][A-Za-z0-9-]{1,22}(?:\s+[A-Za-z][A-Za-z0-9-]{1,18})?)\b"
)

# Excludes enumeration phrases ("First, we introduce...", "The first is...").
_EN_NOVELTY_EVIDENCE_RE = re.compile(
    r"\b(?:for\s+the\s+first\s+time|first[- ]ever|pioneer\w*|unprecedented|inaugural|"
    r"never\s+before|novel\b|fill\w*\s+(?:this|the|a)\s+(?:research\s+)?gap|"
    r"the\s+first\s+(?:to\b|(?:comprehensive|unified|systematic|end-to-end|general|open|"
    r"large[- ]scale|benchmark|dataset|framework|method|approach|study|work|model|system|"
    r"attempt|effort|survey|architecture|algorithm|theory)\b))",
    re.I,
)
_EN_SOTA_EVIDENCE_RE = re.compile(
    r"\b(?:state[- ]of[- ]the[- ]art|sota|best[- ]performing)\b", re.I
)
_EN_SUPERIOR_EVIDENCE_RE = re.compile(
    r"\b(?:significant\w*|substantial\w*|dramatic\w*|markedly|consistently\s+outperform\w*|"
    r"consistent\s+superiorit\w*|superior\w*|outperform\w*|stronger\s+gain)\b",
    re.I,
)
_EN_THEORY_EVIDENCE_RE = re.compile(
    r"\b(?:theor\w*|formal\s+(?:proof|guarantee|analysis|bound))\b", re.I
)
_EN_BREAKTHROUGH_EVIDENCE_RE = re.compile(
    r"\b(?:breakthrough|milestone|revolution\w*|disruptive|foundational|seminal)\b", re.I
)

_ASSERTION_RULES: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    (
        "无依据的新颖性断言（如首次/率先/开创性）",
        re.compile(r"(?:首次|首个|首创|率先|开创性地?|破天荒|前所未有|填补了?[^，。；;]{0,16}空白)"),
        _EN_NOVELTY_EVIDENCE_RE,
    ),
    (
        "无依据的最先进/SOTA断言",
        re.compile(
            r"(?:state[- ]of[- ]the[- ]art|\bsota\b|最先进|业界领先|国际领先|全面领先)", re.I
        ),
        _EN_SOTA_EVIDENCE_RE,
    ),
    (
        "无依据的显著优于/全面超越断言",
        re.compile(r"(?:显著优于|大幅优于|大幅超越|全面超越|显著超越)"),
        _EN_SUPERIOR_EVIDENCE_RE,
    ),
    (
        "无依据的理论支撑修饰",
        re.compile(r"(?:系统性的?|系统的)?理论支撑"),
        _EN_THEORY_EVIDENCE_RE,
    ),
    (
        "无依据的夸大评价修饰",
        re.compile(
            r"(?:重要探索|有益探索|重要突破|重大突破|里程碑式|革命性|颠覆性|"
            r"奠定了?坚实的?基础|具有重要(?:的)?(?:学术|应用|研究)?(?:意义|价值)|深远影响)"
        ),
        _EN_BREAKTHROUGH_EVIDENCE_RE,
    ),
)


def _norm(value: str | None) -> str:
    text = unicodedata.normalize("NFKC", value or "")
    text = re.sub(r"\\(?:textbf|textit|emph)\{([^}]*)\}", r"\1", text)
    text = text.replace(r"\%", "%")
    return " ".join(text.split())


def _split_source_sentences(source_text: str | None) -> list[str]:
    units: list[str] = []
    for raw_line in (source_text or "").splitlines():
        line = _norm(raw_line)
        if not line:
            continue
        units.extend(p.strip() for p in _EN_SENTENCE_SPLIT_RE.split(line) if p.strip())
    return units


def _split_en(title: str, abstract: str) -> list[str]:
    units: list[str] = []
    t = _norm(title)
    if t:
        units.append(t)
    units.extend(_split_source_sentences(abstract))
    return units


def _canonical_bare(num: str) -> str:
    return num.rstrip("%").replace(",", "")


def _number_token_re(bare: str) -> re.Pattern[str]:
    clean = bare.replace(",", "")
    if "." in clean:
        int_part, frac_part = clean.split(".", 1)
    else:
        int_part, frac_part = clean, ""
    if int_part.isdigit() and len(int_part) >= 4:
        # Allow both "1200" and "1,200" (or "1000000" and "1,000,000") to match each other.
        rem = len(int_part) % 3
        groups = ([int_part[:rem]] if rem else []) + [
            int_part[i : i + 3] for i in range(rem, len(int_part), 3)
        ]
        num_pat = rf"(?:{int_part}|{','.join(groups)})"
        if frac_part:
            num_pat = rf"{num_pat}\.{re.escape(frac_part)}"
    else:
        num_pat = re.escape(clean)
    return re.compile(
        rf"(?<![A-Za-z0-9.])(?<!\d,){num_pat}%?(?![A-Za-z0-9]|\.\d)(?!,\d{{3}}(?!\d))"
    )


def ungrounded_numbers(claim_text: str | None, source_text: str | None) -> list[str]:
    """Return concrete decimals/percentages/3+ digit numbers absent from source_text."""
    norm_claim = _norm(claim_text)
    norm_source = _norm(source_text)
    if not norm_claim or not norm_source:
        return []
    source_nums = set(_CONCRETE_NUMBER_RE.findall(norm_source))
    source_bare = {_canonical_bare(n) for n in source_nums}
    missing: list[str] = []
    for num in _CONCRETE_NUMBER_RE.findall(norm_claim):
        bare = _canonical_bare(num)
        if (
            num not in source_nums
            and bare not in source_bare
            and not _number_token_re(bare).search(norm_source)
            and num not in missing
        ):
            missing.append(num)
    return missing


def _source_sentences_containing_number(num: str, source_sentences: Sequence[str]) -> list[str]:
    pat = _number_token_re(_canonical_bare(num))
    return [s for s in source_sentences if pat.search(s)]


def _extract_respectively_bindings(source_sentences: Sequence[str]) -> dict[str, set[str]]:
    bindings: dict[str, set[str]] = {}
    for sent in source_sentences:
        for match in _EN_RESPECTIVELY_RE.finditer(sent):
            m1, m2, n1, n2 = match.group(1), match.group(2), match.group(3), match.group(4)
            for fam, en_pat, _ in _METRIC_FAMILIES:
                if en_pat.search(m1):
                    bindings.setdefault(_canonical_bare(n1), set()).add(fam)
                if en_pat.search(m2):
                    bindings.setdefault(_canonical_bare(n2), set()).add(fam)
    return bindings


def _match_has_local_pattern(
    sent: str,
    match: re.Match[str],
    neg_pat: re.Pattern[str],
    *,
    pos_pat: re.Pattern[str] | None = None,
    before_chars: int = 55,
    after_chars: int = 35,
) -> bool:
    win_start = max(0, match.start() - before_chars)
    win_end = min(len(sent), match.end() + after_chars)
    window = sent[win_start:win_end]
    rel_start = match.start() - win_start
    rel_end = match.end() - win_start

    def _min_dist(pat: re.Pattern[str]) -> int | None:
        dists: list[int] = []
        for hit in pat.finditer(window):
            if hit.end() <= rel_start:
                dists.append(rel_start - hit.end())
            elif hit.start() >= rel_end:
                dists.append(hit.start() - rel_end)
            else:
                dists.append(0)
        return min(dists) if dists else None

    neg_dist = _min_dist(neg_pat)
    if neg_dist is None:
        return False
    if pos_pat is not None:
        pos_dist = _min_dist(pos_pat)
        if pos_dist is not None and pos_dist < neg_dist:
            return False
    return True


def _match_preceded_by_degrade(sent: str, match: re.Match[str], *, before_chars: int = 55) -> bool:
    prefix = sent[max(0, match.start() - before_chars) : match.start()]
    degrade_matches = list(_EN_DEGRADE_RE.finditer(prefix))
    if not degrade_matches:
        return False
    last_degrade = degrade_matches[-1].end()
    improve_matches = list(_EN_IMPROVE_RE.finditer(prefix))
    return not (improve_matches and improve_matches[-1].start() > last_degrade)


def _check_numeric_sentence_binding(
    sentence: str,
    source_sentences: Sequence[str],
    norm_source: str,
    respectively_bindings: Mapping[str, set[str]],
) -> list[str]:
    nums = _CONCRETE_NUMBER_RE.findall(sentence)
    if not nums:
        return []
    missing = ungrounded_numbers(sentence, norm_source)
    if missing:
        return [f"包含原文未出现的数值：{'、'.join(missing[:4])}"]
    # A generated label alone cannot turn a claim into a verified quotation.
    if sentence.startswith(("原文定量结果", "摘要原文摘录")):
        _, _, quote = sentence.partition(":")
        if quote.strip() and quote.strip().rstrip("。") in norm_source:
            return []

    issues: list[str] = []
    sent_bare_nums = {_canonical_bare(x) for x in nums}
    for clause in re.findall(r"分别[^，,。！？；;]+", sentence):
        clause_nums = _CONCRETE_NUMBER_RE.findall(clause)
        if len(clause_nums) >= 2 and not any(
            all(_number_token_re(_canonical_bare(n)).search(s) for n in clause_nums)
            for s in source_sentences
        ):
            issues.append(f"『分别』并列结构混排了原文不同句子的数值：{'、'.join(clause_nums)}")
        for n in clause_nums:
            bare = _canonical_bare(n)
            for src in _source_sentences_containing_number(n, source_sentences):
                for m in _EN_PAIRED_DELTA_RE.finditer(src):
                    a, b = _canonical_bare(m.group(1)), _canonical_bare(m.group(2))
                    if bare in (a, b):
                        other = b if bare == a else a
                        if other not in sent_bare_nums:
                            issues.append(f"成对增量（{a} 与 {b}）遗漏了 {other}，导致数值错配")

    for match in _CONCRETE_NUMBER_RE.finditer(sentence):
        num = match.group(0)
        bare = _canonical_bare(num)
        claim_win = sentence[max(0, match.start() - 28) : min(len(sentence), match.end() + 28)]
        before_claim = sentence[max(0, match.start() - 24) : match.start()]
        src_sents = _source_sentences_containing_number(num, source_sentences)
        if not src_sents:
            continue
        num_pat = _number_token_re(bare)
        if (
            all(
                any(
                    _match_has_local_pattern(
                        s, m, _EN_MISMATCH_METRIC_RE, pos_pat=_EN_POS_METRIC_RE
                    )
                    for m in num_pat.finditer(s)
                )
                for s in src_sents
            )
            and _ZH_POS_MATCH_RE.search(claim_win)
            and not _ZH_NEG_MISMATCH_RE.search(claim_win)
        ):
            issues.append(f"数值 {num} 对应原文不匹配率，摘要误写为正向匹配率")
        if all(
            any(
                _match_has_local_pattern(s, m, _EN_NEG_METRIC_RE, pos_pat=_EN_POS_METRIC_RE)
                for m in num_pat.finditer(s)
            )
            for s in src_sents
        ):
            if _ZH_POS_ACCURACY_RE.search(claim_win) and not _ZH_NEG_ERROR_RE.search(claim_win):
                issues.append(f"数值 {num} 对应原文错误/失败类负向指标，摘要反转了指标极性")
            is_src_delta = any(
                _EN_DELTA_BEFORE_NUM_RE.search(s[max(0, m.start() - 45) : m.start()])
                for s in src_sents
                for m in num_pat.finditer(s)
            )
            if (
                not is_src_delta
                and _ZH_GAIN_VERB_RE.search(before_claim)
                and not _ZH_REDUCE_VERB_RE.search(before_claim)
            ):
                issues.append(f"数值 {num} 在原文中为负向绝对指标，摘要误写为提升幅度")
        degrade_hits = [
            any(_match_preceded_by_degrade(s, m) for m in num_pat.finditer(s))
            for s in src_sents
        ]
        if (
            degrade_hits
            and all(degrade_hits)
            and re.search(r"(?:提升至|提高至|提升到|提高到)\s*$", before_claim)
        ):
            issues.append(f"数值 {num} 在原文中表示性能下降，摘要误写为提升")

        expected_fams = respectively_bindings.get(bare)
        if expected_fams:
            c_start = max(
                (
                    sentence.rfind(sep, 0, match.start()) + len(sep)
                    for sep in ("，", ",", "、", "；", ";", "和", "与", "及")
                    if sentence.rfind(sep, 0, match.start()) != -1
                ),
                default=0,
            )
            c_ends = [
                pos
                for sep in ("，", ",", "、", "；", ";", "和", "与", "及", "。", "！")
                if (pos := sentence.find(sep, match.end())) != -1
            ]
            c_end = min(c_ends) if c_ends else len(sentence)
            local_ctx = sentence[max(c_start, match.start() - 16) : min(c_end, match.end() + 14)]
            matched_fams = [
                fam for fam, _, zh_pat in _METRIC_FAMILIES if zh_pat.search(local_ctx)
            ]
            if matched_fams and not (expected_fams & set(matched_fams)):
                got = "/".join(matched_fams)
                exp = "/".join(sorted(expected_fams))
                issues.append(f"数值 {num} 原文对应 {exp}，摘要错配给 {got}")
    return list(dict.fromkeys(issues))


def find_polarity_flips(claim_text: str | None, source_text: str | None) -> list[str]:
    """Detect qualitative negative-metric polarity inversions (e.g. mismatch rate -> 匹配率)."""
    norm_claim = _norm(claim_text)
    norm_source = _norm(source_text)
    if (
        norm_claim
        and norm_source
        and _EN_MISMATCH_METRIC_RE.search(norm_source)
        and not re.search(r"(?<![a-z])match\s+rate\b", norm_source, re.I)
        and re.search(r"(?<![不错误失])匹配率", norm_claim)
    ):
        return ["原文为不匹配率（mismatch rate），摘要误写为正向匹配率"]
    return []


def repair_polarity_flips(text: str | None, *, title: str = "", abstract: str = "") -> str:
    """Repair deterministic polarity flips (e.g. '跨场景匹配率' -> '跨场景不匹配率')."""
    norm_text = _norm(text)
    norm_source = _norm(f"{title}\n{abstract}")
    if (
        norm_text
        and norm_source
        and _EN_MISMATCH_METRIC_RE.search(norm_source)
        and not re.search(r"(?<![a-z])match\s+rate\b", norm_source, re.I)
    ):
        norm_text = re.sub(r"(?<![不错误失])匹配率", "不匹配率", norm_text)
    return norm_text


def find_numeric_binding_issues(claim_text: str | None, source_text: str | None) -> list[str]:
    """Return all numeric-metric binding, polarity inversion, or paired-delta errors."""
    norm_claim = _norm(claim_text)
    norm_source = _norm(source_text)
    if not norm_claim or not norm_source:
        return []
    src_sents = _split_source_sentences(source_text)
    bindings = _extract_respectively_bindings(src_sents)
    issues = list(find_polarity_flips(norm_claim, norm_source))
    for sent in _SENTENCE_SPLIT_RE.split(norm_claim):
        if sent.strip():
            issues.extend(
                _check_numeric_sentence_binding(sent.strip(), src_sents, norm_source, bindings)
            )
    return list(dict.fromkeys(issues))


def sanitize_numeric_sentences(
    text: str | None,
    *,
    title: str = "",
    abstract: str = "",
    allow_verbatim_fallback: bool = True,
) -> str:
    """Drop sentences with misbound/polarity-flipped numbers or replace with verbatim quote."""
    norm_text = _norm(text)
    norm_source = _norm(f"{title}\n{abstract}")
    if not norm_text or not norm_source:
        return norm_text
    src_sents = _split_en(title, abstract)
    bindings = _extract_respectively_bindings(src_sents)
    kept: list[str] = []
    fallback_quotes: list[str] = []
    for raw_sent in _SENTENCE_SPLIT_RE.split(norm_text):
        sent = raw_sent.strip()
        if not sent:
            continue
        if not _check_numeric_sentence_binding(sent, src_sents, norm_source, bindings):
            kept.append(sent)
            continue
        if allow_verbatim_fallback and not ungrounded_numbers(sent, norm_source):
            for num in _CONCRETE_NUMBER_RE.findall(sent):
                for src in _source_sentences_containing_number(num, src_sents):
                    if src not in fallback_quotes and len(src) <= 220:
                        fallback_quotes.append(src)
                        break
                if len(fallback_quotes) >= 2:
                    break
    result = "".join(kept).strip()
    if fallback_quotes and (not result or len(result) < 160):
        quote_text = " ".join(fallback_quotes[:2])
        if len(quote_text) > 240:
            quote_text = fallback_quotes[0][:240]
        if result and result[-1] not in "。！？!?.":
            result += "。"
        result = f"{result}原文定量结果：{quote_text}"
    return result


def find_duplicate_parallel_terms(text: str | None) -> list[str]:
    """Detect duplicated Chinese terms in parallel lists like '（设置、话题、目标、目标）'."""
    norm = _norm(text)
    if not norm:
        return []
    duplicates: list[str] = []
    for match in _ZH_PARALLEL_ENUM_RE.finditer(norm):
        parts = [p.strip() for p in re.split(r"[、，,]", match.group(2)) if p.strip()]
        seen: set[str] = set()
        for part in parts:
            if _CJK_RE.search(part) and part in seen and part not in duplicates:
                duplicates.append(part)
            seen.add(part)
    inline_dup = re.compile(r"([\u4e00-\u9fff]{1,6})[、，,和与及]\1(?=[、，,。！？）)\s]|$)")
    for match in inline_dup.finditer(norm):
        if match.group(1) not in duplicates:
            duplicates.append(match.group(1))
    return duplicates


def repair_duplicate_parallel_terms(
    text: str | None, *, title: str = "", abstract: str = ""
) -> str:
    """Replace colliding parallel Chinese translations with English originals when available."""
    norm = _norm(text)
    if not norm or not find_duplicate_parallel_terms(norm):
        return norm
    en_lists: list[list[str]] = []
    for src in (title, abstract):
        for m in _EN_PARALLEL_LIST_RE.finditer(_norm(src)):
            parts = re.split(r",\s*and\s+|\s+and\s+|,\s*", m.group(1))
            items = [i.strip() for i in parts if i.strip()]
            if len(items) >= 2:
                en_lists.append(items)

    def _replace_paren(match: re.Match[str]) -> str:
        open_p, inner, close_p = match.group(1), match.group(2), match.group(3)
        parts = [p.strip() for p in re.split(r"[、，,]", inner) if p.strip()]
        if len(parts) < 2 or len(set(parts)) == len(parts):
            return match.group(0)
        for en_items in en_lists:
            if len(en_items) == len(parts):
                fmt = "、".join(item.capitalize() if item.islower() else item for item in en_items)
                return f"{open_p}{fmt}{close_p}"
        return f"{open_p}{'、'.join(dict.fromkeys(parts))}{close_p}"

    repaired = _ZH_PARALLEL_ENUM_RE.sub(_replace_paren, norm)
    return re.sub(r"([\u4e00-\u9fff]{1,6})[、，,和与及]\1(?=[、，,。！？）)\s]|$)", r"\1", repaired)


def find_unsupported_assertions(
    text: str | None, title: str = "", abstract: str = ""
) -> list[str]:
    """Identify novelty, superlative, or editorial puffery claims lacking abstract evidence."""
    norm_text = _norm(text)
    norm_source = _norm(f"{title}\n{abstract}")
    if not norm_text or not norm_source:
        return []
    return [
        label
        for label, zh_pat, en_pat in _ASSERTION_RULES
        if zh_pat.search(norm_text) and not en_pat.search(norm_source)
    ]


def strip_unsupported_assertions(text: str | None, title: str = "", abstract: str = "") -> str:
    """Surgically remove unsupported novelty, SOTA, superiority, and editorial puffery."""
    norm_text = _norm(text)
    norm_source = _norm(f"{title}\n{abstract}")
    if not norm_text or not norm_source:
        return norm_text
    cleaned = norm_text
    if not _EN_NOVELTY_EVIDENCE_RE.search(norm_source):
        cleaned = re.sub(r"[，,]?\s*填补了?[^，。；;]{0,18}空白", "", cleaned)
        cleaned = re.sub(r"首个", "一个", cleaned)
        cleaned = re.sub(
            r"(?:迄今为止)?(?:首次|首创|率先|开创性地?|破天荒地?|前所未有地?)", "", cleaned
        )
    if not _EN_SOTA_EVIDENCE_RE.search(norm_source):
        sota = (
            r"(?:state[- ]of[- ]the[- ]art|\bsota\b|"
            r"最先进的?|业界领先的?|国际领先的?|全面领先的?)"
        )
        cleaned = re.sub(rf"{sota}\s*(?=(?:基线|方法|模型|系统|框架))", "现有", cleaned, flags=re.I)
        cleaned = re.sub(
            rf"(?:达到|取得)(?:了)?{sota}(?:水平|性能)?", "取得较好效果", cleaned, flags=re.I
        )
        cleaned = re.sub(sota, "", cleaned, flags=re.I)
    if not _EN_SUPERIOR_EVIDENCE_RE.search(norm_source):
        cleaned = re.sub(r"(?:显著|大幅|全面)(?:优于|超越)", "优于", cleaned)
    if not _EN_THEORY_EVIDENCE_RE.search(norm_source):
        cleaned = re.sub(
            r"[，,]?\s*为[^，。；;]{0,65}?提供了?(?:系统性的?|系统的)?理论支撑", "", cleaned
        )
        cleaned = re.sub(r"(?:系统性的?|系统的)?理论支撑", "系统视角", cleaned)
    if not _EN_BREAKTHROUGH_EVIDENCE_RE.search(norm_source):
        cleaned = re.sub(
            r"[，,]?\s*(?:是|成为)[^，。；;]{0,45}?"
            r"(?:的重要探索|的有益探索|的重要突破|的重大突破|的里程碑)",
            "",
            cleaned,
        )
        cleaned = re.sub(
            r"[，,]?\s*(?:取得了?|实现了?|进行了?|做出了?)?(?:一次|一项)?(?:重要探索|有益探索|重要突破|重大突破)",
            "",
            cleaned,
        )
        cleaned = re.sub(r"[，,]?\s*(?:为[^，。；;]{0,45}?)?奠定了?(?:坚实的?)?基础", "", cleaned)
        cleaned = re.sub(
            r"[，,]?\s*具有(?:重要的?|深远的?|极高的?)(?:学术|应用|研究)?(?:意义|价值|影响)",
            "",
            cleaned,
        )
        cleaned = re.sub(r"[，,]?\s*(?:产生了?|带来了?|造成了?|有着)?深远(?:的)?影响", "", cleaned)
        cleaned = re.sub(r"(?:里程碑式的?|革命性的?|颠覆性的?)", "", cleaned)
    cleaned = re.sub(r"[，,]{2,}", "，", cleaned)
    cleaned = re.sub(r"[，,]\s*([。！？；;])", r"\1", cleaned)
    cleaned = re.sub(r"([。！？；;])\s*[，,]+", r"\1", cleaned).lstrip("，,；; ")
    if cleaned and cleaned[-1] not in "。！？!?.…":
        cleaned = f"{cleaned}。"
    return cleaned
