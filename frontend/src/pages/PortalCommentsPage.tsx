import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Card, Checkbox, Empty, Input, Pagination, Select, Space, Tag, Typography } from 'antd'
import { api, queryString } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import { safeHttpUrl } from '../components/safeUrl'
import { sentimentTags } from '../components/sentimentTags'
import type { CommentHistoryItem, PageResult, PortalMe } from '../types'

const sentimentOptions = [
  { value: 'positive', label: '看好' },
  { value: 'negative', label: '不看好' },
  { value: 'neutral', label: '中性' },
]

export default function PortalCommentsPage() {
  const [page, setPage] = useState(1)
  const [chatId, setChatId] = useState('')
  const [sentiment, setSentiment] = useState<string>()
  const [mineOnly, setMineOnly] = useState(false)
  const [search, setSearch] = useState('')

  const meQuery = useQuery({ queryKey: ['portal-me'], queryFn: () => api<PortalMe>('/api/member/auth/me') })

  const params = queryString({
    page,
    page_size: 20,
    chat_id: chatId || undefined,
    sentiment,
    mine_only: mineOnly || undefined,
    q: search || undefined,
  })
  const query = useQuery({
    queryKey: ['portal-comment-history', params],
    queryFn: () => api<PageResult<CommentHistoryItem>>(`/api/member/comments/history${params}`),
  })

  const chats = meQuery.data?.chats ?? []

  return (
    <>
      <PageTitle
        title="历史点评"
        description="组内共享的论文点评记录，帮助推荐越来越准"
        extra={<RefreshButton onClick={() => query.refetch()} loading={query.isFetching} />}
      />
      <Card size="small" style={{ marginBottom: 16 }}>
        <Space wrap size={12}>
          <Input.Search
            allowClear
            placeholder="搜索点评内容 / 论文标题"
            style={{ width: 260 }}
            onSearch={(value) => { setSearch(value.trim()); setPage(1) }}
          />
          <Select
            allowClear
            placeholder="推送群"
            style={{ width: 200 }}
            value={chatId || undefined}
            onChange={(value) => { setChatId(value ?? ''); setPage(1) }}
            options={chats.map((chat) => ({ value: chat.chat_id, label: chat.chat_name ?? chat.chat_id }))}
          />
          <Select
            allowClear
            placeholder="情感倾向"
            style={{ width: 140 }}
            value={sentiment}
            onChange={(value) => { setSentiment(value); setPage(1) }}
            options={sentimentOptions}
          />
          <Checkbox
            checked={mineOnly}
            onChange={(event) => { setMineOnly(event.target.checked); setPage(1) }}
          >
            只看我的
          </Checkbox>
        </Space>
      </Card>
      {query.isPending ? null : (query.data?.items.length ?? 0) === 0 ? (
        <Empty description="还没有点评，去历史论文里写第一条吧" />
      ) : (
        (query.data?.items ?? []).map((item) => {
          const tag = item.sentiment ? sentimentTags[item.sentiment] : undefined
          return (
            <Card key={item.id} size="small" style={{ marginBottom: 12 }}>
              <Space size={6} wrap>
                <Typography.Text strong>{item.member_name}</Typography.Text>
                {tag && <Tag color={tag.color}>{tag.label}</Tag>}
                {item.chat_name && <Tag>{item.chat_name}</Tag>}
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {new Date(item.created_at).toLocaleString('zh-CN')}
                </Typography.Text>
              </Space>
              <Typography.Paragraph style={{ margin: '8px 0 4px' }}>
                {item.content}
              </Typography.Paragraph>
              {(() => {
                const safeUrl = safeHttpUrl(item.paper_url)
                return safeUrl ? (
                  <Typography.Link href={safeUrl} target="_blank" rel="noopener noreferrer" style={{ fontSize: 12 }}>
                    {item.paper_title}
                  </Typography.Link>
                ) : (
                  <Typography.Text style={{ fontSize: 12 }}>{item.paper_title}</Typography.Text>
                )
              })()}
            </Card>
          )
        })
      )}
      <Pagination
        current={page}
        pageSize={20}
        total={query.data?.total ?? 0}
        showTotal={(total) => `共 ${total} 条点评`}
        onChange={setPage}
        style={{ marginTop: 16 }}
      />
    </>
  )
}
