import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Card, Col, Row, Select, Space, Statistic, Table, Tag } from 'antd'
import { LikeOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import type { MemberFeedback, PageResult } from '../types'

const actionColors: Record<string, string> = {
  interested: 'green',
  not_relevant: 'red',
  read_later: 'blue',
  deep_dive: 'purple',
}

const actionLabels: Record<string, string> = {
  interested: '感兴趣',
  not_relevant: '不相关',
  read_later: '稍后阅读',
  deep_dive: '深度解读',
}

export default function FeedbackPage() {
  const [page, setPage] = useState(1)
  const [action, setAction] = useState<string>()
  const stats = useQuery({
    queryKey: ['feedback-stats'],
    queryFn: () => api<{ total: number; by_action: Record<string, number> }>('/api/admin/feedback/stats'),
  })
  const query = useQuery({
    queryKey: ['feedback', page, action],
    queryFn: () => api<PageResult<MemberFeedback>>(`/api/admin/feedback${queryString({ page, page_size: 20, action })}`),
  })

  const byAction = stats.data?.by_action || {}

  return (
    <>
      <PageTitle
        title="反馈统计"
        description="成员在推荐卡片上的交互反馈，会异步写入画像学习事件"
        extra={<RefreshButton onClick={() => { stats.refetch(); query.refetch() }} loading={stats.isFetching || query.isFetching} />}
      />
      <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
        <Col xs={12} md={6}><Card><Statistic title="总反馈" value={stats.data?.total ?? 0} prefix={<LikeOutlined />} /></Card></Col>
        <Col xs={12} md={6}><Card><Statistic title="感兴趣" value={byAction.interested ?? 0} valueStyle={{ color: '#3f8600' }} /></Card></Col>
        <Col xs={12} md={6}><Card><Statistic title="不相关" value={byAction.not_relevant ?? 0} valueStyle={{ color: '#cf1322' }} /></Card></Col>
        <Col xs={12} md={6}><Card><Statistic title="深度解读" value={byAction.deep_dive ?? 0} /></Card></Col>
      </Row>
      <div className="table-toolbar">
        <Space>
          <Select
            allowClear
            placeholder="筛选动作"
            style={{ width: 180 }}
            value={action}
            onChange={(value) => { setAction(value); setPage(1) }}
            options={Object.entries(actionLabels).map(([value, label]) => ({ value, label }))}
          />
        </Space>
      </div>
      <Table<MemberFeedback>
        rowKey="id"
        loading={query.isPending}
        dataSource={query.data?.items}
        scroll={{ x: 1100 }}
        pagination={{
          current: page,
          pageSize: 20,
          total: query.data?.total,
          showTotal: (total) => `共 ${total} 条反馈`,
          onChange: setPage,
        }}
        columns={[
          {
            title: '成员',
            key: 'member',
            width: 180,
            render: (_, row) => (
              <div className="primary-cell">
                <b>{row.member_name || '未命名'}</b>
                <span>{row.member_open_id}</span>
              </div>
            ),
          },
          {
            title: '论文',
            key: 'paper',
            width: 360,
            render: (_, row) => (
              <div className="primary-cell">
                <b>{row.paper_title}</b>
                <span>{row.paper_source} · {row.paper_external_id}</span>
              </div>
            ),
          },
          {
            title: '动作',
            dataIndex: 'action',
            width: 120,
            render: (value: string) => <Tag color={actionColors[value] || 'default'}>{actionLabels[value] || value}</Tag>,
          },
          {
            title: '任务',
            dataIndex: 'source_job_id',
            width: 140,
            ellipsis: true,
            render: (value) => value || '—',
          },
          {
            title: '时间',
            dataIndex: 'created_at',
            width: 170,
            render: (value) => dayjs(value).format('YYYY-MM-DD HH:mm'),
          },
        ]}
      />
    </>
  )
}
