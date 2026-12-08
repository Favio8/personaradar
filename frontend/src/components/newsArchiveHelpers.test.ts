import { describe, expect, it } from 'vitest'
import { formatArchiveDateHeading, normalizeTopicKey, topicRuleFor } from './newsArchiveHelpers'

describe('newsArchiveHelpers', () => {
  it('formats archive dates with weekday and relative labels in the target timezone', () => {
    // 2026-12-08 15:00 CST (07:00 UTC)
    const now = new Date('2026-12-08T07:00:00Z')
    expect(formatArchiveDateHeading('2026-12-08', 'Asia/Shanghai', now)).toStrictEqual({
      heading: '2026年12月8日',
      weekday: '周二',
      relative: '今天',
    })
    expect(formatArchiveDateHeading('2026-12-07', 'Asia/Shanghai', now)).toStrictEqual({
      heading: '2026年12月7日',
      weekday: '周一',
      relative: '昨天',
    })
    expect(formatArchiveDateHeading('2026-12-06', 'Asia/Shanghai', now)).toStrictEqual({
      heading: '2026年12月6日',
      weekday: '周日',
      relative: '前天',
    })
    expect(formatArchiveDateHeading('2026-12-01', 'Asia/Shanghai', now)).toStrictEqual({
      heading: '2026年12月1日',
      weekday: '周二',
      relative: undefined,
    })
  })

  it('matches topic rules case-insensitively and with normalized whitespace', () => {
    const rules = [
      { label: 'AI 模型', preference: 'followed' as const },
      { label: 'Artificial Intelligence', preference: 'blocked' as const },
    ]
    expect(normalizeTopicKey('  AI   模型 ')).toBe('ai 模型')
    expect(topicRuleFor('ai 模型', rules)).toBe('followed')
    expect(topicRuleFor('artificial intelligence', rules)).toBe('blocked')
    expect(topicRuleFor('论文', rules)).toBeNull()
  })
})
