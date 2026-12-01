import LabMembershipPanel from '../components/LabMembershipPanel'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  App,
  Button,
  Card,
  Col,
  Empty,
  Popconfirm,
  Row,
  Space,
  Spin,
  Statistic,
  Timeline,
  Typography,
} from 'antd'
import { ArrowLeftOutlined, DeleteOutlined, EditOutlined } from '@ant-design/icons'
import { useNavigate, useParams } from 'react-router-dom'
import dayjs from 'dayjs'
import { api } from '../api'
import { DangerConfirm } from '../components/Common'
import LabDirectionFormModal from '../components/LabDirectionFormModal'
import LabMaterialPanel from '../components/LabMaterialPanel'
import LabKnowledgePanel from '../components/LabKnowledgePanel'
import { LabDirectionStatusTag } from '../components/LabStatusTags'
import type { LabDirectionItem, MemberAccount } from '../types'

const actionLabels: Record<string, string> = {
  created: '创建方向',
  submitted: '提交方向',
  approved: '审批通过',
  rejected: '驳回方向',
  withdrawn: '撤回方向',
  archived: '归档方向',
  restored: '恢复方向',
  edited: '编辑方向',
  material_added: '添加资料',
  material_edited: '编辑资料',
  material_removed: '删除资料',
  material_retried: '重试资料',
}

export default function LabDirectionDetailPage() {
  const { id } = useParams()
  const navigate = useNavigate()
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [editing, setEditing] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const directionId = Number(id)

  const query = useQuery({
    queryKey: ['lab-direction', directionId],
    queryFn: () => api<LabDirectionItem>(`/api/admin/lab-directions/${directionId}`),
    enabled: Number.isFinite(directionId) && directionId > 0,
  })
  const ownersQuery = useQuery({
    queryKey: ['lab-owners'],
    queryFn: () => api<{ items: MemberAccount[] }>('/api/admin/member-accounts'),
  })

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['lab-direction', directionId] })
    queryClient.invalidateQueries({ queryKey: ['lab-directions'] })
  }

  const update = useMutation({
    mutationFn: (values: { name: string; description: string; owner_account_id?: number }) =>
      api(`/api/admin/lab-directions/${directionId}`, {
        method: 'PATCH',
        body: JSON.stringify(values),
      }),
    onSuccess: () => {
      message.success('方向已更新')
      setEditing(false)
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const archive = useMutation({
    mutationFn: () => api(`/api/admin/lab-directions/${directionId}/archive`, { method: 'POST' }),
    onSuccess: () => {
      message.success('方向已归档')
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const restore = useMutation({
    mutationFn: () => api(`/api/admin/lab-directions/${directionId}/restore`, { method: 'POST' }),
    onSuccess: () => {
      message.success('方向已恢复')
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const remove = useMutation({
    mutationFn: () =>
      api(`/api/admin/lab-directions/${directionId}`, {
        method: 'DELETE',
        body: JSON.stringify({ confirmation: query.data?.name }),
      }),
    onSuccess: () => {
      message.success('方向已删除')
      navigate('/lab-directions', { replace: true })
    },
    onError: (error: Error) => message.error(error.message),
  })

  if (query.isPending) {
    return <div className="boot-screen"><Spin size="large" /></div>
  }
  if (query.isError || !query.data) {
    return <Empty description={(query.error as Error)?.message || '方向不存在'} />
  }
  const direction = query.data

  return (
    <>
      <Space style={{ marginBottom: 12 }}>
        <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/lab-directions')}>
          返回列表
        </Button>
      </Space>
      <Card style={{ marginBottom: 16 }}>
        <Space align="start" style={{ width: '100%', justifyContent: 'space-between' }} wrap>
          <div style={{ maxWidth: 820 }}>
            <Space wrap>
              <Typography.Title level={3} style={{ margin: 0 }}>
                {direction.name}
              </Typography.Title>
              <LabDirectionStatusTag status={direction.status} />
            </Space>
            <Typography.Paragraph type="secondary" style={{ marginTop: 8, marginBottom: 8 }}>
              {direction.description}
            </Typography.Paragraph>
            <Typography.Text type="secondary">
              负责人：{direction.owner?.display_name || '未指派'}
              {direction.owner ? `（${direction.owner.username}）` : ''} · 更新于{' '}
              {dayjs(direction.updated_at).format('YYYY-MM-DD HH:mm')}
            </Typography.Text>
          </div>
          <Space wrap>
            {direction.can_edit && (
              <Button icon={<EditOutlined />} onClick={() => setEditing(true)}>
                编辑
              </Button>
            )}
            {direction.status === 'active' && (
              <Popconfirm
                title="归档该方向？"
                description="归档后门户不再展示，资料只读。"
                okText="归档"
                cancelText="取消"
                onConfirm={() => archive.mutate()}
              >
                <Button>归档</Button>
              </Popconfirm>
            )}
            {direction.can_restore && (
              <Button onClick={() => restore.mutate()}>恢复</Button>
            )}
            {direction.can_delete && (
              <Button danger icon={<DeleteOutlined />} onClick={() => setDeleting(true)}>
                删除
              </Button>
            )}
          </Space>
        </Space>
      </Card>
      {direction.status === 'archived' && (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message="该方向已归档，资料只读；恢复后可继续投稿。"
        />
      )}
      {direction.status === 'active' && !direction.owner && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 16 }}
          message="该方向尚未指派负责人，请编辑并指派一名博士。"
        />
      )}
      <LabMembershipPanel direction={direction} admin />
      <LabKnowledgePanel key={direction.id} directionId={direction.id} member={false} />
      <Row gutter={[12, 12]} style={{ marginBottom: 16 }}>
        <Col xs={12} sm={8} md={4}>
          <Card size="small"><Statistic title="资料总数" value={direction.counts.total} /></Card>
        </Col>
        <Col xs={12} sm={8} md={4}>
          <Card size="small"><Statistic title="论文" value={direction.counts.paper} /></Card>
        </Col>
        <Col xs={12} sm={8} md={4}>
          <Card size="small"><Statistic title="博客" value={direction.counts.blog} /></Card>
        </Col>
        <Col xs={12} sm={8} md={4}>
          <Card size="small"><Statistic title="新闻/报告" value={direction.counts.news + direction.counts.report} /></Card>
        </Col>
        <Col xs={12} sm={8} md={4}>
          <Card size="small"><Statistic title="处理中" value={direction.counts.processing} /></Card>
        </Col>
        <Col xs={12} sm={8} md={4}>
          <Card size="small"><Statistic title="失败" value={direction.counts.failed} valueStyle={{ color: direction.counts.failed ? '#cf1322' : undefined }} /></Card>
        </Col>
      </Row>
      <Card title="资料" style={{ marginBottom: 16 }}>
        <LabMaterialPanel direction={direction} member={false} onChanged={invalidate} />
      </Card>
      <Card title="操作记录">
        {direction.events && direction.events.length > 0 ? (
          <Timeline
            items={direction.events.map((event) => ({
              children: (
                <div>
                  <Space size={8} wrap>
                    <b>{actionLabels[event.action] ?? event.action}</b>
                    <Typography.Text type="secondary">
                      {event.actor_name || '系统'} · {dayjs(event.created_at).format('YYYY-MM-DD HH:mm')}
                    </Typography.Text>
                  </Space>
                  {event.payload && Object.keys(event.payload).length > 0 && (
                    <Typography.Paragraph type="secondary" style={{ margin: '4px 0 0', fontSize: 12 }}>
                      {JSON.stringify(event.payload)}
                    </Typography.Paragraph>
                  )}
                </div>
              ),
            }))}
          />
        ) : (
          <Empty description="暂无操作记录" />
        )}
      </Card>
      <LabDirectionFormModal
        open={editing}
        mode="admin"
        direction={direction}
        owners={ownersQuery.data?.items ?? []}
        loading={update.isPending}
        onCancel={() => setEditing(false)}
        onSubmit={(values) => update.mutate(values)}
      />
      {deleting && (
        <DangerConfirm
          open
          title="永久删除课题组方向"
          description="该方向的全部资料、文件记录与事件将一并删除，此操作无法撤销。"
          expected={direction.name}
          loading={remove.isPending}
          onCancel={() => setDeleting(false)}
          onConfirm={() => remove.mutate()}
        />
      )}
    </>
  )
}
