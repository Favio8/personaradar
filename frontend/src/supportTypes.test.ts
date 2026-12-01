import { describe, expect, it } from 'vitest'
import {
  supportCreateLink,
  supportModule,
  supportRequestKey,
} from './supportTypes'

describe('feedback navigation and request identity', () => {
  it('creates independent identifiers using the HTTP-compatible random API', () => {
    const first = supportRequestKey()
    const second = supportRequestKey()
    expect(first).toMatch(/^[a-f0-9]{32}$/)
    expect(first).not.toBe(second)
  })

  it('only carries the current path and an approved paper reference', () => {
    const link = new URL(
      supportCreateLink('/portal/papers', '?paper_id=48681&token=secret'),
      'http://test.local',
    )
    expect(link.searchParams.get('from')).toBe('/portal/papers')
    expect(link.searchParams.get('ref_kind')).toBe('paper')
    expect(link.searchParams.get('ref_id')).toBe('48681')
    expect(link.toString()).not.toContain('secret')
  })

  it('associates a visible topic or lab direction through explicit identifiers', () => {
    expect(supportCreateLink('/portal/topics', '?report=report-id')).toContain(
      'ref_kind=topic',
    )
    expect(supportCreateLink('/portal/lab-directions/12', '')).toContain(
      'ref_id=12',
    )
    expect(supportModule('/portal/profile')).toBe('directions')
    expect(supportModule('/portal/lab-directions/12')).toBe('materials')
  })
})
