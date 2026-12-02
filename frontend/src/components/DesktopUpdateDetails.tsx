import { Alert, Button, Space, Spin, Typography } from 'antd'
import { useMutation, useQuery } from '@tanstack/react-query'
import { checkDesktopUpdate, openDesktopUpdate } from '../desktopBridge'

export default function DesktopUpdateDetails() {
  const check = useQuery({
    queryKey: ['desktop-update'], queryFn: checkDesktopUpdate, retry: false,
    staleTime: 0, refetchOnMount: 'always',
  })
  const download = useMutation({ mutationFn: openDesktopUpdate })
  const release = check.data
  if (check.isPending) return <p role="status"><Spin size="small" /> 正在检查更新…</p>
  return <div className="desktop-update-details">
    {check.error && <Alert type="error" showIcon title={check.error.message}
      action={<Button size="small" onClick={() => void check.refetch()}>重试</Button>} />}
    {release && <>
      <Typography.Text type="secondary">当前版本 {release.current_version}</Typography.Text>
      {release.status === 'current' && <p role="status">已是最新版本</p>}
      {release.status === 'unpublished' && <p role="status">发布渠道暂无可下载版本</p>}
      {release.status === 'installer_missing' && <p role="status">版本 {release.latest_version} 已发布，Windows 安装包尚未提供。</p>}
      {release.tag && <>
        <p><strong>新版本 {release.latest_version}</strong></p>
        {release.notes && <pre className="desktop-update-notes" aria-label="版本变更">{release.notes}</pre>}
        {release.sha256 && <details><summary>安装包 SHA-256</summary>
          <Typography.Text code copyable>{release.sha256}</Typography.Text>
        </details>}
        <Space wrap><Button type="primary" loading={download.isPending}
          onClick={() => { if (release.tag) download.mutate(release.tag) }}>下载 Windows 安装包</Button></Space>
      </>}
    </>}
    {download.error && <Alert type="error" showIcon title={download.error.message} />}
  </div>
}
