import { describe, expect, it } from 'vitest'

import {
  buildAccountEditInitialValues,
  buildMemberSaveRequest,
  isSameEditorTarget,
  isSameSelectedId,
} from './memberEditorGuard'

describe('buildMemberSaveRequest', () => {
  it('snapshots PATCH vs POST target from submitted memberId rather than mutable drawer state', () => {
    expect(buildMemberSaveRequest(42)).toEqual({
      path: '/api/admin/members/42',
      method: 'PATCH',
      successMessage: '成员画像已更新',
    })
    expect(buildMemberSaveRequest(null)).toEqual({
      path: '/api/admin/members',
      method: 'POST',
      successMessage: '成员已创建',
    })
  })
})

describe('isSameEditorTarget', () => {
  it('prevents a settled save for one member from closing another member or create drawer', () => {
    expect(isSameEditorTarget({ id: 1 }, 1)).toBe(true)
    expect(isSameEditorTarget({ id: 2 }, 1)).toBe(false)
    expect(isSameEditorTarget(null, 1)).toBe(false)
    expect(isSameEditorTarget(undefined, 1)).toBe(false)

    expect(isSameEditorTarget(null, null)).toBe(true)
    expect(isSameEditorTarget({ id: 1 }, null)).toBe(false)
    expect(isSameEditorTarget(undefined, null)).toBe(false)
  })
})

describe('isSameSelectedId', () => {
  it('matches only the exact active record id', () => {
    expect(isSameSelectedId({ id: 7 }, 7)).toBe(true)
    expect(isSameSelectedId({ id: 8 }, 7)).toBe(false)
    expect(isSameSelectedId(null, 7)).toBe(false)
    expect(isSameSelectedId(undefined, 7)).toBe(false)
  })
})

describe('buildAccountEditInitialValues', () => {
  it('normalizes null display_name to empty string so switching accounts never leaks prior display_name', () => {
    expect(
      buildAccountEditInitialValues({
        username: '20260002',
        open_id: 'ou_b',
        display_name: null,
      }),
    ).toEqual({
      username: '20260002',
      open_id: 'ou_b',
      display_name: '',
    })

    expect(
      buildAccountEditInitialValues({
        username: '20260001',
        open_id: 'ou_a',
        display_name: 'Alice',
      }),
    ).toEqual({
      username: '20260001',
      open_id: 'ou_a',
      display_name: 'Alice',
    })
  })
})
