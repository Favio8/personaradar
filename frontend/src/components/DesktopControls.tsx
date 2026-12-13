import { useEffect, useState } from 'react'
import { BlockOutlined, BorderOutlined, CloseOutlined, MinusOutlined } from '@ant-design/icons'
import { App } from 'antd'
import { isTauriDesktop } from '../desktopBridge'

export default function DesktopControls() {
  const [maximized, setMaximized] = useState(false)
  const { message } = App.useApp()
  const ipc = window.__TAURI_INTERNALS__
  useEffect(() => {
    if (!ipc) return
    let cancelled = false
    let rafId: number | null = null
    let seq = 0
    const sync = () => {
      const current = ++seq
      void ipc.invoke<boolean>('desktop_window_action', { action: 'state' }).then(
        value => { if (!cancelled && current === seq) setMaximized(value) },
        () => {},
      )
    }
    const onResize = () => {
      if (rafId !== null) return
      rafId = window.requestAnimationFrame(() => {
        rafId = null
        if (!cancelled) sync()
      })
    }
    sync()
    window.addEventListener('resize', onResize)
    return () => {
      cancelled = true
      if (rafId !== null) window.cancelAnimationFrame(rafId)
      window.removeEventListener('resize', onResize)
    }
  }, [ipc])
  if (!isTauriDesktop() || !ipc) return null
  const action = (name: string) => {
    void ipc.invoke<boolean>('desktop_window_action', { action: name }).then(setMaximized, error => message.error(String(error)))
  }
  return <>
    <div className="desktop-drag" onMouseDown={e => {
      if (e.button === 0) action(e.detail === 2 ? 'maximize' : 'drag')
    }} />
    <div className="desktop-controls" role="group" aria-label="窗口控制">
      <button aria-label="最小化" onClick={() => action('minimize')}><MinusOutlined /></button>
      <button aria-label={maximized ? '还原窗口' : '最大化'} onClick={() => action('maximize')}>{maximized ? <BlockOutlined /> : <BorderOutlined />}</button>
      <button aria-label="关闭到托盘" onClick={() => action('close')}><CloseOutlined /></button>
    </div>
  </>
}
