import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Select, Space, Table } from 'antd'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { PageTitle, RefreshButton, StatusTag } from '../components/Common'
import type { Chat, MemberRecommendation, PageResult } from '../types'

export default function RecommendationsPage() {
  const [page, setPage] = useState(1)
  const [chatId, setChatId] = useState<string>()
  const [status, setStatus] = useState<string>()
  const query = useQuery({
    queryKey: ['recommendations', page, chatId, status],
    queryFn: () => api<PageResult<MemberRecommendation>>(`/api/admin/recommendations${queryString({ page, page_size: 20, chat_id: chatId, status })}`),
  })
  const chats = useQuery({
    queryKey: ['recommendation-chat-options'],
    queryFn: () => api<PageResult<Chat>>('/api/admin/chats?page_size=100'),
  })

  return (
    <>
      <PageTitle title="成员推荐" description="查看每位成员实际入选和推送的个性化论文" extra={<RefreshButton onClick={() => query.refetch()} loading={query.isFetching} />} />
      <div className="table-toolbar">
        <Space wrap>
          <Select allowClear placeholder="筛选群组" value={chatId} onChange={(value) => { setChatId(value); setPage(1) }} style={{ width: 260 }} options={chats.data?.items.map((chat) => ({ value: chat.chat_id, label: chat.chat_name || chat.chat_id }))} />
          <Select allowClear placeholder="推送状态" value={status} onChange={(value) => { setStatus(value); setPage(1) }} style={{ width: 150 }} options={['selected', 'pushed', 'failed'].map((value) => ({ value, label: value }))} />
        </Space>
      </div>
      <Table<MemberRecommendation>
        rowKey="id"
        loading={query.isPending}
        dataSource={query.data?.items}
        scroll={{ x: 1250 }}
        pagination={{ current: page, pageSize: 20, total: query.data?.total, showTotal: (total) => `共 ${total} 条推荐`, onChange: setPage }}
        columns={[
          { title: '成员', key: 'member', width: 190, render: (_, row) => <div className="primary-cell"><b>{row.member_name || '未命名成员'}</b><span>{row.member_open_id}</span></div> },
          { title: '论文', dataIndex: 'paper_title', width: 360, ellipsis: true },
          { title: '分数', dataIndex: 'score', width: 90, render: (value) => <span className={`score-badge score-${value >= 80 ? 'high' : value >= 65 ? 'mid' : 'low'}`}>{value}</span> },
          { title: '排名', dataIndex: 'rank', width: 75, render: (value) => `#${value}` },
          { title: '理由', dataIndex: 'reason', width: 320, ellipsis: true },
          { title: '状态', dataIndex: 'status', width: 105, render: (value) => <StatusTag status={value} /> },
          { title: '推荐时间', dataIndex: 'recommended_at', width: 170, render: (value) => dayjs(value).format('YYYY-MM-DD HH:mm') },
        ]}
      />
    </>
  )
}
