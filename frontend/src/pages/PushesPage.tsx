import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { App, Button, DatePicker, Drawer, Select, Space, Table, Tag, Typography } from 'antd'
import { EyeOutlined, RedoOutlined } from '@ant-design/icons'
import dayjs, { type Dayjs } from 'dayjs'
import { api, queryString } from '../api'
import { PageTitle, RefreshButton, StatusTag } from '../components/Common'
import type { Chat, PageResult, PushLog } from '../types'

const CHANNEL_LABELS: Record<string, string> = { digest: '早间汇总', realtime: '实时推荐' }
const { RangePicker } = DatePicker

export default function PushesPage() {
  const { message, modal } = App.useApp()
  const [page, setPage] = useState(1)
  const [status, setStatus] = useState<string>()
  const [channel, setChannel] = useState<string>()
  const [chatId, setChatId] = useState<string>()
  const [dates, setDates] = useState<[Dayjs, Dayjs] | null>(() => [dayjs(), dayjs()])
  const [selected, setSelected] = useState<PushLog>()
  const chats = useQuery({
    queryKey: ['pushes-chat-options'],
    queryFn: () => api<PageResult<Chat>>('/api/admin/chats?page=1&page_size=100'),
  })
  const query = useQuery({
    queryKey: ['pushes', page, status, channel, chatId, dates?.[0]?.format('YYYY-MM-DD'), dates?.[1]?.format('YYYY-MM-DD')],
    queryFn: () => api<PageResult<PushLog>>(`/api/admin/push-logs${queryString({
      page,
      page_size: 20,
      status,
      channel,
      chat_id: chatId,
      date_from: dates?.[0]?.format('YYYY-MM-DD'),
      date_to: dates?.[1]?.format('YYYY-MM-DD'),
    })}`),
  })
  const retry = useMutation({ mutationFn: (item: PushLog) => api(`/api/admin/push-logs/${item.id}/retry`, { method: 'POST' }), onSuccess: () => message.success('重新推送任务已创建'), onError: (error: Error) => message.error(error.message) })
  const confirmRetry = (item: PushLog) => modal.confirm({ title: '确认重新推送？', content: '这篇论文可能已经发送过，重新推送会再次向群内发送卡片。', okText: '确认重推', cancelText: '取消', onOk: () => retry.mutateAsync(item) })
  return <>
    <PageTitle title="推送记录" description="追踪论文卡片的投递结果与失败原因" extra={<RefreshButton onClick={() => query.refetch()} loading={query.isFetching} />} />
    <div className="table-toolbar">
      <Select allowClear placeholder="筛选推送状态" value={status} onChange={(value) => { setStatus(value); setPage(1) }} style={{ width: 150 }} options={[['success', '成功'], ['failed', '失败'], ['pending', '等待中'], ['rate_limited', '频控延迟'], ['night_queued', '夜间排队']].map(([value, label]) => ({ value, label }))} />
      <Select allowClear placeholder="筛选推送类型" value={channel} onChange={(value) => { setChannel(value); setPage(1) }} style={{ width: 150 }} options={Object.entries(CHANNEL_LABELS).map(([value, label]) => ({ value, label }))} />
      <Select allowClear showSearch optionFilterProp="label" placeholder="筛选群组" value={chatId} onChange={(value) => { setChatId(value); setPage(1) }} style={{ width: 220 }} options={chats.data?.items.map((chat) => ({ value: chat.chat_id, label: chat.chat_name || chat.chat_id }))} />
      <RangePicker value={dates} onChange={(value) => { setDates(value && value[0] && value[1] ? [value[0], value[1]] : null); setPage(1) }} format="YYYY-MM-DD" allowClear />
    </div>
    <Table<PushLog> rowKey="id" loading={query.isPending} dataSource={query.data?.items} scroll={{ x: 1200 }} pagination={{ current: page, pageSize: 20, total: query.data?.total, showTotal: (total) => `共 ${total} 条推送`, onChange: setPage }} columns={[
      { title: '论文', dataIndex: 'paper_title', width: 340, ellipsis: true },
      { title: '类型', dataIndex: 'channel', width: 110, render: (value) => value ? <Tag color={value === 'realtime' ? 'orange' : 'blue'}>{CHANNEL_LABELS[value] || value}</Tag> : '—' },
      { title: '群组 ID', dataIndex: 'chat_id', width: 200, ellipsis: true },
      { title: '状态', dataIndex: 'status', width: 100, render: (value) => <StatusTag status={value} /> },
      { title: '消息 ID', dataIndex: 'message_id', width: 200, ellipsis: true, render: (value) => value || '—' },
      { title: '推送时间', dataIndex: 'pushed_at', width: 170, render: (value) => value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '—' },
      { title: '操作', key: 'actions', fixed: 'right', width: 115, render: (_, row) => <Space><Button type="text" icon={<EyeOutlined />} title="查看详情" onClick={() => setSelected(row)} /><Button type="text" icon={<RedoOutlined />} title="重新推送" onClick={() => confirmRetry(row)} /></Space> },
    ]} />
    <Drawer title="推送详情" width={620} open={Boolean(selected)} onClose={() => setSelected(undefined)}>{selected && <div className="detail-stack"><div><span>论文</span><b>{selected.paper_title}</b></div><div><span>群组</span><b>{selected.chat_id}</b></div><div><span>任务</span><b>{selected.job_id || '—'}</b></div><div><span>状态</span><StatusTag status={selected.status} /></div><div><span>错误信息</span><Typography.Text type={selected.error ? 'danger' : 'secondary'}>{selected.error || '无错误'}</Typography.Text></div></div>}</Drawer>
  </>
}
