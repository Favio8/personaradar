import { useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Collapse,
  Descriptions,
  Form,
  Input,
  Modal,
  QRCode,
  Segmented,
  Select,
  Space,
  Spin,
  Tag,
  Typography,
} from 'antd'
import type { QRCodeProps } from 'antd'
import {
  CheckCircleOutlined,
  DisconnectOutlined,
  LinkOutlined,
  QrcodeOutlined,
  ReloadOutlined,
  RightOutlined,
  SendOutlined,
} from '@ant-design/icons'
import { api } from '../api'
import { deliveryKey } from './deliveryHelpers'
import { safeHttpUrl } from './safeUrl'

export type FeishuNotificationMode = 'off' | 'webhook' | 'app'
export type FeishuDomain = 'feishu' | 'lark'
export type FeishuAuthSource = 'none' | 'qr' | 'manual_app' | 'webhook'

export interface FeishuMeta {
  auth_source: FeishuAuthSource
  bot_name: string
  connected_at: string | null
  last_test_at: string | null
  last_test_ok: boolean | null
  last_test_detail: string
  last_delivery_at: string | null
  last_delivery_kind: string
  last_delivery_status: string
  last_delivery_error_code: string
  last_delivery_message_id: string
}

export interface FeishuConnectionSettings {
  feishu_notification_mode?: FeishuNotificationMode
  feishu_domain?: FeishuDomain
  feishu_app_id?: string
  feishu_app_secret_set?: boolean
  feishu_recipient_open_id?: string
  feishu_webhook_url?: string
  feishu_webhook_signing_secret_set?: boolean
  feishu_worker_online?: boolean
  feishu_meta?: FeishuMeta
}

type FeishuQrStatus =
  | 'pending'
  | 'slow_down'
  | 'succeeded'
  | 'denied'
  | 'expired'
  | 'cancelled'
  | 'failed'

interface FeishuQrStartResponse {
  session_id: string
  qr_url: string
  user_code: string
  expires_in: number
  expires_at: string
  interval: number
  brand: FeishuDomain
}

interface FeishuQrPollResponse {
  session_id: string
  status: FeishuQrStatus
  interval: number
  brand: FeishuDomain
  brand_switched: boolean
  detail: string
  welcome_sent?: boolean | null
  welcome_detail?: string
  settings?: FeishuConnectionSettings
}

interface FeishuSavePayload {
  mode: FeishuNotificationMode
  domain?: FeishuDomain
  app_id?: string
  app_secret?: string
  recipient_open_id?: string
  webhook_url?: string
  webhook_signing_secret?: string
  clear_webhook_signing_secret?: boolean
  disconnect?: boolean
}

interface FeishuTestResponse {
  ok: boolean
  detail: string
  message_id?: string
  bot_name?: string
  mode: 'app' | 'webhook'
}

interface ManualFields {
  domain?: FeishuDomain
  app_id?: string
  app_secret?: string
  recipient_open_id?: string
  webhook_url?: string
  webhook_signing_secret?: string
}

type QrPhase =
  | 'idle'
  | 'starting'
  | 'polling'
  | 'succeeded'
  | 'denied'
  | 'expired'
  | 'failed'
  | 'untrusted_url'

const FEISHU_ENDPOINT = '/api/member/workspace-settings/feishu'
const ALLOWED_FEISHU_QR_HOSTS = new Set(['open.feishu.cn', 'open.larksuite.com'])
const REQUIRED_RULE = [{ required: true, whitespace: true, message: '请填写此项' }]

function isSafeFeishuLauncherUrl(raw?: string | null): string | undefined {
  const safe = safeHttpUrl(raw)
  if (!safe) return undefined
  try {
    const parsed = new URL(safe)
    if (parsed.protocol !== 'https:') return undefined
    if (parsed.username || parsed.password) return undefined
    if (!ALLOWED_FEISHU_QR_HOSTS.has(parsed.hostname.toLowerCase())) return undefined
    return parsed.toString()
  } catch {
    return undefined
  }
}

function isAbortError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  return 'name' in error && (error as { name?: unknown }).name === 'AbortError'
}

function maskOpenId(value?: string): string {
  const trimmed = (value ?? '').trim()
  if (!trimmed) return '未设置'
  if (trimmed.length <= 10) {
    return `${trimmed.slice(0, 3)}…${trimmed.slice(-2)}`
  }
  return `${trimmed.slice(0, 7)}…${trimmed.slice(-4)}`
}

function maskWebhookUrl(raw?: string): string {
  const trimmed = (raw ?? '').trim()
  if (!trimmed) return '未设置'
  try {
    const parsed = new URL(trimmed)
    const segments = parsed.pathname.split('/').filter(Boolean)
    if (segments.length === 0) return parsed.host
    const last = segments[segments.length - 1]
    const maskedLast = last.length > 8 ? `${last.slice(0, 4)}…${last.slice(-4)}` : '••••'
    const prefix = segments.slice(0, -1).join('/')
    return `${parsed.host}/${prefix ? `${prefix}/` : ''}${maskedLast}`
  } catch {
    return trimmed.length > 12 ? `${trimmed.slice(0, 6)}…${trimmed.slice(-4)}` : '已配置'
  }
}

function formatTimestamp(iso?: string | null): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString('zh-CN', { hour12: false })
}

function formatCountdown(seconds: number): string {
  const clamped = Math.max(0, Math.floor(seconds))
  const mins = Math.floor(clamped / 60)
  const secs = clamped % 60
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
}

function computeDeadlineMs(session: FeishuQrStartResponse): number {
  if (Number.isFinite(session.expires_in) && session.expires_in > 0) {
    return Date.now() + Math.round(session.expires_in) * 1000
  }
  const parsed = Date.parse(session.expires_at)
  if (!Number.isNaN(parsed)) return parsed
  return Date.now() + 300_000
}

function normalizePollIntervalSec(value?: number): number {
  if (typeof value === 'number' && Number.isFinite(value) && value >= 1) {
    return value
  }
  return 3
}

function inferDomain(data: FeishuConnectionSettings): FeishuDomain {
  if (data.feishu_domain === 'lark') return 'lark'
  if (data.feishu_notification_mode === 'webhook' && data.feishu_webhook_url) {
    try {
      const host = new URL(data.feishu_webhook_url).hostname.toLowerCase()
      if (host.includes('larksuite.com')) return 'lark'
    } catch {
      // Fall back to default feishu domain.
    }
  }
  return 'feishu'
}

function deliveryKindLabel(kind?: string): string {
  if (!kind) return ''
  const labels: Record<string, string> = {
    paper: '论文推送',
    papers: '论文推送',
    manual_scan: '手动扫描推送',
    news: '资讯推送',
    realtime_news: '实时资讯推送',
    digest: '每日汇总',
    welcome: '欢迎消息',
    test: '测试消息',
  }
  return labels[kind] ?? kind
}

function deliveryStatusLabel(status?: string): string {
  if (!status) return ''
  const labels: Record<string, string> = {
    sent: '已发送',
    ok: '已发送',
    succeeded: '已发送',
    failed: '发送失败',
    error: '发送失败',
    skipped: '已跳过',
  }
  return labels[status] ?? status
}

function authSourceLabel(source?: FeishuAuthSource): string | undefined {
  if (source === 'qr') return '扫码绑定'
  if (source === 'manual_app') return '手动应用配置'
  if (source === 'webhook') return '群 Webhook'
  return undefined
}

function ManualFeishuForm({
  data,
  onSettingsUpdated,
}: {
  data: FeishuConnectionSettings
  onSettingsUpdated: (updated: FeishuConnectionSettings) => void
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm<ManualFields>()
  const [manualMode, setManualMode] = useState<'app' | 'webhook'>(
    data.feishu_notification_mode === 'webhook' ? 'webhook' : 'app',
  )
  const [clearSigningSecret, setClearSigningSecret] = useState(false)
  const [testOutcome, setTestOutcome] = useState<{ ok: boolean; detail: string; messageId?: string } | null>(null)

  const buildPayload = (values: ManualFields): FeishuSavePayload => {
    if (manualMode === 'webhook') {
      const signingSecret = values.webhook_signing_secret?.trim()
      return {
        mode: 'webhook',
        webhook_url: values.webhook_url?.trim(),
        ...(signingSecret ? { webhook_signing_secret: signingSecret } : {}),
        ...(clearSigningSecret && !signingSecret ? { clear_webhook_signing_secret: true } : {}),
      }
    }
    const appSecret = values.app_secret?.trim()
    return {
      mode: 'app',
      domain: values.domain ?? 'feishu',
      app_id: values.app_id?.trim(),
      ...(appSecret ? { app_secret: appSecret } : {}),
      recipient_open_id: values.recipient_open_id?.trim(),
    }
  }

  const save = useMutation({
    mutationFn: (values: ManualFields) =>
      api<FeishuConnectionSettings>(FEISHU_ENDPOINT, {
        method: 'PUT',
        body: JSON.stringify(buildPayload(values)),
      }),
    onSuccess: updated => {
      onSettingsUpdated(updated)
      form.setFieldsValue({ app_secret: undefined, webhook_signing_secret: undefined })
      setClearSigningSecret(false)
      setTestOutcome(null)
      void message.success('已保存飞书配置')
    },
  })

  const testConfig = useMutation({
    mutationFn: (values: ManualFields) =>
      api<FeishuTestResponse>(`${FEISHU_ENDPOINT}/test`, {
        method: 'POST',
        body: JSON.stringify(buildPayload(values)),
      }),
    onSuccess: result => {
      setTestOutcome({
        ok: result.ok,
        detail: result.detail || (result.ok ? '测试消息已发送' : '测试消息发送失败'),
        messageId: result.message_id,
      })
    },
    onError: error => {
      setTestOutcome({
        ok: false,
        detail: error instanceof Error ? error.message : '测试失败，请检查配置',
      })
    },
  })

  const handleModeSwitch = (nextMode: 'app' | 'webhook') => {
    setManualMode(nextMode)
    // Clear secret drafts immediately so credentials never linger across mode switches.
    form.setFieldsValue({ app_secret: undefined, webhook_signing_secret: undefined })
    setClearSigningSecret(false)
    setTestOutcome(null)
    save.reset()
    testConfig.reset()
  }

  const handleTestClick = () => {
    const fields = manualMode === 'app'
      ? (['domain', 'app_id', 'app_secret', 'recipient_open_id'] as const)
      : (['webhook_url', 'webhook_signing_secret'] as const)
    void form.validateFields([...fields]).then(values => {
      setTestOutcome(null)
      save.reset()
      testConfig.mutate(values)
    }, () => {})
  }

  return (
    <div>
      <Typography.Paragraph type="secondary" style={{ marginBottom: 12 }}>
        适用于企业管理员限制创建个人机器人，或希望把推送发往飞书群聊的场景。密钥仅保存在本机，不会回显明文。
      </Typography.Paragraph>
      <Form
        layout="vertical"
        form={form}
        preserve={false}
        initialValues={{
          domain: data.feishu_domain ?? 'feishu',
          app_id: data.feishu_app_id ?? '',
          recipient_open_id: data.feishu_recipient_open_id ?? '',
          webhook_url: data.feishu_webhook_url ?? '',
        }}
        onFinish={values => save.mutate(values)}
        onValuesChange={() => {
          setTestOutcome(null)
          save.reset()
          testConfig.reset()
        }}
      >
        <Form.Item label="手动接入方式">
          <Segmented
            aria-label="手动接入方式"
            value={manualMode}
            onChange={value => handleModeSwitch(value as 'app' | 'webhook')}
            options={[
              { value: 'app', label: '自建应用私聊（App）' },
              { value: 'webhook', label: '飞书群机器人（Webhook）' },
            ]}
          />
        </Form.Item>

        {manualMode === 'app' ? (
          <>
            <Form.Item name="domain" label="服务区域">
              <Select
                aria-label="飞书服务区域"
                options={[
                  { value: 'feishu', label: '飞书（国内版 open.feishu.cn）' },
                  { value: 'lark', label: 'Lark（国际版 open.larksuite.com）' },
                ]}
              />
            </Form.Item>
            <Form.Item name="app_id" label="App ID" rules={REQUIRED_RULE}>
              <Input placeholder="cli_xxxxxxxxxxxxxxxx" autoComplete="off" />
            </Form.Item>
            <Form.Item
              name="app_secret"
              label="App Secret"
              rules={data.feishu_app_secret_set ? undefined : REQUIRED_RULE}
            >
              <Input.Password
                autoComplete="new-password"
                placeholder={data.feishu_app_secret_set ? '已配置，留空保留当前密钥' : '输入 App Secret'}
              />
            </Form.Item>
            <Form.Item name="recipient_open_id" label="接收人 Open ID" rules={REQUIRED_RULE}>
              <Input placeholder="ou_xxxxxxxxxxxxxxxx" autoComplete="off" />
            </Form.Item>
          </>
        ) : (
          <>
            <Form.Item name="webhook_url" label="群机器人 Webhook 地址" rules={REQUIRED_RULE}>
              <Input
                placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."
                autoComplete="off"
              />
            </Form.Item>
            <Form.Item name="webhook_signing_secret" label="签名校验密钥（可选）">
              <Input.Password
                autoComplete="new-password"
                placeholder={
                  clearSigningSecret
                    ? '保存后将清除当前签名密钥'
                    : data.feishu_webhook_signing_secret_set
                      ? '已配置，留空保留当前密钥'
                      : '选填，若群机器人开启了签名校验请填写'
                }
                onChange={e => {
                  if (e.target.value.trim() && clearSigningSecret) {
                    setClearSigningSecret(false)
                  }
                }}
              />
            </Form.Item>
            {data.feishu_webhook_signing_secret_set && (
              <Form.Item>
                <Checkbox
                  checked={clearSigningSecret}
                  onChange={e => {
                    const checked = e.target.checked
                    setClearSigningSecret(checked)
                    if (checked) {
                      form.setFieldValue('webhook_signing_secret', undefined)
                    }
                    setTestOutcome(null)
                    save.reset()
                  }}
                >
                  清除已保存的签名密钥
                </Checkbox>
              </Form.Item>
            )}
          </>
        )}

        <Space wrap>
          <Button type="primary" htmlType="submit" loading={save.isPending}>
            保存配置
          </Button>
          <Button loading={testConfig.isPending} onClick={handleTestClick}>
            测试配置
          </Button>
        </Space>

        {testOutcome && (
          <Alert
            type={testOutcome.ok ? 'success' : 'error'}
            showIcon
            title={testOutcome.detail}
            description={testOutcome.messageId ? `消息 ID：${testOutcome.messageId}` : undefined}
          />
        )}
        {save.error && <Alert type="error" showIcon title={save.error.message} />}
      </Form>
    </div>
  )
}

export default function FeishuConnectionCard({ data }: { data: FeishuConnectionSettings }) {
  const client = useQueryClient()
  const { message, modal } = App.useApp()

  const mode: FeishuNotificationMode = data.feishu_notification_mode ?? 'off'
  const isConnected = mode === 'app' || mode === 'webhook'
  const domain = inferDomain(data)
  const meta = data.feishu_meta

  const [savedTestFeedback, setSavedTestFeedback] = useState<{
    ok: boolean
    detail: string
    messageId?: string
  } | null>(null)

  const [qrModalOpen, setQrModalOpen] = useState(false)
  const [brand, setBrand] = useState<FeishuDomain>(data.feishu_domain ?? 'feishu')
  const [qrPhase, setQrPhase] = useState<QrPhase>('idle')
  const [qrSession, setQrSession] = useState<FeishuQrStartResponse | null>(null)
  const [qrPoll, setQrPoll] = useState<FeishuQrPollResponse | null>(null)
  const [qrError, setQrError] = useState('')
  const [brandSwitched, setBrandSwitched] = useState(false)
  const [deadlineMs, setDeadlineMs] = useState<number | null>(null)
  const [remainingSeconds, setRemainingSeconds] = useState(0)

  const flowIdRef = useRef(0)
  const abortRef = useRef<AbortController | null>(null)
  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const activeSessionRef = useRef<{ sessionId: string; terminal: boolean } | null>(null)

  const applySettingsUpdate = useCallback(
    (updated: FeishuConnectionSettings) => {
      client.setQueryData<Record<string, unknown>>(['workspace-settings'], prev =>
        prev ? { ...prev, ...updated } : { ...updated },
      )
      void client.invalidateQueries({ queryKey: deliveryKey })
    },
    [client],
  )

  const cancelActiveSessionBestEffort = useCallback(() => {
    const active = activeSessionRef.current
    if (!active || active.terminal) return
    activeSessionRef.current = { ...active, terminal: true }
    void api<{ cancelled: boolean }>(
      `${FEISHU_ENDPOINT}/qr/${encodeURIComponent(active.sessionId)}/cancel`,
      { method: 'POST' },
    ).catch(() => {})
  }, [])

  const stopFlow = useCallback(
    (sendCancel: boolean) => {
      flowIdRef.current += 1
      if (pollTimerRef.current !== null) {
        clearTimeout(pollTimerRef.current)
        pollTimerRef.current = null
      }
      if (abortRef.current) {
        abortRef.current.abort()
        abortRef.current = null
      }
      if (sendCancel) {
        cancelActiveSessionBestEffort()
      }
    },
    [cancelActiveSessionBestEffort],
  )

  useEffect(() => () => stopFlow(true), [stopFlow])

  const schedulePollRef = useRef<(flowId: number, sessionId: string, intervalSec: number) => void>(() => {})

  const pollOnce = useCallback(
    async (flowId: number, sessionId: string, prevIntervalSec: number) => {
      if (flowIdRef.current !== flowId) return
      const controller = new AbortController()
      abortRef.current = controller
      try {
        const result = await api<FeishuQrPollResponse>(
          `${FEISHU_ENDPOINT}/qr/${encodeURIComponent(sessionId)}`,
          { method: 'GET', signal: controller.signal },
        )
        if (flowIdRef.current !== flowId) return
        setQrPoll(result)
        if (result.brand === 'feishu' || result.brand === 'lark') {
          setBrand(result.brand)
        }
        if (result.brand_switched) {
          setBrandSwitched(true)
        }
        if (result.status === 'pending') {
          schedulePollRef.current(flowId, sessionId, normalizePollIntervalSec(result.interval || prevIntervalSec))
          return
        }
        if (result.status === 'slow_down') {
          const serverInterval = normalizePollIntervalSec(result.interval)
          const slowedInterval = Math.max(serverInterval, prevIntervalSec + 5)
          schedulePollRef.current(flowId, sessionId, slowedInterval)
          return
        }

        activeSessionRef.current = { sessionId, terminal: true }
        setDeadlineMs(null)

        if (result.status === 'succeeded') {
          setQrPhase('succeeded')
          setQrError('')
          setSavedTestFeedback(null)
          if (result.settings) {
            applySettingsUpdate(result.settings)
          } else {
            void client.invalidateQueries({ queryKey: ['workspace-settings'] })
            void client.invalidateQueries({ queryKey: deliveryKey })
          }
          return
        }
        if (result.status === 'denied') {
          setQrPhase('denied')
          setQrError(result.detail || '你已在飞书中拒绝授权，可重新生成二维码再试。')
          return
        }
        if (result.status === 'expired') {
          setQrPhase('expired')
          setQrError(result.detail || '二维码已过期，请重新生成后再扫码。')
          return
        }
        if (result.status === 'cancelled') {
          setQrPhase('failed')
          setQrError(result.detail || '本次扫码会话已取消。')
          return
        }
        setQrPhase('failed')
        setQrError(result.detail || '飞书扫码绑定失败，请重新生成二维码重试。')
      } catch (error) {
        if (flowIdRef.current !== flowId || isAbortError(error)) return
        activeSessionRef.current = { sessionId, terminal: true }
        setDeadlineMs(null)
        setQrPhase('failed')
        setQrError(error instanceof Error ? error.message : '查询扫码状态失败，请重试。')
      }
    },
    [applySettingsUpdate, client],
  )

  useEffect(() => {
    schedulePollRef.current = (flowId: number, sessionId: string, intervalSec: number) => {
      if (flowIdRef.current !== flowId) return
      const delayMs = Math.max(1000, Math.round(normalizePollIntervalSec(intervalSec) * 1000))
      pollTimerRef.current = setTimeout(() => {
        pollTimerRef.current = null
        void pollOnce(flowId, sessionId, intervalSec)
      }, delayMs)
    }
  }, [pollOnce])

  const startQrSession = useCallback(
    async (targetBrand: FeishuDomain) => {
      stopFlow(true)
      const myFlowId = flowIdRef.current
      setQrPhase('starting')
      setQrSession(null)
      setQrPoll(null)
      setQrError('')
      setBrandSwitched(false)
      setDeadlineMs(null)
      setRemainingSeconds(0)

      const controller = new AbortController()
      abortRef.current = controller

      try {
        const started = await api<FeishuQrStartResponse>(`${FEISHU_ENDPOINT}/qr/start`, {
          method: 'POST',
          body: JSON.stringify({ brand: targetBrand }),
          signal: controller.signal,
        })
        if (flowIdRef.current !== myFlowId) return

        const safeUrl = isSafeFeishuLauncherUrl(started.qr_url)
        if (!safeUrl) {
          activeSessionRef.current = { sessionId: started.session_id, terminal: false }
          cancelActiveSessionBestEffort()
          setQrPhase('untrusted_url')
          setQrError('返回的二维码链接域名不受信任，已阻止展示与跳转。')
          return
        }

        const nextDeadline = computeDeadlineMs(started)
        activeSessionRef.current = { sessionId: started.session_id, terminal: false }
        setQrSession(started)
        setBrand(started.brand === 'lark' ? 'lark' : 'feishu')
        setDeadlineMs(nextDeadline)
        setRemainingSeconds(Math.max(1, Math.ceil((nextDeadline - Date.now()) / 1000)))
        setQrPhase('polling')
        schedulePollRef.current(myFlowId, started.session_id, normalizePollIntervalSec(started.interval))
      } catch (error) {
        if (flowIdRef.current !== myFlowId || isAbortError(error)) return
        setQrPhase('failed')
        setQrError(error instanceof Error ? error.message : '生成扫码会话失败，请重试。')
      }
    },
    [cancelActiveSessionBestEffort, stopFlow],
  )

  useEffect(() => {
    if (!qrModalOpen || qrPhase !== 'polling' || deadlineMs === null) return
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | null = null
    const tick = () => {
      if (cancelled) return
      const left = Math.max(0, Math.ceil((deadlineMs - Date.now()) / 1000))
      setRemainingSeconds(left)
      if (left <= 0) {
        if (activeSessionRef.current) {
          activeSessionRef.current = { ...activeSessionRef.current, terminal: true }
        }
        stopFlow(false)
        setQrPhase('expired')
        setQrError('二维码已过期，请点击重新生成。')
        return
      }
      timer = setTimeout(tick, 1000)
    }
    timer = setTimeout(tick, 1000)
    return () => {
      cancelled = true
      if (timer !== null) clearTimeout(timer)
    }
  }, [deadlineMs, qrModalOpen, qrPhase, stopFlow])

  const openQrModal = useCallback(() => {
    const initialBrand: FeishuDomain = data.feishu_domain === 'lark' ? 'lark' : 'feishu'
    setBrand(initialBrand)
    setQrModalOpen(true)
    void startQrSession(initialBrand)
  }, [data.feishu_domain, startQrSession])

  const closeQrModal = useCallback(() => {
    stopFlow(true)
    setQrModalOpen(false)
    setDeadlineMs(null)
  }, [stopFlow])

  const handleScanButtonClick = () => {
    if (!isConnected) {
      openQrModal()
      return
    }
    modal.confirm({
      title: '确认重新扫码绑定飞书？',
      content: '重新扫码将在飞书创建并绑定一个新的个人推送机器人，并覆盖当前已保存的飞书凭据。是否继续？',
      okText: '继续扫码',
      cancelText: '取消',
      onOk: () => openQrModal(),
    })
  }

  const testSaved = useMutation({
    mutationFn: () =>
      api<FeishuTestResponse>(`${FEISHU_ENDPOINT}/test`, {
        method: 'POST',
      }),
    onSuccess: result => {
      setSavedTestFeedback({
        ok: result.ok,
        detail: result.detail || (result.ok ? '测试消息已发送' : '测试消息发送失败'),
        messageId: result.message_id,
      })
      void client.invalidateQueries({ queryKey: ['workspace-settings'] })
    },
    onError: error => {
      setSavedTestFeedback({
        ok: false,
        detail: error instanceof Error ? error.message : '测试消息发送失败',
      })
    },
  })

  const disconnect = useMutation({
    mutationFn: () =>
      api<FeishuConnectionSettings>(FEISHU_ENDPOINT, {
        method: 'PUT',
        body: JSON.stringify({ mode: 'off', disconnect: true } satisfies FeishuSavePayload),
      }),
    onSuccess: updated => {
      applySettingsUpdate(updated)
      setSavedTestFeedback(null)
      void message.success('已断开飞书连接')
    },
  })

  const handleDisconnectClick = () => {
    modal.confirm({
      title: '确认断开飞书连接？',
      content: '断开后将清除当前已保存的飞书推送凭据，论文与资讯将不再同步推送到飞书。',
      okText: '确认断开',
      okButtonProps: { danger: true },
      cancelText: '取消',
      onOk: () => disconnect.mutateAsync(),
    })
  }

  const safeQrUrl = qrSession ? isSafeFeishuLauncherUrl(qrSession.qr_url) : undefined
  const qrStatus: QRCodeProps['status'] =
    qrPhase === 'starting'
      ? 'loading'
      : qrPhase === 'succeeded'
        ? 'scanned'
        : qrPhase === 'expired' || qrPhase === 'denied' || qrPhase === 'failed'
          ? 'expired'
          : 'active'

  const connectedBotName = qrPoll?.settings?.feishu_meta?.bot_name || meta?.bot_name
  const manualFormKey = [
    mode,
    data.feishu_domain ?? 'feishu',
    data.feishu_app_id ?? '',
    data.feishu_recipient_open_id ?? '',
    data.feishu_webhook_url ?? '',
    String(Boolean(data.feishu_app_secret_set)),
    String(Boolean(data.feishu_webhook_signing_secret_set)),
  ].join('|')

  const sourceTag = authSourceLabel(meta?.auth_source)
  const summaryItems = isConnected
    ? [
        ...(meta?.bot_name ? [{ key: 'bot', label: '机器人名称', children: meta.bot_name }] : []),
        mode === 'app'
          ? {
              key: 'target',
              label: '绑定账号',
              children: <code className="ink-mono">{maskOpenId(data.feishu_recipient_open_id)}</code>,
            }
          : {
              key: 'webhook',
              label: 'Webhook 路径',
              children: <code className="ink-mono">{maskWebhookUrl(data.feishu_webhook_url)}</code>,
            },
        ...(meta?.last_test_at
          ? [
              {
                key: 'last_test',
                label: '最近测试',
                children: (
                  <Space wrap size={6}>
                    <Tag color={meta.last_test_ok ? 'success' : 'error'}>
                      {meta.last_test_ok ? '通过' : '失败'}
                    </Tag>
                    <span>{formatTimestamp(meta.last_test_at)}</span>
                    {meta.last_test_detail && (
                      <Typography.Text type="secondary">{meta.last_test_detail}</Typography.Text>
                    )}
                  </Space>
                ),
              },
            ]
          : []),
        ...(meta?.last_delivery_at
          ? [
              {
                key: 'last_delivery',
                label: '最近推送',
                children: (
                  <Space wrap size={6}>
                    <span>{formatTimestamp(meta.last_delivery_at)}</span>
                    {meta.last_delivery_kind && <Tag>{deliveryKindLabel(meta.last_delivery_kind)}</Tag>}
                    {meta.last_delivery_status && (
                      <Tag
                        color={
                          ['sent', 'ok', 'succeeded'].includes(meta.last_delivery_status)
                            ? 'success'
                            : ['failed', 'error'].includes(meta.last_delivery_status)
                              ? 'error'
                              : undefined
                        }
                      >
                        {deliveryStatusLabel(meta.last_delivery_status)}
                      </Tag>
                    )}
                    {meta.last_delivery_error_code && (
                      <Typography.Text type="danger">错误码：{meta.last_delivery_error_code}</Typography.Text>
                    )}
                    {meta.last_delivery_message_id && (
                      <Typography.Text type="secondary">
                        消息 ID：<code className="ink-mono">{meta.last_delivery_message_id}</code>
                      </Typography.Text>
                    )}
                  </Space>
                ),
              },
            ]
          : []),
      ]
    : []

  return (
    <Card id="feishu-connection" title="飞书通知" className="ink-card">
      <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
        <Space wrap size={8} align="center">
          {isConnected ? (
            <>
              <Tag color="success">已连接</Tag>
              <Tag>{mode === 'app' ? '飞书私聊机器人' : '飞书群 Webhook'}</Tag>
              <Tag>{domain === 'lark' ? 'Lark 国际版' : '国内飞书'}</Tag>
              {sourceTag && <Tag>{sourceTag}</Tag>}
              {mode === 'app' && (
                <Tag color={data.feishu_worker_online ? 'processing' : 'default'}>
                  {data.feishu_worker_online ? '卡片反馈在线' : '卡片反馈连接中/未启用'}
                </Tag>
              )}
            </>
          ) : (
            <Tag>未连接</Tag>
          )}
        </Space>

        {isConnected ? (
          summaryItems.length > 0 && <Descriptions column={1} size="small" items={summaryItems} />
        ) : (
          <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
            使用手机飞书扫一扫即可创建并绑定个人推送机器人，无需手动复制 App ID、Secret 或
            open_id，随时在手机接收精读论文和资讯汇总。
          </Typography.Paragraph>
        )}

        <Space wrap>
          <Button
            type={isConnected ? 'default' : 'primary'}
            icon={<QrcodeOutlined />}
            onClick={handleScanButtonClick}
          >
            {isConnected ? '重新扫码绑定' : '扫码连接飞书'}
          </Button>
          {isConnected && (
            <>
              <Button
                icon={<SendOutlined />}
                loading={testSaved.isPending}
                onClick={() => {
                  setSavedTestFeedback(null)
                  disconnect.reset()
                  testSaved.mutate()
                }}
              >
                发送测试消息
              </Button>
              <Button
                danger
                icon={<DisconnectOutlined />}
                loading={disconnect.isPending}
                onClick={handleDisconnectClick}
              >
                断开连接
              </Button>
            </>
          )}
        </Space>

        {savedTestFeedback && (
          <Alert
            type={savedTestFeedback.ok ? 'success' : 'error'}
            showIcon
            title={savedTestFeedback.detail}
            description={savedTestFeedback.messageId ? `消息 ID：${savedTestFeedback.messageId}` : undefined}
          />
        )}
        {disconnect.error && <Alert type="error" showIcon title={disconnect.error.message} />}

        <Collapse
          ghost
          expandIcon={({ isActive }) => <RightOutlined rotate={isActive ? 90 : 0} />}
          items={[
            {
              key: 'manual',
              label: '高级：手动配置已有应用 / Webhook 群机器人',
              children: (
                <ManualFeishuForm
                  key={manualFormKey}
                  data={data}
                  onSettingsUpdated={applySettingsUpdate}
                />
              ),
            },
          ]}
        />
      </Space>

      <Modal
        title="扫码连接飞书"
        open={qrModalOpen}
        width={460}
        onCancel={closeQrModal}
        destroyOnHidden
        footer={
          qrPhase === 'succeeded' ? (
            <Button type="primary" onClick={closeQrModal}>
              完成
            </Button>
          ) : qrPhase === 'expired' ||
            qrPhase === 'denied' ||
            qrPhase === 'failed' ||
            qrPhase === 'untrusted_url' ? (
            <Space>
              <Button onClick={closeQrModal}>关闭</Button>
              <Button
                type="primary"
                icon={<ReloadOutlined />}
                onClick={() => void startQrSession(brand)}
              >
                重新生成二维码
              </Button>
            </Space>
          ) : (
            <Button onClick={closeQrModal}>取消扫码</Button>
          )
        }
      >
        <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
          <div style={{ display: 'flex', justifyContent: 'center' }}>
            <Segmented
              aria-label="飞书版本选择"
              value={brand}
              disabled={qrPhase === 'succeeded'}
              onChange={value => {
                const nextBrand = value as FeishuDomain
                setBrand(nextBrand)
                void startQrSession(nextBrand)
              }}
              options={[
                { value: 'feishu', label: '飞书（国内版）' },
                { value: 'lark', label: 'Lark（国际版）' },
              ]}
            />
          </div>

          {brandSwitched && qrPhase === 'polling' && (
            <Alert
              type="info"
              showIcon
              title={
                brand === 'lark'
                  ? '已识别国际版 Lark 账号，正在自动切换域名完成绑定…'
                  : '已识别国内版飞书账号，正在自动切换域名完成绑定…'
              }
            />
          )}

          {qrPhase === 'succeeded' && (
            <Alert
              type="success"
              showIcon
              icon={<CheckCircleOutlined />}
              title={connectedBotName ? `飞书已连接：${connectedBotName}` : '飞书已成功连接'}
              description={
                qrPoll?.welcome_sent === true
                  ? qrPoll.welcome_detail || '已向你的飞书发送欢迎消息，请打开手机飞书查看。'
                  : qrPoll?.welcome_sent === false
                    ? qrPoll.welcome_detail ||
                      '绑定已完成，但欢迎消息暂未发送成功，可点击「发送测试消息」验证。'
                    : qrPoll?.welcome_detail ||
                      '绑定已完成，可前往「推送与资讯源」开启论文与资讯飞书同步。'
              }
            />
          )}

          {(qrPhase === 'denied' ||
            qrPhase === 'expired' ||
            qrPhase === 'failed' ||
            qrPhase === 'untrusted_url') && (
            <Alert type="error" showIcon title={qrError || '扫码绑定未完成，请重新生成二维码'} />
          )}

          <div
            style={{
              display: 'flex',
              flexDirection: 'column',
              alignItems: 'center',
              gap: 10,
              paddingBlock: 8,
            }}
          >
            {qrPhase === 'starting' ? (
              <div
                style={{
                  width: 208,
                  height: 208,
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 10,
                  border: '1px solid var(--ink-line, #e4dccb)',
                  borderRadius: 8,
                }}
              >
                <Spin />
                <Typography.Text type="secondary">正在生成二维码…</Typography.Text>
              </div>
            ) : safeQrUrl ? (
              <QRCode
                type="svg"
                value={safeQrUrl}
                size={208}
                status={qrStatus}
                onRefresh={() => void startQrSession(brand)}
              />
            ) : null}

            {qrSession && safeQrUrl && qrPhase === 'polling' && (
              <Space wrap size={12}>
                <Typography.Text type="secondary">
                  确认码：<code className="ink-mono">{qrSession.user_code}</code>
                </Typography.Text>
                <Typography.Text type="secondary">
                  剩余 <span className="ink-mono">{formatCountdown(remainingSeconds)}</span>
                </Typography.Text>
              </Space>
            )}

            {safeQrUrl && qrPhase === 'polling' && (
              <a href={safeQrUrl} target="_blank" rel="noopener noreferrer">
                <LinkOutlined /> 在浏览器中打开确认页
              </a>
            )}
          </div>

          {qrPhase !== 'succeeded' && (
            <ol style={{ margin: 0, paddingInlineStart: 20, color: 'var(--ink-muted, #6b665c)' }}>
              <li>打开手机端 {brand === 'lark' ? 'Lark' : '飞书'}，点击右上角「扫一扫」</li>
              <li>扫描上方二维码并核对页面上的确认码</li>
              <li>在手机上确认授权，工作台会自动创建个人推送机器人并完成绑定</li>
            </ol>
          )}
        </Space>
      </Modal>
    </Card>
  )
}
