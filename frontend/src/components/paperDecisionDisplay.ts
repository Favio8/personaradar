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

/** Small local models sometimes return a match label such as `direct` or `semantic_match` instead of a method description. */
export function readableMethod(text: string | null | undefined): string {
  const clean = text?.trim() ?? ''
  return /^[a-z]+(?:[_-][a-z]+)*$/.test(clean) ? '' : clean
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
  return paged.find(ev => /^(?:table|表)\s*\d/i.test(ev.locator.trim())) ?? paged[0]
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
        steps.push({
          key: `visual-followup-${step.pages.join('-')}`,
          label: '图表特写核查',
          shortLabel: ok
            ? `核验 P.${step.pages[0] ?? ''}`
            : failed
              ? '视觉暂不可用'
              : '证据不足',
          tone: ok ? 'ok' : failed ? 'error' : 'warn',
          model: step.model ?? snapshot.vision_model,
          detail: [
            `第 ${step.pages.join('、')} 页`,
            ok ? '读数与 PDF 文字层交叉核验通过' : step.outcome === 'insufficient' ? '未确认目标读数' : '',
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
