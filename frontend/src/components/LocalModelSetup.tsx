import { App, Button, Card, Progress, Space, Tag } from 'antd'
import { DownloadOutlined, FileTextOutlined, PauseOutlined, ReloadOutlined, SettingOutlined } from '@ant-design/icons'
import { Link } from 'react-router-dom'
import { canOpenWorkspaceLogs, isManagedWorkspace, openWorkspaceLogs } from '../desktopBridge'
import { useModelReadiness } from './modelReadiness'

type Setup = ReturnType<typeof useModelReadiness>

/** Status, progress and the actions that move the local model toward "ready". */
export function ModelReadinessBody({ setup, showSettingsLink = true }: { setup: Setup; showSettingsLink?: boolean }) {
  const { message } = App.useApp()
  const { readiness, change, recheck, checking, status } = setup
  const state = readiness.state
  const download = (action: 'download' | 'pause') => change.mutate(action, { onError: error => message.error(error.message) })
  const engineDown = status.data?.available === false
  return <div className="ink-model-body">
    <div className="ink-model-line" role="status">
      <span className="ink-chip" data-tone={state === 'ready' ? 'ok' : state === 'downloading' || state === 'checking' ? 'active'
        : state === 'failed' || state === 'custom_failed' || state === 'engine_offline' ? 'error' : 'warn'}>{readiness.title}</span>
      {readiness.progressLabel && <span className="ink-step-muted">{readiness.progressLabel}</span>}
    </div>
    {state === 'downloading' && readiness.percent !== undefined && <Progress percent={readiness.percent} size="small" />}
    {readiness.detail && <p className="ink-model-detail">{readiness.detail}</p>}
    {readiness.visionNote && <p className="ink-model-detail">{readiness.visionNote}</p>}
    <Space wrap size={8}>
      {state === 'needs_download' && <Button type="primary" icon={<DownloadOutlined />} loading={change.isPending}
        onClick={() => download('download')}>下载官方模型</Button>}
      {state === 'downloading' && <Button icon={<PauseOutlined />} loading={change.isPending}
        onClick={() => download('pause')}>暂停下载</Button>}
      {state === 'paused' && <Button type="primary" icon={<DownloadOutlined />} loading={change.isPending}
        onClick={() => download('download')}>继续下载</Button>}
      {state === 'failed' && <Button type="primary" icon={<ReloadOutlined />} loading={change.isPending}
        disabled={engineDown} onClick={() => download('download')}>重试下载</Button>}
      {state !== 'downloading' && state !== 'ready' && <Button icon={<ReloadOutlined />} loading={checking}
        onClick={() => void recheck()}>重新检测</Button>}
      {(state === 'failed' || state === 'engine_offline') && canOpenWorkspaceLogs() && <Button icon={<FileTextOutlined />}
        onClick={() => void openWorkspaceLogs().catch((error: unknown) => message.error(error instanceof Error ? error.message : '无法打开启动日志'))}>
        打开启动日志</Button>}
      {state === 'ready' && !showSettingsLink && status.data?.models.some(model => !model.installed) &&
        <Button icon={<DownloadOutlined />} loading={change.isPending} onClick={() => download('download')}>补全官方模型</Button>}
      {showSettingsLink && state !== 'ready' && <Link to="/settings?tab=connections" className="ink-inline-link">
        <SettingOutlined aria-hidden /> {readiness.usesCustomService ? '检查模型设置' : '使用其他模型或兼容服务'}</Link>}
    </Space>
  </div>
}

/** Settings card for the desktop-managed MiniCPM install. */
export default function LocalModelSetup() {
  const setup = useModelReadiness()
  if (!isManagedWorkspace()) return null
  const models = setup.status.data?.models ?? []
  return <Card className="ink-card" title="本地 MiniCPM 模型" extra={setup.status.data?.engine === 'bundled'
    ? '内置 Ollama' : setup.status.data?.engine === 'system' ? '系统 Ollama' : undefined}>
    {models.length > 0 && <Space wrap size={[12, 6]} className="ink-model-list">
      {models.map(model => <span key={model.name}><Tag color={model.installed ? 'success' : undefined}>
        {model.installed ? '已安装' : '待下载'}</Tag>{model.name}</span>)}
    </Space>}
    <ModelReadinessBody setup={setup} showSettingsLink={false} />
  </Card>
}
