import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { App, Button, DatePicker, Drawer, Input, Table, Typography } from 'antd'
import { ClearOutlined, EyeOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { PageTitle, RefreshButton, StatusTag } from '../components/Common'
import type { CommandLog, PageResult } from '../types'

export default function CommandsPage() {
  const { message, modal } = App.useApp(); const queryClient = useQueryClient()
  const [page, setPage] = useState(1); const [search, setSearch] = useState(''); const [selected, setSelected] = useState<CommandLog>()
  const query = useQuery({ queryKey: ['commands', page, search], queryFn: () => api<PageResult<CommandLog>>(`/api/admin/command-logs${queryString({ page, page_size: 20, search })}`) })
  const cleanup = useMutation({ mutationFn: (before: string) => api<{ deleted: number }>('/api/admin/command-logs/cleanup', { method: 'POST', body: JSON.stringify({ before }) }), onSuccess: (result) => { message.success(`已清理 ${result.deleted} 条命令日志`); queryClient.invalidateQueries({ queryKey: ['commands'] }) }, onError: (error: Error) => message.error(error.message) })
  const chooseCleanup = () => { let before = dayjs().subtract(90, 'day'); modal.confirm({ title: '清理历史命令日志', content: <div><Typography.Paragraph type="secondary">将永久删除所选日期之前的命令日志。</Typography.Paragraph><DatePicker defaultValue={before} onChange={(value) => { if (value) before = value }} /></div>, okText: '确认清理', okButtonProps: { danger: true }, onOk: () => cleanup.mutateAsync(before.startOf('day').toISOString()) }) }
  return <>
    <PageTitle title="命令日志" description="查看飞书群中的指令、响应和处理状态" extra={<><RefreshButton onClick={() => query.refetch()} loading={query.isFetching} /><Button danger icon={<ClearOutlined />} onClick={chooseCleanup}>清理历史</Button></>} />
    <div className="table-toolbar"><Input.Search allowClear placeholder="搜索命令或消息内容" onSearch={(value) => { setSearch(value); setPage(1) }} style={{ width: 340 }} /></div>
    <Table<CommandLog> rowKey="id" loading={query.isPending} dataSource={query.data?.items} scroll={{ x: 1200 }} pagination={{ current: page, pageSize: 20, total: query.data?.total, showTotal: (total) => `共 ${total} 条命令`, onChange: setPage }} columns={[
      { title: '命令', dataIndex: 'command', width: 150, render: (value) => <Typography.Text code>{value}</Typography.Text> },
      { title: '消息内容', dataIndex: 'raw_message', width: 330, ellipsis: true },
      { title: '群组', dataIndex: 'chat_id', width: 220, ellipsis: true },
      { title: '成员 Open ID', dataIndex: 'open_id', width: 200, ellipsis: true },
      { title: '状态', dataIndex: 'status', width: 100, render: (value) => <StatusTag status={value} /> },
      { title: '时间', dataIndex: 'created_at', width: 170, render: (value) => dayjs(value).format('YYYY-MM-DD HH:mm') },
      { title: '操作', key: 'actions', fixed: 'right', width: 70, render: (_, row) => <Button type="text" icon={<EyeOutlined />} title="查看响应" onClick={() => setSelected(row)} /> },
    ]} />
    <Drawer title="命令处理详情" width={660} open={Boolean(selected)} onClose={() => setSelected(undefined)}>{selected && <div className="detail-stack"><div><span>原始消息</span><b>{selected.raw_message}</b></div><div><span>系统响应</span><Typography.Paragraph>{selected.response || '没有响应内容'}</Typography.Paragraph></div><div><span>消息 ID</span><b>{selected.message_id}</b></div></div>}</Drawer>
  </>
}
