import { useEffect, useRef, useState, type ReactNode } from 'react'
import { ArrowLeftOutlined, BellOutlined, CloudDownloadOutlined, ExperimentOutlined, ExportOutlined, FolderOpenOutlined, PoweroffOutlined, RadarChartOutlined } from '@ant-design/icons'
import { Alert, Button } from 'antd'
import { useMutation, useQuery } from '@tanstack/react-query'
import { api } from '../api'
import { readRuntimeStatus, serviceWaitText, trayAction } from '../desktopBridge'
import type { ZoteroStatusResponse } from '../types'
import { LOCAL_MODELS_PATH, type LocalModelStatus } from './modelReadiness'
import DesktopUpdateDetails from './DesktopUpdateDetails'
import { noticeEndpoint, type DeliveryInboxState } from './deliveryHelpers'
import InkSealMark from './BrandMark'
import './TrayPanel.css'

interface RecentScan {
  status: string
  phases: { papers: { published?: number } }
}

const scanLabels: Record<string, string> = {
  queued: '已排队', waiting_for_worker: '等待任务服务', running: '扫描中', cancel_requested: '正在停止',
  prepared: '已准备，待推送', completed: '已完成', partial: '部分完成', cancelled: '已停止', failed: '扫描失败', expired: '扫描超时',
}

function StatusRow({ title, detail, icon, tone }: {
  title: string; detail: string; icon: ReactNode; tone: 'ready' | 'busy' | 'idle'
}) {
  return <div className="tray-status-row">
    <span className="tray-status-icon" aria-hidden>{icon}</span>
    <div><strong>{title}</strong><span>{detail}</span></div>
    <i className="tray-status-dot" data-tone={tone} aria-hidden />
  </div>
}

export default function TrayPanel() {
  const [focused, setFocused] = useState(() => document.hasFocus())
  const [updates, setUpdates] = useState(false)
  const runtime = useQuery({
    queryKey: ['tray-runtime'], queryFn: readRuntimeStatus, enabled: focused, retry: false,
    refetchInterval: query => query.state.data?.phase === 'ready' && query.state.data.background_status !== 'starting' ? 8000 : 1200,
  })
  const ready = runtime.data?.phase === 'ready' || runtime.data?.phase === 'external'
  const scanWait = serviceWaitText(runtime.data, 'worker')
  const active = focused && ready
  const scan = useQuery({
    queryKey: ['tray-scan'], queryFn: () => api<RecentScan | null>('/api/member/radar/scans/latest'),
    enabled: active, retry: false, refetchInterval: 2500,
  })
  const model = useQuery({
    queryKey: ['tray-model'], queryFn: () => api<LocalModelStatus>(LOCAL_MODELS_PATH),
    enabled: active && runtime.data?.phase === 'ready', retry: false, refetchInterval: 10_000,
  })
  const zotero = useQuery({
    queryKey: ['tray-zotero'], queryFn: () => api<ZoteroStatusResponse>('/api/member/zotero/status'),
    enabled: active, retry: false, staleTime: 0, refetchInterval: 60_000,
  })
  const inbox = useQuery({
    queryKey: ['tray-delivery-notices'], queryFn: () => api<DeliveryInboxState>(noticeEndpoint),
    enabled: active && runtime.data?.phase === 'ready', retry: false, refetchInterval: 8_000,
  })
  const action = useMutation({
    mutationFn: trayAction,
    onSuccess: (_, command) => { if (command === 'scan') void scan.refetch() },
  })
  const refetchRef = useRef({ runtime: runtime.refetch, scan: scan.refetch, zotero: zotero.refetch, ready })
  useEffect(() => {
    refetchRef.current = { runtime: runtime.refetch, scan: scan.refetch, zotero: zotero.refetch, ready }
  })

  useEffect(() => {
    const focus = () => {
      setFocused(true)
      void refetchRef.current.runtime()
      if (refetchRef.current.ready) {
        void refetchRef.current.scan()
        void refetchRef.current.zotero()
      }
    }
    const blur = () => { setFocused(false); setUpdates(false) }
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') void trayAction('hide').catch(() => undefined) }
    window.addEventListener('focus', focus)
    window.addEventListener('blur', blur)
    window.addEventListener('keydown', escape)
    return () => {
      window.removeEventListener('focus', focus)
      window.removeEventListener('blur', blur)
      window.removeEventListener('keydown', escape)
    }
  }, [])

  const scanStatus = scan.data?.status ?? ''
  const scanning = ['queued', 'waiting_for_worker', 'running', 'cancel_requested'].includes(scanStatus)
  const scanCount = scan.data?.phases.papers.published
  const scanDetail = scan.error ? '读取失败' : scan.data
    ? [scanLabels[scanStatus] ?? scanStatus, scanCount === undefined ? '' : '新增 ' + scanCount + ' 篇'].filter(Boolean).join(' · ')
    : scan.isSuccess ? '暂无扫描记录' : '等待工作台'
  const modelDetail = model.data?.phase === 'downloading' ? '正在下载模型'
    : model.data?.configured_text_ready ? '文本模型已就绪'
    : model.data?.configured_text_ready === false ? '本地模型待连接'
    : model.data?.available ? '自定义模型 · 查看主窗口'
    : model.isError || model.data ? '模型服务不可用' : '等待工作台'
  const zoteroDetail = zotero.data?.can_write ? '已连接，可写入分类'
    : zotero.data?.mode === 'disabled' ? '已关闭'
    : zotero.data?.can_read ? '可读取，待写入授权'
    : zotero.isError || zotero.data ? '等待连接' : '等待工作台'

  return <main className="tray-surface">
    <header className="tray-header">
      {updates && <Button type="text" size="small" aria-label="返回托盘概览" icon={<ArrowLeftOutlined />} onClick={() => setUpdates(false)} />}
      <InkSealMark className="tray-brand-mark" />
      <div className="tray-header-copy">
        <strong>{updates ? '检查更新' : 'PersonaRadar'}</strong>
        {!updates && <span>端侧科研雷达</span>}
      </div>
    </header>
    <div className="tray-content">
      {updates ? <DesktopUpdateDetails /> : <div className="tray-status-stack">
        <StatusRow icon={<RadarChartOutlined />} title="最近扫描" detail={scanDetail}
          tone={scanning || scanStatus === 'partial' ? 'busy' : scanStatus === 'completed' ? 'ready' : 'idle'} />
        <StatusRow icon={<ExperimentOutlined />} title="科研模型" detail={modelDetail} tone={model.data?.configured_text_ready ? 'ready' : model.data?.phase === 'downloading' ? 'busy' : 'idle'} />
        <StatusRow icon={<FolderOpenOutlined />} title="Zotero 资料库" detail={zoteroDetail} tone={zotero.data?.can_write ? 'ready' : 'idle'} />
      </div>}
      {action.error && <Alert type="error" showIcon title={action.error.message} />}
    </div>
    <footer className="tray-actions">
      <Button type="primary" icon={<ExportOutlined />} onClick={() => action.mutate('open')}>打开主窗口</Button>
      <Button icon={<RadarChartOutlined />} disabled={!ready || scanning || Boolean(scanWait)} title={scanWait}
        loading={action.isPending && action.variables === 'scan'} onClick={() => action.mutate('scan')}>立即扫描</Button>
      <Button type="text" icon={<BellOutlined />} disabled={!ready} onClick={() => action.mutate('inbox')}>
        消息记录{inbox.data?.unread ? ` · ${inbox.data.unread} 未读` : ''}
      </Button>
      <Button type="text" icon={<CloudDownloadOutlined />} onClick={() => setUpdates(true)}>检查更新</Button>
      <Button type="text" danger aria-label="退出" icon={<PoweroffOutlined />} onClick={() => action.mutate('quit')}>退出</Button>
    </footer>
  </main>
}
