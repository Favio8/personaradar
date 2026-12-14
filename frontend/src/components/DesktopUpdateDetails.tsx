import { Alert, Button, Progress, Space, Spin, Typography } from 'antd'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  cancelDesktopUpdate,
  checkDesktopUpdate,
  getDesktopUpdateStatus,
  installDesktopUpdate,
  openReleasePage,
  openWebsitePage,
  revealDesktopUpdate,
  startDesktopUpdate,
  type DesktopUpdateProgress,
} from '../desktopBridge'
import Markdown from './Markdown'
import { DisclosureChevron } from './DisclosureChevron'
import { formatBytes, formatSpeed, normalizeReleaseNotes } from './desktopUpdateFormat'
import './DesktopUpdateDetails.css'

const ACTIVE_PHASES = new Set(['preparing', 'downloading', 'verifying', 'installing'])

function sourceSuffix(source?: string | null): string {
  if (source === 'modelscope') return '（国内加速镜像）'
  if (source === 'github') return '（GitHub）'
  return ''
}

function phaseLabel(progress: DesktopUpdateProgress): string {
  switch (progress.phase) {
    case 'preparing':
      return '正在连接并校验发布签名…'
    case 'downloading':
      return `正在下载安装包${sourceSuffix(progress.source)}…`
    case 'verifying':
      return '正在校验 SHA-256 完整性…'
    case 'installing':
      return '正在准备安装…'
    default:
      return ''
  }
}

export default function DesktopUpdateDetails() {
  const queryClient = useQueryClient()
  const check = useQuery({
    queryKey: ['desktop-update'],
    queryFn: checkDesktopUpdate,
    retry: false,
    staleTime: 30_000,
  })
  const progressQuery = useQuery({
    queryKey: ['desktop-update-progress'],
    queryFn: getDesktopUpdateStatus,
    retry: false,
    refetchInterval: query => {
      const phase = query.state.data?.phase
      return phase && ACTIVE_PHASES.has(phase) ? 250 : false
    },
  })

  const startDownload = useMutation({
    mutationFn: startDesktopUpdate,
    onSuccess: data => {
      queryClient.setQueryData(['desktop-update-progress'], data)
    },
  })
  const cancelDownload = useMutation({
    mutationFn: cancelDesktopUpdate,
    onSuccess: data => {
      queryClient.setQueryData(['desktop-update-progress'], data)
    },
  })
  const installNow = useMutation({
    mutationFn: installDesktopUpdate,
    onSuccess: () => {
      void progressQuery.refetch()
    },
  })
  const revealFile = useMutation({ mutationFn: revealDesktopUpdate })
  const releasePage = useMutation({ mutationFn: openReleasePage })
  const websitePage = useMutation({ mutationFn: openWebsitePage })

  const release = check.data
  const progress = progressQuery.data
  const sameTag = Boolean(release?.tag ? progress?.tag === release.tag : progress && ACTIVE_PHASES.has(progress.phase))
  const activeProgress = sameTag ? progress : undefined
  const phase = activeProgress?.phase ?? 'idle'
  const notes = normalizeReleaseNotes(release?.notes)
  const isBusyDownload = phase === 'preparing' || phase === 'downloading' || phase === 'verifying'
  const speedText = formatSpeed(activeProgress?.speed_bps)
  const sizeText = activeProgress && activeProgress.downloaded > 0
    ? activeProgress.total
      ? `${formatBytes(activeProgress.downloaded)} / ${formatBytes(activeProgress.total)}`
      : formatBytes(activeProgress.downloaded)
    : ''
  const statsText = [sizeText, speedText].filter(Boolean).join(' · ')
  const progressPercent = phase === 'verifying'
    ? 100
    : Math.max(0, Math.min(100, Math.round(activeProgress?.percent ?? 0)))

  if (check.isPending && !isBusyDownload && phase !== 'ready' && phase !== 'installing') {
    return <p role="status"><Spin size="small" /> 正在检查更新…</p>
  }

  return <div className="desktop-update-details">
    {check.error && <Alert type="warning" showIcon title={check.error.message}
      action={<Space wrap>
        <Button size="small" loading={check.isFetching} onClick={() => void check.refetch()}>重试</Button>
        <Button size="small" onClick={() => websitePage.mutate()}>官网下载</Button>
        <Button size="small" onClick={() => releasePage.mutate()}>GitHub 发布页</Button>
      </Space>} />}
    {release && <>
      <div className="desktop-update-version-row">
        <Typography.Text type="secondary">当前版本 {release.current_version}</Typography.Text>
        {release.tag && release.latest_version && (
          <span className="desktop-update-badge">新版本 {release.latest_version}</span>
        )}
      </div>
      {release.status === 'current' && <p className="desktop-update-status-line" role="status">已是最新版本</p>}
      {release.status === 'unpublished' && <p className="desktop-update-status-line" role="status">发布渠道暂无可下载版本</p>}
      {release.status === 'installer_missing' && <>
        <p className="desktop-update-status-line" role="status">
          版本 {release.latest_version} 已发布，可到发布页查看 Windows 安装包。
          <Button type="link" size="small" onClick={() => releasePage.mutate()}>打开发布页</Button>
        </p>
        {notes && <div className="desktop-update-notes" role="region" aria-label="版本变更">
          <Markdown>{notes}</Markdown>
        </div>}
      </>}
      {release.tag && <>
        {notes && <div className="desktop-update-notes" role="region" aria-label="版本变更">
          <Markdown>{notes}</Markdown>
        </div>}
        {release.sha256 && <details className="desktop-update-checksum">
          <summary><DisclosureChevron /><span>安装包 SHA-256</span></summary>
          <Typography.Text code copyable>{release.sha256}</Typography.Text>
        </details>}

        {isBusyDownload && activeProgress && <div className="desktop-update-progress" role="status" aria-live="polite">
          <div className="desktop-update-progress-meta">
            <span>{phaseLabel(activeProgress)}</span>
            {statsText && <span className="desktop-update-progress-stats">{statsText}</span>}
          </div>
          <Progress percent={progressPercent} status="active" strokeColor="#B5382A" size="small" />
        </div>}

        {phase === 'ready' && <Alert
          type="success"
          showIcon
          title={`v${release.latest_version} 安装包已就绪并通过 SHA-256 校验`}
        />}

        {phase === 'installing' && <Alert
          type="info"
          showIcon
          title="正在退出并自动安装更新，完成后将自动重启 PersonaRadar…"
        />}

        {phase === 'cancelled' && <Alert type="warning" showIcon title="已取消下载，可随时重新开始。" />}

        {(phase === 'error' || startDownload.error) && <Alert
          type="error"
          showIcon
          title={activeProgress?.error || startDownload.error?.message || '安装包下载失败，请重试'}
        />}

        <Space wrap>
          {(phase === 'idle' || phase === 'error' || phase === 'cancelled') && <>
            <Button
              type="primary"
              loading={startDownload.isPending}
              onClick={() => { if (release.tag) startDownload.mutate(release.tag) }}
            >
              {phase === 'error' || phase === 'cancelled' ? '重新下载更新' : '立即下载更新'}
            </Button>
            <Button onClick={() => websitePage.mutate()}>官网下载</Button>
            <Button onClick={() => releasePage.mutate()}>GitHub 发布页</Button>
          </>}

          {isBusyDownload && <>
            <Button
              disabled={phase === 'verifying'}
              loading={cancelDownload.isPending}
              onClick={() => cancelDownload.mutate()}
            >
              取消下载
            </Button>
            <Button onClick={() => websitePage.mutate()}>官网下载</Button>
            <Button onClick={() => releasePage.mutate()}>GitHub 发布页</Button>
          </>}

          {phase === 'ready' && <>
            <Button
              type="primary"
              loading={installNow.isPending}
              onClick={() => installNow.mutate()}
            >
              立即重启并安装
            </Button>
            <Button loading={revealFile.isPending} onClick={() => revealFile.mutate()}>
              打开安装包目录
            </Button>
          </>}

          {phase === 'installing' && <Button type="primary" loading disabled>正在安装更新…</Button>}
        </Space>
      </>}
    </>}
    {cancelDownload.error && <Alert type="error" showIcon title={cancelDownload.error.message} />}
    {installNow.error && <Alert type="error" showIcon title={installNow.error.message} />}
    {revealFile.error && <Alert type="error" showIcon title={revealFile.error.message} />}
    {releasePage.error && <Alert type="error" showIcon title={releasePage.error.message} />}
    {websitePage.error && <Alert type="error" showIcon title={websitePage.error.message} />}
  </div>
}
