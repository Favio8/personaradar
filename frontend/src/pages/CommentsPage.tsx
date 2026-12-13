import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Card, Col, Input, Row, Select, Space, Statistic, Table, Tag } from 'antd'
import { CommentOutlined, DislikeOutlined, LikeOutlined, MehOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import { safeHttpUrl } from '../components/safeUrl'
import { sentimentTags } from '../components/sentimentTags'
import type { AdminComment, Chat, PageResult } from '../types'

const sentimentOptions = [
  { value: 'positive', label: '看好' },
  { value: 'negative', label: '不看好' },
  { value: 'neutral', label: '中性' },
]

export default function CommentsPage() {
  const [page, setPage] = useState(1)
  const [chatId, setChatId] = useState<string>()
  const [sentiment, setSentiment] = useState<string>()
  const [search, setSearch] = useState('')

  const stats = useQuery({
    queryKey: ['comment-stats'],
    queryFn: () => api<{ total: number; by_sentiment: Record<string, number> }>('/api/admin/comments/stats'),
  })
  const chats = useQuery({
    queryKey: ['chats-for-filter'],
    queryFn: () => api<PageResult<Chat>>('/api/admin/chats?page_size=100'),
  })
  const query = useQuery({
    queryKey: ['admin-comments', page, chatId, sentiment, search],
    queryFn: () =>
      api<PageResult<AdminComment>>(
        `/api/admin/comments${queryString({ page, page_size: 20, chat_id: chatId, sentiment, q: search || undefined })}`,
      ),
  })

  const bySentiment = stats.data?.by_sentiment ?? {}

  return (
    <>
      <PageTitle
        title="历史点评"
        description="全部群、全部成员的论文点评存档，情感由 LLM 异步提取"
        extra={<RefreshButton onClick={() => { stats.refetch(); query.refetch() }} loading={stats.isFetching || query.isFetching} />}
      />
      <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
        <Col xs={12} md={6}><Card><Statistic title="总点评" value={stats.data?.total ?? 0} prefix={<CommentOutlined />} /></Card></Col>
        <Col xs={12} md={6}><Card><Statistic title="看好" value={bySentiment.positive ?? 0} valueStyle={{ color: '#3f8600' }} prefix={<LikeOutlined />} /></Card></Col>
        <Col xs={12} md={6}><Card><Statistic title="不看好" value={bySentiment.negative ?? 0} valueStyle={{ color: '#cf1322' }} prefix={<DislikeOutlined />} /></Card></Col>
        <Col xs={12} md={6}><Card><Statistic title="中性" value={bySentiment.neutral ?? 0} prefix={<MehOutlined />} /></Card></Col>
      </Row>
      <div className="table-toolbar">
        <Space wrap>
          <Input.Search
            allowClear
            placeholder="搜索点评 / 论文 / 成员"
            style={{ width: 260 }}
            onSearch={(value) => { setSearch(value.trim()); setPage(1) }}
          />
          <Select
            allowClear
            placeholder="筛选群"
            style={{ width: 220 }}
            value={chatId}
            onChange={(value) => { setChatId(value); setPage(1) }}
            options={(chats.data?.items ?? []).map((chat) => ({ value: chat.chat_id, label: chat.chat_name ?? chat.chat_id }))}
          />
          <Select
            allowClear
            placeholder="筛选情感"
            style={{ width: 140 }}
            value={sentiment}
            onChange={(value) => { setSentiment(value); setPage(1) }}
            options={sentimentOptions}
          />
        </Space>
      </div>
      <Table<AdminComment>
        rowKey="id"
        loading={query.isPending}
        dataSource={query.data?.items}
        scroll={{ x: 1200 }}
        pagination={{
          current: page,
          pageSize: 20,
          total: query.data?.total,
          showTotal: (total) => `共 ${total} 条点评`,
          onChange: setPage,
        }}
        columns={[
          {
            title: '成员',
            key: 'member',
            width: 160,
            render: (_, row) => (
              <div className="primary-cell">
                <b>{row.member_name}</b>
                <span>{row.member_open_id}</span>
              </div>
            ),
          },
          { title: '群', dataIndex: 'chat_name', width: 160, ellipsis: true, render: (value) => value || '—' },
          {
            title: '论文',
            key: 'paper',
            width: 280,
            render: (_, row) => {
              const safeUrl = safeHttpUrl(row.paper_url)
              return safeUrl ? (
                <a href={safeUrl} target="_blank" rel="noopener noreferrer">
                  {row.paper_title}
                </a>
              ) : (
                row.paper_title
              )
            },
          },
          { title: '点评内容', dataIndex: 'content', ellipsis: true },
          {
            title: '情感',
            dataIndex: 'sentiment',
            width: 90,
            render: (value: string | null) => {
              const tag = value ? sentimentTags[value] : undefined
              return tag ? <Tag color={tag.color}>{tag.label}</Tag> : '—'
            },
          },
          {
            title: '时间',
            dataIndex: 'created_at',
            width: 160,
            render: (value) => dayjs(value).format('YYYY-MM-DD HH:mm'),
          },
        ]}
      />
    </>
  )
}
