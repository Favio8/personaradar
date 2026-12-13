import { useEffect, useRef, useState } from 'react'
import { Button } from 'antd'
import { BellOutlined, CloseOutlined } from '@ant-design/icons'
import { deliveryPopup } from '../desktopBridge'

export default function DeliveryPopup() {
  const [message, setMessage] = useState<Awaited<ReturnType<typeof deliveryPopup>>>(null)
  const updateGen = useRef(0)
  useEffect(() => {
    let active = true
    const update = () => {
      const gen = ++updateGen.current
      void deliveryPopup()
        .then(next => {
          if (active && gen === updateGen.current) setMessage(next)
        })
        .catch(() => undefined)
    }
    update()
    window.addEventListener('personaradar-delivery-popup', update)
    return () => {
      active = false
      window.removeEventListener('personaradar-delivery-popup', update)
    }
  }, [])
  useEffect(() => {
    const token = message?.lease_token
    if (!token) return
    let acked = false
    const ack = () => {
      if (acked) return
      acked = true
      void deliveryPopup('shown', token).catch(() => undefined)
    }
    let displayed = 0
    const frame = requestAnimationFrame(() => {
      displayed = requestAnimationFrame(ack)
    })
    const fallback = window.setTimeout(ack, 150)
    return () => {
      acked = true
      cancelAnimationFrame(frame)
      cancelAnimationFrame(displayed)
      window.clearTimeout(fallback)
    }
  }, [message?.lease_token])
  return <section className="delivery-popup" aria-label="PersonaRadar 桌面提醒">
    <BellOutlined />
    <div>
      <strong>{message?.title ?? 'PersonaRadar'}</strong>
      <p>{message?.body}</p>
      {message && <button onClick={() => void deliveryPopup('open', message.lease_token).catch(() => undefined)}>查看消息</button>}
    </div>
    <Button type="text" size="small" aria-label="关闭提醒" icon={<CloseOutlined />}
      onClick={() => void deliveryPopup('close', message?.lease_token).catch(() => undefined)} />
  </section>
}
