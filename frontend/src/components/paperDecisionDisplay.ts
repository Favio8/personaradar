import { resolveApiUrl } from '../desktopBridge'
import type { PaperDecisionBody, PaperDecisionEvidence, PaperDecisionSnapshot } from '../types'

export const SOURCE_DISPLAY_NAMES: Record<string, string> = {
  arxiv_rss: 'arXiv 公告',
  arxiv: 'arXiv',
  semantic_scholar: 'Semantic Scholar',
  pubmed: 'PubMed',
  crossref: 'Crossref',
}

export function buildRunScanInit(goal: string, includeNews?: boolean): RequestInit {
  const trimmed = goal.trim()
  if (includeNews !== undefined) return { method: 'POST', body: JSON.stringify({ goal: trimmed || null, include_news: includeNews }) }
  return trimmed ? { method: 'POST', body: JSON.stringify({ goal: trimmed }) } : { method: 'POST' }
}

/** Small local models sometimes return a match label (`direct`, `semantic_match`) or prompt echo instead of a method description. */
export function readableMethod(text: string | null | undefined): string {
  const clean = text?.trim() ?? ''
  if (!clean || /^[a-z]+(?:[_-][a-z]+)*$/.test(clean)) return ''
  if (/^(?:理解该方向需要用到|该方向聚焦|该方向关注)/.test(clean)) return ''
  return clean
}

export interface ParsedRecommendationReason {
  /** What the paper itself did (method / finding). */
  paperPart: string
  /** How it connects to the user's confirmed direction or profile. */
  matchPart: string
  /** Matched direction label, if named in the reason. */
  direction: string
}

/**
 * Parse a recommendation reason into paper takeaway + profile match,
 * supporting both the paper-first format ("<paper>。与你的『方向』...")
 * and legacy direction-first strings ("与你的『方向』相关：<detail>").
 */
export function parseRecommendationReason(reason: string | null | undefined): ParsedRecommendationReason {
  const clean = reason?.trim() ?? ''
  if (!clean) return { paperPart: '', matchPart: '', direction: '' }

  const legacy = /^与你的[『「]([^』」]+)[』」]相关[：:]\s*(.+)$/.exec(clean)
  if (legacy) {
    return { paperPart: '', matchPart: legacy[2].trim(), direction: legacy[1].trim() }
  }

  const split = /^(.+?[。！？!?.])\s*((?:[与和]你的[『「]([^』」]+)[』」]|摘要未命中[『「]([^』」]+)[』」]).+)$/.exec(clean)
  if (split) {
    return { paperPart: split[1].trim(), matchPart: split[2].trim(), direction: (split[3] ?? split[4] ?? '').trim() }
  }

  return { paperPart: '', matchPart: clean, direction: '' }
}

function normalizeProse(value: string | null | undefined): string {
  return (value ?? '').replace(/[\s。！？!?.,，；;：:、"'“”‘’()（）]+/g, '').toLowerCase()
}

function splitProseSentences(value: string): string[] {
  return value
    .trim()
    .split(/(?<=[。！？!?；;])\s*|(?<=\.)\s+(?=[A-Z0-9\u4e00-\u9fff])/)
    .map(part => part.trim())
    .filter(Boolean)
}

/** True when two prose snippets convey the same text (exact or >=12-char substring overlap). */
export function isSameProse(a: string | null | undefined, b: string | null | undefined): boolean {
  const left = normalizeProse(a)
  const right = normalizeProse(b)
  if (!left || !right) return false
  if (left === right) return true
  const shorter = left.length <= right.length ? left : right
  const longer = left.length <= right.length ? right : left
  return shorter.length >= 12 && longer.includes(shorter)
}

export interface DeduplicatedReason extends ParsedRecommendationReason {
  /** Combined distinct reason text with any prose already shown in summary removed. */
  text: string
}

/**
 * Deterministically strip any sentences or prefixes from ``reason`` that duplicate ``summary``,
 * preventing historical or generated cards from showing the same paragraph twice.
 */
export function deduplicateReasonAgainstSummary(
  reason: string | null | undefined,
  summary: string | null | undefined,
): DeduplicatedReason {
  const parsed = parseRecommendationReason(reason)
  const normSummary = normalizeProse(summary)
  const stripDupSentences = (segment: string): string => {
    const clean = segment.trim()
    if (!clean || !normSummary) return clean
    const normClean = normalizeProse(clean)
    if (!normClean) return ''
    if (normClean === normSummary || (normClean.length >= 12 && normSummary.includes(normClean))) return ''
    const kept = splitProseSentences(clean).filter(sentence => {
      const normSent = normalizeProse(sentence)
      return !normSent || normSent.length < 12 || !normSummary.includes(normSent)
    })
    return kept.join('').trim()
  }
  const paperPart = stripDupSentences(parsed.paperPart)
  const matchPart = stripDupSentences(parsed.matchPart)
  const formattedMatch = matchPart
    ? (parsed.direction && !matchPart.includes(parsed.direction)
      ? `与你的『${parsed.direction}』相关：${matchPart}`
      : matchPart)
    : ''
  const text = [paperPart, formattedMatch].filter(Boolean).join(' ').trim()
  return { paperPart, matchPart, direction: parsed.direction, text }
}

const TERM_GROUNDING_RULES: ReadonlyArray<{ label: string; groups: ReadonlyArray<ReadonlyArray<RegExp>>; lightMem?: boolean }> = [
  {
    label: '记忆增强生成',
    groups: [
      [/\bmemory[- ]?augment\w*/i],
      [/\bmemor\w*/i, /(?:retrieval[- ]?augment\w*|\brag\b|response\s+generat\w*|answer\s+generat\w*)/i],
    ],
  },
  { label: '检索增强生成', groups: [[/(?:retrieval[- ]?augment\w*|\brag\b)/i]] },
  {
    label: '分层记忆',
    groups: [
      [/\bhierarch\w*/i, /\bmemor\w*/i],
      [/\b(?:multi[- ]?tier\w*|multi[- ]?level\w*|tiered|layered)\b/i, /\bmemor\w*/i],
      [/\bshort[- ]?term\b/i, /\blong[- ]?term\b/i, /\bmemor\w*/i],
    ],
  },
  {
    label: '轻量级记忆',
    groups: [[/\b(?:light[- ]?weight|low[- ]?overhead|minimal\s+overhead|compact|small\s+footprint)\b/i, /\bmemor\w*/i]],
    lightMem: true,
  },
  { label: '遗忘机制', groups: [[/\b(?:forget\w*|decay\w*|evict\w*|prun\w*|oblivion|obsolesc\w*)\b/i]] },
  { label: '长上下文', groups: [[/\b(?:long[- ]?context|long[- ]?horizon|long[- ]?term|extended\s+context|context\s+window\w*|multi[- ]?session)\b/i]] },
  { label: '对话', groups: [[/\b(?:conversation\w*|dialog\w*|chat(?:bot)?|multi[- ]?turn|message\s+histor\w*)\b/i]] },
  { label: '记忆', groups: [[/\bmemor\w*/i]] },
]

const LIGHT_MEM_PROXIMITY = /\b(?:light[- ]?weight|low[- ]?overhead|compact)\b.{0,45}\bmemor\w*|\bmemor\w*.{0,45}\b(?:light[- ]?weight|low[- ]?overhead|compact)\b/i

/**
 * Deterministic check for historical cards: returns false ONLY when a known checkable
 * direction term (or ASCII technical phrase) has no supporting basis in the paper title/abstract.
 * Unrecognized Chinese narrative phrases return true to avoid false positives.
 */
export function isTermGroundedInAbstract(
  term: string | null | undefined,
  title: string | null | undefined,
  abstract: string | null | undefined,
): boolean {
  const cleanTerm = (term ?? '').normalize('NFKC').replace(/\s+/g, ' ').trim()
  const source = `${title ?? ''}\n${abstract ?? ''}`.normalize('NFKC').replace(/\s+/g, ' ').trim()
  if (!cleanTerm || !source) return true
  if (cleanTerm.length > 28) return true
  const sentences = [
    (title ?? '').normalize('NFKC').replace(/\s+/g, ' ').trim(),
    ...(abstract ?? '').normalize('NFKC').replace(/\s+/g, ' ').split(/(?<=[.!?。！？;；])\s+/),
  ].filter(Boolean)

  if (source.toLowerCase().includes(cleanTerm.toLowerCase())) return true

  const hasCjk = /[\u3400-\u9fff]/.test(cleanTerm)
  if (hasCjk) {
    let remaining = cleanTerm
    const matchedRules: Array<{ groups: ReadonlyArray<ReadonlyArray<RegExp>>; lightMem?: boolean }> = []
    for (const rule of TERM_GROUNDING_RULES) {
      if (remaining.includes(rule.label)) {
        matchedRules.push(rule)
        remaining = remaining.replace(rule.label, ' ')
      }
    }
    const asciiWords = (cleanTerm.match(/[A-Za-z][A-Za-z0-9-]{1,}/g) ?? []).map(w => w.toLowerCase())
    for (const w of asciiWords) {
      const escaped = w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      matchedRules.push({ groups: [[new RegExp(`(?<![a-z0-9])${escaped}\\w*`, 'i')]] })
    }
    if (!matchedRules.length) return true
    return sentences.some(sent => matchedRules.every(rule => {
      if (rule.lightMem && !LIGHT_MEM_PROXIMITY.test(sent)) return false
      return rule.groups.some(group => group.every(re => re.test(sent)))
    }))
  }

  // Pure ASCII term: enforce same-sentence proximity for modifier compounds (lightweight/hierarchical memory),
  // and full title+abstract coverage for general multi-word terms like "agent memory".
  const stop = new Set(['a', 'an', 'the', 'of', 'for', 'in', 'on', 'to', 'with', 'via', 'and', 'or', 'system', 'systems', 'driven', 'based', 'management'])
  const words = cleanTerm.toLowerCase().split(/[^a-z0-9]+/).filter(w => w.length >= 2 && !stop.has(w))
  if (!words.length) return true
  const lightMem = words.includes('lightweight') && words.some(w => w.startsWith('memor'))
  const hierMem = words.some(w => w.startsWith('hierarch')) && words.some(w => w.startsWith('memor'))
  const matchWord = (text: string, w: string) => {
    const stem = w.length > 5 ? w.slice(0, 5) : w
    const escaped = stem.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    const re = w.length <= 4 ? new RegExp(`(?<![a-z0-9])${escaped}(?![a-z0-9])`, 'i') : new RegExp(`(?<![a-z0-9])${escaped}\\w*`, 'i')
    return re.test(text)
  }
  if (lightMem || hierMem) {
    return sentences.some(sent => (!lightMem || LIGHT_MEM_PROXIMITY.test(sent)) && words.every(w => matchWord(sent, w)))
  }
  return words.every(w => matchWord(source, w))
}

/**
 * Honest explanation when the visual audit canvas has no rendered page crop to display.
 * Distinguishes: failed image load, missing local PDF, vision service unavailable,
 * PDF checked without corroborated readings, PDF download unavailable, and abstract-only triage.
 */
export function visualAuditEmptyReason(
  snapshot: PaperDecisionSnapshot,
  embedded: boolean,
  hasActiveEvidence: boolean,
): string {
  if (hasActiveEvidence) {
    return embedded && snapshot.document_id
      ? '当前预览暂不可用，可重试加载或点击右上角打开本地 PDF 核对对应页码。'
      : '本次推荐未归档本地 PDF 原图，仅保留结构化文本证据。'
  }
  const steps = snapshot.visual_review ?? []
  const unavailable = Boolean(snapshot.vision_retryable)
    || steps.some(step => step.outcome === 'unavailable' || step.outcome === 'failed')
  if (unavailable) {
    return '已尝试 PDF 页面视觉核查，但本地视觉模型当时暂不可用，可重新扫描核查。'
  }
  const ranVisual = Boolean(snapshot.vision_model || steps.length > 0 || snapshot.document_id)
  if (ranVisual) {
    return '已下载本地 PDF 并执行视觉核查，但视觉模型未能从候选页中确认可与文字层交叉核对的图表读数。'
  }
  const downgrade = snapshot.downgrade_reason ?? ''
  if (/公开全文|公开获取|全文获取失败|全文访问受限|人机校验|闭源|订阅|PDF 暂时无法保存|来源站返回异常|全文响应/.test(downgrade)) {
    return '未能获取该论文的公开 PDF 全文，本次推荐仅基于摘要证据。'
  }
  return '本次推荐仅使用摘要级证据，未触发 PDF 页面视觉核查。'
}

export function visualReviewStageLabel(stage: 'overview' | 'followup' | 'inspect'): string {
  if (stage === 'overview') return '检查页面概览'
  if (stage === 'followup') return '补查图表'
  return '图表视觉核查'
}
export function decisionTierMeta(tier: PaperDecisionBody['tier']) {
  switch (tier) {
    case 'must_read': return { label: '值得精读', color: 'volcano' }
    case 'daily_digest': return { label: '每日速览', color: 'geekblue' }
    case 'discard': return null
  }
}

export function formatEvidenceLocator(item: PaperDecisionEvidence): string {
  const page = item.page === null ? '' : `第 ${item.page} 页 · `
  return `${item.source_id} · ${page}${item.locator}`
}

export function formatDecisionModels(snapshot: PaperDecisionSnapshot): string[] {
  const models = [`文本 ${snapshot.text_model}`]
  if (snapshot.vision_model) models.push(`视觉 ${snapshot.vision_model}`)
  if (snapshot.critic_model) models.push(`质检 ${snapshot.critic_model}`)
  return models
}

export interface ParsedEvidenceReading {
  row: string
  metric: string
  value: string
}

/** Parse corroborated table readings formatted as "Row · Metric = Value". */
export function parseEvidenceReading(observed: string): ParsedEvidenceReading | null {
  const sep = observed.indexOf(' · ')
  if (sep <= 0) return null
  const row = observed.slice(0, sep).trim()
  const rest = observed.slice(sep + 3)
  const eq = rest.lastIndexOf(' = ')
  if (eq <= 0) return null
  const metric = rest.slice(0, eq).trim()
  const value = rest.slice(eq + 3).trim()
  if (!row || !metric || !value) return null
  return { row, metric, value }
}

export function evidenceImageUrl(
  recId: number,
  ev: PaperDecisionEvidence,
  view: 'crop' | 'page' = 'crop',
): string | null {
  if (ev.page == null || ev.page < 1) return null
  const params = new URLSearchParams({ page: String(ev.page), view })
  if (ev.locator.trim()) params.set('locator', ev.locator.trim())
  return resolveApiUrl(`/api/member/radar/readings/${recId}/evidence-image?${params.toString()}`)
}

export function primaryVisualEvidence(snapshot: PaperDecisionSnapshot): PaperDecisionEvidence | null {
  const paged = snapshot.decision.evidence.filter(ev => ev.page != null && ev.page >= 1)
  if (!paged.length) return null
  return paged.find(ev => /^(?:table|表)\s*(?:\d|[IVX]+\b)/i.test(ev.locator.trim())) ?? paged[0]
}

export interface DecisionTrailStep {
  key: string
  label: string
  shortLabel: string
  tone: 'ok' | 'warn' | 'error' | 'active'
  model?: string | null
  detail: string
}

export function buildDecisionTrail(snapshot: PaperDecisionSnapshot): DecisionTrailStep[] {
  const { decision } = snapshot
  const steps: DecisionTrailStep[] = []
  const proposedLabel = snapshot.proposed_tier === 'must_read'
    ? '拟精读'
    : snapshot.proposed_tier === 'daily_digest'
      ? '拟速览'
      : null

  steps.push({
    key: 'triage',
    label: '摘要初判',
    shortLabel: `初判 ${decision.raw_relevance} 分`,
    tone: decision.raw_relevance >= 80 ? 'ok' : 'active',
    model: snapshot.text_model,
    detail: proposedLabel
      ? `相关性 ${decision.raw_relevance} 分 · ${proposedLabel}`
      : `相关性 ${decision.raw_relevance} 分`,
  })

  if (snapshot.visual_review?.length) {
    for (const step of snapshot.visual_review) {
      if (step.stage === 'overview') {
        const stopped = step.action === 'stop'
        const invalid = step.outcome === 'invalid_page'
        steps.push({
          key: `visual-overview-${step.pages.join('-')}`,
          label: '页面概览选页',
          shortLabel: step.target_page
            ? `选页 P.${step.target_page}`
            : stopped
              ? '概览止步'
              : `概览 ${step.pages.length} 页`,
          tone: invalid ? 'error' : stopped ? 'warn' : 'ok',
          model: step.model ?? snapshot.vision_model,
          detail: [
            `审阅第 ${step.pages.join('、')} 页`,
            step.target_page ? `锁定第 ${step.target_page} 页补查` : stopped ? '停止补查' : '',
            step.reason ?? '',
          ].filter(Boolean).join(' · '),
        })
      } else {
        const ok = step.outcome === 'confirmed'
        const failed = step.outcome === 'failed' || step.outcome === 'unavailable'
        const direct = step.stage === 'inspect'
        steps.push({
          key: `visual-${step.stage}-${step.pages.join('-')}`,
          label: direct ? '图表视觉核查' : '图表特写核查',
          shortLabel: ok
            ? `核验 P.${step.pages[0] ?? ''}`
            : failed
              ? '视觉暂不可用'
              : direct
                ? '图表未确认'
                : '证据不足',
          tone: ok ? 'ok' : failed ? 'error' : 'warn',
          model: step.model ?? snapshot.vision_model,
          detail: [
            `第 ${step.pages.join('、')} 页`,
            ok ? '读数与 PDF 文字层交叉核验通过' : step.outcome === 'insufficient' ? '未确认可核对读数' : '',
            step.reason ?? '',
          ].filter(Boolean).join(' · '),
        })
      }
    }
  } else if (snapshot.vision_model) {
    const paged = decision.evidence.filter(ev => ev.page != null)
    steps.push({
      key: 'visual-direct',
      label: '图表视觉核查',
      shortLabel: paged.length ? `视觉取证 ${paged.length} 处` : '图表未确认',
      tone: paged.length ? 'ok' : 'warn',
      model: snapshot.vision_model,
      detail: paged.length
        ? `已核查第 ${[...new Set(paged.map(ev => ev.page))].join('、')} 页图表并完成原文交叉核验`
        : snapshot.downgrade_reason || '视觉模型未在候选页确认可引用读数',
    })
  }

  const downgraded = Boolean(snapshot.downgrade_reason)
  const finalLabel = decision.tier === 'must_read' ? '交付精读' : '降级速览'
  steps.push({
    key: 'critic',
    label: '质检与硬门交付',
    shortLabel: !decision.critic_passed
      ? '质检未通过'
      : downgraded
        ? '防幻觉降级'
        : decision.tier === 'must_read'
          ? '质检通过 · 精读'
          : '质检通过',
    tone: !decision.critic_passed ? 'error' : downgraded ? 'warn' : 'ok',
    model: snapshot.critic_model ?? snapshot.text_model,
    detail: [
      decision.critic_passed ? '独立质检通过' : '独立质检未通过',
      downgraded ? `已自动降级：${snapshot.downgrade_reason}` : finalLabel,
      decision.critic_reason,
    ].filter(Boolean).join(' · '),
  })

  return steps
}
