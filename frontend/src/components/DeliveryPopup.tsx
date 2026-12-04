import { useEffect, useState } from 'react'
import { Button } from 'antd'
import { BellOutlined, CloseOutlined } from '@ant-design/icons'
import { deliveryPopup } from '../desktopBridge'

export default function DeliveryPopup() {
  const [message, setMessage] = useState<Awaited<ReturnType<typeof deliveryPopup>>>(null)
  useEffect(() => {
    const update = () => { void deliveryPopup().then(setMessage).catch(() => undefined) }
    update()
    window.addEventListener('personaradar-delivery-popup', update)
    return () => window.removeEventListener('personaradar-delivery-popup', update)
  }, [])
  useEffect(() => {
    if (!message?.lease_token) return
    let displayed = 0
    const frame = requestAnimationFrame(() => {
      displayed = requestAnimationFrame(() => {
        void deliveryPopup('shown', message.lease_token).catch(() => undefined)
      })
    })
    return () => {
      cancelAnimationFrame(frame)
      cancelAnimationFrame(displayed)
    }
  }, [message?.lease_token])
  return <section className="delivery-popup" aria-label="PersonaRadar 桌面提醒">
    <BellOutlined />
    <div>
      <strong>{message?.title ?? 'PersonaRadar'}</strong>
      <p>{message?.body}</p>
      {message && <button onClick={() => void deliveryPopup('open')}>查看消息</button>}
    </div>
    <Button type="text" size="small" aria-label="关闭提醒" icon={<CloseOutlined />}
      onClick={() => void deliveryPopup('close')} />
  </section>
}
