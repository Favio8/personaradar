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
  /** Icon-only delivery inbox for compact toolbars. */
  inbox: ReactNode
  openScanHistory: () => void
  /** Runtime warnings, scan errors and the first-run guide. */
  notices: ReactNode
  /** The full scan step view, present only while a scan needs attention (running, prepared, failed). */
  scanBar: ReactNode
  scanLine: ScanLine | null
  openScan: () => void
  schedule: ReactNode
  /** Research directions for the history filter. */
  directions: { direction_id: number; name: string }[]
  /** Days the home feed covers; history starts after them. */
  recentDays?: number
  /** The full classic news view, opened for date archives and topic rules. */
  newsManager: ReactNode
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
  /** Paper phase progress while running, 0-100. */
  progress?: number
  goal?: string
}

export const READ_STATES: { value: ReadState; label: string }[] = [
  { value: 'unread', label: '未读' }, { value: 'all', label: '全部' }, { value: 'read', label: '已读' },
]

export function tierOptions(feed: RecommendationFeed): { value: TierFilter; label: string; count: number; tone?: 'warn' }[] {
  const facets = feed.facets
  if (!facets || feed.focused) return []
  const active = feed.tier
  return [
    { value: 'all' as const, label: '全部', count: facets.all },
    { value: 'must_read' as const, label: '精读', count: facets.must_read },
    ...(facets.visual || active === 'visual' ? [{ value: 'visual' as const, label: '已核验', count: facets.visual }] : []),
    ...(facets.downgraded || active === 'downgraded'
      ? [{ value: 'downgraded' as const, label: '降级', count: facets.downgraded, tone: 'warn' as const }] : []),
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

/** 今天 / 昨天 / 12月7日 周一, for grouping a list by delivery day. */
export function dayLabel(value?: string | null): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  const start = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  const days = Math.round((start(new Date()) - start(date)) / 86_400_000)
  if (days === 0) return '今天'
  if (days === 1) return '昨天'
  return date.toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', weekday: 'short' })
}

const DIGITS = '〇一二三四五六七八九'
const chineseNumber = (value: number) => value <= 10 ? (value === 10 ? '十' : DIGITS[value])
  : value < 20 ? `十${DIGITS[value % 10]}` : `${DIGITS[Math.floor(value / 10)]}十${value % 10 ? DIGITS[value % 10] : ''}`

/** 二〇二六年十二月九日 · 星期三, in the voice of a printed masthead. */
export function mastheadDate(date: Date): string {
  const year = [...String(date.getFullYear())].map(digit => DIGITS[Number(digit)]).join('')
  const weekday = date.toLocaleDateString('zh-CN', { weekday: 'long' })
  return `${year}年${chineseNumber(date.getMonth() + 1)}月${chineseNumber(date.getDate())}日 · ${weekday}`
}