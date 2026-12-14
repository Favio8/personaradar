import { api } from '../api'
import type { NoticeItem } from './deliveryNotices'

export const deliveryEndpoint = '/api/member/radar/delivery'
export const deliveryKey = ['desktop-delivery'] as const
export const noticeKey = ['desktop-notices'] as const
export const noticeEndpoint = `${deliveryEndpoint}/notices`

export type DeliveryArchiveRule = {
  direction_id: number
  mode: 'local' | 'web'
  library_id: string
  collection_key: string
}

export type DeliveryPreferences = {
  news_enabled: boolean
  news_time: string
  realtime: boolean
  audience: 'profile' | 'subscriptions' | 'followed_topics'
  paper_desktop: boolean
  news_desktop: boolean
  paper_feishu: boolean
  manual_scan_feishu: boolean
  news_feishu: boolean
  realtime_feishu: boolean
  reminder_style: 'system' | 'overlay'
  paper_directions: number[]
  paper_history_days: 0 | 3 | 7 | 14 | 30
  archive_rule: DeliveryArchiveRule | null
}

export type DeliverySource = {
  id: number
  name: string
  url: string
  enabled: boolean
  feed_enabled: boolean
  preset: boolean
  daily_issue: boolean
  last_success_at: string | null
  latest_item_at: string | null
  next_fetch_at: string | null
  failed: boolean
}

export type DeliveryStatus = {
  preferences: DeliveryPreferences
  sources: DeliverySource[]
  directions: { direction_id: number; name: string }[]
  timezone: string
  news_schedule: { next_run_at: string | null; status: string; last_error?: string | null }
  paper_enabled: boolean
  feishu_connected?: boolean
  feishu_mode?: 'off' | 'webhook' | 'app'
  feishu_worker_online?: boolean
}

export type DeliveryNotice = {
  id: number
  kind: string
  title: string
  body: string
  items: NoticeItem[]
  created_at: string
  read_at: string | null
}

export type DeliveryInboxState = {
  unread: number
  items: DeliveryNotice[]
}

export function deliveryTime(value: string | null, timezone: string) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  try {
    return date.toLocaleString('zh-CN', { timeZone: timezone || undefined, hour12: false })
  } catch {
    return date.toLocaleString('zh-CN', { hour12: false })
  }
}

export function markNewsRead(id: number) {
  return api(`${deliveryEndpoint}/news/${id}/reading`, {
    method: 'PUT',
    body: JSON.stringify({ read: true }),
  })
}
