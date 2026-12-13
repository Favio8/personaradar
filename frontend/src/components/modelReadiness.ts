import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'
import { isManagedWorkspace } from '../desktopBridge'
import { useWorkspaceRuntime } from './workspaceRuntime'

/** Shape of GET /api/member/workspace-settings/local-models (desktop-managed workspaces only). */
export interface LocalModelStatus {
  phase: 'idle' | 'downloading' | 'paused' | 'complete' | 'failed'
  available: boolean
  models: { name: string; installed: boolean }[]
  model?: string
  completed?: number
  total?: number
  detail?: string
  engine?: 'system' | 'bundled'
  /** null: the configured address is not the managed engine, so it must be checked via /model/test. */
  configured_text_ready?: boolean | null
  configured_vision_ready?: boolean | null
  error_code?: string | null
  model_index?: number
  model_count?: number
}

export interface WorkspaceModelSettings {
  llm_provider: string
  ollama_base_url: string
  minicpm_text_model?: string
  minicpm_vision_model?: string
  openai_base_url?: string
  openai_model?: string
}

export type ReadinessState =
  | 'not_managed' | 'checking' | 'ready' | 'needs_download' | 'downloading'
  | 'paused' | 'failed' | 'engine_offline' | 'custom_failed'

export interface ModelReadiness {
  state: ReadinessState
  canRunModel: boolean
  title: string
  detail?: string
  percent?: number
  progressLabel?: string
  visionNote?: string
  usesCustomService: boolean
}

export interface CustomCheck { pending: boolean; ok?: boolean; detail?: string }

export const LOCAL_MODELS_PATH = '/api/member/workspace-settings/local-models'
export const LOCAL_MODELS_KEY = ['local-model-installation'] as const
export const MODEL_TEST_KEY = ['configured-model-status'] as const

export function modelTestQueryKey(settings?: WorkspaceModelSettings) {
  return [
    ...MODEL_TEST_KEY,
    'text',
    settings?.llm_provider,
    settings?.ollama_base_url,
    settings?.minicpm_text_model,
    settings?.openai_base_url,
    settings?.openai_model,
  ] as const
}

export function failureText(code: string | null | undefined, engine: LocalModelStatus['engine'], detail?: string): string {
  switch (code) {
    case 'disk': return '磁盘空间不足。清理出空间后点击“重试下载”，已下载的部分会继续使用。'
    case 'version': return engine === 'bundled'
      ? '内置模型引擎版本无法加载该模型，请更新 PersonaRadar 后重试。'
      : '系统 Ollama 版本过旧。请升级 Ollama，或退出系统 Ollama 后重启工作台以改用内置引擎。'
    case 'tag': return '模型仓库中没有找到该官方版本。请核对模型标签，或在设置中改用其他模型。'
    case 'network': return '无法连接模型仓库。检查网络后点击“重试下载”，已下载的分层会复用。'
    default: return detail || '模型下载未完成，可以重试。'
  }
}

export function needsCustomCheck(status: LocalModelStatus | undefined, settings: WorkspaceModelSettings | undefined): boolean {
  if (settings?.llm_provider === 'openai') return true
  return status?.configured_text_ready === null
}

function legacyTextReady(status: LocalModelStatus, settings?: WorkspaceModelSettings): boolean | undefined {
  if (settings && settings.llm_provider !== 'ollama') return undefined
  return status.available && status.models.length > 0 && status.models.every(model => model.installed)
}

/** Pure readiness rules shared by onboarding, scan controls and AI drafting buttons. */
export function deriveModelReadiness({ managed, status, statusError, settings, custom }: {
  managed: boolean
  status?: LocalModelStatus
  statusError?: unknown
  settings?: WorkspaceModelSettings
  custom?: CustomCheck
}): ModelReadiness {
  if (!managed) return { state: 'not_managed', canRunModel: true, title: '', usesCustomService: false }
  const customService = settings?.llm_provider === 'openai'
    || status?.configured_text_ready === null
    || (!status && Boolean(statusError) && settings?.llm_provider === 'openai')
  if (customService) {
    if (!custom || custom.pending) {
      return { state: 'checking', canRunModel: false, title: '正在检测已配置的模型服务', usesCustomService: true }
    }
    if (custom.ok) {
      return { state: 'ready', canRunModel: true, title: '模型服务已连接', detail: custom.detail, usesCustomService: true }
    }
    return {
      state: 'custom_failed', canRunModel: false, title: '已配置的模型服务暂时无法连接',
      detail: custom.detail || '请在设置中检查服务地址、模型名称与密钥。', usesCustomService: true,
    }
  }
  if (!status) {
    if (statusError) {
      return {
        state: 'engine_offline', canRunModel: false, title: '本地模型服务尚未连接',
        detail: statusError instanceof Error ? statusError.message : undefined, usesCustomService: false,
      }
    }
    return { state: 'checking', canRunModel: false, title: '正在检测本地模型', usesCustomService: false }
  }
  const textReady = status.configured_text_ready ?? legacyTextReady(status, settings)
  const visionNote = status.configured_vision_ready === false
    ? '视觉模型尚未就绪，PDF 图表核查暂不可用，文本整理与扫描不受影响。' : undefined
  if (status.phase === 'downloading') {
    const percent = status.total ? Math.min(100, Math.floor(100 * (status.completed ?? 0) / status.total)) : undefined
    const count = status.model_count ?? status.models.length
    const progressLabel = [status.model_index && count ? `第 ${status.model_index}/${count} 个模型` : '', status.model ?? '']
      .filter(Boolean).join(' · ')
    return { state: 'downloading', canRunModel: !!textReady, title: '正在下载本地模型', percent, progressLabel, usesCustomService: false }
  }
  if (status.phase === 'paused') {
    return { state: 'paused', canRunModel: !!textReady, title: '模型下载已暂停', detail: '继续下载会复用已完成的部分。', usesCustomService: false }
  }
  if (status.phase === 'failed') {
    return {
      state: 'failed', canRunModel: !!textReady, title: '模型下载失败',
      detail: failureText(status.error_code, status.engine, status.detail), usesCustomService: false,
    }
  }
  if (textReady) return { state: 'ready', canRunModel: true, title: '本地模型已就绪', visionNote, usesCustomService: false }
  if (!status.available) {
    return {
      state: 'engine_offline', canRunModel: false,
      title: status.engine === 'bundled' ? '内置模型引擎尚未启动' : '未检测到本机 Ollama 服务',
      detail: status.engine === 'bundled'
        ? '可以重新检测，或打开启动日志查看原因。'
        : '请启动 Ollama 后重新检测，也可以在设置中改用其他兼容服务。',
      usesCustomService: false,
    }
  }
  return {
    state: 'needs_download', canRunModel: false, title: '下载本地模型后即可使用 AI 整理与扫描',
    detail: '文本模型用于科研画像与选读，视觉模型核查 PDF 图表。两项约 3.4 GB，可随时暂停后继续。',
    usesCustomService: false,
  }
}

export function useModelReadiness() {
  const client = useQueryClient()
  const managed = isManagedWorkspace()
  const modelStarting = useWorkspaceRuntime()?.services?.model === 'starting'
  const status = useQuery({
    queryKey: LOCAL_MODELS_KEY, enabled: managed && !modelStarting, retry: false,
    queryFn: () => api<LocalModelStatus>(LOCAL_MODELS_PATH),
    refetchInterval: query => query.state.data?.phase === 'downloading' ? 1200 : 20_000,
  })
  const settings = useQuery({
    queryKey: ['workspace-settings'], enabled: managed, retry: false,
    queryFn: () => api<WorkspaceModelSettings>('/api/member/workspace-settings'),
  })
  const checkCustom = managed && (needsCustomCheck(status.data, settings.data)
    || (!status.data && status.isError && settings.data?.llm_provider === 'openai'))
  const custom = useQuery({
    queryKey: modelTestQueryKey(settings.data),
    enabled: checkCustom, retry: false, staleTime: 60_000,
    queryFn: () => api<{ detail: string }>('/api/member/workspace-settings/model/test?text_only=true', { method: 'POST' }),
  })
  const change = useMutation({
    mutationFn: (action: 'pause' | 'download') => api(LOCAL_MODELS_PATH + '/' + action, { method: 'POST' }),
    onSettled: () => client.invalidateQueries({ queryKey: LOCAL_MODELS_KEY }),
  })
  const readiness = deriveModelReadiness({
    managed, status: status.data, statusError: status.error, settings: settings.data,
    custom: checkCustom ? { pending: custom.isPending, ok: custom.isSuccess, detail: custom.data?.detail ?? custom.error?.message } : undefined,
  })
  const recheck = () => Promise.all([
    status.refetch(), settings.refetch(), ...(checkCustom ? [custom.refetch()] : []),
  ])
  return { readiness, status, settings, custom, change, recheck, checking: status.isFetching || custom.isFetching }
}
