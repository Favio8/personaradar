import { describe, expect, it } from 'vitest'

import {
  buildHotPreviewSignature,
  HotPreviewTracker,
  isAbortError,
  resolveHotPreviewTargets,
} from './hotDeliveryGuard'

describe('resolveHotPreviewTargets', () => {
  it('returns empty targets in member mode when no bound user target exists', () => {
    expect(resolveHotPreviewTargets(true, [], [])).toEqual([])
    expect(resolveHotPreviewTargets(true, [], undefined)).toEqual([])
    expect(resolveHotPreviewTargets(true, [], [{ id: '   ' }])).toEqual([])
  })

  it('resolves the bound user in member mode and parses deduplicated targets in admin mode', () => {
    expect(resolveHotPreviewTargets(true, ['chat:ignored'], [{ id: 'u_1' }])).toEqual([
      { target_type: 'user', target_id: 'u_1' },
    ])
    expect(
      resolveHotPreviewTargets(false, ['chat:c_1', 'user:u_2', 'chat:c_1', 'chat:', 'bad', 'other:x']),
    ).toEqual([
      { target_type: 'chat', target_id: 'c_1' },
      { target_type: 'user', target_id: 'u_2' },
    ])
  })
})

describe('HotPreviewTracker', () => {
  it('aborts an earlier target preview and rejects its late response when targets switch', () => {
    const tracker = new HotPreviewTracker()
    const sigChatA = buildHotPreviewSignature('snap-1', ['ev-1'], [{ target_type: 'chat', target_id: 'c_a' }])
    const sigChatB = buildHotPreviewSignature('snap-1', ['ev-1'], [{ target_type: 'chat', target_id: 'c_b' }])

    const reqA = tracker.begin(sigChatA)
    expect(reqA.signal.aborted).toBe(false)

    // Admin switches destination to Chat B and starts a new preview before Chat A returns.
    const reqB = tracker.begin(sigChatB)
    expect(reqA.signal.aborted).toBe(true)
    expect(reqB.signal.aborted).toBe(false)

    // Chat B returns first and is accepted.
    expect(tracker.isCurrent(reqB.generation, sigChatB)).toBe(true)
    // Late response from Chat A must be rejected so it cannot overwrite Chat B's preview_token.
    expect(tracker.isCurrent(reqA.generation, sigChatA)).toBe(false)
    expect(tracker.isCurrent(reqA.generation, sigChatB)).toBe(false)
  })

  it('aborts and invalidates in-flight preview when modal closes or selection changes', () => {
    const tracker = new HotPreviewTracker()
    const sig = buildHotPreviewSignature('snap-1', ['ev-1', 'ev-2'], [{ target_type: 'chat', target_id: 'c_a' }])
    const req = tracker.begin(sig)

    tracker.invalidate()
    expect(req.signal.aborted).toBe(true)
    expect(tracker.isCurrent(req.generation, sig)).toBe(false)
  })

  it('rejects a preview response when the current signature no longer matches', () => {
    const tracker = new HotPreviewTracker()
    const sigA = buildHotPreviewSignature('snap-1', ['ev-1'], [{ target_type: 'chat', target_id: 'c_a' }])
    const sigB = buildHotPreviewSignature('snap-2', ['ev-1'], [{ target_type: 'chat', target_id: 'c_a' }])
    const req = tracker.begin(sigA)

    expect(tracker.isCurrent(req.generation, sigB)).toBe(false)
  })
})

describe('isAbortError', () => {
  it('identifies abort errors without swallowing ordinary request errors', () => {
    expect(isAbortError(new DOMException('The operation was aborted.', 'AbortError'))).toBe(true)
    expect(isAbortError({ name: 'AbortError' })).toBe(true)
    expect(isAbortError(new Error('网络错误'))).toBe(false)
    expect(isAbortError(null)).toBe(false)
  })
})
