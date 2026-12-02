import { afterEach, expect, it, vi } from 'vitest'
import { dirtyLabels, dirtySources, discardDirty, saveDirty, setDirtySource } from './leaveGuard'

afterEach(() => { for (const key of ['a', 'b']) setDirtySource(key, null) })

it('tracks in-page and route-level dirty editors separately', () => {
  setDirtySource('a', { label: '研究方向', inPage: true, save: async () => {}, discard: () => {} })
  setDirtySource('b', { label: '排除词', inPage: false, save: async () => {}, discard: () => {} })
  expect(dirtySources()).toHaveLength(2)
  expect(dirtySources(true).map(source => source.label)).toEqual(['研究方向'])
  expect(dirtyLabels(dirtySources())).toBe('研究方向、排除词')
  setDirtySource('a', null)
  expect(dirtySources(true)).toHaveLength(0)
})

it('saves sequentially and stops at the first failure', async () => {
  const order: string[] = []
  const later = vi.fn()
  setDirtySource('a', { label: 'A', inPage: false, save: async () => { order.push('a'); throw new Error('bad') }, discard: () => {} })
  setDirtySource('b', { label: 'B', inPage: false, save: async () => { later() }, discard: () => {} })
  await expect(saveDirty(dirtySources())).rejects.toThrow('bad')
  expect(order).toEqual(['a'])
  expect(later).not.toHaveBeenCalled()
})

it('discards every registered editor', () => {
  const discard = vi.fn()
  setDirtySource('a', { label: 'A', inPage: false, save: async () => {}, discard })
  setDirtySource('b', { label: 'B', inPage: true, save: async () => {}, discard })
  discardDirty(dirtySources())
  expect(discard).toHaveBeenCalledTimes(2)
})
