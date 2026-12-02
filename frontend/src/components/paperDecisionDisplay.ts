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
