import { resolveApiUrl } from './desktopBridge'

export class ApiError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

function getCookie(name: string): string {
  if (typeof document === 'undefined') return ''
  const item = document.cookie
    .split('; ')
    .find((entry) => entry.startsWith(`${name}=`))
  return item ? decodeURIComponent(item.split('=').slice(1).join('=')) : ''
}

function fieldLabel(loc: unknown): string {
  if (!Array.isArray(loc)) return ''
  const field = loc.filter((part) => part !== 'body' && part !== 'query' && part !== 'path').join('.')
  if (field === 'password' || field.endsWith('.password')) return '密码'
  if (field === 'username' || field.endsWith('.username')) return '学号'
  if (field === 'current_password') return '当前密码'
  if (field === 'new_password') return '新密码'
  return field
}

function translateValidationMsg(msg: string, label: string): string {
  if (msg.includes('at least 8 characters')) {
    return label ? `${label}至少 8 个字符` : '至少 8 个字符'
  }
  if (msg.includes('at least 1 character') || msg.includes('Field required')) {
    return label ? `请输入${label}` : '请填写必填项'
  }
  return label && msg ? `${label}: ${msg}` : msg
}

function formatValidationItem(item: unknown): string {
  if (typeof item === 'string' && item.trim()) return item
  if (!item || typeof item !== 'object') return ''
  const record = item as { loc?: unknown; msg?: unknown; message?: unknown }
  const raw = typeof record.msg === 'string' ? record.msg : typeof record.message === 'string' ? record.message : ''
  if (!raw) return ''
  return translateValidationMsg(raw, fieldLabel(record.loc))
}

export function formatApiDetail(detail: unknown, fallback: string): string {
  if (typeof detail === 'string' && detail.trim()) return detail
  if (Array.isArray(detail)) {
    const parts = detail.map(formatValidationItem).filter(Boolean)
    if (parts.length) return [...new Set(parts)].join('；')
  }
  if (detail && typeof detail === 'object') {
    const record = detail as Record<string, unknown>
    if (typeof record.msg === 'string' && record.msg.trim()) return record.msg
    if (typeof record.message === 'string' && record.message.trim()) return record.message
    if ('detail' in record) return formatApiDetail(record.detail, fallback)
  }
  return fallback
}

function isLoginRequest(path: string): boolean {
  return /\/auth\/login\/?$/.test(path)
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  // Member portal requests use their own CSRF cookie and session-expired event
  // so the two auth realms never interfere with each other.
  const isMemberScope = path.startsWith('/api/member')
  const csrf = getCookie(isMemberScope ? 'rr_member_csrf' : 'rr_csrf')
  if (csrf && !['GET', 'HEAD'].includes((init.method ?? 'GET').toUpperCase())) {
    headers.set('X-CSRF-Token', csrf)
  }
  const response = await fetch(resolveApiUrl(path), {
    ...init,
    headers,
    credentials: 'include',
  })
  if (response.status === 401 && !isLoginRequest(path) && typeof window !== 'undefined') {
    window.dispatchEvent(new Event(isMemberScope ? 'member-session-expired' : 'admin-session-expired'))
  }
  if (!response.ok) {
    const fallback = `请求失败 (${response.status})`
    let detail = fallback
    try {
      const payload = (await response.json()) as { detail?: unknown }
      detail = formatApiDetail(payload.detail, fallback)
    } catch {
      // Keep the status-based fallback for non-JSON responses.
    }
    throw new ApiError(response.status, detail)
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

export function queryString(params: Record<string, string | number | boolean | undefined>): string {
  const search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== '') search.set(key, String(value))
  })
  const encoded = search.toString()
  return encoded ? `?${encoded}` : ''
}

export function uploadPdf<T>(
  path: string,
  file: File,
  onProgress?: (percent: number) => void,
): Promise<T> {
  return uploadFile<T>(path, file, onProgress, 'application/pdf')
}

export function uploadFile<T>(
  path: string,
  file: File,
  onProgress?: (percent: number) => void,
  contentType = file.type || 'application/octet-stream',
  signal?: AbortSignal,
): Promise<T> {
  const isMemberScope = path.startsWith('/api/member')
  const csrf = getCookie(isMemberScope ? 'rr_member_csrf' : 'rr_csrf')
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('POST', resolveApiUrl(path))
    xhr.withCredentials = true
    xhr.setRequestHeader('Content-Type', contentType)
    xhr.setRequestHeader('X-Filename', encodeURIComponent(file.name))
    xhr.setRequestHeader('X-Filename-Encoding', 'utf-8')
    if (csrf) xhr.setRequestHeader('X-CSRF-Token', csrf)
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && onProgress) {
        onProgress(Math.max(1, Math.round((event.loaded / event.total) * 100)))
      }
    }
    xhr.onload = () => {
      let payload: unknown
      try {
        payload = JSON.parse(xhr.responseText)
      } catch {
        payload = undefined
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(payload as T)
        return
      }
      if (xhr.status === 401 && typeof window !== 'undefined') {
        window.dispatchEvent(new Event(isMemberScope ? 'member-session-expired' : 'admin-session-expired'))
      }
      const detail = formatApiDetail(
        (payload as { detail?: unknown } | undefined)?.detail,
        `请求失败 (${xhr.status})`,
      )
      reject(new ApiError(xhr.status, detail))
    }
    xhr.onerror = () => reject(new ApiError(0, '网络错误，请稍后重试'))
    xhr.onabort = () => reject(new ApiError(0, '上传已取消'))
    signal?.addEventListener('abort', () => xhr.abort(), { once: true })
    xhr.send(file)
  })
}
