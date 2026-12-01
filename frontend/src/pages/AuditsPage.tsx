import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Button, Select, Space, Table, Tag } from 'antd'
import { EyeOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { JsonDrawer, PageTitle, RefreshButton } from '../components/Common'
import type { AuditLog, PageResult } from '../types'

const actionColors: Record<string, string> = { create: 'green', update: 'blue', delete: 'red', retry: 'orange', login: 'cyan', logout: 'default', cleanup: 'volcano', trigger_digest: 'purple', reanalyze: 'geekblue', change_password: 'gold' }

export default function AuditsPage() {
  const [page, setPage] = useState(1); const [action, setAction] = useState<string>(); const [resource, setResource] = useState<string>(); const [selected, setSelected] = useState<AuditLog>()
  const query = useQuery({ queryKey: ['audits', page, action, resource], queryFn: () => api<PageResult<AuditLog>>(`/api/admin/audit-logs${queryString({ page, page_size: 20, action, resource_type: resource })}`) })
  return <>
    <PageTitle title="操作审计" description="不可修改的管理员关键操作轨迹" extra={<RefreshButton onClick={() => query.refetch()} loading={query.isFetching} />} />
    <div className="table-toolbar"><Space wrap><Select allowClear placeholder="操作类型" value={action} onChange={(value) => { setAction(value); setPage(1) }} style={{ width: 160 }} options={['create', 'update', 'delete', 'retry', 'login', 'logout', 'cleanup', 'reanalyze'].map((value) => ({ value, label: value }))} /><Select allowClear placeholder="资源类型" value={resource} onChange={(value) => { setResource(value); setPage(1) }} style={{ width: 180 }} options={['chat', 'member', 'paper', 'match', 'job', 'push', 'admin_session', 'command_log'].map((value) => ({ value, label: value }))} /></Space></div>
    <Table<AuditLog> rowKey="id" loading={query.isPending} dataSource={query.data?.items} scroll={{ x: 1050 }} pagination={{ current: page, pageSize: 20, total: query.data?.total, showTotal: (total) => `共 ${total} 条审计记录`, onChange: setPage }} columns={[
      { title: '操作', dataIndex: 'action', width: 150, render: (value) => <Tag color={actionColors[value] ?? 'default'}>{value}</Tag> },
      { title: '操作者', dataIndex: 'actor', width: 150 },
      { title: '资源', key: 'resource', width: 250, render: (_, row) => <div className="primary-cell"><b>{row.resource_type}</b><span>{row.resource_id || '—'}</span></div> },
      { title: '来源 IP', dataIndex: 'ip_address', width: 160, render: (value) => value || '—' },
      { title: '时间', dataIndex: 'created_at', width: 180, render: (value) => dayjs(value).format('YYYY-MM-DD HH:mm:ss') },
      { title: '详情', key: 'actions', fixed: 'right', width: 75, render: (_, row) => <Button type="text" icon={<EyeOutlined />} title="查看变更前后" onClick={() => setSelected(row)} /> },
    ]} />
    <JsonDrawer title={selected ? `${selected.action} · ${selected.resource_type}` : '审计详情'} value={selected ? { before: selected.before_data, after: selected.after_data, ip_address: selected.ip_address, time: selected.created_at } : null} open={Boolean(selected)} onClose={() => setSelected(undefined)} />
  </>
}
