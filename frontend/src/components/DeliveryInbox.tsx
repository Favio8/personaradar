import { Badge, Button, Drawer, Empty, List, Space, Spin, Tag, Typography } from 'antd'
import { BellOutlined } from '@ant-design/icons'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { headlineItem, type NoticeItem as Item } from './deliveryNotices'
import { markNewsRead, noticeEndpoint, noticeKey, type DeliveryInboxState } from './deliveryHelpers'

/** Message history; `compact` renders a bell icon for toolbars that have no room for a labelled button. */
export default function DeliveryInbox({ compact = false }: { compact?: boolean } = {}) {
  const client = useQueryClient()
  const [params, setParams] = useSearchParams()
  const selected = params.get('notice')
  const open = Boolean(selected || params.get('inbox'))
  const query = useQuery({
    queryKey: noticeKey, queryFn: () => api<DeliveryInboxState>(noticeEndpoint),
    retry: false, refetchInterval: open ? 5_000 : 30_000,
  })
  const mark = useMutation({
    mutationFn: (id?: number) => api(noticeEndpoint + '/read' + (id ? `?notice_id=${id}` : ''), { method: 'POST' }),
    onSuccess: () => void client.invalidateQueries({ queryKey: noticeKey }),
  })
  const all = query.data?.items ?? []
  const active = selected ? all.find(item => String(item.id) === selected) : undefined
  const items = active ? [active] : all
  const close = () => setParams(previous => {
    const next = new URLSearchParams(previous)
    next.delete('notice')
    next.delete('inbox')
    return next
  }, { replace: true })
  return <>
    <Badge count={query.data?.unread ?? 0} size="small" offset={compact ? [-4, 4] : undefined}>
      <Button icon={<BellOutlined />} type={compact ? 'text' : 'default'} aria-label={compact ? '消息记录' : undefined}
        title={compact ? '消息记录' : undefined} className={compact ? 'delivery-inbox-icon' : undefined} onClick={() => setParams(previous => {
        const next = new URLSearchParams(previous)
        next.set('inbox', '1')
        return next
      })}>{compact ? null : '消息记录'}</Button>
    </Badge>
    <Drawer title="消息记录" open={open} onClose={close} size="min(640px, 100vw)"
      extra={<Space>
        {active && <Button onClick={() => setParams({ inbox: '1' })}>全部</Button>}
        <Button size="small" loading={mark.isPending} disabled={!query.data?.unread} onClick={() => mark.mutate(undefined)}>全部已读</Button>
      </Space>}>
      {query.isPending ? <Spin /> : query.error
        ? <p role="alert">暂时无法读取消息记录 <Button onClick={() => void query.refetch()}>重试</Button></p>
        : items.length === 0 ? <Empty description="暂无推送消息" />
          : <List dataSource={items} renderItem={notice => {
            const clickable = notice.kind === 'papers' || notice.kind === 'news' || notice.kind === 'realtime'
            const openItem = (item: Item) => {
              if (notice.kind === 'papers') {
                setParams({ tab: 'papers', recommendation: String(item.id) })
              } else {
                setParams({ tab: 'news', news: String(item.id) })
                void markNewsRead(item.id).then(() => client.invalidateQueries({ queryKey: ['subscription-news'] }), () => {})
              }
              if (!notice.read_at) mark.mutate(notice.id)
            }
            const itemLink = (item: Item, strong = false) => clickable
              ? <Button type="link" className="delivery-notice-link" data-strong={strong || undefined}
                onClick={() => openItem(item)}>{item.title}</Button>
              : strong ? <strong>{item.title}</strong> : <span>{item.title}</span>
            const only = headlineItem(notice)
            const listed = only ? [] : notice.items
            return <List.Item>
              <Space orientation="vertical" style={{ width: '100%' }}>
                <Space wrap align="baseline">
                  {only ? itemLink(only, true) : <strong>{notice.title}</strong>}
                  {!notice.read_at && <Tag color="blue">未读</Tag>}
                  {only?.tier === 'must_read' && <Tag color="red">值得精读</Tag>}
                  {only?.already_alerted && <Tag>已提醒</Tag>}
                  <Typography.Text type="secondary">{new Date(notice.created_at).toLocaleString('zh-CN')}</Typography.Text>
                </Space>
                <Typography.Text>{notice.body}</Typography.Text>
                {only?.reason && notice.kind === 'papers' && <Typography.Paragraph type="secondary">{only.reason}</Typography.Paragraph>}
                {listed.map(item => <div className="delivery-notice-item" key={item.id}>
                  <Space wrap>
                    {itemLink(item)}
                    {item.source && <Tag>{item.source}</Tag>}
                    {item.already_alerted && <Tag>已提醒</Tag>}
                    {item.tier === 'must_read' && <Tag color="red">值得精读</Tag>}
                  </Space>
                  {item.reason && notice.kind === 'papers' && <Typography.Paragraph type="secondary">{item.reason}</Typography.Paragraph>}
                </div>)}
                {!notice.read_at && <Button size="small" onClick={() => mark.mutate(notice.id)}>标为已读</Button>}
              </Space>
            </List.Item>
          }} />}
    </Drawer>
  </>
}
