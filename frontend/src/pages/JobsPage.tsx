import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { App, Button, Form, Input, InputNumber, Modal, Progress, Select, Space, Table, Typography } from 'antd'
import {
  DeleteOutlined,
  EyeOutlined,
  PlusOutlined,
  RedoOutlined,
  StopOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { DangerConfirm, JsonDrawer, PageTitle, RefreshButton, StatusTag } from '../components/Common'
import type { Chat, Job, PageResult } from '../types'

interface NewJobForm {
  kind: 'digest' | 'search'
  chat_id?: string
  query?: string
  max_results: number
}

const terminalStatuses = ['completed', 'failed', 'skipped', 'cancelled']
const retryableStatuses = ['failed', 'skipped', 'cancelled']
const stageLabels: Record<string, string> = {
  collecting: '收集昨日资讯', grouping: '合并同事件', matching: '匹配成员', prepared: '准备完成',
  delivering: '发送资讯',
}
const emptyLabels: Record<string, string> = {
  no_content: '昨日内容为空', model_failed: '模型分析失败', filtered: '筛选后为空',
}

export default function JobsPage() {
  const { message, modal } = App.useApp()
  const queryClient = useQueryClient()
  const [page, setPage] = useState(1)
  const [status, setStatus] = useState<string>()
  const [chatId, setChatId] = useState('')
  const [detail, setDetail] = useState<Job>()
  const [deleting, setDeleting] = useState<Job | null>(null)
  const [createOpen, setCreateOpen] = useState(false)
  const [form] = Form.useForm<NewJobForm>()
  const selectedKind = Form.useWatch('kind', form)

  const query = useQuery({
    queryKey: ['jobs', page, status, chatId],
    queryFn: () => api<PageResult<Job>>(`/api/admin/jobs${queryString({ page, page_size: 20, status, chat_id: chatId })}`),
    refetchInterval: 5_000,
    refetchIntervalInBackground: true,
  })
  const chats = useQuery({
    queryKey: ['job-chat-options'],
    queryFn: () => api<PageResult<Chat>>('/api/admin/chats?page_size=100&enabled=true'),
  })
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['jobs'] })

  const create = useMutation({
    mutationFn: (values: NewJobForm) => values.kind === 'search'
      ? api('/api/admin/jobs/search', { method: 'POST', body: JSON.stringify({ query: values.query, chat_id: values.chat_id, max_results: values.max_results }) })
      : api('/api/admin/jobs/daily-digest', { method: 'POST', body: JSON.stringify({ chat_id: values.chat_id }) }),
    onSuccess: () => {
      message.success('新任务已进入队列')
      setCreateOpen(false)
      form.resetFields()
      refresh()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const retry = useMutation({
    mutationFn: (item: Job) => api(`/api/admin/jobs/${item.id}/retry`, { method: 'POST' }),
    onSuccess: () => { message.success('重试任务已创建'); refresh() },
    onError: (error: Error) => message.error(error.message),
  })
  const cancel = useMutation({
    mutationFn: ({ item, force }: { item: Job; force: boolean }) =>
      api<{ status: string }>(`/api/admin/jobs/${item.id}/cancel`, { method: 'POST', body: JSON.stringify({ force }) }),
    onSuccess: (result) => {
      message.success(result.status === 'cancel_requested' ? '已请求停止，当前步骤结束后退出' : '任务已取消')
      refresh()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const remove = useMutation({
    mutationFn: (item: Job) => api<void>(`/api/admin/jobs/${item.id}`, { method: 'DELETE', body: JSON.stringify({ confirmation: item.id }) }),
    onSuccess: () => { message.success('任务记录已删除'); setDeleting(null); refresh() },
    onError: (error: Error) => message.error(error.message),
  })

  const confirmCancel = (item: Job, force = false) => modal.confirm({
    title: force ? '强制终止这个任务？' : '停止这个任务？',
    content: force
      ? '强制终止会结束 Celery 执行进程，仅用于长时间无法正常停止的任务。'
      : item.status === 'pending'
        ? '任务仍在等待队列中，将直接撤销。'
        : '系统将在当前网络或模型调用结束后安全停止，不会继续推送。',
    okText: force ? '强制终止' : '确认停止',
    okButtonProps: { danger: true },
    cancelText: '返回',
    onOk: () => cancel.mutateAsync({ item, force }),
  })

  return <>
    <PageTitle
      title="任务中心"
      description="创建、停止、重试并跟踪搜索和推荐任务"
      extra={<>
        <RefreshButton onClick={() => query.refetch()} loading={query.isFetching} />
        <Button type="primary" icon={<PlusOutlined />} onClick={() => { form.setFieldsValue({ kind: 'digest', max_results: 10 }); setCreateOpen(true) }}>新建任务</Button>
      </>}
    />
    <div className="table-toolbar">
      <Space wrap>
        <Select
          allowClear
          placeholder="筛选状态"
          value={status}
          onChange={(value) => { setStatus(value); setPage(1) }}
          style={{ width: 160 }}
          options={['pending', 'running', 'cancel_requested', 'cancelled', 'completed', 'failed', 'skipped'].map((value) => ({ value, label: value }))}
        />
        <Input.Search allowClear placeholder="按群组 ID 筛选" onSearch={(value) => { setChatId(value); setPage(1) }} style={{ width: 280 }} />
      </Space>
    </div>
    <Table<Job>
      rowKey="id"
      loading={query.isPending}
      dataSource={query.data?.items}
      scroll={{ x: 1320 }}
      pagination={{ current: page, pageSize: 20, total: query.data?.total, showTotal: (total) => `共 ${total} 个任务`, onChange: setPage }}
      columns={[
        { title: '任务', key: 'job', width: 300, render: (_, row) => <div className="primary-cell"><b>{row.kind}</b><span>{row.id}</span></div> },
        { title: '群组', dataIndex: 'chat_id', width: 210, ellipsis: true, render: (value) => value || '全部群组' },
        { title: '状态', dataIndex: 'status', width: 110, render: (value) => <StatusTag status={value} /> },
        { title: '进度', dataIndex: 'progress', width: 160, render: (value, row) => <Progress percent={value} size="small" status={row.status === 'failed' ? 'exception' : row.status === 'completed' ? 'success' : 'active'} /> },
        { title: '处理阶段', key: 'stage', width: 220, render: (_, row) => <Space direction="vertical" size={0}>
          {row.result.stage != null && <span>{stageLabels[String(row.result.stage)] ?? String(row.result.stage)}</span>}
          {row.result.candidates != null && <Typography.Text type="secondary">候选 {String(row.result.candidates)} · 合格 {String(row.result.qualified_pairs ?? row.result.prepared ?? '—')}</Typography.Text>}
          {row.result.empty_reason != null && <Typography.Text type="warning">{emptyLabels[String(row.result.empty_reason)] ?? String(row.result.empty_reason)}</Typography.Text>}
        </Space> },
        { title: '错误摘要', dataIndex: 'error', ellipsis: true, render: (value) => value ? <Typography.Text type="danger">{value}</Typography.Text> : '—' },
        { title: '创建时间', dataIndex: 'created_at', width: 170, render: (value) => dayjs(value).format('YYYY-MM-DD HH:mm') },
        { title: '操作', key: 'actions', fixed: 'right', width: 180, render: (_, row) => <Space>
          <Button type="text" icon={<EyeOutlined />} title="查看任务数据" onClick={() => setDetail(row)} />
          {['pending', 'running'].includes(row.status) && <Button type="text" danger icon={<StopOutlined />} title="停止任务" onClick={() => confirmCancel(row)} />}
          {row.status === 'cancel_requested' && <Button type="text" danger icon={<ThunderboltOutlined />} title="强制终止" onClick={() => confirmCancel(row, true)} />}
          {retryableStatuses.includes(row.status) && <Button type="text" icon={<RedoOutlined />} title="重新执行" onClick={() => retry.mutate(row)} />}
          {terminalStatuses.includes(row.status) && <Button type="text" danger icon={<DeleteOutlined />} title="删除记录" onClick={() => setDeleting(row)} />}
        </Space> },
      ]}
    />
    <Modal
      title="新建任务"
      open={createOpen}
      onCancel={() => setCreateOpen(false)}
      okText="创建并执行"
      confirmLoading={create.isPending}
      onOk={() => form.submit()}
    >
      <Form form={form} layout="vertical" onFinish={(values) => create.mutate(values)} initialValues={{ kind: 'digest', max_results: 10 }}>
        <Form.Item name="kind" label="任务类型" rules={[{ required: true }]}>
          <Select options={[{ value: 'digest', label: '生成每日推荐' }, { value: 'search', label: '搜索论文' }]} />
        </Form.Item>
        <Form.Item name="chat_id" label="目标群组" rules={[{ required: selectedKind === 'search', message: '搜索任务请选择目标群组' }]}>
          <Select allowClear placeholder="每日推荐留空时执行全部启用群组" options={chats.data?.items.map((chat) => ({ value: chat.chat_id, label: chat.chat_name || chat.chat_id }))} />
        </Form.Item>
        {selectedKind === 'search' && <>
          <Form.Item name="query" label="搜索主题" rules={[{ required: true, min: 2, message: '请输入至少 2 个字符的搜索主题' }]}><Input.TextArea rows={3} placeholder="例如：multimodal medical imaging" /></Form.Item>
          <Form.Item name="max_results" label="候选论文数量" rules={[{ required: true }]}><InputNumber min={1} max={30} style={{ width: '100%' }} /></Form.Item>
        </>}
      </Form>
    </Modal>
    <JsonDrawer title={detail ? `${detail.kind} · ${detail.id}` : '任务详情'} value={detail} open={Boolean(detail)} onClose={() => setDetail(undefined)} />
    {deleting && <DangerConfirm open title="删除任务记录" description="只删除任务记录，不会撤回已经完成的推送。" expected={deleting.id} loading={remove.isPending} onCancel={() => setDeleting(null)} onConfirm={() => remove.mutate(deleting)} />}
  </>
}
