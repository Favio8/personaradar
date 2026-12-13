import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  App,
  Button,
  Card,
  Empty,
  Input,
  List,
  Pagination,
  Space,
  Spin,
  Tabs,
  Tag,
  Typography,
} from 'antd'
import { api } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import { AddPaperToDirectionModal, PaperReviewDrawer } from '../components/PaperInsight'
import { safeHttpUrl } from '../components/safeUrl'
import type { PageResult } from '../types'

interface Bookmark {
  paper_id: number
  title: string
  summary: string
  authors: string[]
  venue: string | null
  url: string
  pdf_url: string | null
  saved_at: string
}

interface Feedback {
  id: number
  paper_id: number
  title: string
  action: string
  created_at: string
  processed_at: string | null
  state: string
  topics: string[]
  weight_delta: number | null
}

interface History extends PageResult<Feedback> {
  policy: Record<string, number>
}

const actions: Record<string, string> = {
  interested: '有用',
  not_relevant: '无关',
  deep_dive: '深度解读',
  read_later: '收藏',
}
const states: Record<string, string> = {
  pending: '已记录，等待画像处理',
  applied: '已进入画像学习',
  no_topics: '已处理，缺少可学习主题',
  expired: '详细事件已超过保留期',
  saved: '当前已收藏',
  removed: '已取消收藏',
}

export default function PortalLibraryPage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') === 'feedback' ? 'feedback' : 'bookmarks'
  const [search, setSearch] = useState('')
  const [q, setQ] = useState('')
  const [page, setPage] = useState(1)
  const [reviewPaper, setReviewPaper] = useState<number | null>(null)
  const [libraryPaper, setLibraryPaper] = useState<number | null>(null)
  const query = new URLSearchParams({ q, page: String(page), page_size: '20' })
  const bookmarks = useQuery({
    queryKey: ['portal-bookmarks', query.toString()],
    queryFn: () => api<PageResult<Bookmark>>(`/api/member/bookmarks?${query}`),
    enabled: tab === 'bookmarks',
  })
  const feedback = useQuery({
    queryKey: ['portal-feedback-history', query.toString()],
    queryFn: () => api<History>(`/api/member/feedback-history?${query}`),
    enabled: tab === 'feedback',
  })
  const remove = useMutation({
    mutationFn: (paperId: number) => api(`/api/member/bookmarks/${paperId}`, { method: 'DELETE' }),
    onSuccess: () => {
      message.success('已取消收藏')
      queryClient.invalidateQueries({ queryKey: ['portal-bookmarks'] })
      queryClient.invalidateQueries({ queryKey: ['portal-recommendations'] })
      queryClient.invalidateQueries({ queryKey: ['portal-feedback-history'] })
      setPage(1)
    },
    onError: (error: Error) => message.error(error.message),
  })
  const current = tab === 'bookmarks' ? bookmarks : feedback
  const policy = feedback.data?.policy

  return (
    <div>
      <PageTitle
        title="收藏与反馈"
        description="飞书和门户收藏统一保存在这里，可查看反馈参与画像学习的记录。"
        extra={<RefreshButton onClick={() => current.refetch()} loading={current.isFetching} />}
      />
      <Tabs
        activeKey={tab}
        items={[
          { key: 'bookmarks', label: '我的收藏' },
          { key: 'feedback', label: '反馈与推荐影响' },
        ]}
        onChange={(key) => {
          setParams(key === 'feedback' ? { tab: key } : {})
          setPage(1)
        }}
      />
      {tab === 'feedback' && policy && (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message="反馈如何参与推荐"
          description={
            <Space orientation="vertical" size={4}>
              <span>
                有用以 {policy.interested}、深度解读以 {policy.deep_dive}{' '}
                的事件权重积累正向主题，无关以 {policy.not_relevant}{' '}
                积累负向主题。收藏用于个人阅读管理。
              </span>
              <span>
                画像事件按 {policy.half_life_days} 天半衰期计算，详细事件保留{' '}
                {policy.event_ttl_days}{' '}
                天。下方展示每次实际提取的主题与记录权重，后续推送仍须通过当前相关性资格。
              </span>
            </Space>
          }
        />
      )}
      <Input.Search
        placeholder="搜索论文标题"
        allowClear
        value={search}
        style={{ maxWidth: 420, marginBottom: 16 }}
        onChange={(event) => setSearch(event.target.value)}
        onSearch={(value) => {
          setQ(value.trim())
          setPage(1)
        }}
      />
      {current.isPending ? (
        <Spin />
      ) : current.isError ? (
        <Alert type="error" showIcon message="加载失败" description={current.error.message} />
      ) : (
        <>
          {tab === 'bookmarks' && (
            <List
              dataSource={bookmarks.data?.items ?? []}
              locale={{ emptyText: <Empty description="还没有收藏的论文" /> }}
              renderItem={(item) => {
                const paperUrl = safeHttpUrl(item.url)
                const pdfUrl = safeHttpUrl(item.pdf_url)
                return (
                <Card key={item.paper_id} style={{ marginBottom: 12 }}>
                  <Space orientation="vertical" style={{ width: '100%' }} size={8}>
                    {paperUrl ? (
                      <Typography.Link strong href={paperUrl} target="_blank" rel="noopener noreferrer">
                        {item.title}
                      </Typography.Link>
                    ) : (
                      <Typography.Text strong>{item.title}</Typography.Text>
                    )}
                    <Typography.Text type="secondary">
                      {item.authors.slice(0, 6).join(', ')} {item.venue && ` · ${item.venue}`} ·
                      收藏于 {new Date(item.saved_at).toLocaleString('zh-CN')}
                    </Typography.Text>
                    <Typography.Paragraph
                      ellipsis={{ rows: 3, expandable: true, symbol: '展开' }}
                      style={{ marginBottom: 0 }}
                    >
                      {item.summary}
                    </Typography.Paragraph>
                    <Space wrap>
                      <Button size="small" onClick={() => setLibraryPaper(item.paper_id)}>
                        加入方向资料库
                      </Button>
                      <Button size="small" onClick={() => setReviewPaper(item.paper_id)}>
                        质量与可复现性
                      </Button>
                      {pdfUrl && (
                        <Button size="small" href={pdfUrl} target="_blank" rel="noopener noreferrer">
                          PDF
                        </Button>
                      )}
                      <Button
                        size="small"
                        loading={remove.isPending && remove.variables === item.paper_id}
                        onClick={() => remove.mutate(item.paper_id)}
                      >
                        取消收藏
                      </Button>
                    </Space>
                  </Space>
                </Card>
                )
              }}
            />
          )}
          {tab === 'feedback' && (
            <List
              dataSource={feedback.data?.items ?? []}
              locale={{ emptyText: <Empty description="还没有反馈记录" /> }}
              renderItem={(item) => (
                <Card key={item.id} style={{ marginBottom: 12 }}>
                  <Space orientation="vertical" style={{ width: '100%' }} size={8}>
                    <Typography.Text strong>{item.title}</Typography.Text>
                    <Space wrap>
                      <Tag>{actions[item.action] ?? item.action}</Tag>
                      <Tag color={item.state === 'pending' ? 'orange' : 'blue'}>
                        {states[item.state] ?? item.state}
                      </Tag>
                      <Typography.Text type="secondary">
                        {new Date(item.created_at).toLocaleString('zh-CN')}
                      </Typography.Text>
                    </Space>
                    {item.topics.length > 0 && (
                      <Space wrap>
                        <Typography.Text>
                          {item.action === 'not_relevant' ? '负向主题' : '正向主题'}
                        </Typography.Text>
                        {item.topics.map((topic) => (
                          <Tag key={topic}>{topic}</Tag>
                        ))}
                      </Space>
                    )}
                    {item.weight_delta != null && (
                      <Typography.Text type="secondary">
                        记录权重 {item.weight_delta} · 处理于{' '}
                        {item.processed_at && new Date(item.processed_at).toLocaleString('zh-CN')}
                      </Typography.Text>
                    )}
                    <Button size="small" onClick={() => setReviewPaper(item.paper_id)}>
                      查看论文评审
                    </Button>
                  </Space>
                </Card>
              )}
            />
          )}
          <Pagination
            current={page}
            total={current.data?.total ?? 0}
            pageSize={20}
            showSizeChanger={false}
            onChange={setPage}
            showTotal={(total) => `共 ${total} 条`}
          />
        </>
      )}
      {libraryPaper != null && (
        <AddPaperToDirectionModal
          paperId={libraryPaper}
          entryPoint="portal"
          onClose={() => setLibraryPaper(null)}
        />
      )}
      {reviewPaper != null && (
        <PaperReviewDrawer paperId={reviewPaper} onClose={() => setReviewPaper(null)} />
      )}
    </div>
  )
}
