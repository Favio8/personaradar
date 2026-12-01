import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  App,
  Badge,
  Button,
  Descriptions,
  Form,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Table,
  Tabs,
  Typography,
} from 'antd'
import { PlusOutlined } from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { DangerConfirm, PageTitle, RefreshButton } from '../components/Common'
import LabDirectionFormModal from '../components/LabDirectionFormModal'
import { LabDirectionStatusTag } from '../components/LabStatusTags'
import type {
  LabDirectionItem,
  LabDirectionListResponse,
  MemberAccount,
} from '../types'

const tabs = [
  { key: 'all', label: '全部' },
  { key: 'pending', label: '待审批' },
  { key: 'active', label: '进行中' },
  { key: 'archived', label: '已归档' },
]

interface DirectionValues {
  name: string
  description: string
  owner_account_id?: number
}

export default function LabDirectionsPage() {
  const { message } = App.useApp()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const [tab, setTab] = useState('all')
  const [q, setQ] = useState('')
  const [page, setPage] = useState(1)
  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState<LabDirectionItem | null>(null)
  const [approving, setApproving] = useState<LabDirectionItem | null>(null)
  const [rejecting, setRejecting] = useState<LabDirectionItem | null>(null)
  const [deleting, setDeleting] = useState<LabDirectionItem | null>(null)
  const [approveForm] = Form.useForm<{ owner_account_id: number; note?: string }>()
  const [rejectForm] = Form.useForm<{ reason: string }>()
  const status = tab === 'all' ? undefined : tab

  const ownersQuery = useQuery({
    queryKey: ['lab-owners'],
    queryFn: () => api<{ items: MemberAccount[] }>('/api/admin/member-accounts'),
  })
  const pendingQuery = useQuery({
    queryKey: ['lab-pending-count'],
    queryFn: () =>
      api<LabDirectionListResponse>(
        '/api/admin/lab-directions?status=pending&page=1&page_size=1',
      ),
  })
  const query = useQuery({
    queryKey: ['lab-directions', tab, q, page],
    queryFn: () =>
      api<LabDirectionListResponse>(
        `/api/admin/lab-directions${queryString({ status, q, page, page_size: 20 })}`,
      ),
  })

  useEffect(() => {
    if (approving) {
      approveForm.resetFields()
      approveForm.setFieldsValue({
        owner_account_id: approving.owner_account_id ?? undefined,
      })
    }
  }, [approveForm, approving])

  useEffect(() => {
    if (rejecting) rejectForm.resetFields()
  }, [rejectForm, rejecting])

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['lab-directions'] })
    queryClient.invalidateQueries({ queryKey: ['lab-pending-count'] })
    queryClient.invalidateQueries({ queryKey: ['lab-direction'] })
  }

  const create = useMutation({
    mutationFn: (values: DirectionValues) =>
      api<LabDirectionItem>('/api/admin/lab-directions', {
        method: 'POST',
        body: JSON.stringify(values),
      }),
    onSuccess: (data) => {
      message.success('方向已创建')
      if (data.similar?.length) {
        message.warning(`检测到相似方向：${data.similar.map((item) => item.name).join('、')}`)
      }
      setCreating(false)
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const update = useMutation({
    mutationFn: (values: DirectionValues) =>
      api(`/api/admin/lab-directions/${editing?.id}`, {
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
  const approve = useMutation({
    mutationFn: (values: { owner_account_id: number; note?: string }) =>
      api(`/api/admin/lab-directions/${approving?.id}/approve`, {
        method: 'POST',
        body: JSON.stringify(values),
      }),
    onSuccess: () => {
      message.success('方向已通过')
      setApproving(null)
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const reject = useMutation({
    mutationFn: (values: { reason: string }) =>
      api(`/api/admin/lab-directions/${rejecting?.id}/reject`, {
        method: 'POST',
        body: JSON.stringify(values),
      }),
    onSuccess: () => {
      message.success('方向已驳回')
      setRejecting(null)
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const archive = useMutation({
    mutationFn: (direction: LabDirectionItem) =>
      api(`/api/admin/lab-directions/${direction.id}/archive`, { method: 'POST' }),
    onSuccess: () => {
      message.success('方向已归档')
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const restore = useMutation({
    mutationFn: (direction: LabDirectionItem) =>
      api(`/api/admin/lab-directions/${direction.id}/restore`, { method: 'POST' }),
    onSuccess: () => {
      message.success('方向已恢复')
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const remove = useMutation({
    mutationFn: (direction: LabDirectionItem) =>
      api(`/api/admin/lab-directions/${direction.id}`, {
        method: 'DELETE',
        body: JSON.stringify({ confirmation: direction.name }),
      }),
    onSuccess: () => {
      message.success('方向已删除')
      setDeleting(null)
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })

  const featureDisabled = query.data?.enabled === false
  const enabled = query.data?.enabled === true
  const owners = ownersQuery.data?.items ?? []

  return (
    <>
      <PageTitle
        title="课题组方向"
        description="维护课题组方向目录与共享资料库，每个方向由一名博士负责"
        extra={
          <>
            <RefreshButton onClick={() => query.refetch()} loading={query.isFetching} />
            <Button
              type="primary"
              icon={<PlusOutlined />}
              disabled={!enabled}
              onClick={() => setCreating(true)}
            >
              新建方向
            </Button>
          </>
        }
      />
      {featureDisabled && (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message="课题组方向功能尚未开启"
          description="请在后端环境变量中设置 LAB_DIRECTIONS_ENABLED=true 并重启服务。"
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
      <Tabs
        activeKey={tab}
        onChange={(key) => {
          setTab(key)
          setPage(1)
        }}
        items={tabs.map((item) => ({
          key: item.key,
          label:
            item.key === 'pending' ? (
              <Badge count={pendingQuery.data?.total ?? 0} size="small" offset={[8, -2]}>
                {item.label}
              </Badge>
            ) : (
              item.label
            ),
        }))}
      />
      <div className="table-toolbar">
        <Input.Search
          allowClear
          placeholder="搜索方向名称或简介"
          style={{ width: 320 }}
          onSearch={(value) => {
            setQ(value)
            setPage(1)
          }}
        />
      </div>
      <Table<LabDirectionItem>
        rowKey="id"
        loading={query.isPending}
        dataSource={query.data?.items}
        scroll={{ x: 1080 }}
        pagination={{
          current: page,
          pageSize: 20,
          total: query.data?.total,
          showTotal: (total) => `共 ${total} 个方向`,
          onChange: setPage,
        }}
        columns={[
          {
            title: '方向',
            dataIndex: 'name',
            width: 300,
            render: (_, row) => (
              <button
                className="paper-link"
                onClick={() => navigate(`/lab-directions/${row.id}`)}
              >
                <b>{row.name}</b>
                <span>{row.description}</span>
              </button>
            ),
          },
          {
            title: '状态',
            dataIndex: 'status',
            width: 100,
            render: (value) => <LabDirectionStatusTag status={value} />,
          },
          {
            title: '成员', key: 'members', width: 220,
            render: (_, row) => <span>{row.member_count ?? 0} 人 · {(row.members ?? []).map(m => m.display_name).join('、') || '尚无成员'}</span>,
          },
          {
            title: '负责人',
            key: 'owner',
            width: 140,
            render: (_, row) =>
              row.owner ? (
                <div>
                  <div>{row.owner.display_name}</div>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {row.owner.username}
                  </Typography.Text>
                </div>
              ) : (
                <Typography.Text type="danger">未指派</Typography.Text>
              ),
          },
          {
            title: '资料',
            key: 'counts',
            width: 180,
            render: (_, row) => (
              <div>
                <div>共 {row.counts.total} 条</div>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  论文 {row.counts.paper} · 博客 {row.counts.blog} · 新闻/报告{' '}
                  {row.counts.news + row.counts.report}
                </Typography.Text>
              </div>
            ),
          },
          {
            title: '待处理',
            key: 'processing',
            width: 110,
            render: (_, row) =>
              row.counts.processing || row.counts.failed ? (
                <Space direction="vertical" size={0}>
                  {row.counts.processing > 0 && <span>处理中 {row.counts.processing}</span>}
                  {row.counts.failed > 0 && (
                    <Typography.Text type="danger">失败 {row.counts.failed}</Typography.Text>
                  )}
                </Space>
              ) : (
                '—'
              ),
          },
          {
            title: '更新时间',
            dataIndex: 'updated_at',
            width: 150,
            render: (value: string) => dayjs(value).format('YYYY-MM-DD HH:mm'),
          },
          {
            title: '操作',
            key: 'actions',
            fixed: 'right',
            width: 260,
            render: (_, row) => (
              <Space size={4} wrap>
                <Button type="link" size="small" onClick={() => navigate(`/lab-directions/${row.id}`)}>
                  查看
                </Button>
                {row.status === 'pending' && (
                  <Button type="link" size="small" onClick={() => setApproving(row)}>
                    审批
                  </Button>
                )}
                {row.can_edit && (
                  <Button type="link" size="small" onClick={() => setEditing(row)}>
                    编辑
                  </Button>
                )}
                {row.status === 'active' && (
                  <Popconfirm
                    title="归档该方向？"
                    description="归档后门户不再展示，资料只读。"
                    okText="归档"
                    cancelText="取消"
                    onConfirm={() => archive.mutate(row)}
                  >
                    <Button type="link" size="small">
                      归档
                    </Button>
                  </Popconfirm>
                )}
                {row.status === 'archived' && (
                  <>
                    <Button type="link" size="small" onClick={() => restore.mutate(row)}>
                      恢复
                    </Button>
                    <Button type="link" size="small" danger onClick={() => setDeleting(row)}>
                      删除
                    </Button>
                  </>
                )}
              </Space>
            ),
          },
        ]}
      />
      <LabDirectionFormModal
        open={creating}
        mode="admin"
        requireOwner
        owners={owners}
        loading={create.isPending}
        onCancel={() => setCreating(false)}
        onSubmit={(values) => create.mutate(values)}
      />
      <LabDirectionFormModal
        open={Boolean(editing)}
        mode="admin"
        owners={owners}
        direction={editing}
        loading={update.isPending}
        onCancel={() => setEditing(null)}
        onSubmit={(values) => update.mutate(values)}
      />
      <Modal
        open={Boolean(approving)}
        title={`审批：${approving?.name ?? ''}`}
        onCancel={() => setApproving(null)}
        footer={[
          <Button key="cancel" onClick={() => setApproving(null)}>
            取消
          </Button>,
          <Button
            key="reject"
            danger
            onClick={() => {
              setRejecting(approving)
              setApproving(null)
            }}
          >
            驳回
          </Button>,
          <Button key="ok" type="primary" loading={approve.isPending} onClick={() => approveForm.submit()}>
            通过
          </Button>,
        ]}
      >
        {approving && (
          <>
            <Descriptions column={1} size="small" bordered style={{ marginBottom: 12 }}>
              <Descriptions.Item label="提交人">
                {approving.creator?.display_name || approving.creator?.username || '成员提交'}
              </Descriptions.Item>
              <Descriptions.Item label="方向简介">{approving.description}</Descriptions.Item>
            </Descriptions>
            {approving.similar && approving.similar.length > 0 && (
              <Alert
                type="warning"
                showIcon
                style={{ marginBottom: 12 }}
                message={`疑似已有方向：${approving.similar.map((item) => item.name).join('、')}`}
              />
            )}
          </>
        )}
        <Form form={approveForm} layout="vertical" onFinish={(values) => approve.mutate(values)}>
          <Form.Item
            name="owner_account_id"
            label="指派负责人"
            rules={[{ required: true, message: '请指派方向负责人' }]}
          >
            <Select
              showSearch
              optionFilterProp="label"
              placeholder="选择成员账号"
              options={owners
                .filter((owner) => owner.enabled)
                .map((owner) => ({
                  value: owner.id,
                  label: `${owner.display_name || owner.member_name || owner.username}（${owner.username}）`,
                }))}
            />
          </Form.Item>
          <Form.Item name="note" label="备注（可选）">
            <Input.TextArea rows={2} maxLength={500} showCount />
          </Form.Item>
        </Form>
      </Modal>
      <Modal
        open={Boolean(rejecting)}
        title={`驳回：${rejecting?.name ?? ''}`}
        okText="确认驳回"
        okButtonProps={{ danger: true, loading: reject.isPending }}
        cancelText="取消"
        onCancel={() => setRejecting(null)}
        onOk={() => rejectForm.submit()}
      >
        <Form form={rejectForm} layout="vertical" onFinish={(values) => reject.mutate(values)}>
          <Form.Item
            name="reason"
            label="驳回理由"
            rules={[{ required: true, message: '请填写驳回理由' }]}
          >
            <Input.TextArea rows={4} maxLength={500} showCount />
          </Form.Item>
        </Form>
      </Modal>
      {deleting && (
        <DangerConfirm
          open
          title="永久删除课题组方向"
          description="该方向的全部资料、文件记录与事件将一并删除，此操作无法撤销。"
          expected={deleting.name}
          loading={remove.isPending}
          onCancel={() => setDeleting(null)}
          onConfirm={() => remove.mutate(deleting)}
        />
      )}
    </>
  )
}
