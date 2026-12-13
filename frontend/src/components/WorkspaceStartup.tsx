import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Space, Typography } from 'antd'
import { isTauriDesktop, openWorkspaceLogs, readRuntimeStatus, restartWorkspace, type RuntimeStatus } from '../desktopBridge'
import InkSealMark from './BrandMark'
import DesktopControls from './DesktopControls'
import { WorkspaceRuntime } from './workspaceRuntime'
import { finishStartupPreview } from '../startupPreview'

export default function WorkspaceStartup({ children }: { children: ReactNode }) {
  const desktop = isTauriDesktop()
  const client = useQueryClient()
  const { message } = App.useApp()
  const [mountedOnce, setMountedOnce] = useState(false)
  const prevRef = useRef<{ phase?: RuntimeStatus['phase']; base?: string }>({})
  const runtime = useQuery({
    queryKey: ['desktop-runtime'],
    queryFn: async () => {
      const status = await readRuntimeStatus()
      if (status.phase === 'ready' || status.phase === 'external') setMountedOnce(true)
      return status
    },
    enabled: desktop,
    retry: false,
    refetchInterval: q => q.state.data?.phase === 'external' ? false
      : q.state.data?.phase === 'ready' && q.state.data.background_status !== 'starting' ? 5000 : 500,
  })
  const retry = useMutation({
    mutationFn: restartWorkspace,
    onSettled: () => runtime.refetch(),
  })
  const phase = runtime.data?.phase
  const base = runtime.data?.base
  const failed = phase === 'failed' || runtime.isError
  useEffect(() => {
    const prev = prevRef.current
    const baseChanged = Boolean(prev.base && base && prev.base !== base)
    const recovered = (prev.phase === 'failed' || prev.phase === 'starting') && phase === 'ready'
    if (baseChanged || recovered) {
      void client.invalidateQueries({
        predicate: query => query.queryKey[0] !== 'desktop-runtime',
      })
    }
    if (phase !== undefined || base !== undefined) {
      prevRef.current = { phase, base: base ?? prev.base }
    }
  }, [phase, base, client])
  useEffect(() => {
    if (failed || phase === 'external') finishStartupPreview()
    if (phase === 'ready') {
      // Release the live UI even if its first request fails or navigation changes.
      const fallback = window.setTimeout(finishStartupPreview, 5_000)
      return () => window.clearTimeout(fallback)
    }
  }, [failed, phase])
  if (!desktop || phase === 'ready' || phase === 'external') {
    return <WorkspaceRuntime.Provider value={runtime.data}>{children}</WorkspaceRuntime.Provider>
  }
  if (mountedOnce) {
    return (
      <WorkspaceRuntime.Provider value={runtime.data}>
        <div style={{ position: 'fixed', top: 32, left: '50%', transform: 'translateX(-50%)', zIndex: 1100, width: 'min(620px, calc(100vw - 24px))' }}>
          <Alert
            type="warning"
            showIcon
            title="本地工作台连接中断，已保留当前页面内容"
            description={retry.error?.message ?? runtime.data?.detail ?? runtime.error?.message}
            action={
              <Space wrap>
                <Button size="small" type="primary" onClick={() => retry.mutate()} loading={retry.isPending}>重新连接</Button>
                <Button size="small" onClick={() => void openWorkspaceLogs().catch((error: unknown) => message.error(error instanceof Error && error.message ? error.message : '无法打开日志目录'))}>查看日志</Button>
              </Space>
            }
          />
        </div>
        {children}
      </WorkspaceRuntime.Provider>
    )
  }
  return <><DesktopControls /><main className="desktop-startup">
    <div className="desktop-startup-card">
      <div className="desktop-startup-brand">
        <InkSealMark className="desktop-startup-mark" />
        <div>
          <Typography.Title level={2}>PersonaRadar</Typography.Title>
          <span className="desktop-startup-sub">本地科研情报与多模态精读智能体</span>
        </div>
      </div>
      {failed ? <Alert type="error" showIcon title="本地工作台未能启动"
        description={<>{retry.error?.message ?? runtime.data?.detail ?? runtime.error?.message}{runtime.data?.logs && <p>启动日志 · {runtime.data.logs}</p>}</>}
        action={<Space wrap><Button onClick={() => retry.mutate()} loading={retry.isPending}>重新启动</Button>
          <Button onClick={() => void openWorkspaceLogs().catch((error: unknown) => message.error(error instanceof Error && error.message ? error.message : '无法打开日志目录'))}>打开启动日志</Button>
        </Space>} /> :
        <div className="desktop-startup-status" role="status">
          <div className="desktop-startup-bar" aria-hidden="true"><span /></div>
          <p>{runtime.data?.detail || '正在打开个人工作台…'}</p>
        </div>}
    </div>
  </main></>
}
