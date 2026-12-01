import LabMembershipPanel from '../components/LabMembershipPanel'
import './portalLabDirections.css'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  App,
  Button,
  Card,
  Col,
  Empty,
  Input,
  Pagination,
  Popconfirm,
  Row,
  Space,
  Spin,
  Typography,
} from 'antd'
import { PlusOutlined } from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { PageTitle } from '../components/Common'
import LabDirectionFormModal from '../components/LabDirectionFormModal'
import { LabDirectionStatusTag } from '../components/LabStatusTags'
import type { LabDirectionItem, LabDirectionListResponse } from '../types'

interface Values {
  name: string
  description: string
}

export default function PortalLabDirectionsPage() {
  const { message } = App.useApp()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const [q, setQ] = useState('')
  const [joinedOnly, setJoinedOnly] = useState(false)
  const [page, setPage] = useState(1)
  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState<LabDirectionItem | null>(null)
  const [resubmitting, setResubmitting] = useState<LabDirectionItem | null>(null)

  const query = useQuery({
    queryKey: ['lab-directions', 'member', q, page, joinedOnly],
    queryFn: () =>
      api<LabDirectionListResponse>(
        `/api/member/lab-directions${queryString({ q, page, page_size: 12, joined_only: joinedOnly })}`,
      ),
  })

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['lab-directions'] })
    queryClient.invalidateQueries({ queryKey: ['lab-direction'] })
  }

  const create = useMutation({
    mutationFn: (values: Values) =>
      api<LabDirectionItem>('/api/member/lab-directions', {
        method: 'POST',
        body: JSON.stringify(values),
      }),
    onSuccess: (data) => {
      message.success('方向已提交，等待管理员审批')
      if (data.similar?.length) {
        message.warning(`检测到相似方向：${data.similar.map((item) => item.name).join('、')}`)
      }
      setCreating(false)
      setResubmitting(null)
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const update = useMutation({
    mutationFn: (values: Values) =>
      api(`/api/member/lab-directions/${editing?.id}`, {
        method: 'PATCH',
        body: JSON.stringify(values),
      }),
    onSuccess: () => {
      message.success('方向已更新')
      setEditing(null)
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const withdraw = useMutation({
    mutationFn: (direction: LabDirectionItem) =>
      api(`/api/member/lab-directions/${direction.id}/withdraw`, { method: 'POST' }),
    onSuccess: () => {
      message.success('方向已撤回')
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })

  const featureDisabled = query.data?.enabled === false
  const enabled = query.data?.enabled === true
  const items = query.data?.items ?? []

  return (
    <>
      <PageTitle
        title="课题组方向"
        description="浏览课题组共享资料；每个方向由一名博士负责，欢迎提交新方向或贡献资料"
        extra={
          <Button
            type="primary"
            icon={<PlusOutlined />}
            disabled={!enabled}
            onClick={() => setCreating(true)}
          >
            提交新方向
          </Button>
        }
      />
      {featureDisabled && (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message="课题组方向功能尚未开启，请联系管理员。"
        />
      )}
      {query.isError && (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 16 }}
          message={(query.error as Error).message}
        />
      )}
      <div className="table-toolbar lab-directions-toolbar">
        <Button type={joinedOnly ? 'primary' : 'default'} onClick={() => { setJoinedOnly(!joinedOnly); setPage(1) }}>{joinedOnly ? '我加入的方向' : '全部方向'}</Button>
        <Input.Search
          allowClear
          placeholder="搜索方向名称或简介"
          className="lab-directions-search"
          onSearch={(value) => {
            setQ(value)
            setPage(1)
          }}
        />
      </div>
      {query.isPending ? (
        <div className="boot-screen"><Spin size="large" /></div>
      ) : items.length === 0 ? (
        <Empty description="暂无已批准的方向，提交第一个方向吧" />
      ) : (
        <Row gutter={[16, 16]}>
          {items.map((direction) => (
            <Col xs={24} md={12} xl={8} key={direction.id}>
              <Card
                hoverable
                onClick={() => { if (direction.status !== 'archived') navigate(`/portal/lab-directions/${direction.id}`) }}
                title={
                  <Space wrap>
                    <span>{direction.name}</span>
                    <LabDirectionStatusTag status={direction.status} />
                  </Space>
                }
                actions={[
                  direction.status === 'pending' ? (
                    <Button
                      key="edit"
                      type="link"
                      onClick={(event) => {
                        event.stopPropagation()
                        setEditing(direction)
                      }}
                    >
                      编辑
                    </Button>
                  ) : direction.status === 'rejected' ? (
                    <Button
                      key="resubmit"
                      type="link"
                      onClick={(event) => {
                        event.stopPropagation()
                        setResubmitting(direction)
                      }}
                    >
                      重新提交
                    </Button>
                  ) : (
                    <Button
                      key="view"
                      disabled={direction.status === 'archived'}
                      type="link"
                      onClick={(event) => {
                        event.stopPropagation()
                        navigate(`/portal/lab-directions/${direction.id}`)
                      }}
                    >
                      查看资料
                    </Button>
                  ),
                  direction.status === 'pending' ? (
                    <Popconfirm
                      key="withdraw"
                      title="撤回该方向？"
                      okText="撤回"
                      cancelText="取消"
                      onConfirm={() => withdraw.mutate(direction)}
                    >
                      <Button type="link" danger onClick={(event) => event.stopPropagation()}>
                        撤回
                      </Button>
                    </Popconfirm>
                  ) : (
                    <Typography.Text key="updated" type="secondary" style={{ fontSize: 12 }}>
                      {dayjs(direction.updated_at).format('MM-DD HH:mm')}
                    </Typography.Text>
                  ),
                ]}
              >
                <Typography.Paragraph
                  type="secondary"
                  ellipsis={{ rows: 2 }}
                  style={{ minHeight: 44 }}
                >
                  {direction.description}
                </Typography.Paragraph>
                <Space wrap size={12}>
                  <Typography.Text>
                    负责人：{direction.owner?.display_name || '待指派'}
                  </Typography.Text>
                  <Typography.Text type="secondary">
                    资料 {direction.counts.total} 条（论文 {direction.counts.paper}）
                  </Typography.Text>
                </Space>
                <LabMembershipPanel direction={direction} compact />
                {direction.rejection_reason && (
                  <Alert
                    style={{ marginTop: 12 }}
                    type="error"
                    showIcon
                    message={`驳回理由：${direction.rejection_reason}`}
                  />
                )}
              </Card>
            </Col>
          ))}
        </Row>
      )}
      {(query.data?.total ?? 0) > 12 && (
        <Pagination
          style={{ marginTop: 16, textAlign: 'right' }}
          current={page}
          pageSize={12}
          total={query.data?.total}
          showSizeChanger={false}
          onChange={setPage}
        />
      )}
      <LabDirectionFormModal
        open={creating}
        mode="member"
        loading={create.isPending}
        onCancel={() => setCreating(false)}
        onSubmit={(values) => create.mutate(values)}
      />
      <LabDirectionFormModal
        open={Boolean(editing)}
        mode="member"
        direction={editing}
        loading={update.isPending}
        onCancel={() => setEditing(null)}
        onSubmit={(values) => update.mutate(values)}
      />
      <LabDirectionFormModal
        open={Boolean(resubmitting)}
        mode="member"
        direction={resubmitting}
        titleOverride="重新提交方向"
        loading={create.isPending}
        onCancel={() => setResubmitting(null)}
        onSubmit={(values) => create.mutate(values)}
      />
    </>
  )
}
