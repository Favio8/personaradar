import type { ReactNode } from 'react'
import type { ReadState, RecommendationFeed, TierFilter } from './useRecommendationFeed'

export type FeedTab = 'papers' | 'history' | 'news'

/** Shared page pieces that RadarFeedPage builds once and each layout arranges in its own way. */
export interface FeedChrome {
  managed: boolean
  tab: FeedTab
  setTab: (tab: FeedTab) => void
  /** Scan record button and the delivery inbox. */
  topActions: ReactNode
  /** Runtime warnings, scan errors and the first-run guide. */
  notices: ReactNode
  /** The full scan step view, present only while a scan needs attention (running, prepared, failed). */
  scanBar: ReactNode
  scanLine: ScanLine | null
  openScan: () => void
  schedule: ReactNode
  historyTab: ReactNode
  newsTab: ReactNode
  goal: string
  setGoal: (goal: string) => void
  presets: readonly { label: string; goal: string }[]
  runScan: () => void
  scanning: boolean
  blockedReason: string
  emptyHint?: string
  onOpenHistory?: () => void
}

export interface ScanLine {
  label: string
  tone?: 'ok' | 'warn' | 'error' | 'active'
  summary: string
  at?: string
  running: boolean
  goal?: string
}

export const READ_STATES: { value: ReadState; label: string }[] = [
  { value: 'unread', label: '未读' }, { value: 'all', label: '全部' }, { value: 'read', label: '已读' },
]

export function tierOptions(feed: RecommendationFeed): { value: TierFilter; label: string; tone?: 'warn' }[] {
  const facets = feed.facets
  if (!facets || feed.focused) return []
  const active = feed.tier
  if (active === 'all' && !facets.must_read && !facets.visual && !facets.downgraded) return []
  return [
    { value: 'all' as const, label: `全部 ${facets.all}` },
    { value: 'must_read' as const, label: `精读 ${facets.must_read}` },
    ...(facets.visual || active === 'visual' ? [{ value: 'visual' as const, label: `含图表核验 ${facets.visual}` }] : []),
    ...(facets.downgraded || active === 'downgraded'
      ? [{ value: 'downgraded' as const, label: `防幻觉降级 ${facets.downgraded}`, tone: 'warn' as const }] : []),
  ]
}

export function isTypingTarget(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null
  return Boolean(element && (element.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(element.tagName)
    || element.closest('[role="dialog"], .ant-select-dropdown, .ant-picker-dropdown')))
}

export function formatShortTime(value?: string | null): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}
