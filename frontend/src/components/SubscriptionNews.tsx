import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Card, Drawer, Dropdown, Empty, Input, List, Segmented, Space, Tag, Typography } from 'antd'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { serviceWaitText } from '../desktopBridge'
import Markdown from './Markdown'
import { safeHttpUrl } from './safeUrl'
import { useWorkspaceRuntime } from './workspaceRuntime'

const root = '/api/member/radar/delivery'
const queryKey = ['subscription-news']
type View = 'unread' | 'latest' | 'interested' | 'history'
type SummaryScope = 'full_article' | 'rss_excerpt' | null
type Story = {
  id: number; title: string; source: string; url: string | null; published_at: string; summary: string
  ai_summary: string | null; ai_summary_scope?: SummaryScope; ai_summary_stale?: boolean
  can_summarize: boolean; read_at: string | null
  feedback: 'interested' | 'hidden' | null; topics: string[]
}
type Page = { items: Story[]; has_more: boolean; topics: { label: string; preference: 'followed' | 'blocked' }[] }
type Summary = {
  status: 'idle' | 'pending' | 'completed' | 'failed'
  summary?: string
  scope?: SummaryScope
  stale?: boolean
}

export function markNewsRead(id: number) {
  return api(`${root}/news/${id}/reading`, { method: 'PUT', body: JSON.stringify({ read: true }) })
}

function StoryDetail({ item, close }: { item: Story; close: () => void }) {
  const client = useQueryClient()
  const summaryWait = serviceWaitText(useWorkspaceRuntime(), 'interactive')
  const route = `${root}/news/${item.id}/summary`
  const key = ['subscription-summary', item.id]
  const [regenerating, setRegenerating] = useState(false)
  const summary = useQuery({
    queryKey: key,
    queryFn: () => api<Summary>(route),
    enabled: item.can_summarize && (!item.ai_summary || regenerating),
    retry: false,
    refetchInterval: query => query.state.data?.status === 'pending' ? 2500 : false,
  })
  const start = useMutation({
    mutationFn: (force?: boolean) => api<Summary>(force ? `${route}?force=true` : route, { method: 'POST' }),
    onSuccess: result => {
      setRegenerating(true)
      client.setQueryData(key, result)
    },
  })
  const introduction = useMutation({
    mutationFn: () => api<{ introduction: string | null }>(
      `${root}/news/${item.id}/introduction`, { method: 'POST' },
    ),
  })
  const pending = start.isPending || summary.data?.status === 'pending'
  const value = pending ? null : (summary.data?.summary ?? item.ai_summary)
  const scope = summary.data?.scope ?? item.ai_summary_scope ?? null
  const isStale = Boolean(summary.data?.stale ?? item.ai_summary_stale)
  const sourceSummary = item.summary.trim()
  const readingText = sourceSummary || introduction.data?.introduction
  const safeUrl = safeHttpUrl(item.url)
  useEffect(() => {
    if (summary.data?.status === 'completed' && summary.data.summary) {
      void client.invalidateQueries({ queryKey })
    }
  }, [summary.data?.status, summary.data?.summary, client])

  return <Drawer title={item.title} open onClose={close} size="min(720px, 100vw)">
    <Space orientation="vertical" size="middle" style={{ display: 'flex' }}>
      <Space wrap>
        <Tag>{item.source}</Tag>
        <Typography.Text type="secondary">{new Date(item.published_at).toLocaleString('zh-CN')}</Typography.Text>
        {safeUrl && <Button size="small" href={safeUrl} target="_blank" rel="noopener noreferrer">打开原文</Button>}
      </Space>

      {value ? (
        <Card
          size="small"
          className="ink-card"
          title={
            <Space wrap size={8}>
              <span>AI 全文中文速览</span>
              {scope === 'full_article' && <Tag color="green">已抓取原文全文</Tag>}
              {scope === 'rss_excerpt' && <Tag color="gold">基于订阅源摘录</Tag>}
              {isStale && <Tag color="orange">旧版简摘</Tag>}
            </Space>
          }
          extra={item.can_summarize && (
            <Button
              size="small"
              type="link"
              disabled={Boolean(summaryWait) || pending}
              title={summaryWait}
              onClick={() => start.mutate(true)}
            >
              重新生成全文速览
            </Button>
          )}
        >
          <Markdown>{value}</Markdown>
        </Card>
      ) : item.can_summarize && (
        <Space wrap>
          <Button
            type="primary"
            disabled={Boolean(summaryWait)}
            title={summaryWait}
            loading={pending}
            onClick={() => start.mutate(false)}
          >
            {summary.data?.status === 'failed' ? '重试生成 AI 全文速览' : '生成 AI 全文速览'}
          </Button>
          <Typography.Text type="secondary">自动抓取整篇原文并生成简体中文要点总结</Typography.Text>
        </Space>
      )}
      {start.error && <Alert type="warning" title={start.error.message} />}
      {summary.data?.status === 'failed' && !start.error && (
        <Alert type="warning" title="AI 全文速览暂未完成，可点击重试或直接阅读下方来源摘录。" />
      )}

      {readingText ? <div>
        <Typography.Text strong>{sourceSummary ? '来源摘录' : '原文简介'}</Typography.Text>
        <Typography.Paragraph style={{ marginBlock: '6px 0', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
          {readingText}
        </Typography.Paragraph>
      </div> : <Space orientation="vertical">
        <Typography.Text type="secondary">
          {introduction.isSuccess ? '原文页面没有提供可读取的简介。' : '订阅源未提供摘要。'}
        </Typography.Text>
        {safeUrl && <Button loading={introduction.isPending} onClick={() => introduction.mutate()}>
          {introduction.isError || introduction.isSuccess ? '重新读取原文简介' : '读取原文简介'}
        </Button>}
        {introduction.error && <Alert type="warning" title={introduction.error.message} />}
      </Space>}
    </Space>
  </Drawer>
}

export default function SubscriptionNews() {
  const refreshWait = serviceWaitText(useWorkspaceRuntime(), 'news')
  const [params, setParams] = useSearchParams()
  const [view, setView] = useState<View>('unread')
  const [search, setSearch] = useState('')
  const [q, setQ] = useState('')
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<Story | null>(null)
  const trigger = useRef<HTMLElement | null>(null)
  const [showRules, setShowRules] = useState(false)
  const client = useQueryClient()
  const { message } = App.useApp()
  const linked = Number(params.get('news'))
  const query = useQuery({
    queryKey: [...queryKey, view, page, q],
    queryFn: () => api<Page>(`${root}/news?${new URLSearchParams({ view, page: String(page), q })}`),
    refetchInterval: 20_000,
  })
  const detail = useQuery({
    queryKey: [...queryKey, linked],
    enabled: linked > 0,
    queryFn: () => api<Page>(`${root}/news?item_id=${linked}`),
    retry: false,
  })
  const reading = useMutation({
    mutationFn: ({ id, read, feedback }: {
      id: number; read?: boolean; feedback?: 'interested' | 'hidden' | 'clear'; deferRefresh?: boolean
    }) => api(`${root}/news/${id}/reading`, { method: 'PUT', body: JSON.stringify({ read, feedback }) }),
    onSuccess: (_, variables) => {
      if (variables.deferRefresh) {
        const stamp = variables.read ? new Date().toISOString() : null
        client.setQueryData<Page>([...queryKey, view, page, q], old => old ? {
          ...old,
          items: old.items.map(item => item.id === variables.id ? { ...item, read_at: stamp } : item),
        } : old)
      } else {
        void client.invalidateQueries({ queryKey })
      }
    },
    onError: error => void message.error(error.message),
  })
  const markAllRead = useMutation({
    mutationFn: () => api<{ marked: number }>(`${root}/news/read-all`, { method: 'POST' }),
    onSuccess: res => {
      setPage(1)
      void client.invalidateQueries({ queryKey })
      void message.success(res.marked > 0 ? `已将 ${res.marked} 条资讯标为已读` : '当前没有未读资讯')
    },
    onError: error => void message.error(error.message),
  })
  const topic = useMutation({
    mutationFn: ({ item_id, label, preference }: { item_id?: number; label: string; preference: 'followed' | 'blocked' | 'clear' }) =>
      api(`${root}/news-topics`, { method: 'PUT', body: JSON.stringify({ item_id, label, preference }) }),
    onSuccess: (_, change) => {
      void client.invalidateQueries({ queryKey })
      if (change.preference !== 'clear') void message.success(`已${change.preference === 'blocked' ? '屏蔽' : '关注'}「${change.label}」`)
    },
    onError: error => void message.error(error.message),
  })
  const refresh = useMutation({
    mutationFn: () => api(`${root}/refresh`, { method: 'POST' }),
    onSuccess: () => void message.success('正在检查订阅源，有更新时列表会自动刷新'),
    onError: error => void message.error(error.message),
  })
  const active = selected ?? detail.data?.items[0]
  const openStory = (item: Story, opener: HTMLElement) => {
    trigger.current = opener
    setSelected(item)
    if (!item.read_at) reading.mutate({ id: item.id, read: true, deferRefresh: true })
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
  const hasUnread = (query.data?.items ?? []).some(item => !item.read_at)

  return <div className="radar-panel">
    <Space wrap>
      <Segmented<View>
        value={view}
        options={[
          { label: '未读', value: 'unread' },
          { label: '最新', value: 'latest' },
          { label: '感兴趣', value: 'interested' },
          { label: '历史', value: 'history' },
        ]}
        onChange={value => { setView(value); setPage(1) }}
      />
      <Input.Search allowClear aria-label="搜索资讯" placeholder="搜索资讯" value={search}
        onChange={event => setSearch(event.target.value)} onSearch={value => { setQ(value.trim()); setPage(1) }} />
      <Button onClick={() => refresh.mutate()} loading={refresh.isPending}
        disabled={Boolean(refreshWait)} title={refreshWait}>立即检查</Button>
      {/* The bulk endpoint ignores the search box, so only offer it for the unfiltered list. */}
      {hasUnread && !q && (
        <Button onClick={() => markAllRead.mutate()} loading={markAllRead.isPending}>全部标为已读</Button>
      )}
      <Button onClick={() => setShowRules(true)}>主题设置</Button>
      <Link to="/settings?tab=delivery">管理订阅源</Link>
    </Space>
    {query.error ? <Alert type="error" title="无法读取订阅资讯" action={<Button onClick={() => void query.refetch()}>重试</Button>} />
      : <List loading={query.isPending} dataSource={query.data?.items ?? []}
        locale={{
          emptyText: <Empty description={view === 'unread' ? '当前未读资讯已全部看完' : '暂无符合条件的资讯'}>
            {view === 'unread' && <Space wrap>
              <Button size="small" onClick={() => { setView('latest'); setPage(1) }}>查看全部最新</Button>
              <Button size="small" onClick={() => { setView('history'); setPage(1) }}>查看历史</Button>
            </Space>}
          </Empty>,
        }}
        renderItem={item => {
          const safeUrl = safeHttpUrl(item.url)
          return <List.Item>
            <Card className="ink-card desktop-reading-card" data-read={Boolean(item.read_at) || undefined} style={{ width: '100%' }}>
              <Space orientation="vertical">
                <Button type="link" className="subscription-title" onClick={event => openStory(item, event.currentTarget)}>{item.title}</Button>
                <Space wrap><Tag>{item.source}</Tag><Typography.Text type="secondary">{new Date(item.published_at).toLocaleString('zh-CN')}</Typography.Text>
                  {item.read_at ? <Tag>已读</Tag> : <Tag color="blue">未读</Tag>}
                  {item.ai_summary && item.ai_summary_scope === 'full_article' && <Tag color="green">AI 全文速览</Tag>}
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
                  {item.read_at
                    ? <Button size="small" type="link" onClick={() => reading.mutate({ id: item.id, read: false })}>标为未读</Button>
                    : <Button size="small" type="link" onClick={() => reading.mutate({ id: item.id, read: true })}>标为已读</Button>}
                  {safeUrl && <Button size="small" type="link" href={safeUrl} target="_blank" rel="noopener noreferrer"
                    onClick={() => { if (!item.read_at) reading.mutate({ id: item.id, read: true, deferRefresh: true }) }}>原文</Button>}
                </Space>
              </Space>
            </Card>
          </List.Item>
        }} />}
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
