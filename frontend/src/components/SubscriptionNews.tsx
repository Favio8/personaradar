import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeftOutlined, CalendarOutlined, DownOutlined, LeftOutlined, RightOutlined, StarFilled, StarOutlined } from '@ant-design/icons'
import { Alert, App, Button, Card, Drawer, Dropdown, Empty, Input, List, Segmented, Space, Spin, Tag, Typography } from 'antd'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { serviceWaitText } from '../desktopBridge'
import Markdown from './Markdown'
import { useModelReadiness } from './modelReadiness'
import { formatArchiveDateHeading, normalizeTopicKey, topicRuleFor, type TopicRule } from './newsArchiveHelpers'
import { safeHttpUrl } from './safeUrl'
import { useWorkspaceRuntime } from './workspaceRuntime'

const root = '/api/member/radar/delivery'
const queryKey = ['subscription-news']
type View = 'unread' | 'latest' | 'interested' | 'history'
type InterestScope = 'all' | 'starred' | 'topics'
type SummaryScope = 'full_article' | 'rss_excerpt' | null
export type Story = {
  id: number; title: string; source: string; url: string | null; published_at: string; summary: string
  ai_summary: string | null; ai_summary_scope?: SummaryScope; ai_summary_stale?: boolean
  can_summarize: boolean; read_at: string | null
  feedback: 'interested' | 'hidden' | null; topics: string[]
  matched_followed_topics?: string[]
  matched_blocked_topics?: string[]
}
type Page = {
  items: Story[]
  has_more: boolean
  timezone?: string
  topics: TopicRule[]
}
export type HistoryDateBucket = {
  date: string
  total: number
  unread: number
  interested: number
  hidden: number
  sources: string[]
  preview_titles: string[]
}
export type HistoryDatesPage = {
  timezone: string
  total_days: number
  total_items: number
  has_more: boolean
  dates: HistoryDateBucket[]
  topics: TopicRule[]
}
type Summary = {
  status: 'idle' | 'pending' | 'completed' | 'failed'
  summary?: string
  scope?: SummaryScope
  stale?: boolean
  stage?: string | null
  error?: string | null
  regeneration_error?: string | null
}

function summaryStageText(stage?: string | null): string {
  if (stage === 'fetching') return '正在抓取原文网页…'
  if (stage === 'generating') return '正在生成简体中文速览…'
  return '正在排队等待模型…'
}

/** Summary, AI digest and source excerpt of one story; shared by the drawer and the compact news reader. */
export function StoryBody({ item, showMeta = true }: { item: Story; showMeta?: boolean }) {
  const client = useQueryClient()
  const runtime = useWorkspaceRuntime()
  const { readiness } = useModelReadiness()
  const interactiveWait = serviceWaitText(runtime, 'interactive')
  const modelWait = readiness.state !== 'not_managed' && readiness.state !== 'checking' && !readiness.canRunModel
    ? '模型尚未就绪，请在「设置 → 连接」检查模型状态'
    : undefined
  const summaryWait = interactiveWait || modelWait
  const route = `${root}/news/${item.id}/summary`
  const key = ['subscription-summary', item.id]
  const cachedPending = client.getQueryData<Summary>(key)?.status === 'pending'
  const [regenerating, setRegenerating] = useState(() => cachedPending)
  const wasPendingRef = useRef(cachedPending)
  const summary = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => api<Summary>(route, { signal }),
    enabled: item.can_summarize && (!item.ai_summary || regenerating || cachedPending),
    retry: false,
    refetchInterval: query => query.state.data?.status === 'pending' ? 2000 : false,
  })
  if (regenerating && summary.data?.status && summary.data.status !== 'pending') {
    setRegenerating(false)
  }
  const start = useMutation({
    mutationFn: (force?: boolean) => api<Summary>(force ? `${route}?force=true` : route, { method: 'POST' }),
    onMutate: async () => {
      await client.cancelQueries({ queryKey: key })
    },
    onSuccess: result => {
      client.setQueryData(key, result)
      wasPendingRef.current = result.status === 'pending'
      setRegenerating(result.status === 'pending')
      if (result.status === 'completed' && result.summary) {
        void client.invalidateQueries({ queryKey })
      }
    },
  })
  const cancel = useMutation({
    mutationFn: () => api<{ status: string }>(route, { method: 'DELETE' }),
    onMutate: async () => {
      await client.cancelQueries({ queryKey: key })
    },
    onSuccess: () => {
      client.setQueryData<Summary>(key, { status: 'idle' })
      wasPendingRef.current = false
      setRegenerating(false)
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
  const summaryError = start.error?.message
    ?? cancel.error?.message
    ?? summary.error?.message
    ?? (summary.data?.status === 'failed'
      ? (summary.data.error || summary.data.regeneration_error || 'AI 全文速览暂未完成，可点击重试或直接阅读下方来源摘录。')
      : summary.data?.regeneration_error || null)

  useEffect(() => {
    if (summary.data?.status === 'pending') {
      wasPendingRef.current = true
    } else if (wasPendingRef.current && summary.data?.status === 'completed' && summary.data.summary) {
      wasPendingRef.current = false
      void client.invalidateQueries({ queryKey })
    } else if (summary.data?.status === 'failed' || summary.data?.status === 'idle') {
      wasPendingRef.current = false
    }
  }, [summary.data?.status, summary.data?.summary, client])

  return <Space orientation="vertical" size="middle" style={{ display: 'flex' }}>
      {showMeta && <Space wrap>
        <Tag>{item.source}</Tag>
        <Typography.Text type="secondary">{new Date(item.published_at).toLocaleString('zh-CN')}</Typography.Text>
        {safeUrl && <Button size="small" href={safeUrl} target="_blank" rel="noopener noreferrer">打开原文</Button>}
      </Space>}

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
              onClick={() => { cancel.reset(); start.mutate(true) }}
            >
              重新生成全文速览
            </Button>
          )}
        >
          <Markdown>{value}</Markdown>
        </Card>
      ) : item.can_summarize && (
        <Space wrap align="center">
          <Button
            type="primary"
            disabled={Boolean(summaryWait)}
            title={summaryWait}
            loading={pending}
            onClick={() => { cancel.reset(); start.mutate(false) }}
          >
            {pending
              ? summaryStageText(summary.data?.stage)
              : (summary.data?.status === 'failed' || summary.isError)
                ? '重试生成 AI 全文速览'
                : '生成 AI 全文速览'}
          </Button>
          {pending && (
            <Button size="small" loading={cancel.isPending} disabled={start.isPending} onClick={() => cancel.mutate()}>
              取消
            </Button>
          )}
          <Typography.Text type="secondary">
            {summaryWait || (pending ? '已优先调度模型，通常在 15–60 秒内完成' : '自动抓取整篇原文并生成简体中文要点总结')}
          </Typography.Text>
        </Space>
      )}
      {summaryError && !pending && <Alert type="warning" showIcon title={summaryError} />}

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
}

function StoryDetail({ item, close }: { item: Story | null | undefined; close: () => void }) {
  return <Drawer title={item?.title} open={Boolean(item)} onClose={close} size="min(720px, 100vw)" push={false} destroyOnHidden>
    {item && <StoryBody key={item.id} item={item} />}
  </Drawer>
}

export default function SubscriptionNews() {
  const refreshWait = serviceWaitText(useWorkspaceRuntime(), 'news')
  const [params, setParams] = useSearchParams()
  const [view, setView] = useState<View>('unread')
  const [interestScope, setInterestScope] = useState<InterestScope>('all')
  const [selectedDate, setSelectedDate] = useState<string | null>(null)
  const [datesPage, setDatesPage] = useState(1)
  const [search, setSearch] = useState('')
  const [q, setQ] = useState('')
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<Story | null>(null)
  const trigger = useRef<HTMLElement | null>(null)
  const [showRules, setShowRules] = useState(false)
  const client = useQueryClient()
  const { message } = App.useApp()
  const linked = Number(params.get('news'))

  const showingDateIndex = view === 'history' && selectedDate === null

  const historyDates = useQuery({
    queryKey: [...queryKey, 'history-dates', datesPage, q],
    enabled: view === 'history',
    queryFn: ({ signal }) => {
      const searchParams = new URLSearchParams({ page: String(datesPage), page_size: '30' })
      if (q) searchParams.set('q', q)
      return api<HistoryDatesPage>(`${root}/news/history-dates?${searchParams.toString()}`, { signal })
    },
    refetchInterval: showingDateIndex ? 30_000 : false,
  })

  const activeListKey = [...queryKey, view, page, q, selectedDate ?? '', view === 'interested' ? interestScope : '']
  const query = useQuery({
    queryKey: activeListKey,
    enabled: !showingDateIndex,
    queryFn: ({ signal }) => {
      const searchParams = new URLSearchParams({ view, page: String(page) })
      if (q) searchParams.set('q', q)
      if (view === 'history' && selectedDate) searchParams.set('date', selectedDate)
      if (view === 'interested') searchParams.set('interest_scope', interestScope)
      return api<Page>(`${root}/news?${searchParams.toString()}`, { signal })
    },
    refetchInterval: 20_000,
  })

  const detail = useQuery({
    queryKey: [...queryKey, linked],
    enabled: linked > 0,
    queryFn: ({ signal }) => api<Page>(`${root}/news?item_id=${linked}`, { signal }),
    retry: false,
  })

  const reading = useMutation({
    mutationFn: ({ id, read, feedback }: {
      id: number; read?: boolean; feedback?: 'interested' | 'hidden' | 'clear'; deferRefresh?: boolean
    }) => api(`${root}/news/${id}/reading`, { method: 'PUT', body: JSON.stringify({ read, feedback }) }),
    onMutate: async () => {
      await client.cancelQueries({ queryKey })
    },
    onSuccess: (_, variables) => {
      if (variables.deferRefresh) {
        const stamp = variables.read ? new Date().toISOString() : null
        client.setQueriesData<Page>({ queryKey }, old => old && Array.isArray(old.items) ? {
          ...old,
          items: old.items.map(item => item.id === variables.id ? { ...item, read_at: stamp } : item),
        } : old)
        void client.invalidateQueries({ queryKey, refetchType: 'none' })
        void client.invalidateQueries({ queryKey: [...queryKey, 'badge'] })
      } else {
        void client.invalidateQueries({ queryKey })
      }
      if (variables.feedback !== undefined) {
        const nextFeedback = variables.feedback === 'clear' ? null : variables.feedback
        setSelected(prev => prev && prev.id === variables.id ? { ...prev, feedback: nextFeedback } : prev)
        if (variables.feedback === 'interested') void message.success('已标记为感兴趣，可在「感兴趣」查看')
        else if (variables.feedback === 'hidden') void message.success('已隐藏这条资讯，可在「历史」中恢复')
        else void message.success('已更新标记')
      }
    },
    onError: error => void message.error(error.message),
  })

  const markAllRead = useMutation({
    mutationFn: () => {
      const searchParams = new URLSearchParams({ view })
      if (q) searchParams.set('q', q)
      if (view === 'history' && selectedDate) searchParams.set('date', selectedDate)
      if (view === 'interested') searchParams.set('interest_scope', interestScope)
      return api<{ marked: number }>(`${root}/news/read-all?${searchParams.toString()}`, { method: 'POST' })
    },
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
      if (change.preference === 'followed') void message.success(`已关注主题「${change.label}」，匹配资讯将显示在「感兴趣」`)
      else if (change.preference === 'blocked') void message.success(`已屏蔽主题「${change.label}」`)
      else void message.success(`已取消主题规则「${change.label}」`)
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
    if (linked > 0) {
      const next = new URLSearchParams(params)
      next.delete('news')
      setParams(next, { replace: true })
    }
    const opener = trigger.current
    trigger.current = null
    if (opener) requestAnimationFrame(() => {
      if (opener.isConnected) opener.focus({ preventScroll: true })
    })
  }

  const allRules = query.data?.topics ?? historyDates.data?.topics ?? []
  const followedRules = allRules.filter(rule => rule.preference === 'followed')
  const timezone = query.data?.timezone ?? historyDates.data?.timezone
  const hasUnread = !showingDateIndex && (query.data?.items ?? []).some(item => !item.read_at)

  const archiveDates = historyDates.data?.dates ?? []
  const selectedDateIndex = selectedDate ? archiveDates.findIndex(row => row.date === selectedDate) : -1
  const newerDate = selectedDateIndex > 0 ? archiveDates[selectedDateIndex - 1].date : null
  const olderDate = selectedDateIndex >= 0 && selectedDateIndex < archiveDates.length - 1 ? archiveDates[selectedDateIndex + 1].date : null
  const selectedBucket = selectedDateIndex >= 0 ? archiveDates[selectedDateIndex] : null

  const switchView = (next: View) => {
    setView(next)
    setPage(1)
    if (next !== 'history') setSelectedDate(null)
    if (next === 'history') setDatesPage(1)
  }

  const markReadLabel = view === 'history' && selectedDate
    ? (q ? '当前结果标为已读' : '当日标为已读')
    : (q || view === 'interested' ? '当前结果标为已读' : '全部标为已读')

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
        onChange={switchView}
      />
      <Input.Search allowClear aria-label="搜索资讯" placeholder="搜索资讯" value={search}
        onChange={event => {
          const next = event.target.value
          setSearch(next)
          if (!next) { setQ(''); setPage(1); setDatesPage(1) }
        }}
        onSearch={value => { setQ(value.trim()); setPage(1); setDatesPage(1) }} />
      <Button onClick={() => refresh.mutate()} loading={refresh.isPending}
        disabled={Boolean(refreshWait)} title={refreshWait}>立即检查</Button>
      {hasUnread && (
        <Button onClick={() => markAllRead.mutate()} loading={markAllRead.isPending}>
          {markReadLabel}
        </Button>
      )}
      <Button onClick={() => setShowRules(true)}>
        主题设置{allRules.length > 0 ? `（${allRules.length}）` : ''}
      </Button>
      <Link to="/settings?tab=delivery">管理订阅源</Link>
    </Space>

    {view === 'interested' && (
      <div className="news-interest-bar">
        <Segmented<InterestScope>
          size="small"
          value={interestScope}
          options={[
            { label: '全部感兴趣', value: 'all' },
            { label: '单条收藏', value: 'starred' },
            { label: '关注主题', value: 'topics' },
          ]}
          onChange={value => { setInterestScope(value); setPage(1) }}
        />
        {followedRules.length > 0 && (
          <Space wrap size={4}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>已关注主题：</Typography.Text>
            {followedRules.map(rule => (
              <Tag
                key={rule.label}
                color="cyan"
                closable
                onClose={event => {
                  event.preventDefault()
                  topic.mutate({ label: rule.label, preference: 'clear' })
                }}
              >
                {rule.label}
              </Tag>
            ))}
          </Space>
        )}
      </div>
    )}

    {view === 'history' && selectedDate && (() => {
      const formatted = formatArchiveDateHeading(selectedDate, timezone)
      return <div className="news-archive-bar">
        <Space wrap>
          <Button size="small" icon={<ArrowLeftOutlined />} onClick={() => { setSelectedDate(null); setPage(1) }}>
            返回日期归档
          </Button>
          <Typography.Text strong className="news-archive-bar-title">
            <CalendarOutlined /> {formatted.heading}
          </Typography.Text>
          {formatted.weekday && <Tag>{formatted.weekday}</Tag>}
          {formatted.relative && <Tag color="blue">{formatted.relative}</Tag>}
          {selectedBucket && <Typography.Text type="secondary">共 {selectedBucket.total} 条</Typography.Text>}
        </Space>
        <Space size={6}>
          <Button size="small" icon={<LeftOutlined />} disabled={!newerDate}
            onClick={() => { if (newerDate) { setSelectedDate(newerDate); setPage(1) } }}>较新一天</Button>
          <Button size="small" icon={<RightOutlined />} iconPlacement="end" disabled={!olderDate}
            onClick={() => { if (olderDate) { setSelectedDate(olderDate); setPage(1) } }}>较早一天</Button>
        </Space>
      </div>
    })()}

    {showingDateIndex ? (
      historyDates.error ? (
        <Alert type="error" title="无法读取历史归档" action={<Button onClick={() => void historyDates.refetch()}>重试</Button>} />
      ) : historyDates.isPending ? (
        <div style={{ padding: 32, textAlign: 'center' }}><Spin /></div>
      ) : archiveDates.length === 0 ? (
        <Empty description={q ? `没有找到包含「${q}」的历史资讯` : '暂无历史归档资讯'} />
      ) : (
        <>
          <Typography.Text type="secondary">
            {q
              ? `搜索「${q}」命中 ${historyDates.data?.total_days ?? 0} 天 · 共 ${historyDates.data?.total_items ?? 0} 条，点击日期进入查看`
              : `按日期归档 · 共 ${historyDates.data?.total_days ?? 0} 天 · ${historyDates.data?.total_items ?? 0} 条历史资讯，点击日期进入查看`}
          </Typography.Text>
          <div className="news-archive-grid">
            {archiveDates.map(bucket => {
              const formatted = formatArchiveDateHeading(bucket.date, timezone)
              return <Card
                key={bucket.date}
                hoverable
                className="ink-card news-archive-card"
                onClick={() => { setSelectedDate(bucket.date); setPage(1) }}
                role="button"
                tabIndex={0}
                onKeyDown={event => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault()
                    setSelectedDate(bucket.date)
                    setPage(1)
                  }
                }}
              >
                <div className="news-archive-card-head">
                  <Space size={6} wrap>
                    <Typography.Text strong className="news-archive-date">{formatted.heading}</Typography.Text>
                    {formatted.weekday && <Tag>{formatted.weekday}</Tag>}
                    {formatted.relative && <Tag color="blue">{formatted.relative}</Tag>}
                  </Space>
                  <Tag color="default" className="ink-mono">{bucket.total} 条</Tag>
                </div>
                <Space wrap size={4} style={{ marginTop: 8 }}>
                  {bucket.unread > 0 && <Tag color="blue">{bucket.unread} 未读</Tag>}
                  {bucket.interested > 0 && <Tag color="cyan">{bucket.interested} 感兴趣</Tag>}
                  {bucket.hidden > 0 && <Tag>{bucket.hidden} 已隐藏</Tag>}
                  {bucket.sources.slice(0, 4).map(source => <Tag key={source}>{source}</Tag>)}
                  {bucket.sources.length > 4 && <Typography.Text type="secondary" style={{ fontSize: 12 }}>+{bucket.sources.length - 4}</Typography.Text>}
                </Space>
                {bucket.preview_titles.length > 0 && (
                  <ul className="news-archive-previews">
                    {bucket.preview_titles.map((title, idx) => <li key={idx}>{title}</li>)}
                  </ul>
                )}
              </Card>
            })}
          </div>
          {(datesPage > 1 || historyDates.data?.has_more) && <Space>
            <Button disabled={datesPage === 1} onClick={() => setDatesPage(datesPage - 1)}>上一页</Button>
            <Typography.Text>第 {datesPage} 页</Typography.Text>
            <Button disabled={!historyDates.data?.has_more} onClick={() => setDatesPage(datesPage + 1)}>下一页</Button>
          </Space>}
        </>
      )
    ) : query.error ? (
      <Alert type="error" title="无法读取订阅资讯" action={<Button onClick={() => void query.refetch()}>重试</Button>} />
    ) : (
      <>
        <List loading={query.isPending} dataSource={query.data?.items ?? []}
          locale={{
            emptyText: <Empty description={
              view === 'unread' ? '当前未读资讯已全部看完'
                : view === 'interested' ? '暂无感兴趣的内容。点击「感兴趣」可直接收藏单条，或展开箭头关注主题。'
                  : '暂无符合条件的资讯'
            }>
              {view === 'unread' && <Space wrap>
                <Button size="small" onClick={() => switchView('latest')}>查看全部最新</Button>
                <Button size="small" onClick={() => switchView('history')}>按日期查看历史</Button>
              </Space>}
              {view === 'history' && selectedDate && q && (
                <Button size="small" onClick={() => { setSelectedDate(null); setPage(1) }}>在全部日期中搜索「{q}」</Button>
              )}
            </Empty>,
          }}
          renderItem={item => {
            const safeUrl = safeHttpUrl(item.url)
            const followedMatched = item.matched_followed_topics ?? []
            const followedKeys = new Set(followedMatched.map(normalizeTopicKey))
            const blockedMatched = item.matched_blocked_topics ?? []
            const followMenuItems = item.topics.map(label => {
              const rule = topicRuleFor(label, allRules)
              return {
                key: (rule === 'followed' ? 'clear:' : 'follow:') + label,
                label: rule === 'followed' ? `取消关注主题 · ${label}` : `关注主题 · ${label}`,
              }
            })
            const blockMenuItems = item.topics.map(label => {
              const rule = topicRuleFor(label, allRules)
              return {
                key: (rule === 'blocked' ? 'clear:' : 'block:') + label,
                label: rule === 'blocked' ? `取消屏蔽主题 · ${label}` : `屏蔽主题 · ${label}`,
              }
            })
            return <List.Item>
              <Card className="ink-card desktop-reading-card" data-read={Boolean(item.read_at) || undefined} style={{ width: '100%' }}>
                <Space orientation="vertical">
                  <Button type="link" className="subscription-title" onClick={event => openStory(item, event.currentTarget)}>{item.title}</Button>
                  <Space wrap>
                    <Tag>{item.source}</Tag>
                    <Typography.Text type="secondary">{new Date(item.published_at).toLocaleString('zh-CN')}</Typography.Text>
                    {item.read_at ? <Tag>已读</Tag> : <Tag color="blue">未读</Tag>}
                    {item.feedback === 'interested' && <Tag color="gold">已收藏</Tag>}
                    {followedMatched.map(label => <Tag key={'f-' + label} color="cyan">已关注 · {label}</Tag>)}
                    {item.ai_summary && item.ai_summary_scope === 'full_article' && <Tag color="green">AI 全文速览</Tag>}
                    {item.feedback === 'hidden' && <Tag>已隐藏</Tag>}
                    {blockedMatched.map(label => <Tag key={'b-' + label}>已屏蔽 · {label}</Tag>)}
                    {item.topics.filter(label => !followedKeys.has(normalizeTopicKey(label))).slice(0, 4).map(label => <Tag key={label}>{label}</Tag>)}
                  </Space>
                  {item.summary && <Typography.Paragraph ellipsis={{ rows: 2 }}>{item.summary}</Typography.Paragraph>}
                  <Space wrap>
                    <Button size="small" onClick={event => openStory(item, event.currentTarget)}>
                      {item.summary.trim() ? '查看完整摘要' : '查看详情'}
                    </Button>
                    <Space.Compact size="small">
                      <Button
                        size="small"
                        icon={item.feedback === 'interested' ? <StarFilled /> : <StarOutlined />}
                        type={item.feedback === 'interested' ? 'primary' : 'default'}
                        onClick={() => reading.mutate({ id: item.id, feedback: item.feedback === 'interested' ? 'clear' : 'interested' })}
                      >
                        {item.feedback === 'interested' ? '已感兴趣' : '感兴趣'}
                      </Button>
                      {followMenuItems.length > 0 && (
                        <Dropdown
                          trigger={['click']}
                          menu={{
                            items: followMenuItems,
                            onClick: ({ key }) => {
                              if (key.startsWith('clear:')) {
                                topic.mutate({ label: key.slice(6), preference: 'clear' })
                              } else {
                                topic.mutate({ item_id: item.id, label: key.slice(7), preference: 'followed' })
                              }
                            },
                          }}
                        >
                          <Button size="small" type={item.feedback === 'interested' ? 'primary' : 'default'} icon={<DownOutlined />} aria-label="关注主题选项" />
                        </Dropdown>
                      )}
                    </Space.Compact>
                    <Space.Compact size="small">
                      <Button
                        size="small"
                        onClick={() => reading.mutate({ id: item.id, feedback: item.feedback === 'hidden' ? 'clear' : 'hidden' })}
                      >
                        {item.feedback === 'hidden' ? '恢复显示' : '不感兴趣'}
                      </Button>
                      {blockMenuItems.length > 0 && (
                        <Dropdown
                          trigger={['click']}
                          menu={{
                            items: blockMenuItems,
                            onClick: ({ key }) => {
                              if (key.startsWith('clear:')) {
                                topic.mutate({ label: key.slice(6), preference: 'clear' })
                              } else {
                                topic.mutate({ item_id: item.id, label: key.slice(6), preference: 'blocked' })
                              }
                            },
                          }}
                        >
                          <Button size="small" icon={<DownOutlined />} aria-label="屏蔽主题选项" />
                        </Dropdown>
                      )}
                    </Space.Compact>
                    {item.read_at
                      ? <Button size="small" type="link" onClick={() => reading.mutate({ id: item.id, read: false })}>标为未读</Button>
                      : <Button size="small" type="link" onClick={() => reading.mutate({ id: item.id, read: true })}>标为已读</Button>}
                    {safeUrl && <Button size="small" type="link" href={safeUrl} target="_blank" rel="noopener noreferrer"
                      onClick={() => { if (!item.read_at) reading.mutate({ id: item.id, read: true, deferRefresh: true }) }}>原文</Button>}
                  </Space>
                </Space>
              </Card>
            </List.Item>
          }} />
        {(page > 1 || query.data?.has_more) && <Space>
          <Button disabled={page === 1} onClick={() => setPage(page - 1)}>上一页</Button>
          <Typography.Text>第 {page} 页</Typography.Text>
          <Button disabled={!query.data?.has_more} onClick={() => setPage(page + 1)}>下一页</Button>
        </Space>}
      </>
    )}

    <StoryDetail item={active} close={close} />
    {linked > 0 && detail.isError && <Alert type="warning" title="无法打开这条资讯" closable onClose={close} />}
    <Drawer title="资讯主题" open={showRules} onClose={() => setShowRules(false)} size="min(420px, 100vw)" push={false}>
      <List dataSource={allRules} locale={{ emptyText: '还没有关注或屏蔽的主题' }}
        renderItem={rule => <List.Item actions={[<Button key="clear" onClick={() => topic.mutate({ label: rule.label, preference: 'clear' })}>取消</Button>]}>
          <Tag color={rule.preference === 'blocked' ? 'default' : 'cyan'}>{rule.preference === 'blocked' ? '已屏蔽' : '已关注'}</Tag>{rule.label}
        </List.Item>} />
    </Drawer>
  </div>
}
