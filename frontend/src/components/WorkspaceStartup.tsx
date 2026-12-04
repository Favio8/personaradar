import { useEffect, type ReactNode } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Alert, App, Button, Space, Spin, Typography } from 'antd'
import { isTauriDesktop, readRuntimeStatus, openWorkspaceLogs } from '../desktopBridge'
import DesktopControls from './DesktopControls'
import { WorkspaceRuntime } from './workspaceRuntime'
import { finishStartupPreview } from '../startupPreview'

export default function WorkspaceStartup({ children }: { children: ReactNode }) {
  const desktop = isTauriDesktop()
  const { message } = App.useApp()
  const runtime = useQuery({
    queryKey: ['desktop-runtime'], queryFn: readRuntimeStatus, enabled: desktop, retry: false,
    refetchInterval: q => q.state.data?.phase === 'external' ? false
      : q.state.data?.phase === 'ready' && q.state.data.background_status !== 'starting' ? 5000 : 500,
  })
  const retry = useMutation({
    mutationFn: () => window.__TAURI_INTERNALS__!.invoke('restart_workspace'),
    onSettled: () => runtime.refetch(),
  })
  const phase = runtime.data?.phase
  const failed = phase === 'failed' || runtime.isError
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
  return <><DesktopControls /><main className="desktop-startup">
    <Typography.Title level={2}>PersonaRadar</Typography.Title>
    {failed ? <Alert type="error" showIcon title="本地工作台未能启动"
      description={<>{runtime.data?.detail ?? runtime.error?.message}{runtime.data?.logs && <p>启动日志 · {runtime.data.logs}</p>}</>}
      action={<Space wrap><Button onClick={() => retry.mutate()} loading={retry.isPending}>重新启动</Button>
        <Button onClick={() => void openWorkspaceLogs().catch(() => message.error('无法打开日志目录'))}>打开启动日志</Button>
      </Space>} /> :
      <div role="status"><Spin /><p>{runtime.data?.detail || '正在打开个人工作台…'}</p></div>}
  </main></>
}
