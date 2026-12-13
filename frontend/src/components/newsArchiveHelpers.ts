export type TopicRule = {
  label: string
  preference: 'followed' | 'blocked'
}

export function normalizeTopicKey(value: string): string {
  return value.normalize('NFKC').toLowerCase().trim().replace(/\s+/g, ' ').slice(0, 120)
}

export function topicRuleFor(label: string, rules: TopicRule[]): 'followed' | 'blocked' | null {
  const key = normalizeTopicKey(label)
  if (!key) return null
  const found = rules.find(rule => normalizeTopicKey(rule.label) === key)
  return found ? found.preference : null
}

export function isoDateInTimezone(date: Date, timezone?: string): string {
  try {
    const parts = new Intl.DateTimeFormat('en-CA', {
      timeZone: timezone || undefined,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
    }).formatToParts(date)
    const year = parts.find(p => p.type === 'year')?.value
    const month = parts.find(p => p.type === 'month')?.value
    const day = parts.find(p => p.type === 'day')?.value
    if (year && month && day) return `${year}-${month}-${day}`
  } catch {
    // Fall back to local date formatting below.
  }
  const y = date.getFullYear()
  const m = String(date.getMonth() + 1).padStart(2, '0')
  const d = String(date.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'] as const

export function formatArchiveDateHeading(
  isoDate: string,
  timezone?: string,
  now: Date = new Date(),
): { heading: string; weekday: string; relative?: string } {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate)
  if (!match) return { heading: isoDate, weekday: '' }
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  const utcDay = Date.UTC(year, month - 1, day)
  const weekday = WEEKDAYS[new Date(utcDay).getUTCDay()] ?? ''
  const heading = `${year}年${month}月${day}日`

  const todayIso = isoDateInTimezone(now, timezone)
  const todayMatch = /^(\d{4})-(\d{2})-(\d{2})$/.exec(todayIso)
  let relative: string | undefined
  if (todayMatch) {
    const todayUtc = Date.UTC(Number(todayMatch[1]), Number(todayMatch[2]) - 1, Number(todayMatch[3]))
    const diffDays = Math.round((todayUtc - utcDay) / 86_400_000)
    if (diffDays === 0) relative = '今天'
    else if (diffDays === 1) relative = '昨天'
    else if (diffDays === 2) relative = '前天'
  }
  return { heading, weekday, relative }
}
