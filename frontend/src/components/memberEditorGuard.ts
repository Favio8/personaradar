import type { MemberAccount } from '../types'

export interface MemberSaveRequestSpec {
  path: string
  method: 'POST' | 'PATCH'
  successMessage: string
}

/**
 * Snapshot the member save target at submission time instead of reading mutable
 * React drawer state inside mutationFn/onSuccess closures.
 */
export function buildMemberSaveRequest(memberId: number | null): MemberSaveRequestSpec {
  if (memberId !== null) {
    return {
      path: `/api/admin/members/${memberId}`,
      method: 'PATCH',
      successMessage: '成员画像已更新',
    }
  }
  return {
    path: '/api/admin/members',
    method: 'POST',
    successMessage: '成员已创建',
  }
}

/**
 * Check whether an open create/edit drawer (`undefined` closed, `null` create,
 * `{ id }` edit) still matches the target submitted when the mutation started.
 */
export function isSameEditorTarget(
  current: { id: number } | null | undefined,
  submittedId: number | null,
): boolean {
  if (current === undefined) return false
  return (current?.id ?? null) === submittedId
}

/** Check whether a modal/drawer target still points to the same record id. */
export function isSameSelectedId(
  current: { id: number } | null | undefined,
  targetId: number,
): boolean {
  return current != null && current.id === targetId
}

/**
 * Explicit field values for editing a member account so optional `display_name`
 * never leaks from a previously opened account when the next account has `null`.
 */
export function buildAccountEditInitialValues(
  account: Pick<MemberAccount, 'username' | 'open_id' | 'display_name'>,
): { username: string; open_id: string; display_name: string } {
  return {
    username: account.username,
    open_id: account.open_id,
    display_name: account.display_name ?? '',
  }
}
