export type NoticeItem = {
  id: number
  title: string
  url?: string
  reason?: string
  source?: string
  tier?: string
  already_alerted?: boolean
}

/**
 * The item to show as the notice heading, or null when the notice lists several items.
 * A real-time alert carries one item whose title is the notice title, so the heading
 * itself becomes the link instead of repeating the title as a second line.
 */
export function headlineItem(notice: { title: string; items: NoticeItem[] }): NoticeItem | null {
  const [first, ...rest] = notice.items
  return first && rest.length === 0 && first.title.trim() === notice.title.trim() ? first : null
}