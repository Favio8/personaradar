import { describe, expect, it } from 'vitest'
import { headlineItem } from './deliveryNotices'

const item = (id: number, title: string) => ({ id, title })

describe('headlineItem', () => {
  it('merges a real-time alert whose only item repeats the notice title', () => {
    const only = item(7, '英伟达隐瞒与北京监管机构达成的芯片协议')
    expect(headlineItem({ title: ' 英伟达隐瞒与北京监管机构达成的芯片协议', items: [only] })).toBe(only)
  })

  it('keeps the list for digests and differently titled single items', () => {
    expect(headlineItem({ title: '论文推送', items: [item(1, 'A'), item(2, 'B')] })).toBeNull()
    expect(headlineItem({ title: '论文推送', items: [item(1, 'A')] })).toBeNull()
    expect(headlineItem({ title: '研究资讯', items: [] })).toBeNull()
  })
})