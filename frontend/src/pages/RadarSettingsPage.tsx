import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Card, Collapse, Descriptions, Form, Input, Modal, Select, Segmented, Space, Spin, Tabs, Typography } from 'antd'
import { RightOutlined } from '@ant-design/icons'
import '../components/feed/feedLayouts.css'
import { useAppearance, type FeedLayout, type Palette, type Motion } from '../components/appearance'
import { api } from '../api'
import LocalModelSetup from '../components/LocalModelSetup'
import { LOCAL_MODELS_KEY } from '../components/modelReadiness'
import DesktopUpdateDetails from '../components/DesktopUpdateDetails'
import DeliverySettings from '../components/DeliverySettings'
import { isManagedWorkspace, isTauriDesktop, probeLocalServices } from '../desktopBridge'
import { collectionOptions, loadZoteroCollections, zoteroModeLabel, zoteroReasonText } from '../components/zoteroDisplay'
import type { ZoteroCollectionsResponse, ZoteroMode, ZoteroSettings } from '../types'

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
  zotero_mode: ZoteroMode
  zotero_local_base_url: string
  zotero_library_id: string
  zotero_key_set: boolean
}
interface ModelFields { base_url: string; model: string; vision_model?: string; api_key?: string }
interface WebFields { library_id?: string; api_key?: string }
const endpoint = '/api/member/workspace-settings'
const required = [{ required: true, whitespace: true, message: '请填写此项' }]
const collectionsQuery = { queryKey: ['zotero-collections'], queryFn: loadZoteroCollections, retry: false }

function ModelSettings({ data }: { data: Connections }) {
  const [provider, setProvider] = useState(data.llm_provider)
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
      method: 'PUT', body: JSON.stringify({ ...fields, provider, api_key: fields.api_key || undefined }),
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
      method: 'POST', body: JSON.stringify({ ...fields, provider, api_key: fields.api_key || undefined }),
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
  const folders = useQuery(collectionsQuery)
  const library = folders.data
  const authorize = useMutation({
    mutationFn: () => api('/api/member/zotero/authorize-local', { method: 'POST' }),
    onSuccess: () => folders.refetch(),
  })
  const reason = library?.can_read && zoteroReasonText(library.reason_code)
  return <Card title="资料库连接" className="ink-card" extra={<Button onClick={() => void folders.refetch()} loading={folders.isFetching}>重新检测</Button>}>
    {(folders.error || authorize.error) && <Alert type="error" title={(folders.error || authorize.error)?.message} />}
    <p role="status">{libraryStatus(library)}</p>
    {reason && <Alert type="info" showIcon title={reason} />}
    {!!library?.items.length && <Collapse ghost expandIcon={({isActive}) => <RightOutlined rotate={isActive ? 90 : 0} />}
      items={[{ key: 'folders', label: '查看文件夹', children: <ul>{library.items.map(item => <li key={item.key}>{item.path}</li>)}</ul> }]} />}
    {library?.mode === 'local' && library.can_read && (library.can_write || library.reason_code === 'unauthorized') &&
      <Space direction="vertical">
        <Button loading={authorize.isPending} onClick={() => authorize.mutate()}>
          {library.can_write ? '重新授权本地写入' : '授权本地写入'}
        </Button>
        <Typography.Text type="secondary">在 Zotero 的确认窗口选择「始终允许」，可一次授权保存条目和阅读笔记。</Typography.Text>
      </Space>}
  </Card>
}

function ZoteroConnection({ data }: { data: Connections }) {
  const [mode, setMode] = useState(data.zotero_mode)
  const [form] = Form.useForm<WebFields>()
  const client = useQueryClient()
  const { message } = App.useApp()
  const save = useMutation({
    mutationFn: (fields: WebFields) => api<Connections>(endpoint + '/zotero', {
      method: 'PUT', body: JSON.stringify(mode === 'web' ? { ...fields, mode, api_key: fields.api_key || undefined } : { mode }),
    }),
    onSuccess: async result => {
      client.setQueryData(['workspace-settings'], result)
      form.setFieldValue('api_key', undefined)
      await Promise.all(['zotero-settings', 'zotero-collections'].map(key => client.invalidateQueries({ queryKey: [key] })))
      void message.success('已保存 Zotero 连接配置')
    },
  })
  return <div className="radar-panel"><Card title="Zotero 连接" className="ink-card">
    <Form layout="vertical" form={form} initialValues={{ library_id: data.zotero_library_id }} onFinish={values => save.mutate(values)}>
      <Form.Item label="连接方式"><Select aria-label="连接方式" value={mode} onChange={setMode} options={
        (['local', 'web', 'disabled'] as const).map(value => ({ value, label: zoteroModeLabel(value) }))
      } /></Form.Item>
      {mode === 'local' && <p>本地服务地址 <code>{data.zotero_local_base_url}</code></p>}
      {mode === 'web' && <>
        <Alert type="info" title="归档时，论文元数据、笔记和可下载的 PDF 将发送至所选 Zotero Web 个人库。" />
        <Form.Item name="library_id" label="个人库 ID" rules={required}><Input inputMode="numeric" /></Form.Item>
        <Form.Item name="api_key" label="Zotero Web API Key"><Input.Password autoComplete="new-password" placeholder={data.zotero_key_set ? '已配置，留空保留当前密钥' : '输入个人库密钥'} /></Form.Item>
      </>}
      <Button type="primary" htmlType="submit" loading={save.isPending}>保存连接配置</Button>
      {save.error && <Alert type="error" title={save.error.message} />}
    </Form>
  </Card>{mode === data.zotero_mode && mode !== 'disabled' && <ZoteroPreferences />}</div>
}

function ServiceStatus() {
  const health = useQuery({ queryKey: ['backend-health'], queryFn: () => api('/health'), retry: false })
  const model = useQuery({ queryKey: ['configured-model-status'], queryFn: () => api<{ detail: string }>(endpoint + '/model/test', { method: 'POST' }), retry: false })
  const library = useQuery(collectionsQuery)
  return <Card title="服务状态" className="ink-card" extra={<Button
    loading={health.isFetching || model.isFetching || library.isFetching}
    onClick={() => void Promise.all([health.refetch(), model.refetch(), library.refetch()])}>刷新</Button>}>
    <Descriptions column={1} items={[
      { key: 'api', label: '后端 API', children: health.error?.message ?? (health.isSuccess ? '在线' : '检测中…') },
      { key: 'model', label: '当前大模型', children: model.error?.message ?? model.data?.detail ?? '检测中…' },
      { key: 'library', label: 'Zotero', children: library.error?.message ?? libraryStatus(library.data) },
    ]} />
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
  const [updateOpen, setUpdateOpen] = useState(false)
  const tab = params.get('tab') ?? 'general'
  const settings = useQuery({ queryKey: ['workspace-settings'], queryFn: () => api<Connections>(endpoint), retry: false })
  const data = settings.data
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
    {data && <Tabs destroyOnHidden activeKey={(isManagedWorkspace() ? ['general','appearance','connections','delivery'] : ['general','appearance','connections']).includes(tab) ? tab : 'general'}
      onChange={key => setParams(key === 'general' ? {} : { tab: key }, { replace: true })} items={[
      { key: 'general', label: '通用', children: <div className="radar-panel">
        <GeneralSettings />
      </div> },
      ...(isManagedWorkspace() ? [{ key: 'delivery', label: '推送与资讯源', children: <DeliverySettings /> }] : []),
      { key: 'appearance', label: '外观', children: <AppearanceSettings /> },
      { key: 'connections', label: '连接', children: <div className="radar-panel"><LocalModelSetup /><ModelSettings data={data} /><ZoteroConnection data={data} /><ServiceStatus /></div> },
    ]} />}
  </div>
}
