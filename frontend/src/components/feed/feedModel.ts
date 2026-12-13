import type { ReactNode } from 'react'
import { isoDateInTimezone } from '../newsArchiveHelpers'
import type { CollectionFilter, ReceiptView, RecommendationFeed, TierFilter } from './useRecommendationFeed'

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
  /** Preferred IANA timezone matching backend schedule_timezone. */
  timezone?: string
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
  clearRecommendation?: () => void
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

/** Fixed 3-item collection bar (All / Interested / Archived); never hides empty tabs so the bar never jumps. */
export function collectionOptions(
  feed: Pick<RecommendationFeed, 'focused' | 'collectionFacets'>,
): { value: CollectionFilter; label: string; count?: number }[] {
  if (feed.focused) return []
  const facets = feed.collectionFacets
  return [
    { value: 'all', label: '全部', count: facets?.all },
    { value: 'interested', label: '感兴趣', count: facets?.interested },
    { value: 'archived', label: '已归档', count: facets?.archived },
  ]
}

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

/** Formats an ISO calendar date string (YYYY-MM-DD) for fallback notices. */
export function formatIsoDayLabel(isoDate?: string | null): string {
  if (!isoDate) return ''
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate.trim())
  if (!match) return isoDate
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]))
  if (Number.isNaN(date.getTime())) return isoDate
  return date.toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', weekday: 'short' })
}

/** Button label for the Zotero action; resumable retries and missing PDFs take precedence over saved status. */
export function zoteroActionText(receipt: ReceiptView | null, variant: 'clarity' | 'edition'): string {
  if (!receipt) return variant === 'edition' ? '归入 Zotero →' : '存入 Zotero'
  if (receipt.actionLabel !== '存入 Zotero') return variant === 'edition' ? `${receipt.actionLabel} →` : receipt.actionLabel
  if (receipt.tone === 'ok') return variant === 'edition' ? '已归入 Zotero · 再存一份' : '已存入 · 再存一份'
  return variant === 'edition' ? '归入 Zotero →' : '存入 Zotero'
}

export function isTypingTarget(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null
  return Boolean(element && (element.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(element.tagName)
    || element.closest('[role="dialog"], .ant-select-dropdown, .ant-picker-dropdown')))
}

/** True when any Ant Design drawer, modal, popover, or dropdown is currently visible on screen, regardless of focus target. */
export function hasOpenOverlay(): boolean {
  if (typeof document === 'undefined') return false
  if (document.querySelector('.ant-drawer-open')) return true
  for (const el of document.querySelectorAll<HTMLElement>(
    '.ant-modal-wrap, .ant-popover:not(.ant-popover-hidden), .ant-dropdown:not(.ant-dropdown-hidden)',
  )) {
    const style = getComputedStyle(el)
    if (style.display !== 'none' && style.visibility !== 'hidden') return true
  }
  return false
}

export function formatShortTime(value?: string | null): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

/** 今天 / 昨天 / 12月7日 周一, for grouping a list by delivery day. */
export function dayLabel(value?: string | null, timezone?: string, now: Date = new Date()): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  const toUtcDay = (iso: string) => {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso)
    return match ? Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])) : Number.NaN
  }
  const todayUtc = toUtcDay(isoDateInTimezone(now, timezone))
  const itemUtc = toUtcDay(isoDateInTimezone(date, timezone))
  if (Number.isFinite(todayUtc) && Number.isFinite(itemUtc)) {
    const days = Math.round((todayUtc - itemUtc) / 86_400_000)
    if (days === 0) return '今天'
    if (days === 1) return '昨天'
  }
  try {
    return date.toLocaleDateString('zh-CN', {
      timeZone: timezone || undefined,
      month: 'long',
      day: 'numeric',
      weekday: 'short',
    })
  } catch {
    return date.toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', weekday: 'short' })
  }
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