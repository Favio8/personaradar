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
  Typography,
} from 'antd'
import { ArrowLeftOutlined, EditOutlined } from '@ant-design/icons'
import { useNavigate, useParams } from 'react-router-dom'
import dayjs from 'dayjs'
import { api } from '../api'
import LabDirectionFormModal from '../components/LabDirectionFormModal'
import LabMaterialPanel from '../components/LabMaterialPanel'
import LabKnowledgePanel from '../components/LabKnowledgePanel'
import { LabDirectionStatusTag } from '../components/LabStatusTags'
import type { LabDirectionItem } from '../types'

export default function PortalLabDirectionDetailPage() {
  const { id } = useParams()
  const navigate = useNavigate()
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [editing, setEditing] = useState(false)
  const [resubmitting, setResubmitting] = useState(false)
  const directionId = Number(id)

  const query = useQuery({
    queryKey: ['lab-direction', directionId],
    queryFn: () => api<LabDirectionItem>(`/api/member/lab-directions/${directionId}`),
    enabled: Number.isFinite(directionId) && directionId > 0,
  })

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['lab-direction', directionId] })
    queryClient.invalidateQueries({ queryKey: ['lab-directions'] })
  }

  const update = useMutation({
    mutationFn: (values: { name: string; description: string }) =>
      api(`/api/member/lab-directions/${directionId}`, {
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
  const withdraw = useMutation({
    mutationFn: () =>
      api(`/api/member/lab-directions/${directionId}/withdraw`, { method: 'POST' }),
    onSuccess: () => {
      message.success('方向已撤回')
      navigate('/portal/lab-directions', { replace: true })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const archive = useMutation({
    mutationFn: () =>
      api(`/api/member/lab-directions/${directionId}/archive`, { method: 'POST' }),
    onSuccess: () => {
      message.success('方向已归档')
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const resubmit = useMutation({
    mutationFn: (values: { name: string; description: string }) =>
      api('/api/member/lab-directions', { method: 'POST', body: JSON.stringify(values) }),
    onSuccess: () => {
      message.success('方向已重新提交，等待管理员审批')
      setResubmitting(false)
      navigate('/portal/lab-directions', { replace: true })
    },
    onError: (error: Error) => message.error(error.message),
  })

  if (query.isPending) {
    return <div className="boot-screen"><Spin size="large" /></div>
  }
  if (query.isError || !query.data) {
    return <Empty description={(query.error as Error)?.message || '方向不存在或不可见'} />
  }
  const direction = query.data

  return (
    <>
      <Space style={{ marginBottom: 12 }}>
        <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/portal/lab-directions')}>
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
              负责人：{direction.owner?.display_name || '待指派'} · 更新于{' '}
              {dayjs(direction.updated_at).format('YYYY-MM-DD HH:mm')}
            </Typography.Text>
          </div>
          <Space wrap>
            {direction.status === 'pending' && (
              <>
                <Button icon={<EditOutlined />} onClick={() => setEditing(true)}>
                  编辑
                </Button>
                <Popconfirm
                  title="撤回该方向？"
                  okText="撤回"
                  cancelText="取消"
                  onConfirm={() => withdraw.mutate()}
                >
                  <Button danger>撤回</Button>
                </Popconfirm>
              </>
            )}
            {direction.status === 'active' && direction.can_edit && (
              <Button icon={<EditOutlined />} onClick={() => setEditing(true)}>
                编辑
              </Button>
            )}
            {direction.status === 'active' && direction.can_archive && (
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
            {direction.status === 'rejected' && (
              <Button type="primary" onClick={() => setResubmitting(true)}>
                重新提交
              </Button>
            )}
          </Space>
        </Space>
      </Card>
      {direction.status === 'pending' && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 16 }}
          message="该方向正在等待管理员审批，审批前仅你和管理员可见。"
        />
      )}
      {direction.status === 'rejected' && (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 16 }}
          message={`方向被驳回：${direction.rejection_reason || '未填写理由'}`}
        />
      )}
      {direction.status === 'archived' && (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message="该方向已归档，资料只读。"
        />
      )}
      {direction.status === 'active' && !direction.owner && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 16 }}
          message="该方向尚未指派负责人，请联系管理员。"
        />
      )}
      <LabMembershipPanel direction={direction} />
      <LabKnowledgePanel key={direction.id} directionId={direction.id} member />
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
          <Card size="small"><Statistic title="失败" value={direction.counts.failed} /></Card>
        </Col>
      </Row>
      <Card title="资料">
        <LabMaterialPanel direction={direction} member onChanged={invalidate} />
      </Card>
      <LabDirectionFormModal
        open={editing}
        mode="member"
        direction={direction}
        loading={update.isPending}
        onCancel={() => setEditing(false)}
        onSubmit={(values) => update.mutate(values)}
      />
      <LabDirectionFormModal
        open={resubmitting}
        mode="member"
        direction={direction}
        titleOverride="重新提交方向"
        loading={resubmit.isPending}
        onCancel={() => setResubmitting(false)}
        onSubmit={(values) => resubmit.mutate(values)}
      />
    </>
  )
}
