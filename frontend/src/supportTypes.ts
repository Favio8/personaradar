export interface SupportMeta {
  enabled: boolean
  release: string
  max_file_mb: number
  max_ticket_mb: number
  max_files: number
  extensions: string[]
  statuses: Record<string, string>
  types: Record<string, string>
  modules: Record<string, string>
}

export interface SupportFile {
  id: string
  entry_id?: string | null
  name: string
  mime: string
  size_bytes: number
  sha256: string
  has_preview: boolean
}

export interface SupportEntry {
  id: string
  kind: string
  visibility: 'public' | 'internal'
  actor_name: string
  actor_kind: string
  body: string
  data: Record<string, unknown>
  created_at: string
}

export interface SupportTicket {
  id: string
  ticket_no: string
  title: string
  issue_type: string
  module: string
  visibility: 'public' | 'private'
  status: string
  priority: string
  revision: number
  reporter_name: string
  handler_name?: string | null
  created_at: string
  updated_at: string
  reply_count: number
  entry_count: number
  notification_statuses?: Record<string, number>
  permissions: {
    edit: boolean
    reply: boolean
    internal: boolean
    claim: boolean
    worklog: boolean
    visibility: boolean
    publish: boolean
    assign: boolean
    export: boolean
    transitions: string[]
  }
  description: string
  reproduction: string
  expected_result: string
  actual_result: string
  context: SupportContext & { backend_release?: string }
  resolution: {
    public_summary?: string
    verification_steps?: string
    release_status?: string
  }
  entries: SupportEntry[]
  attachments: SupportFile[]
  close_reason?: string | null
  duplicate?: { ticket_no: string; title: string }
}

export interface SupportContext {
  page_path: string
  browser?: string
  viewport_width?: number
  viewport_height?: number
  frontend_release?: string
  occurred_at?: string | null
  resource_refs?: { kind: string; id: string; label?: string }[]
}

export interface SupportToken {
  id: string
  name: string
  permission: 'read' | 'work'
  access_scope: 'selected' | 'all'
  ticket_ids: string[]
  expires_at: string
  revoked_at?: string | null
  last_used_at?: string | null
  created_at: string
  token?: string
}

export interface SupportDelivery {
  id: string
  entry_id?: string | null
  recipient_role: string
  status: string
  recipient_open_id?: string | null
  message_id?: string | null
  error_code?: string | null
  error_message?: string | null
  automatic_attempts: number
  next_attempt_at?: string | null
  created_at: string
  sent_at?: string | null
  attempts: {
    status: string
    recipient_open_id: string
    started_at: string
    message_id?: string
  }[]
}

export const supportStatusLabels: Record<string, string> = {
  pending: '待处理',
  processing: '处理中',
  needs_info: '待补充',
  pending_verification: '待验收',
  resolved: '已解决',
  closed: '已关闭',
}

export const supportStatusColors: Record<string, string> = {
  pending: 'default',
  processing: 'processing',
  needs_info: 'orange',
  pending_verification: 'gold',
  resolved: 'success',
  closed: 'default',
}

export const supportDeliveryLabels: Record<string, string> = {
  pending: '通知排队',
  sending: '发送中',
  sent: '已通知',
  retry_wait: '等待补派',
  failed: '通知失败',
  unknown: '结果待核对',
  blocked: '通知暂停或待配置',
  skipped: '接收人不可用',
}

export function supportRequestKey(): string {
  const bytes = new Uint8Array(16)
  globalThis.crypto.getRandomValues(bytes)
  return Array.from(bytes, (value) => value.toString(16).padStart(2, '0')).join(
    '',
  )
}

export function supportCreateLink(pathname: string, search: string): string {
  const query = new URLSearchParams({ new: '1', from: pathname })
  const current = new URLSearchParams(search)
  const direction = /^\/portal\/lab-directions\/(\d+)$/.exec(pathname)
  const paper = current.get('paper_id')
  const report = current.get('report')
  if (direction) {
    query.set('ref_kind', 'direction')
    query.set('ref_id', direction[1])
  } else if (
    pathname.startsWith('/portal/papers') &&
    paper &&
    /^\d+$/.test(paper)
  ) {
    query.set('ref_kind', 'paper')
    query.set('ref_id', paper)
  } else if (pathname.startsWith('/portal/topics') && report) {
    query.set('ref_kind', 'topic')
    query.set('ref_id', report)
  }
  return `/portal/support?${query}`
}

export function supportModule(path: string): string {
  if (path.includes('paper')) return 'papers'
  if (path.includes('topics')) return 'topics'
  if (path.includes('lab-directions')) return 'materials'
  if (path.includes('profile') || path.includes('research-directions'))
    return 'directions'
  if (path.includes('news') || path.includes('hot')) return 'news'
  if (path.includes('login') || path.includes('account')) return 'account'
  return 'other'
}
