import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  Button,
  Card,
  Collapse,
  DatePicker,
  Empty,
  Input,
  List,
  Pagination,
  Select,
  Space,
  Spin,
  Tabs,
  Tag,
  Tooltip,
  Typography,
  App,
} from 'antd'
import {
  BookOutlined,
  CommentOutlined,
  DislikeOutlined,
  LikeOutlined,
  LinkOutlined,
  ReadOutlined,
} from '@ant-design/icons'
import type { Dayjs } from 'dayjs'
import { api } from '../api'
import { PageTitle, RefreshButton, StatusTag, sentimentTags } from '../components/Common'
import { AddPaperToDirectionModal, PaperReviewDrawer } from '../components/PaperInsight'
import type { PageResult, PaperComment, PortalMe, PortalRecommendation } from '../types'

const channelOptions = [
  { value: 'digest', label: '每日精选' },
  { value: 'realtime', label: '实时推送' },
  { value: 'explore', label: '探索推荐' },
]

const statusOptions = [
  { value: 'pushed', label: '已推送' },
  { value: 'selected', label: '待推送' },
  { value: 'skipped', label: '已跳过' },
  { value: 'failed', label: '推送失败' },
]

const feedbackButtons = [
  { action: 'interested', label: '有用', icon: <LikeOutlined />, color: 'green' },
  { action: 'not_relevant', label: '无关', icon: <DislikeOutlined />, color: 'red' },
  { action: 'read_later', label: '收藏', icon: <BookOutlined />, color: 'blue' },
  { action: 'deep_dive', label: '深度解读', icon: <ReadOutlined />, color: 'purple' },
] as const

const sourceLabels: Record<string, string> = {
  arxiv: 'arXiv',
  semantic_scholar: 'Semantic Scholar',
  pubmed: 'PubMed',
  crossref: 'Crossref',
}

function paperVenue(paper: PortalRecommendation['paper']): string {
  if (paper.venue) return paper.venue
  const parts = [sourceLabels[paper.source] ?? paper.source]
  if (paper.categories.length > 0) parts.push(paper.categories[0])
  if (paper.published_at) parts.push(paper.published_at.slice(0, 7))
  return parts.join(' · ')
}

interface Filters {
  chatId: string
  q: string
  channel?: string
  status?: string
  range: [Dayjs | null, Dayjs | null] | null
  page: number
  pageSize: number
}

const initialFilters: Filters = { chatId: '', q: '', range: null, page: 1, pageSize: 20 }

function PaperCommentSection({
  paperId,
  onCommentAdded,
}: {
  paperId: number
  onCommentAdded: () => void
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState('')

  const commentsQuery = useQuery({
    queryKey: ['portal-comments', paperId],
    queryFn: () =>
      api<{ items: PaperComment[]; total: number }>(`/api/member/comments?paper_id=${paperId}`),
  })

  const submit = useMutation({
    mutationFn: (content: string) =>
      api('/api/member/comments', {
        method: 'POST',
        body: JSON.stringify({ paper_id: paperId, content }),
      }),
    onSuccess: () => {
      message.success('点评已提交，组内成员可见，并将用于改进推荐')
      setDraft('')
      queryClient.invalidateQueries({ queryKey: ['portal-comments', paperId] })
      onCommentAdded()
    },
    onError: (error: Error) => message.error(error.message),
  })

  const comments = commentsQuery.data?.items ?? []

  return (
    <div style={{ marginTop: 8, padding: '8px 12px', background: '#fafafa', borderRadius: 8 }}>
      <Space direction="vertical" style={{ width: '100%' }} size={8}>
        {commentsQuery.isPending ? (
          <Spin size="small" />
        ) : comments.length === 0 ? (
          <Typography.Text type="secondary">还没有点评，来写第一条吧</Typography.Text>
        ) : (
          comments.map((comment) => {
            const tag = comment.sentiment ? sentimentTags[comment.sentiment] : undefined
            return (
              <div key={comment.id}>
                <Space size={6} wrap>
                  <Typography.Text strong>{comment.member_name}</Typography.Text>
                  {tag && <Tag color={tag.color}>{tag.label}</Tag>}
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {new Date(comment.created_at).toLocaleString('zh-CN')}
                  </Typography.Text>
                </Space>
                <Typography.Paragraph style={{ marginBottom: 4 }}>
                  {comment.content}
                </Typography.Paragraph>
              </div>
            )
          })
        )}
        <Input.TextArea
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder="写下你的点评（组内共享，并帮助推荐更准）"
          maxLength={1000}
          autoSize={{ minRows: 2, maxRows: 5 }}
        />
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {draft.length} / 1000
          </Typography.Text>
          <Button
            type="primary"
            size="small"
            loading={submit.isPending}
            disabled={draft.trim().length === 0}
            onClick={() => submit.mutate(draft.trim())}
          >
            提交点评
          </Button>
        </div>
      </Space>
    </div>
  )
}

export default function PortalPapersPage({ embedded = false }: { embedded?: boolean }) {
  const [searchParams, setSearchParams] = useSearchParams()
  const [libraryPaper, setLibraryPaper] = useState<number | null>(null)
  const [reviewPaper, setReviewPaper] = useState<number | null>(null)
  const parsedPaper = Number(searchParams.get('paper_id'))
  const linkedPaper = Number.isSafeInteger(parsedPaper) && parsedPaper > 0 ? parsedPaper : null
  const targetLibraryPaper = libraryPaper ?? (searchParams.get('action') === 'add-to-direction' ? linkedPaper : null)
  const targetReviewPaper = reviewPaper ?? (searchParams.get('action') === 'review' ? linkedPaper : null)
  const closeLinkedAction = () => setSearchParams(previous => {
    const next = new URLSearchParams(previous)
    next.delete('action')
    next.delete('paper_id')
    return next
  }, { replace: true })
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [filters, setFilters] = useState<Filters>(initialFilters)
  const [search, setSearch] = useState('')
  const [commentPanels, setCommentPanels] = useState<Record<number, boolean>>({})

  const meQuery = useQuery({ queryKey: ['portal-me'], enabled: !embedded, queryFn: () => api<PortalMe>('/api/member/auth/me') })

  const params = new URLSearchParams()
  if (filters.chatId) params.set('chat_id', filters.chatId)
  if (filters.q) params.set('q', filters.q)
  if (filters.channel) params.set('channel', filters.channel)
  const status = embedded ? 'pushed' : filters.status
  if (status) params.set('status', status)
  if (filters.range?.[0]) params.set('date_from', filters.range[0].startOf('day').toISOString())
  if (filters.range?.[1]) params.set('date_to', filters.range[1].endOf('day').toISOString())
  params.set('page', String(filters.page))
  params.set('page_size', String(filters.pageSize))

  const listQuery = useQuery({
    queryKey: ['portal-recommendations', params.toString()],
    queryFn: () => api<PageResult<PortalRecommendation>>(`/api/member/recommendations?${params.toString()}`),
  })
  const actions = embedded ? feedbackButtons.slice(0, 2).map((button, index) => ({
    ...button, label: index === 0 ? '喜欢' : '不感兴趣',
  })) : feedbackButtons

  const feedback = useMutation({
    mutationFn: (values: { paper_id: number; action: string }) =>
      api('/api/member/feedback', { method: 'POST', body: JSON.stringify(values) }),
    onSuccess: (_data, values) => {
      const label = actions.find((item) => item.action === values.action)?.label ?? values.action
      message.success(`已记录「${label}」反馈`)
      queryClient.invalidateQueries({ queryKey: ['portal-recommendations'] })
      queryClient.invalidateQueries({ queryKey: ['portal-overview'] })
      queryClient.invalidateQueries({ queryKey: ['portal-bookmarks'] })
      queryClient.invalidateQueries({ queryKey: ['portal-feedback-history'] })
      queryClient.invalidateQueries({ queryKey: ['radar-profile-events'] })
    },
    onError: (error: Error) => message.error(error.message),
  })

  const cancelBookmark = useMutation({
    mutationFn: (paperId: number) => api(`/api/member/bookmarks/${paperId}`, { method: 'DELETE' }),
    onSuccess: () => {
      message.success('已取消收藏')
      queryClient.invalidateQueries({ queryKey: ['portal-recommendations'] })
      queryClient.invalidateQueries({ queryKey: ['portal-bookmarks'] })
      queryClient.invalidateQueries({ queryKey: ['portal-feedback-history'] })
    },
    onError: (error: Error) => message.error(error.message),
  })

  const chats = meQuery.data?.chats ?? []
  const tabItems = [
    { key: '', label: '全部群' },
    ...chats.map((chat) => ({ key: chat.chat_id, label: chat.chat_name ?? chat.chat_id })),
  ]

  return (
    <div>
      {!embedded && targetLibraryPaper != null && <AddPaperToDirectionModal key={targetLibraryPaper} paperId={targetLibraryPaper} entryPoint={linkedPaper === targetLibraryPaper ? 'feishu' : 'portal'} onClose={() => { setLibraryPaper(null); closeLinkedAction() }} />}
      {!embedded && targetReviewPaper != null && <PaperReviewDrawer key={targetReviewPaper} paperId={targetReviewPaper} onClose={() => { setReviewPaper(null); closeLinkedAction() }} />}
      {!embedded && <PageTitle
        title="历史论文"
        description="所有历史推荐的论文，按群分类，支持搜索与筛选，可直接反馈兴趣"
        extra={<RefreshButton onClick={() => listQuery.refetch()} loading={listQuery.isFetching} />}
      />}
      {!embedded && <Tabs
        activeKey={filters.chatId}
        items={tabItems}
        onChange={(key) => setFilters((prev) => ({ ...prev, chatId: key, page: 1 }))}
      />}
      <Card style={{ marginBottom: 16 }}>
        <Space wrap>
          <Input.Search
            allowClear
            placeholder="搜索标题 / 摘要关键词"
            style={{ width: 260 }}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            onSearch={(value) => setFilters((prev) => ({ ...prev, q: value.trim(), page: 1 }))}
          />
          {!embedded && <Select
            allowClear
            placeholder="推送渠道"
            style={{ width: 140 }}
            options={channelOptions}
            value={filters.channel}
            onChange={(value) => setFilters((prev) => ({ ...prev, channel: value, page: 1 }))}
          />}
          {!embedded && <Select
            allowClear
            placeholder="推送状态"
            style={{ width: 140 }}
            options={statusOptions}
            value={filters.status}
            onChange={(value) => setFilters((prev) => ({ ...prev, status: value, page: 1 }))}
          />}
          <DatePicker.RangePicker
            value={filters.range}
            onChange={(range) => setFilters((prev) => ({ ...prev, range, page: 1 }))}
          />
        </Space>
      </Card>
      {listQuery.isPending ? (
        <div className="boot-screen"><Spin size="large" /></div>
      ) : listQuery.isError ? (
        <Alert type="error" showIcon message="加载论文列表失败" description={(listQuery.error as Error).message} />
      ) : listQuery.data.items.length === 0 ? (
        <Card><Empty description={embedded ? '暂无论文推荐。首次使用可点击立即扫描。' : '没有符合条件的推荐记录'} /></Card>
      ) : (
        <>
          <List
            dataSource={listQuery.data.items}
            renderItem={(item) => (
              <Card style={{ marginBottom: 12 }} key={item.id}>
                <Space direction="vertical" style={{ width: '100%' }} size={8}>
                  <Space wrap align="center">
                    <Typography.Link href={item.paper.url} target="_blank" strong style={{ fontSize: 16 }}>
                      {item.paper.title}
                    </Typography.Link>
                    {!embedded && <StatusTag status={item.status} />}
                    {item.content_lane === 'classic' && <Tag color="purple">经典回顾</Tag>}
                    {!embedded && <Tag color="blue">{channelOptions.find((option) => option.value === item.channel)?.label ?? item.channel}</Tag>}
                    {!embedded && item.chat_name && <Tag>{item.chat_name}</Tag>}
                    <Tag color="gold">匹配分 {item.score.toFixed(2)}</Tag>
                  </Space>
                  <Typography.Text type="secondary">
                    {item.paper.authors.slice(0, 6).join(', ')}
                    {item.paper.authors.length > 6 ? ' 等' : ''}
                    {' · '}出处：{paperVenue(item.paper)}
                    {' · '}推荐于 {new Date(item.recommended_at).toLocaleString('zh-CN')}
                    {!embedded && item.pushed_at && <> · 推送于 {new Date(item.pushed_at).toLocaleString('zh-CN')}</>}
                  </Typography.Text>
                  {item.reason && (
                    <Typography.Text><Tag color="cyan">推荐理由</Tag>{item.reason}</Typography.Text>
                  )}
                  {Boolean(item.direction_evidence?.length) && <Collapse size="small" ghost items={[{
                    key: 'evidence', label: '查看方向与版本依据', children: <Space direction="vertical" size={12} style={{ width: '100%' }}>
                      {item.direction_evidence?.map(hit => <div key={hit.direction_id}>
                        <Space wrap><Typography.Text strong>{hit.direction_name}</Typography.Text>
                          {hit.version_no != null && <Tag>v{hit.version_no}</Tag>}
                          {hit.confirmed_at && <Typography.Text type="secondary">{new Date(hit.confirmed_at).toLocaleString('zh-CN')}确认</Typography.Text>}
                        </Space>
                        <Typography.Paragraph style={{ marginBottom: 6 }}>{hit.reason}</Typography.Paragraph>
                        <Space wrap>{hit.hit_concepts.map(concept => <Tag key={concept}>{concept}</Tag>)}</Space>
                      </div>)}
                    </Space>,
                  }]} />}
                  <Typography.Paragraph type="secondary" ellipsis={{ rows: 3, expandable: true, symbol: '展开' }} style={{ marginBottom: 0 }}>
                    {item.paper.summary_zh || item.paper.abstract}
                  </Typography.Paragraph>
                  {embedded && Boolean(item.paper.contributions?.length) && <div>
                    <Typography.Text strong>核心贡献</Typography.Text>
                    <ul className="radar-detail-list">{item.paper.contributions?.map((contribution, index) =>
                      <li key={index}>{contribution}</li>)}</ul>
                  </div>}
                  <Space wrap>
                    {!embedded && <Button size="small" onClick={() => setReviewPaper(item.paper.id)}>质量与可复现性</Button>}
                    {!embedded && <Button size="small" onClick={() => setLibraryPaper(item.paper.id)}>加入方向资料库</Button>}
                    {actions.map(({ action, label, icon, color }) => {
                      const active = item.feedback_actions.includes(action)
                      return (
                        <Tooltip key={action} title={active && action === 'read_later' ? '点击取消收藏' : active ? '已反馈' : `反馈：${label}`}>
                          <Button
                            size="small"
                            icon={icon}
                            type={active ? 'primary' : 'default'}
                            aria-pressed={active}
                            style={active ? undefined : { color }}
                            loading={(feedback.isPending && feedback.variables?.paper_id === item.paper.id && feedback.variables?.action === action) || (action === 'read_later' && cancelBookmark.isPending && cancelBookmark.variables === item.paper.id)}
                            onClick={() => active && action === 'read_later' ? cancelBookmark.mutate(item.paper.id) : feedback.mutate({ paper_id: item.paper.id, action })}
                          >
                            {active && action === 'read_later' ? '已收藏' : label}
                          </Button>
                        </Tooltip>
                      )
                    })}
                    <Button size="small" type="link" icon={<LinkOutlined />} href={item.paper.url} target="_blank">原文</Button>
                    {item.paper.pdf_url && (
                      <Button size="small" type="link" icon={<LinkOutlined />} href={item.paper.pdf_url} target="_blank">PDF</Button>
                    )}
                    {!embedded && <Button
                      size="small"
                      type={commentPanels[item.paper.id] ? 'primary' : 'link'}
                      ghost={commentPanels[item.paper.id]}
                      icon={<CommentOutlined />}
                      onClick={() =>
                        setCommentPanels((prev) => ({ ...prev, [item.paper.id]: !prev[item.paper.id] }))
                      }
                    >
                      点评{item.comment_count > 0 ? ` ${item.comment_count}` : ''}
                    </Button>}
                  </Space>
                  {!embedded && commentPanels[item.paper.id] && (
                    <PaperCommentSection
                      paperId={item.paper.id}
                      onCommentAdded={() =>
                        queryClient.invalidateQueries({ queryKey: ['portal-recommendations'] })
                      }
                    />
                  )}
                </Space>
              </Card>
            )}
          />
          <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
            <Pagination
              current={listQuery.data.page}
              pageSize={listQuery.data.page_size}
              total={listQuery.data.total}
              showSizeChanger
              showTotal={(total) => `共 ${total} 条`}
              onChange={(page, pageSize) => setFilters((prev) => ({ ...prev, page, pageSize }))}
            />
          </div>
        </>
      )}
    </div>
  )
}
