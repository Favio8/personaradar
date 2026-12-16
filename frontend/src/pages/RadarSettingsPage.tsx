import { useEffect, useState } from 'react'
import { useLocation, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Card, Collapse, Descriptions, Form, Input, Modal, Select, Segmented, Space, Spin, Switch, Tabs, Tag, Typography } from 'antd'
import { RightOutlined } from '@ant-design/icons'
import '../components/feed/feedLayouts.css'
import { useAppearance, type FeedLayout, type Palette, type Motion } from '../components/appearance'
import { api } from '../api'
import LocalModelSetup from '../components/LocalModelSetup'
import { LOCAL_MODELS_KEY } from '../components/modelReadiness'
import DesktopUpdateDetails from '../components/DesktopUpdateDetails'
import DeliverySettings from '../components/DeliverySettings'
import FeishuConnectionCard, {
  type FeishuDomain,
  type FeishuMeta,
  type FeishuNotificationMode,
} from '../components/FeishuConnectionCard'
import { isManagedWorkspace, isTauriDesktop, probeLocalServices } from '../desktopBridge'
import {
  buildPaperSourcesPayload,
  emptyPaperSourceClears,
  hasPaperSourceChanges,
  type PaperSourceClears,
  type PaperSourceDraft,
  type PaperSourceKeyKind,
  type PaperSourceTestKind,
} from '../components/paperSourceSettings'
import { collectionOptions, loadZoteroCollections, refreshZoteroCollections, zoteroModeLabel, zoteroReasonText, zoteroWebPdfStrategyLabel } from '../components/zoteroDisplay'
import type { ZoteroCollectionsResponse, ZoteroMode, ZoteroSettings, ZoteroWebPdfStrategy } from '../types'

type Provider = 'ollama' | 'openai'
interface Connections {
  llm_provider: Provider
  ollama_base_url: string
  desktop_ollama_url?: string | null
  minicpm_text_model: string
  minicpm_vision_model: string
  openai_base_url: string
  openai_model: string
  openai_key_set: boolean
  semantic_scholar_key_set?: boolean
  openalex_key_set?: boolean
  pubmed_key_set?: boolean
  crossref_mailto?: string
  zotero_mode: ZoteroMode
  zotero_local_base_url: string
  zotero_library_id: string
  zotero_key_set: boolean
  zotero_web_pdf_strategy?: ZoteroWebPdfStrategy
  zotero_webdav_url?: string
  zotero_webdav_username?: string
  zotero_webdav_password_set?: boolean
  feishu_notification_mode: FeishuNotificationMode
  feishu_domain: FeishuDomain
  feishu_app_id: string
  feishu_app_secret_set: boolean
  feishu_recipient_open_id: string
  feishu_webhook_url: string
  feishu_webhook_signing_secret_set: boolean
  feishu_worker_online?: boolean
  feishu_meta?: FeishuMeta
}
interface PaperSourcePrefsResponse {
  customized?: boolean
  items?: {
    arxiv: boolean
    semantic_scholar: boolean
    pubmed: boolean
    openalex: boolean
  }
}
interface ModelFields { base_url: string; model: string; vision_model?: string; api_key?: string }
interface WebFields {
  library_id?: string
  api_key?: string
  web_pdf_strategy?: ZoteroWebPdfStrategy
  webdav_url?: string
  webdav_username?: string
  webdav_password?: string
}
const endpoint = '/api/member/workspace-settings'
const required = [{ required: true, whitespace: true, message: '请填写此项' }]
const collectionsQuery = { queryKey: ['zotero-collections'], queryFn: loadZoteroCollections, retry: false }

function ModelSettings({ data }: { data: Connections }) {
  const [providerDraft, setProviderDraft] = useState<{ base: Provider; value: Provider } | null>(null)
  const provider = providerDraft?.base === data.llm_provider ? providerDraft.value : data.llm_provider
  const setProvider = (value: Provider) => setProviderDraft({ base: data.llm_provider, value })
  return <Card title="大模型配置" className="ink-card">
    <Form.Item label="服务类型">
      <Select aria-label="服务类型" value={provider} onChange={setProvider} options={[
        { value: 'ollama', label: 'Ollama' }, { value: 'openai', label: 'OpenAI 兼容服务' },
      ]} />
    </Form.Item>
    <ModelForm key={provider} provider={provider} data={data} />
  </Card>
}

function ModelForm({ provider, data }: { provider: Provider; data: Connections }) {
  const [form] = Form.useForm<ModelFields>()
  const [customAddress, setCustomAddress] = useState(!data.desktop_ollama_url || data.ollama_base_url !== data.desktop_ollama_url)
  const client = useQueryClient()
  const { message } = App.useApp()
  const local = provider === 'ollama'
  const save = useMutation({
    mutationFn: (fields: ModelFields) => api<Connections>(endpoint + '/model', {
      method: 'PUT', body: JSON.stringify({ ...fields, provider, api_key: fields.api_key?.trim() || undefined }),
    }),
    onSuccess: result => {
      client.setQueryData(['workspace-settings'], result)
      void client.invalidateQueries({ queryKey: ['configured-model-status'] })
      void client.invalidateQueries({ queryKey: LOCAL_MODELS_KEY })
      form.setFieldValue('api_key', undefined)
      void message.success('已保存，新扫描将使用此配置')
    },
  })
  const test = useMutation({
    mutationFn: (fields: ModelFields) => api<{ detail: string }>(endpoint + '/model/test', {
      method: 'POST', body: JSON.stringify({ ...fields, provider, api_key: fields.api_key?.trim() || undefined }),
    }),
  })
  return <Form layout="vertical" form={form} initialValues={{
    base_url: local ? data.ollama_base_url : data.openai_base_url,
    model: local ? data.minicpm_text_model : data.openai_model,
    vision_model: local ? data.minicpm_vision_model : undefined,
  }} onFinish={fields => save.mutate(fields)} onValuesChange={() => { test.reset(); save.reset() }}>
    {local && data.desktop_ollama_url && <Form.Item label="推理服务">
      <Space wrap><span>{customAddress ? '自定义 Ollama' : '本机 Ollama · 工作台自动连接'}</span>
        <Button type="link" onClick={() => {
          if (customAddress) form.setFieldValue('base_url', data.desktop_ollama_url)
          setCustomAddress(!customAddress)
        }}>{customAddress ? '恢复自动连接' : '修改服务地址'}</Button>
      </Space>
    </Form.Item>}
    <Form.Item name="base_url" label="服务地址" hidden={local && !!data.desktop_ollama_url && !customAddress} rules={required}>
      <Input placeholder={local ? 'http://127.0.0.1:11434' : 'https://api.openai.com/v1'} />
    </Form.Item>
    <Form.Item name="model" label="文本模型" rules={required}><Input /></Form.Item>
    {local ? <Form.Item name="vision_model" label="视觉模型（可选）"><Input /></Form.Item>
      : <Form.Item name="api_key" label="API Key"><Input.Password autoComplete="new-password" placeholder={data.openai_key_set ? '已配置，留空保留当前密钥' : '输入密钥'} /></Form.Item>}
    <Space wrap>
      <Button type="primary" htmlType="submit" loading={save.isPending}>保存模型配置</Button>
      <Button loading={test.isPending} onClick={() => void form.validateFields().then(fields => test.mutate(fields), () => {})}>测试连接</Button>
    </Space>
    {test.data && <Alert type="success" showIcon title={test.data.detail} />}
    {(test.error || save.error) && <Alert type="error" showIcon title={(test.error || save.error)?.message} />}
  </Form>
}

function libraryStatus(library?: ZoteroCollectionsResponse): string {
  if (!library) return '检测中…'
  if (library.can_read) return `已连接 · ${library.can_write ? '可读写' : '只读'} · ${library.total} 个文件夹`
  return zoteroReasonText(library.reason_code, library.error_message) ?? '连接状态未知'
}

function GeneralSettings() {
  const client = useQueryClient()
  const { message } = App.useApp()
  const prefs = useQuery({ queryKey: ['zotero-settings'], queryFn: () => api<ZoteroSettings>('/api/member/zotero/settings'), retry: false })
  const folders = useQuery(collectionsQuery)
  const [selection, select] = useState<string | null>(null)
  const data = prefs.data
  const current = data?.auto_export_must_read ? data.default_collection_key : ''
  const destination = selection ?? current ?? ''
  const options = [{ value: '', label: '仅本地论文库' }, ...collectionOptions(folders.data?.items ?? [])]
  if (current && !options.some(item => item.value === current)) options.push({ value: current, label: current + '（待连接）', disabled: true })
  const save = useMutation({
    mutationFn: () => api<ZoteroSettings>('/api/member/zotero/settings', {
      method: 'PUT', body: JSON.stringify({ auto_export_must_read: !!destination,
        ...(destination ? { default_collection_key: destination } : {}) }),
    }),
    onSuccess: result => {
      client.setQueryData(['zotero-settings'], result)
      void client.invalidateQueries({ queryKey: ['zotero-collections'] })
      select(null)
      void message.success('已保存精读归档位置')
    },
  })
  return <Card className="ink-card" title="论文保存">
    <p>推送条目和标签自动保存在本地论文库。精读条目附有笔记和已获取的 PDF。</p>
    <Form layout="vertical" onFinish={() => save.mutate()}>
      <Form.Item label="精读归档位置" extra="选择 Zotero 文件夹后，新精读论文及子笔记会自动归档到该分类。">
        <Select aria-label="精读归档位置" showSearch optionFilterProp="label" value={destination} onChange={select} options={options} />
      </Form.Item>
      <Button htmlType="submit" type="primary" disabled={!data || destination === current} loading={save.isPending}>保存归档位置</Button>
    </Form>
    {(save.error || prefs.error || folders.error) && <Alert type="error" title={(save.error || prefs.error || folders.error)?.message} />}
  </Card>
}

const feedLayoutOptions: { value: FeedLayout; title: string; detail: string }[] = [
  { value: 'classic', title: '经典卡片', detail: '每篇论文展开为完整卡片，取证、模型与操作一次看全。' },
  { value: 'clarity', title: '澄明 · 列表与阅读', detail: '左侧紧凑列表，右侧阅读一篇；研究目标收进 Ctrl/⌘ K，支持 J/K/L/X/Z 快捷键。' },
  { value: 'edition', title: '研究晨报', detail: '按报纸版面排列当天推荐：头版精读、页边取证记录、版末设定下期目标。' },
]

function AppearanceSettings() {
  const { palette, motion, feedLayout, setPalette, setMotion, setFeedLayout } = useAppearance()
  return <Card className="ink-card" title="阅读外观"><Form layout="vertical">
    <Form.Item label="论文推送布局">
      <div className="feed-layout-options" role="group" aria-label="论文推送布局">
        {feedLayoutOptions.map(option => <button key={option.value} type="button"
          aria-pressed={feedLayout === option.value} className="feed-layout-option" data-layout={option.value}
          onClick={() => setFeedLayout(option.value)}>
          <span className="feed-layout-thumb" aria-hidden="true"><i /><i /><i /></span>
          <strong>{option.title}</strong>
          <span>{option.detail}</span>
        </button>)}
      </div>
    </Form.Item>
    <Form.Item label="配色"><Segmented value={palette} onChange={v => setPalette(v as Palette)} options={[
      { label: '纸白', value: 'paper' }, { label: '暖纸', value: 'warm' }, { label: '雾蓝', value: 'mist' },
    ]} /></Form.Item>
    <Form.Item label="界面动效"><Segmented value={motion} onChange={v => setMotion(v as Motion)} options={[
      { label: '跟随系统', value: 'system' }, { label: '减少动效', value: 'reduced' },
    ]} /></Form.Item>
  </Form></Card>
}

function ZoteroPreferences() {
  const client = useQueryClient()
  const folders = useQuery(collectionsQuery)
  const library = folders.data
  const authorize = useMutation({
    mutationFn: () => api('/api/member/zotero/authorize-local', { method: 'POST' }),
    onSuccess: async () => {
      const fresh = await refreshZoteroCollections()
      client.setQueryData(['zotero-collections'], fresh)
      void client.invalidateQueries({ queryKey: ['zotero-settings'] })
    },
  })
  const recheck = useMutation({
    mutationFn: async () => {
      const [fresh, settings] = await Promise.all([
        refreshZoteroCollections(),
        api<ZoteroSettings>('/api/member/zotero/settings?refresh=true'),
      ])
      client.setQueryData(['zotero-collections'], fresh)
      client.setQueryData(['zotero-settings'], settings)
    },
  })
  const reason = library?.can_read && zoteroReasonText(library.reason_code)
  return <Card title="资料库连接" className="ink-card" extra={<Button onClick={() => recheck.mutate()} loading={folders.isFetching || recheck.isPending}>重新检测</Button>}>
    {(folders.error || authorize.error) && <Alert type="error" title={(folders.error || authorize.error)?.message} />}
    <p role="status">{libraryStatus(library)}</p>
    {reason && <Alert type="info" showIcon title={reason} />}
    {!!library?.items.length && <Collapse ghost expandIcon={({isActive}) => <RightOutlined rotate={isActive ? 90 : 0} />}
      items={[{ key: 'folders', label: '查看文件夹', children: <ul>{library.items.map(item => <li key={item.key}>{item.path}</li>)}</ul> }]} />}
    {library?.mode === 'local' && library.can_read && (library.can_write || library.reason_code === 'unauthorized') &&
      <Space orientation="vertical">
        <Button loading={authorize.isPending} onClick={() => authorize.mutate()}>
          {library.can_write ? '重新授权本地写入' : '授权本地写入'}
        </Button>
        <Typography.Text type="secondary">在 Zotero 的确认窗口选择「始终允许」，可一次授权保存条目和阅读笔记。</Typography.Text>
      </Space>}
  </Card>
}

function ZoteroConnection({ data }: { data: Connections }) {
  const savedStrategy: ZoteroWebPdfStrategy = data.zotero_web_pdf_strategy ?? 'zotero_storage'
  const [modeDraft, setModeDraft] = useState<{ base: ZoteroMode; value: ZoteroMode } | null>(null)
  const [strategyDraft, setStrategyDraft] = useState<{ base: ZoteroWebPdfStrategy; value: ZoteroWebPdfStrategy } | null>(null)
  const mode = modeDraft?.base === data.zotero_mode ? modeDraft.value : data.zotero_mode
  const pdfStrategy = strategyDraft?.base === savedStrategy ? strategyDraft.value : savedStrategy
  const setMode = (value: ZoteroMode) => setModeDraft({ base: data.zotero_mode, value })
  const setPdfStrategy = (value: ZoteroWebPdfStrategy) => setStrategyDraft({ base: savedStrategy, value })
  const [form] = Form.useForm<WebFields>()
  const client = useQueryClient()
  const { message } = App.useApp()
  const zoteroSettings = useQuery({
    queryKey: ['zotero-settings'],
    queryFn: () => api<ZoteroSettings>('/api/member/zotero/settings'),
    retry: false,
  })
  const diagnostics = zoteroSettings.data?.diagnostics
  const save = useMutation({
    mutationFn: (fields: WebFields & { overrideMode?: ZoteroMode }) => {
      const targetMode = fields.overrideMode ?? mode
      const body = targetMode === 'web'
        ? {
          mode: targetMode,
          library_id: fields.library_id,
          api_key: fields.api_key?.trim() || undefined,
          web_pdf_strategy: fields.web_pdf_strategy ?? pdfStrategy,
          webdav_url: fields.webdav_url,
          webdav_username: fields.webdav_username,
          webdav_password: fields.webdav_password?.trim() || undefined,
        }
        : { mode: targetMode }
      return api<Connections>(endpoint + '/zotero', {
        method: 'PUT',
        body: JSON.stringify(body),
      })
    },
    onSuccess: async result => {
      client.setQueryData(['workspace-settings'], result)
      setModeDraft(null)
      setStrategyDraft(null)
      form.setFieldValue('api_key', undefined)
      form.setFieldValue('webdav_password', undefined)
      await Promise.all(['zotero-settings', 'zotero-collections', 'tray-zotero'].map(key => client.invalidateQueries({ queryKey: [key] })))
      void message.success('已保存 Zotero 连接配置')
    },
  })
  const testWebdav = useMutation({
    mutationFn: (values: Pick<WebFields, 'webdav_url' | 'webdav_username' | 'webdav_password'>) => {
      return api<{ detail: string; resolved_url: string }>(endpoint + '/zotero/webdav/test', {
        method: 'POST',
        body: JSON.stringify({
          webdav_url: values.webdav_url,
          webdav_username: values.webdav_username,
          webdav_password: values.webdav_password?.trim() || undefined,
        }),
      })
    },
  })
  const showMismatch = mode === 'web' && pdfStrategy === 'zotero_storage' && Boolean(diagnostics?.mismatch_warning)
  return <div className="radar-panel"><Card title="Zotero 连接" className="ink-card">
    <Form layout="vertical" form={form} initialValues={{
      library_id: data.zotero_library_id,
      web_pdf_strategy: data.zotero_web_pdf_strategy ?? 'zotero_storage',
      webdav_url: data.zotero_webdav_url ?? '',
      webdav_username: data.zotero_webdav_username ?? '',
    }} onFinish={values => save.mutate(values)} onValuesChange={() => { testWebdav.reset(); save.reset() }}>
      <Form.Item label="连接方式"><Select aria-label="连接方式" value={mode} onChange={v => { setMode(v); testWebdav.reset(); save.reset() }} options={
        (['local', 'web', 'disabled'] as const).map(value => ({ value, label: zoteroModeLabel(value) }))
      } /></Form.Item>
      {mode === 'local' && <>
        <p>本地服务地址 <code>{data.zotero_local_base_url}</code></p>
        {diagnostics?.local_running && <Alert type="success" showIcon style={{ marginBottom: 12 }}
          title={`已检测到本机 Zotero${diagnostics.local_version ? ' ' + diagnostics.local_version : ''}，PDF 将直接写入本地存储并随 Zotero 同步。`} />}
      </>}
      {mode === 'web' && <>
        {showMismatch && diagnostics?.mismatch_warning && <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          title="检测到本机 Zotero 使用 WebDAV 同步附件"
          description={<Space direction="vertical" size={8}>
            <span>{diagnostics.mismatch_warning}</span>
            <Space wrap>
              {diagnostics.local_write_supported && <Button size="small" type="primary" loading={save.isPending}
                onClick={() => save.mutate({ overrideMode: 'local' })}>一键切换为本地桌面端模式</Button>}
              <Button size="small" onClick={() => {
                setPdfStrategy('webdav')
                form.setFieldValue('web_pdf_strategy', 'webdav')
                if (diagnostics.desktop_webdav_host && !form.getFieldValue('webdav_url')) {
                  form.setFieldValue('webdav_url', 'https://' + diagnostics.desktop_webdav_host)
                }
                testWebdav.reset(); save.reset()
              }}>改用 WebDAV 直传</Button>
              <Button size="small" onClick={() => {
                setPdfStrategy('linked_url')
                form.setFieldValue('web_pdf_strategy', 'linked_url')
                testWebdav.reset(); save.reset()
              }}>仅保存 PDF 链接</Button>
            </Space>
          </Space>}
        />}
        <Alert type="info" style={{ marginBottom: 12 }} title="归档时，论文元数据与 5 段式精读笔记将发送至所选 Zotero Web 个人库。" />
        <Form.Item name="library_id" label="个人库 ID" rules={required}><Input inputMode="numeric" /></Form.Item>
        <Form.Item name="api_key" label="Zotero Web API Key"><Input.Password autoComplete="new-password" placeholder={data.zotero_key_set ? '已配置，留空保留当前密钥' : '输入个人库密钥'} /></Form.Item>
        <Form.Item name="web_pdf_strategy" label="PDF 附件处理策略">
          <Select aria-label="PDF 附件处理策略" value={pdfStrategy} onChange={v => {
            setPdfStrategy(v)
            form.setFieldValue('web_pdf_strategy', v)
            if (v === 'webdav' && diagnostics?.desktop_webdav_host && !form.getFieldValue('webdav_url')) {
              form.setFieldValue('webdav_url', 'https://' + diagnostics.desktop_webdav_host)
            }
            testWebdav.reset(); save.reset()
          }} options={(['zotero_storage', 'webdav', 'linked_url', 'skip'] as const).map(value => ({
            value, label: zoteroWebPdfStrategyLabel(value),
          }))} />
        </Form.Item>
        {pdfStrategy === 'webdav' && <>
          <Form.Item name="webdav_url" label="WebDAV 地址（HTTPS）" rules={required}
            extra={diagnostics?.desktop_webdav_host
              ? <>检测到本机 Zotero WebDAV：<code>https://{diagnostics.desktop_webdav_host}</code>（会自动追加 /zotero 目录）</>
              : '填写与 Zotero 设置一致的 WebDAV 地址（如 https://app.koofr.net/dav/Koofr 或 https://dav.jianguoyun.com/dav/），系统会自动在 /zotero 下按 Zotero 格式写入。'}>
            <Input placeholder="https://app.koofr.net/dav/Koofr" />
          </Form.Item>
          <Form.Item name="webdav_username" label="WebDAV 用户名" rules={required}>
            <Input autoComplete="username" placeholder="WebDAV 登录邮箱或账号" />
          </Form.Item>
          <Form.Item name="webdav_password" label="WebDAV 应用密码">
            <Input.Password autoComplete="new-password" placeholder={data.zotero_webdav_password_set ? '已配置，留空保留当前密码' : '输入 WebDAV 密码或应用专用密码'} />
          </Form.Item>
          <Space wrap style={{ marginBottom: 12 }}>
            <Button onClick={() => void form.validateFields(['webdav_url', 'webdav_username', 'webdav_password']).then(values => testWebdav.mutate(values), () => {})} loading={testWebdav.isPending}>测试 WebDAV 连接</Button>
          </Space>
          {testWebdav.data && <Alert type="success" showIcon style={{ marginBottom: 12 }} title={testWebdav.data.detail} />}
          {testWebdav.error && <Alert type="error" showIcon style={{ marginBottom: 12 }} title={testWebdav.error.message} />}
        </>}
      </>}
      <Button type="primary" htmlType="submit" loading={save.isPending}>保存连接配置</Button>
      {save.error && <Alert type="error" style={{ marginTop: 12 }} title={save.error.message} />}
    </Form>
  </Card>{mode === data.zotero_mode && mode !== 'disabled' && <ZoteroPreferences />}</div>
}

function ServiceStatus({ provider }: { provider: Provider }) {
  const isRemote = provider === 'openai'
  const health = useQuery({ queryKey: ['backend-health'], queryFn: () => api('/health'), retry: false })
  const model = useQuery({
    queryKey: ['configured-model-status', provider],
    queryFn: () => api<{ detail: string }>(endpoint + '/model/test', { method: 'POST' }),
    enabled: !isRemote,
    retry: false,
  })
  const library = useQuery(collectionsQuery)
  const modelStatus = model.error?.message
    ?? model.data?.detail
    ?? (model.isFetching ? '检测中…' : isRemote
      ? <Space size="small"><span>远程 OpenAI 兼容服务（按需测试）</span><Button size="small" onClick={() => void model.refetch()}>测试连接</Button></Space>
      : '检测中…')
  return <Card title="服务状态" className="ink-card" extra={<Button
    loading={health.isFetching || model.isFetching || library.isFetching}
    onClick={() => void Promise.all([health.refetch(), model.refetch(), library.refetch()])}>刷新</Button>}>
    <Descriptions column={1} items={[
      { key: 'api', label: '后端 API', children: health.error?.message ?? (health.isSuccess ? '在线' : '检测中…') },
      { key: 'model', label: '当前大模型', children: modelStatus },
      { key: 'library', label: 'Zotero', children: library.error?.message ?? libraryStatus(library.data) },
    ]} />
  </Card>
}

const KEY_SOURCE_ITEMS: {
  kind: PaperSourceKeyKind
  field: keyof Pick<PaperSourceDraft, 'semantic_scholar_api_key' | 'openalex_api_key' | 'pubmed_api_key'>
  statusField: keyof Pick<Connections, 'semantic_scholar_key_set' | 'openalex_key_set' | 'pubmed_key_set'>
  label: string
  configuredTag: string
  publicTag: string
  placeholder: string
  help: string
}[] = [
  {
    kind: 'semantic_scholar',
    field: 'semantic_scholar_api_key',
    statusField: 'semantic_scholar_key_set',
    label: 'Semantic Scholar API Key',
    configuredTag: '已配置密钥',
    publicTag: '公开匿名额度',
    placeholder: '选填，输入 x-api-key',
    help: '公开共享额度容易触发 HTTP 429 限流；填入个人 API Key 后请求更稳更快。',
  },
  {
    kind: 'openalex',
    field: 'openalex_api_key',
    statusField: 'openalex_key_set',
    label: 'OpenAlex API Key',
    configuredTag: '密钥分页',
    publicTag: '匿名首屏',
    placeholder: '选填，输入 OpenAlex API Key',
    help: '用于联网检索与 OA 全文定位。配置个人免费 Key 后支持游标多页分页。',
  },
  {
    kind: 'pubmed',
    field: 'pubmed_api_key',
    statusField: 'pubmed_key_set',
    label: 'PubMed (NCBI) API Key',
    configuredTag: '已配置 · 10 次/秒',
    publicTag: '公开 · 3 次/秒',
    placeholder: '选填，输入 NCBI E-utilities API Key',
    help: '用于生物医学与临床文献检索，配置后可将 NCBI 限速从 3 次/秒提升至 10 次/秒。',
  },
]

function PaperSourceToggles() {
  const client = useQueryClient()
  const { message } = App.useApp()
  const prefs = useQuery({
    queryKey: ['paper-source-prefs'],
    queryFn: () => api<PaperSourcePrefsResponse>('/api/member/paper-sources'),
    retry: false,
  })
  const [draft, setDraft] = useState<{ semantic_scholar: boolean; pubmed: boolean; openalex: boolean } | null>(null)
  const items = prefs.data?.items
  const save = useMutation({
    mutationFn: (next: { semantic_scholar: boolean; pubmed: boolean; openalex: boolean }) =>
      api<PaperSourcePrefsResponse>('/api/member/paper-sources', {
        method: 'PUT',
        body: JSON.stringify({ arxiv: true, ...next }),
      }),
    onSuccess: result => {
      client.setQueryData(['paper-source-prefs'], result)
      void client.invalidateQueries({ queryKey: ['portal-profile-bundle'] })
      setDraft(null)
      void message.success('已保存联网检索论文源开关')
    },
  })
  if (prefs.isError) {
    return <div className="paper-source-toggles">
      <Alert type="warning" showIcon title="无法读取联网检索论文源开关" description={prefs.error.message}
        action={<Button size="small" onClick={() => void prefs.refetch()}>重试</Button>} />
    </div>
  }
  if (!items) return null
  const current = draft ?? {
    semantic_scholar: items.semantic_scholar,
    pubmed: items.pubmed,
    openalex: items.openalex,
  }
  const dirty =
    draft !== null &&
    (draft.semantic_scholar !== items.semantic_scholar ||
      draft.pubmed !== items.pubmed ||
      draft.openalex !== items.openalex)
  return <div className="paper-source-toggles">
    <div className="paper-source-section-title">
      <strong>联网检索启用来源</strong>
      <Typography.Text type="secondary">控制「检索与探索 → 联网检索」中默认可用及可勾选的学术库；arXiv 始终启用。</Typography.Text>
    </div>
    <div className="paper-source-switch-grid">
      <div className="paper-source-switch-row">
        <Space size={6}><span>arXiv</span><Tag color="green">始终启用</Tag></Space>
        <Switch checked disabled aria-label="启用 arXiv" />
      </div>
      <div className="paper-source-switch-row">
        <span>Semantic Scholar</span>
        <Switch
          checked={current.semantic_scholar}
          aria-label="联网检索启用 Semantic Scholar"
          onChange={semantic_scholar => setDraft({ ...current, semantic_scholar })}
        />
      </div>
      <div className="paper-source-switch-row">
        <span>OpenAlex</span>
        <Switch
          checked={current.openalex}
          aria-label="联网检索启用 OpenAlex"
          onChange={openalex => setDraft({ ...current, openalex })}
        />
      </div>
      <div className="paper-source-switch-row">
        <span>PubMed</span>
        <Switch
          checked={current.pubmed}
          aria-label="联网检索启用 PubMed"
          onChange={pubmed => setDraft({ ...current, pubmed })}
        />
      </div>
    </div>
    {dirty && <Space wrap>
      <Button type="primary" loading={save.isPending} onClick={() => save.mutate(current)}>保存来源开关</Button>
      <Button disabled={save.isPending} onClick={() => setDraft(null)}>撤销</Button>
    </Space>}
    {save.error && <Alert type="error" showIcon title={save.error.message} />}
  </div>
}

function PaperSourceSettings({ data }: { data: Connections }) {
  const client = useQueryClient()
  const { message } = App.useApp()
  const [keysDraft, setKeysDraft] = useState(() => ({
    semantic_scholar_api_key: '',
    openalex_api_key: '',
    pubmed_api_key: '',
  }))
  const [mailtoDraft, setMailtoDraft] = useState<string | null>(null)
  const [clears, setClears] = useState<PaperSourceClears>(() => emptyPaperSourceClears())
  const [testingSource, setTestingSource] = useState<PaperSourceTestKind | null>(null)
  const [testResults, setTestResults] = useState<Partial<Record<PaperSourceTestKind, { ok: boolean; detail: string }>>>({})

  const savedMailto = (data.crossref_mailto ?? '').trim()
  const draft: PaperSourceDraft = {
    ...keysDraft,
    crossref_mailto: mailtoDraft ?? savedMailto,
  }

  const resetDraft = () => {
    setKeysDraft({ semantic_scholar_api_key: '', openalex_api_key: '', pubmed_api_key: '' })
    setMailtoDraft(null)
    setClears(emptyPaperSourceClears())
  }

  const save = useMutation({
    mutationFn: () =>
      api<Connections>(endpoint + '/paper-sources', {
        method: 'PUT',
        body: JSON.stringify(buildPaperSourcesPayload(draft, clears)),
      }),
    onSuccess: result => {
      client.setQueryData(['workspace-settings'], result)
      resetDraft()
      void message.success('已保存论文来源配置，新扫描与检索将立即生效')
    },
  })

  const testSource = useMutation({
    mutationFn: (source: PaperSourceTestKind) =>
      api<{ detail: string; mode?: string }>(endpoint + '/paper-sources/test', {
        method: 'POST',
        body: JSON.stringify({ source, ...buildPaperSourcesPayload(draft, clears) }),
      }),
    onMutate: source => {
      setTestingSource(source)
      setTestResults(prev => ({ ...prev, [source]: undefined }))
    },
    onSuccess: (result, source) => {
      setTestResults(prev => ({ ...prev, [source]: { ok: true, detail: result.detail } }))
    },
    onError: (error: Error, source) => {
      setTestResults(prev => ({ ...prev, [source]: { ok: false, detail: error.message } }))
    },
    onSettled: () => setTestingSource(null),
  })

  const dirty = hasPaperSourceChanges(data, draft, clears)
  const clearResult = (source: PaperSourceTestKind) =>
    setTestResults(prev => (prev[source] ? { ...prev, [source]: undefined } : prev))

  return <Card id="paper-sources" title="论文获取来源与 API Key" className="ink-card">
    <p>arXiv 免密钥默认可用。以下凭据均为可选，填入你自己的 API Key 或联系邮箱后，扫描与联网检索会自动使用个人配额，留空则继续使用公开额度。密钥仅保存在本机工作目录，不会回显明文。</p>
    <Form layout="vertical" onFinish={() => save.mutate()}>
      {KEY_SOURCE_ITEMS.map(item => {
        const configured = Boolean(data[item.statusField])
        const pendingClear = clears[item.kind]
        const inputValue = draft[item.field]
        const probe = testResults[item.kind]
        return <div key={item.kind} className="paper-source-row">
          <div className="paper-source-row-head">
            <Space wrap size={6}>
              <label htmlFor={'paper-source-' + item.kind}><strong>{item.label}</strong></label>
              {pendingClear
                ? <Tag color="warning">保存后清除密钥</Tag>
                : configured
                  ? <Tag color="green">{item.configuredTag}</Tag>
                  : <Tag>{item.publicTag}</Tag>}
            </Space>
            <Space size={6}>
              {configured && (pendingClear
                ? <Button size="small" onClick={() => { setClears(prev => ({ ...prev, [item.kind]: false })); clearResult(item.kind) }}>撤销清除</Button>
                : <Button size="small" danger onClick={() => {
                    setKeysDraft(prev => ({ ...prev, [item.field]: '' }))
                    setClears(prev => ({ ...prev, [item.kind]: true }))
                    clearResult(item.kind)
                    save.reset()
                  }}>清除密钥</Button>)}
              <Button size="small" loading={testingSource === item.kind} disabled={testingSource !== null && testingSource !== item.kind}
                onClick={() => testSource.mutate(item.kind)}>测试连接</Button>
            </Space>
          </div>
          <Input.Password
            id={'paper-source-' + item.kind}
            aria-label={item.label}
            autoComplete="new-password"
            value={inputValue}
            placeholder={pendingClear ? '将清除当前密钥并改用公开额度' : configured ? '已配置，留空保留当前密钥；输入新值则替换' : item.placeholder}
            onChange={e => {
              const nextValue = e.target.value
              setKeysDraft(prev => ({ ...prev, [item.field]: nextValue }))
              if (nextValue.trim() && pendingClear) {
                setClears(prev => ({ ...prev, [item.kind]: false }))
              }
              clearResult(item.kind)
              save.reset()
            }}
          />
          <Typography.Text type="secondary">{item.help}</Typography.Text>
          {probe && <Alert type={probe.ok ? 'success' : 'error'} showIcon title={probe.detail} />}
        </div>
      })}

      <div className="paper-source-row">
        <div className="paper-source-row-head">
          <Space wrap size={6}>
            <label htmlFor="paper-source-crossref"><strong>Crossref / OA 礼貌邮箱（mailto）</strong></label>
            {savedMailto ? <Tag color="green">已启用礼貌池</Tag> : <Tag>默认公共池</Tag>}
          </Space>
          <Button size="small" loading={testingSource === 'crossref'} disabled={testingSource !== null && testingSource !== 'crossref'}
            onClick={() => testSource.mutate('crossref')}>测试连接</Button>
        </div>
        <Input
          id="paper-source-crossref"
          aria-label="Crossref / OA 礼貌邮箱"
          type="email"
          value={draft.crossref_mailto}
          placeholder="选填，例如 researcher@university.edu（用于 Crossref / Unpaywall / PMC / OpenAlex）"
          onChange={e => {
            setMailtoDraft(e.target.value)
            clearResult('crossref')
            save.reset()
          }}
        />
        <Typography.Text type="secondary">Crossref 与 Unpaywall / PMC 无需 API Key，填写有效联系邮箱后将自动进入 Polite Pool 并提升稳定性。</Typography.Text>
        {testResults.crossref && <Alert type={testResults.crossref.ok ? 'success' : 'error'} showIcon title={testResults.crossref.detail} />}
      </div>

      <Space wrap>
        <Button type="primary" htmlType="submit" disabled={!dirty} loading={save.isPending}>保存论文来源配置</Button>
        {dirty && <Button disabled={save.isPending} onClick={() => {
          resetDraft()
          save.reset()
        }}>撤销修改</Button>}
      </Space>
      {save.error && <Alert type="error" showIcon title={save.error.message} />}
    </Form>
    <PaperSourceToggles />
  </Card>
}

function DesktopDiagnostics() {
  const probe = useQuery({ queryKey: ['local-services'], queryFn: probeLocalServices, retry: false })
  return <Card title="本机服务状态" extra={<Button loading={probe.isFetching} onClick={() => void probe.refetch()}>刷新</Button>}>
    {probe.error && <Alert type="error" title={probe.error.message} />}
    {probe.data && <Descriptions column={1} items={[
      { key: 'api', label: '后端 API', children: probe.data.backend.detail },
      { key: 'ollama', label: '本机 Ollama', children: probe.data.ollama.detail },
      { key: 'zotero', label: '本机 Zotero', children: probe.data.zotero.detail },
    ]} />}
  </Card>
}

export default function RadarSettingsPage() {
  const [params, setParams] = useSearchParams()
  const { hash } = useLocation()
  const [updateOpen, setUpdateOpen] = useState(false)
  const tab = params.get('tab') ?? 'general'
  const settings = useQuery({ queryKey: ['workspace-settings'], queryFn: () => api<Connections>(endpoint), retry: false })
  const data = settings.data
  useEffect(() => {
    if (!data || !hash) return
    const target = document.getElementById(hash.slice(1))
    if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [data, hash, tab])
  return <div className="radar-panel radar-settings">
    <div className="radar-settings-heading">
      <Typography.Title level={2}>设置</Typography.Title>
      {isTauriDesktop() && <Button onClick={() => setUpdateOpen(true)}>检查更新</Button>}
    </div>
    {updateOpen && <Modal title="检查更新" width={560} open footer={null} onCancel={() => setUpdateOpen(false)}>
      <DesktopUpdateDetails />
    </Modal>}
    {settings.isPending && <Spin />}
    {settings.error && <Alert type="error" title={settings.error.message} action={<Button onClick={() => void settings.refetch()}>重试</Button>} />}
    {settings.error && isTauriDesktop() && <DesktopDiagnostics />}
    {data && <Tabs activeKey={(isManagedWorkspace() ? ['general','appearance','connections','delivery'] : ['general','appearance','connections']).includes(tab) ? tab : 'general'}
      onChange={key => setParams(key === 'general' ? {} : { tab: key }, { replace: true })} items={[
      { key: 'general', label: '通用', children: <div className="radar-panel">
        <GeneralSettings />
      </div> },
      ...(isManagedWorkspace() ? [{ key: 'delivery', label: '推送与资讯源', children: <DeliverySettings /> }] : []),
      { key: 'appearance', label: '外观', children: <AppearanceSettings /> },
      { key: 'connections', label: '连接', children: <div className="radar-panel"><LocalModelSetup /><ModelSettings data={data} /><PaperSourceSettings data={data} /><ZoteroConnection data={data} /><FeishuConnectionCard data={data} /><ServiceStatus provider={data.llm_provider} /></div> },
    ]} />}
  </div>
}
