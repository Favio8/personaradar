import { Component, type ErrorInfo, type ReactNode } from 'react'
import { Alert, Button, Space } from 'antd'
import { canOpenWorkspaceLogs, openWorkspaceLogs } from '../desktopBridge'

interface State {
  error: Error | null
}

export default class AppErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('PersonaRadar UI boundary caught error:', error, info.componentStack)
  }

  render() {
    if (!this.state.error) return this.props.children
    return (
      <main style={{ maxWidth: 560, margin: '64px auto', padding: '0 20px' }}>
        <Alert
          type="error"
          showIcon
          title="界面遇到异常，已自动隔离保护"
          description={this.state.error.message || '未知渲染错误，可重新加载工作台恢复。'}
          action={
            <Space wrap>
              <Button type="primary" size="small" onClick={() => window.location.reload()}>
                重新加载
              </Button>
              {canOpenWorkspaceLogs() && (
                <Button size="small" onClick={() => void openWorkspaceLogs().catch(() => undefined)}>
                  打开日志目录
                </Button>
              )}
            </Space>
          }
        />
      </main>
    )
  }
}
