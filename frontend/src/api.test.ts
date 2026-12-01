import { afterEach, describe, expect, it, vi } from 'vitest'

import { api, formatApiDetail, queryString } from './api'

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
})
