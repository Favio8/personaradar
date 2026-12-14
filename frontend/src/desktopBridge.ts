type ServiceProbe = { ok: boolean; detail: string }
export type LocalServicesStatus = {
  backend: ServiceProbe
  ollama: ServiceProbe & { models: string[] }
  zotero: ServiceProbe & { server_id: string | null }
}

declare global {
  interface Window {
    __TAURI_INTERNALS__?: { invoke<T>(command: string, args?: Record<string, unknown>): Promise<T> }
  }
}

export function isTauriDesktop(): boolean {
  if (typeof window === 'undefined') return false
  return '__TAURI_INTERNALS__' in window ||
    ['http://tauri.localhost', 'https://tauri.localhost', 'tauri://localhost'].includes(window.location?.origin) ||
    (window.location?.protocol === 'tauri:' && window.location.hostname === 'localhost')
}

export function resolveApiUrl(path: string): string {
  if (/^https?:\/\//i.test(path) || !isTauriDesktop()) return path
  const base = managedApiBase || window.localStorage.getItem('personaradar_api_base') ||
    import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000'
  return base.replace(/\/+$/, '') + '/' + path.replace(/^\/+/, '')
}

let managedApiBase = ''
export type DesktopService = 'worker' | 'interactive' | 'news' | 'model' | 'beat' | 'feishu'
export type ServiceStartup = 'starting' | 'ready' | 'failed'
export interface RuntimeStatus {
  phase: 'starting' | 'ready' | 'failed' | 'external'
  detail?: string
  base?: string
  logs?: string
  services?: Partial<Record<DesktopService, ServiceStartup>>
  background_status?: 'starting' | 'ready' | 'degraded'
}

export function serviceWaitText(runtime: RuntimeStatus | undefined, service: DesktopService): string | undefined {
  const status = runtime?.services?.[service]
  if (status === 'starting') return '后台服务正在启动'
  if (status === 'failed') return '后台服务暂不可用'
}

export async function readRuntimeStatus(): Promise<RuntimeStatus> {
  if (!window.__TAURI_INTERNALS__) return { phase: 'external' }
  const status = await invokeDesktop<RuntimeStatus>('desktop_runtime')
  if (status.phase === 'ready') managedApiBase = status.base ?? ''
  return status
}

export function isManagedWorkspace() { return !!managedApiBase }

export function canOpenWorkspaceLogs(): boolean {
  return isTauriDesktop() && typeof window !== 'undefined' && !!window.__TAURI_INTERNALS__
}

/** Opens the desktop workspace log folder; the shell owns the path, so none is passed from the UI. */
export async function openWorkspaceLogs(): Promise<void> {
  await invokeDesktop<void>('open_workspace_logs')
}

export async function probeLocalServices(): Promise<LocalServicesStatus | null> {
  if (!isTauriDesktop()) return null
  return invokeDesktop<LocalServicesStatus>('probe_local_services', { backendUrl: resolveApiUrl('') })
}

export function restartWorkspace(): Promise<void> {
  return invokeDesktop<void>('restart_workspace')
}

export interface DesktopUpdate {
  status: 'available' | 'current' | 'unpublished' | 'installer_missing'
  current_version: string
  latest_version: string | null
  tag: string | null
  notes: string | null
  sha256: string | null
  source?: string | null
}

export type DesktopUpdatePhase =
  | 'idle'
  | 'preparing'
  | 'downloading'
  | 'verifying'
  | 'ready'
  | 'installing'
  | 'error'
  | 'cancelled'

export interface DesktopUpdateProgress {
  phase: DesktopUpdatePhase
  tag: string | null
  version: string | null
  downloaded: number
  total: number | null
  percent: number | null
  speed_bps: number | null
  installer_path: string | null
  error: string | null
  source?: string | null
}

async function invokeDesktop<T>(operation: string, args?: Record<string, unknown>): Promise<T> {
  const bridge = window.__TAURI_INTERNALS__
  if (!bridge) throw new Error('桌面 IPC 未就绪')
  try {
    return await (args === undefined ? bridge.invoke<T>(operation) : bridge.invoke<T>(operation, args))
  } catch (error) {
    if (error instanceof Error) {
      throw error.message.trim() ? error : new Error('桌面命令执行失败')
    }
    const text = typeof error === 'string' ? error.trim() : String(error ?? '').trim()
    throw new Error(text || '桌面命令执行失败')
  }
}

export function checkDesktopUpdate() {
  return invokeDesktop<DesktopUpdate>('desktop_check_update')
}

export function getDesktopUpdateStatus() {
  return invokeDesktop<DesktopUpdateProgress>('desktop_update_status')
}

export function startDesktopUpdate(tag: string) {
  return invokeDesktop<DesktopUpdateProgress>('desktop_start_update', { tag })
}

export function cancelDesktopUpdate() {
  return invokeDesktop<DesktopUpdateProgress>('desktop_cancel_update')
}

export function installDesktopUpdate() {
  return invokeDesktop<void>('desktop_install_update')
}

export function revealDesktopUpdate() {
  return invokeDesktop<void>('desktop_reveal_update')
}

export function openReleasePage() {
  return invokeDesktop<void>('desktop_open_release_page')
}

export function openWebsitePage() {
  return invokeDesktop<void>('desktop_open_website')
}

export function desktopAutostart(enabled?: boolean) {
  return invokeDesktop<boolean>('desktop_autostart', { enabled: enabled ?? null })
}

export function deliveryPopup(action?: 'open' | 'close' | 'shown', leaseToken?: string) {
  return invokeDesktop<{ title: string; body: string; lease_token: string } | null>(
    'desktop_delivery_popup', { action: action ?? null, leaseToken: leaseToken ?? null },
  )
}

export function trayAction(action: 'open' | 'scan' | 'hide' | 'inbox' | 'quit') {
  return invokeDesktop<void>('desktop_tray_action', { action })
}
