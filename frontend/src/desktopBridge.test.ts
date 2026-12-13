import { afterEach, expect, it, vi } from 'vitest'
import { canOpenWorkspaceLogs, isTauriDesktop, openWorkspaceLogs, probeLocalServices, readRuntimeStatus, resolveApiUrl, restartWorkspace } from './desktopBridge'

afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs() })

it('preserves relative web requests and skips IPC', async () => {
  vi.stubGlobal('window', { location: new URL('http://localhost:3000') })
  expect(isTauriDesktop()).toBe(false)
  expect(resolveApiUrl('/api/config')).toBe('/api/config')
  expect(await probeLocalServices()).toBeNull()
})

it.each(['https://tauri.localhost', 'http://tauri.localhost', 'tauri://localhost'])(
  'recognizes desktop origin %s', (url) => {
    vi.stubGlobal('window', { location: new URL(url) })
    expect(isTauriDesktop()).toBe(true)
  },
)

it('resolves desktop targets and invokes the host probe', async () => {
  const status = { backend: { ok: true, detail: '在线' } }
  const invoke = vi.fn().mockResolvedValue(status)
  const getItem = vi.fn().mockReturnValue(null)
  vi.stubEnv('VITE_API_BASE_URL', '')
  vi.stubGlobal('window', { __TAURI_INTERNALS__: { invoke }, localStorage: { getItem } })
  expect(resolveApiUrl('/api/config')).toBe('http://127.0.0.1:8000/api/config')
  expect(resolveApiUrl('https://example.com/p')).toBe('https://example.com/p')
  vi.stubEnv('VITE_API_BASE_URL', 'http://localhost:8001')
  expect(resolveApiUrl('/health')).toBe('http://localhost:8001/health')
  getItem.mockReturnValue('http://localhost:9000/')
  expect(resolveApiUrl('/health')).toBe('http://localhost:9000/health')
  expect(await probeLocalServices()).toEqual(status)
  expect(invoke).toHaveBeenCalledWith('probe_local_services', { backendUrl: 'http://localhost:9000/' })
})

it('opens workspace logs only through desktop IPC', async () => {
  vi.stubGlobal('window', { location: new URL('http://localhost:3000') })
  expect(canOpenWorkspaceLogs()).toBe(false)
  await expect(openWorkspaceLogs()).rejects.toThrow()
  const invoke = vi.fn().mockResolvedValue(undefined)
  vi.stubGlobal('window', { __TAURI_INTERNALS__: { invoke }, location: new URL('https://tauri.localhost') })
  expect(canOpenWorkspaceLogs()).toBe(true)
  await openWorkspaceLogs()
  expect(invoke).toHaveBeenCalledWith('open_workspace_logs')
})

it('normalizes Rust string and empty errors into Error instances across all desktop commands', async () => {
  const invoke = vi.fn()
    .mockRejectedValueOnce('runtime failed')
    .mockRejectedValueOnce('')
    .mockRejectedValueOnce('probe timeout')
    .mockRejectedValueOnce('restart failed')
  vi.stubGlobal('window', {
    __TAURI_INTERNALS__: { invoke },
    location: new URL('https://tauri.localhost'),
    localStorage: { getItem: () => null },
  })
  await expect(readRuntimeStatus()).rejects.toMatchObject({ message: 'runtime failed' })
  await expect(openWorkspaceLogs()).rejects.toSatisfy(
    (err: unknown) => err instanceof Error && err.message.trim().length > 0,
  )
  await expect(probeLocalServices()).rejects.toMatchObject({ message: 'probe timeout' })
  await expect(restartWorkspace()).rejects.toMatchObject({ message: 'restart failed' })
  expect(invoke).toHaveBeenNthCalledWith(1, 'desktop_runtime')
  expect(invoke).toHaveBeenNthCalledWith(2, 'open_workspace_logs')
  expect(invoke).toHaveBeenNthCalledWith(3, 'probe_local_services', { backendUrl: 'http://127.0.0.1:8000/' })
  expect(invoke).toHaveBeenNthCalledWith(4, 'restart_workspace')
})