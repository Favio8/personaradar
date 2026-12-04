import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Card, Drawer, Dropdown, Empty, Input, List, Segmented, Space, Tag, Typography } from 'antd'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { serviceWaitText } from '../desktopBridge'
import { useWorkspaceRuntime } from './workspaceRuntime'

const root = '/api/member/radar/delivery'
const queryKey = ['subscription-news']
type View = 'latest' | 'unread' | 'interested' | 'history'
type Story = {
  id: number; title: string; source: string; url: string | null; published_at: string; summary: string
  ai_summary: string | null; can_summarize: boolean; read_at: string | null
  feedback: 'interested' | 'hidden' | null; topics: string[]
}
type Page = { items: Story[]; has_more: boolean; topics: { label: string; preference: 'followed' | 'blocked' }[] }
type Summary = { status: 'idle' | 'pending' | 'completed' | 'failed'; summary?: string }

export function markNewsRead(id: number) {
  return api(`${root}/news/${id}/reading`, { method: 'PUT', body: JSON.stringify({ read: true }) })
}

function StoryDetail({ item, close }: { item: Story; close: () => void }) {
  const client = useQueryClient()
  const summaryWait = serviceWaitText(useWorkspaceRuntime(), 'interactive')
  const route = `${root}/news/${item.id}/summary`
  const key = ['subscription-summary', item.id]
  const summary = useQuery({ queryKey: key, queryFn: () => api<Summary>(route),
    enabled: item.can_summarize && !item.ai_summary, retry: false,
    refetchInterval: query => query.state.data?.status === 'pending' ? 2500 : false })
  const start = useMutation({ mutationFn: () => api<Summary>(route, { method: 'POST' }),
    onSuccess: result => client.setQueryData(key, result) })
  const introduction = useMutation({ mutationFn: () => api<{ introduction: string | null }>(
    `${root}/news/${item.id}/introduction`, { method: 'POST' },
  ) })
  const value = summary.data?.summary ?? item.ai_summary
  const sourceSummary = item.summary.trim()
  const readingText = sourceSummary || introduction.data?.introduction
  useEffect(() => { if (summary.data?.summary) void client.invalidateQueries({ queryKey }) }, [summary.data?.summary, client])
  return <Drawer title={item.title} open onClose={close} size="min(700px, 100vw)">
    <Space orientation="vertical" size="middle" style={{ display: 'flex' }}>
      <Space wrap><Tag>{item.source}</Tag>{new Date(item.published_at).toLocaleString('zh-CN')}
        {item.url && <Button href={item.url} target="_blank" rel="noreferrer">打开原文</Button>}
      </Space>
      {readingText ? <div>
        <Typography.Text strong>{sourceSummary ? '完整摘要' : '原文简介'}</Typography.Text>
        <Typography.Paragraph style={{ marginBlock: '6px 0', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
          {readingText}
        </Typography.Paragraph>
      </div> : <Space orientation="vertical">
        <Typography.Text type="secondary">
          {introduction.isSuccess ? '原文页面没有提供可读取的简介。' : '订阅源未提供摘要。'}
        </Typography.Text>
        {item.url && <Button loading={introduction.isPending} onClick={() => introduction.mutate()}>
          {introduction.isError || introduction.isSuccess ? '重新读取原文简介' : '读取原文简介'}
        </Button>}
        {introduction.error && <Alert type="warning" title={introduction.error.message} />}
      </Space>}
      {value && <Typography.Paragraph><b>AI 简摘</b>{' '}{value}</Typography.Paragraph>}
      {!value && item.can_summarize && <Button disabled={Boolean(summaryWait)} title={summaryWait}
        loading={start.isPending || summary.data?.status === 'pending'}
        onClick={() => start.mutate()}>{summary.data?.status === 'failed' ? '重试 AI 简摘' : '生成 AI 简摘'}</Button>}
      {start.error && <Alert type="warning" title={start.error.message} />}
    </Space>
  </Drawer>
}

export default function SubscriptionNews() {
  const refreshWait = serviceWaitText(useWorkspaceRuntime(), 'news')
  const [params, setParams] = useSearchParams()
  const [view, setView] = useState<View>('latest')
  const [search, setSearch] = useState('')
  const [q, setQ] = useState('')
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<Story | null>(null)
  const trigger = useRef<HTMLElement | null>(null)
  const [showRules, setShowRules] = useState(false)
  const client = useQueryClient()
  const { message } = App.useApp()
  const linked = Number(params.get('news'))
  const query = useQuery({ queryKey: [...queryKey, view, page, q],
    queryFn: () => api<Page>(`${root}/news?${new URLSearchParams({ view, page: String(page), q })}`),
    refetchInterval: 20_000 })
  const detail = useQuery({ queryKey: [...queryKey, linked], enabled: linked > 0,
    queryFn: () => api<Page>(`${root}/news?item_id=${linked}`), retry: false })
  const reading = useMutation({ mutationFn: ({ id, ...values }: { id: number; read?: boolean; feedback?: 'interested' | 'hidden' | 'clear' }) =>
    api(`${root}/news/${id}/reading`, { method: 'PUT', body: JSON.stringify(values) }),
    onSuccess: () => void client.invalidateQueries({ queryKey }), onError: error => void message.error(error.message) })
  const topic = useMutation({ mutationFn: ({ item_id, label, preference }: { item_id?: number; label: string; preference: 'followed' | 'blocked' | 'clear' }) =>
    api(`${root}/news-topics`, { method: 'PUT', body: JSON.stringify({ item_id, label, preference }) }),
    onSuccess: (_, change) => {
      void client.invalidateQueries({ queryKey })
      if (change.preference !== 'clear') void message.success(`已${change.preference === 'blocked' ? '屏蔽' : '关注'}「${change.label}」`)
    }, onError: error => void message.error(error.message) })
  const refresh = useMutation({ mutationFn: () => api(`${root}/refresh`, { method: 'POST' }),
    onSuccess: () => void message.success('正在检查订阅源，有更新时列表会自动刷新'), onError: error => void message.error(error.message) })
  const active = selected ?? detail.data?.items[0]
  const openStory = (item: Story, opener: HTMLElement) => {
    trigger.current = opener
    setSelected(item)
    if (!item.read_at) reading.mutate({ id: item.id, read: true })
  }
  const close = () => {
    setSelected(null)
    if (linked > 0) setParams({ tab: 'news' }, { replace: true })
    const opener = trigger.current
    trigger.current = null
    if (opener) requestAnimationFrame(() => {
      if (opener.isConnected) opener.focus({ preventScroll: true })
    })
  }
  return <div className="radar-panel">
    <Space wrap>
      <Segmented<View> value={view} options={[{ label: '最新', value: 'latest' }, { label: '未读', value: 'unread' },
        { label: '感兴趣', value: 'interested' }, { label: '历史', value: 'history' }]}
        onChange={value => { setView(value); setPage(1) }} />
      <Input.Search allowClear aria-label="搜索资讯" placeholder="搜索资讯" value={search}
        onChange={event => setSearch(event.target.value)} onSearch={value => { setQ(value.trim()); setPage(1) }} />
      <Button onClick={() => refresh.mutate()} loading={refresh.isPending}
        disabled={Boolean(refreshWait)} title={refreshWait}>立即检查</Button>
      <Button onClick={() => setShowRules(true)}>主题设置</Button>
      <Link to="/settings?tab=delivery">管理订阅源</Link>
    </Space>
    {query.error ? <Alert type="error" title="无法读取订阅资讯" action={<Button onClick={() => void query.refetch()}>重试</Button>} />
      : <List loading={query.isPending} dataSource={query.data?.items ?? []}
        locale={{ emptyText: <Empty description={view === 'unread' ? '暂无未读资讯' : '暂无符合条件的资讯'} /> }}
        renderItem={item => <List.Item>
          <Card className="ink-card desktop-reading-card" data-read={Boolean(item.read_at) || undefined} style={{ width: '100%' }}>
            <Space orientation="vertical">
              <Button type="link" className="subscription-title" onClick={event => openStory(item, event.currentTarget)}>{item.title}</Button>
              <Space wrap><Tag>{item.source}</Tag><Typography.Text type="secondary">{new Date(item.published_at).toLocaleString('zh-CN')}</Typography.Text>
                {item.read_at ? <Tag>已读</Tag> : <Tag color="blue">未读</Tag>}
                {item.feedback === 'hidden' && <Tag>已隐藏</Tag>}
                {item.topics.slice(0, 4).map(label => <Tag key={label}>{label}</Tag>)}
              </Space>
              {item.summary && <Typography.Paragraph ellipsis={{ rows: 2 }}>{item.summary}</Typography.Paragraph>}
              <Space wrap>
                <Button size="small" onClick={event => openStory(item, event.currentTarget)}>
                  {item.summary.trim() ? '查看完整摘要' : '查看详情'}
                </Button>
                <Dropdown menu={{ items: [
                  { key: 'item', label: item.feedback === 'interested' ? '取消感兴趣' : '仅标记这条资讯' },
                  ...item.topics.map(label => ({ key: 'topic:' + label, label: `关注主题 · ${label}` })),
                ], onClick: ({ key }) => key === 'item'
                  ? reading.mutate({ id: item.id, feedback: item.feedback === 'interested' ? 'clear' : 'interested' })
                  : topic.mutate({ item_id: item.id, label: key.slice(6), preference: 'followed' }) }}>
                  <Button size="small" type={item.feedback === 'interested' ? 'primary' : 'default'}>感兴趣</Button>
                </Dropdown>
                <Dropdown menu={{ items: [
                  { key: 'item', label: item.feedback === 'hidden' ? '恢复这条资讯' : '仅隐藏这条资讯' },
                  ...item.topics.map(label => ({ key: 'topic:' + label, label: `屏蔽主题 · ${label}` })),
                ], onClick: ({ key }) => key === 'item'
                  ? reading.mutate({ id: item.id, feedback: item.feedback === 'hidden' ? 'clear' : 'hidden' })
                  : topic.mutate({ item_id: item.id, label: key.slice(6), preference: 'blocked' }) }}>
                  <Button size="small">不感兴趣</Button>
                </Dropdown>
                {item.read_at && <Button size="small" type="link" onClick={() => reading.mutate({ id: item.id, read: false })}>标为未读</Button>}
                {item.url && <Button size="small" type="link" href={item.url} target="_blank" rel="noreferrer"
                  onClick={() => { if (!item.read_at) reading.mutate({ id: item.id, read: true }) }}>原文</Button>}
              </Space>
            </Space>
          </Card>
        </List.Item>} />}
    {(page > 1 || query.data?.has_more) && <Space>
      <Button disabled={page === 1} onClick={() => setPage(page - 1)}>上一页</Button>
      <Typography.Text>第 {page} 页</Typography.Text>
      <Button disabled={!query.data?.has_more} onClick={() => setPage(page + 1)}>下一页</Button>
    </Space>}
    {active && <StoryDetail key={active.id} item={active} close={close} />}
    {linked > 0 && detail.isError && <Alert type="warning" title="无法打开这条资讯" closable onClose={close} />}
    <Drawer title="资讯主题" open={showRules} onClose={() => setShowRules(false)}>
      <List dataSource={query.data?.topics ?? []} locale={{ emptyText: '还没有关注或屏蔽的主题' }}
        renderItem={rule => <List.Item actions={[<Button key="clear" onClick={() => topic.mutate({ label: rule.label, preference: 'clear' })}>取消</Button>]}>
          <Tag>{rule.preference === 'blocked' ? '已屏蔽' : '已关注'}</Tag>{rule.label}
        </List.Item>} />
    </Drawer>
  </div>
}
