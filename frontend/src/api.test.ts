import { QueryClient } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { api, formatApiDetail, isSessionLoginPath, queryString, uploadFile } from './api'
import { clearSessionCache } from './sessionCache'

describe('queryString', () => {
  it('omits empty values and preserves supported filters', () => {
    expect(queryString({ page: 2, search: '', enabled: false, status: undefined })).toBe(
      '?page=2&enabled=false',
    )
  })
})

describe('formatApiDetail', () => {
  it('turns FastAPI validation arrays into readable text', () => {
    const message = formatApiDetail(
      [
        {
          type: 'string_too_short',
          loc: ['body', 'password'],
          msg: 'String should have at least 8 characters',
          input: '123',
        },
      ],
      '请求失败 (422)',
    )
    expect(message).toBe('密码至少 8 个字符')
    expect(message).not.toContain('[object Object]')
  })

  it('keeps string details unchanged', () => {
    expect(formatApiDetail('学号或密码错误', 'fallback')).toBe('学号或密码错误')
  })
})

describe('api error handling', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('does not show [object Object] for FastAPI 422 bodies', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        status: 422,
        ok: false,
        json: async () => ({
          detail: [
            {
              type: 'string_too_short',
              loc: ['body', 'password'],
              msg: 'String should have at least 8 characters',
            },
          ],
        }),
      }),
    )
    await expect(api('/api/member/auth/login', { method: 'POST', body: '{}' })).rejects.toMatchObject({
      name: 'ApiError',
      status: 422,
      message: '密码至少 8 个字符',
    })
  })

  it('ignores a late 401 from the previous login without swallowing current errors', async () => {
    const dispatchEvent = vi.fn()
    vi.stubGlobal('window', { dispatchEvent })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ status: 401, ok: false, json: async () => ({}) }))
    const stale = api('/api/member/profile')
    await clearSessionCache(new QueryClient())
    await expect(stale).rejects.toMatchObject({ status: 401 })
    expect(dispatchEvent).not.toHaveBeenCalled()
    await expect(api('/api/member/profile')).rejects.toMatchObject({ status: 401 })
    expect(dispatchEvent).toHaveBeenCalledTimes(1)
  })

  it('does not treat a failed login 401 as a session expiry', async () => {
    const dispatchEvent = vi.fn()
    vi.stubGlobal('window', { dispatchEvent })
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        status: 401,
        ok: false,
        json: async () => ({ detail: '学号或密码错误' }),
      }),
    )
    await expect(
      api('/api/member/auth/login', { method: 'POST', body: '{}' }),
    ).rejects.toMatchObject({ message: '学号或密码错误' })
    expect(dispatchEvent).not.toHaveBeenCalled()
  })

  it('recognizes login paths and suppresses duplicate 401 expiry events while already on login', async () => {
    expect(isSessionLoginPath('/login')).toBe(true)
    expect(isSessionLoginPath('/portal/login')).toBe(true)
    expect(isSessionLoginPath('/dashboard')).toBe(false)
    expect(isSessionLoginPath('/portal/papers')).toBe(false)

    const dispatchEvent = vi.fn()
    vi.stubGlobal('window', { dispatchEvent, location: { pathname: '/portal/papers' } })
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        status: 401,
        ok: false,
        json: async () => ({ detail: '未登录' }),
      }),
    )
    await expect(api('/api/member/recommendations')).rejects.toMatchObject({ status: 401 })
    expect(dispatchEvent).toHaveBeenCalledTimes(1)
    expect((dispatchEvent.mock.calls[0][0] as Event).type).toBe('member-session-expired')

    dispatchEvent.mockClear()
    vi.stubGlobal('window', { dispatchEvent, location: { pathname: '/portal/login' } })
    await expect(api('/api/member/recommendations')).rejects.toMatchObject({ status: 401 })
    expect(dispatchEvent).not.toHaveBeenCalled()
  })

  it('survives malformed percent-encoding in CSRF cookies', async () => {
    vi.stubGlobal('document', { cookie: 'rr_member_csrf=%E0%A4%A' })
    const fetchMock = vi.fn().mockResolvedValue({
      status: 200,
      ok: true,
      json: async () => ({ ok: true }),
    })
    vi.stubGlobal('fetch', fetchMock)
    await expect(api('/api/member/feedback', { method: 'POST', body: '{}' })).resolves.toEqual({ ok: true })
    const headers = fetchMock.mock.calls[0][1].headers as Headers
    expect(headers.get('X-CSRF-Token')).toBe('%E0%A4%A')
  })

  it('rejects immediately when uploadFile receives an already-aborted signal and cleans up listener on load', async () => {
    const controller = new AbortController()
    controller.abort()
    const file = new File(['abc'], 'demo.pdf', { type: 'application/pdf' })
    await expect(uploadFile('/api/member/upload', file, undefined, 'application/pdf', controller.signal)).rejects.toMatchObject({
      status: 0,
      message: '上传已取消',
    })

    const liveController = new AbortController()
    const removeSpy = vi.spyOn(liveController.signal, 'removeEventListener')
    class MockXHR {
      withCredentials = false
      status = 200
      responseText = '{"ok":true}'
      upload: { onprogress?: (e: ProgressEvent) => void } = {}
      onload?: () => void
      onerror?: () => void
      onabort?: () => void
      open() {}
      setRequestHeader() {}
      abort() {}
      send() {
        this.onload?.()
      }
    }
    vi.stubGlobal('XMLHttpRequest', MockXHR)
    await expect(uploadFile('/api/member/upload', file, undefined, 'application/pdf', liveController.signal)).resolves.toEqual({ ok: true })
    expect(removeSpy).toHaveBeenCalledWith('abort', expect.any(Function))
  })
})
