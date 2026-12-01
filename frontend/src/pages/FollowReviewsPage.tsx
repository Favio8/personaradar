import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  App,
  Button,
  Card,
  Col,
  Empty,
  List,
  Popconfirm,
  Row,
  Select,
  Space,
  Statistic,
  Table,
  Tag,
} from 'antd'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import type {
  FollowStats,
  GroupFollowBinding,
  PortalFollowSubmission,
} from '../types'

const statusOptions = [
  { value: '', label: '全部状态' },
  { value: 'pending', label: '待审核' },
  { value: 'approved', label: '已通过' },
  { value: 'rejected', label: '已驳回' },
]

const kindLabels: Record<string, string> = {
  author: '作者',
  venue: '会议/期刊',
  source: '实验室/网站/RSS',
}

const statusLabels: Record<string, { color: string; label: string }> = {
  pending: { color: 'orange', label: '待审核' },
  approved: { color: 'green', label: '已通过' },
  rejected: { color: 'red', label: '已驳回' },
}

export default function FollowReviewsPage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [status, setStatus] = useState('pending')
  const listQuery = useQuery({
    queryKey: ['follow-submissions', status],
    queryFn: () =>
      api<{ items: PortalFollowSubmission[] }>(
        `/api/admin/follow-submissions${queryString({ status: status || undefined })}`,
      ),
  })
  const statsQuery = useQuery({
    queryKey: ['follow-stats'],
    queryFn: () => api<FollowStats>('/api/admin/follow-stats?days=30'),
  })
  const bindingsQuery = useQuery({
    queryKey: ['follow-bindings'],
    queryFn: () => api<{ items: GroupFollowBinding[] }>('/api/admin/follow-bindings'),
  })
  const removeBinding = useMutation({
    mutationFn: (id: number) =>
      api(`/api/admin/follow-bindings/${id}`, { method: 'DELETE' }),
    onSuccess: () => {
      message.success('已移除群级关注')
      queryClient.invalidateQueries({ queryKey: ['follow-bindings'] })
      queryClient.invalidateQueries({ queryKey: ['follow-stats'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const review = useMutation({
    mutationFn: ({ id, approve }: { id: number; approve: boolean }) =>
      api(`/api/admin/follow-submissions/${id}/${approve ? 'approve' : 'reject'}`, {
        method: 'POST',
      }),
    onSuccess: (_data, values) => {
      message.success(values.approve ? '已通过并加入群级关注' : '已驳回')
      queryClient.invalidateQueries({ queryKey: ['follow-submissions'] })
      queryClient.invalidateQueries({ queryKey: ['follow-stats'] })
      queryClient.invalidateQueries({ queryKey: ['follow-bindings'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const stats = statsQuery.data
  return (
    <div>
      <PageTitle
        title="关注审核"
        description="审核成员提交的群级关注；通过后该来源会对群内成员生效"
        extra={
          <Space>
            <Select
              style={{ width: 140 }}
              value={status}
              options={statusOptions}
              onChange={setStatus}
            />
            <RefreshButton
              onClick={() => {
                void listQuery.refetch()
                void statsQuery.refetch()
                void bindingsQuery.refetch()
              }}
              loading={listQuery.isFetching || statsQuery.isFetching || bindingsQuery.isFetching}
            />
          </Space>
        }
      />
      <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
        <Col xs={12} md={6}>
          <Card><Statistic title="待审核" value={stats?.submissions_by_status.pending ?? 0} /></Card>
        </Col>
        <Col xs={12} md={6}>
          <Card><Statistic title="群级关注" value={stats?.group_bindings ?? 0} /></Card>
        </Col>
        <Col xs={12} md={6}>
          <Card><Statistic title="近 30 天关注命中" value={stats?.follow_matches ?? 0} /></Card>
        </Col>
        <Col xs={12} md={6}>
          <Card><Statistic title="近 30 天取消关注" value={stats?.removed_follows ?? 0} /></Card>
        </Col>
      </Row>
      <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
        <Col xs={8} md={8}>
          <Card>
            <Statistic
              title="关注命中率"
              value={(stats?.follow_hit_rate ?? 0) * 100}
              precision={1}
              suffix="%"
            />
          </Card>
        </Col>
        <Col xs={8} md={8}>
          <Card>
            <Statistic
              title="关注反馈率"
              value={(stats?.follow_feedback_rate ?? 0) * 100}
              precision={1}
              suffix="%"
            />
          </Card>
        </Col>
        <Col xs={8} md={8}>
          <Card>
            <Statistic
              title="取消关注率"
              value={(stats?.follow_unfollow_rate ?? 0) * 100}
              precision={1}
              suffix="%"
            />
          </Card>
        </Col>
      </Row>
      <Card
        title="群级关注"
        style={{ marginBottom: 16 }}
        extra={<Tag color="blue">{bindingsQuery.data?.items.length ?? 0}</Tag>}
      >
        <List
          size="small"
          loading={bindingsQuery.isPending}
          dataSource={bindingsQuery.data?.items ?? []}
          locale={{
            emptyText: (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无群级关注" />
            ),
          }}
          renderItem={(item) => (
            <List.Item
              actions={[
                <Popconfirm
                  key="remove"
                  title="移除后该关注不再对全群生效"
                  onConfirm={() => removeBinding.mutate(item.id)}
                >
                  <Button danger size="small" disabled={removeBinding.isPending}>
                    移除
                  </Button>
                </Popconfirm>,
              ]}
            >
              <Space wrap>
                <Tag color="geekblue">{item.chat_name ?? item.chat_id}</Tag>
                <Tag>{kindLabels[item.kind] ?? item.kind}</Tag>
                <b>{item.display_name}</b>
                <span>{item.canonical_key}</span>
                <span>通过于 {dayjs(item.approved_at).format('YYYY-MM-DD HH:mm')}</span>
              </Space>
            </List.Item>
          )}
        />
      </Card>
      <Card>
        <Table<PortalFollowSubmission>
          rowKey="id"
          loading={listQuery.isPending}
          dataSource={listQuery.data?.items ?? []}
          pagination={{ pageSize: 20, showTotal: (total) => `共 ${total} 条` }}
          columns={[
            {
              title: '关注',
              key: 'follow',
              render: (_, row) => (
                <Space direction="vertical" size={0}>
                  <Space>
                    <Tag>{kindLabels[row.kind] ?? row.kind}</Tag>
                    <b>{row.display_name}</b>
                  </Space>
                  <span>{row.canonical_key}</span>
                </Space>
              ),
            },
            { title: '目标群', key: 'chat', render: (_, row) => row.chat_name ?? row.chat_id },
            { title: '提交人', dataIndex: 'requested_by_open_id', ellipsis: true },
            {
              title: '状态',
              dataIndex: 'status',
              render: (value: string) => (
                <Tag color={statusLabels[value]?.color ?? 'default'}>
                  {statusLabels[value]?.label ?? value}
                </Tag>
              ),
            },
            { title: '理由', dataIndex: 'reason', ellipsis: true, render: (value) => value || '—' },
            {
              title: '提交时间',
              dataIndex: 'created_at',
              render: (value: string) => dayjs(value).format('YYYY-MM-DD HH:mm'),
            },
            {
              title: '操作',
              key: 'actions',
              render: (_, row) => (
                <Space>
                  <Button
                    type="primary"
                    size="small"
                    disabled={row.status !== 'pending' || review.isPending}
                    onClick={() => review.mutate({ id: row.id, approve: true })}
                  >
                    通过
                  </Button>
                  <Button
                    danger
                    size="small"
                    disabled={row.status !== 'pending' || review.isPending}
                    onClick={() => review.mutate({ id: row.id, approve: false })}
                  >
                    驳回
                  </Button>
                </Space>
              ),
            },
          ]}
        />
      </Card>
    </div>
  )
}
