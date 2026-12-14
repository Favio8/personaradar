import { QueryClient } from '@tanstack/react-query'
import { describe, expect, it } from 'vitest'

import { clearSessionCache } from './sessionCache'

describe('clearSessionCache', () => {
  it('evicts cached member and admin queries while preserving workspace-mode', async () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { staleTime: 20_000, retry: false } },
    })

    queryClient.setQueryData(['workspace-mode'], { single_user_mode: false })
    queryClient.setQueryData(['portal-me'], { username: 'alice', display_name: 'Alice' })
    queryClient.setQueryData(['portal-profile'], { profile: { keywords: ['diffusion'] } })
    queryClient.setQueryData(['portal-recommendations', 'page=1'], { items: [{ id: 1 }] })
    queryClient.setQueryData(['me'], { username: 'admin' })
    queryClient.setQueryData(['members', 1, '', undefined], { items: [{ id: 9 }] })

    await clearSessionCache(queryClient)

    expect(queryClient.getQueryData(['workspace-mode'])).toEqual({ single_user_mode: false })
    expect(queryClient.getQueryData(['portal-me'])).toBeUndefined()
    expect(queryClient.getQueryData(['portal-profile'])).toBeUndefined()
    expect(queryClient.getQueryData(['portal-recommendations', 'page=1'])).toBeUndefined()
    expect(queryClient.getQueryData(['me'])).toBeUndefined()
    expect(queryClient.getQueryData(['members', 1, '', undefined])).toBeUndefined()
  })

  it('cancels in-flight session fetches and prevents stale responses from repopulating cache', async () => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { staleTime: 20_000, retry: false } },
    })

    queryClient.setQueryData(['workspace-mode'], { single_user_mode: false })

    let observedSignal: AbortSignal | undefined
    let resolveStale!: (value: { keywords: string[] }) => void
    const pendingFetch = queryClient
      .fetchQuery({
        queryKey: ['portal-profile'],
        queryFn: ({ signal }) => {
          observedSignal = signal
          return new Promise<{ keywords: string[] }>((resolve) => {
            resolveStale = resolve
          })
        },
      })
      .catch(() => undefined)

    const clearing = clearSessionCache(queryClient)
    expect(observedSignal?.aborted).toBe(true)

    // Even if a non-abort-aware fetch resolves right after cancel starts, cache stays clean.
    resolveStale({ keywords: ['member-a-secret'] })
    await Promise.all([pendingFetch, clearing])

    expect(queryClient.getQueryData(['portal-profile'])).toBeUndefined()
    expect(queryClient.getQueryData(['workspace-mode'])).toEqual({ single_user_mode: false })
  })
})
