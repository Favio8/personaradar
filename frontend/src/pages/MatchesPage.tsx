import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { App, Button, Input, Select, Space, Table, Tag, Typography } from 'antd'
import { DeleteOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { DangerConfirm, PageTitle, RefreshButton } from '../components/Common'
import type { Match, PageResult } from '../types'

const MATCH_TYPE_LABELS: Record<string, { label: string; color: string }> = {
  precise: { label: '精确', color: 'blue' },
  explore: { label: '探索', color: 'cyan' },
  group_popular: { label: '群热度', color: 'orange' },
}

export default function MatchesPage() {
  const { message } = App.useApp(); const queryClient = useQueryClient()
  const [page, setPage] = useState(1); const [search, setSearch] = useState(''); const [minScore, setMinScore] = useState<number>(); const [matchType, setMatchType] = useState<string>(); const [deleting, setDeleting] = useState<Match | null>(null)
  const query = useQuery({ queryKey: ['matches', page, search, minScore, matchType], queryFn: () => api<PageResult<Match>>(`/api/admin/matches${queryString({ page, page_size: 20, search, min_score: minScore, match_type: matchType })}`) })
  const remove = useMutation({ mutationFn: (item: Match) => api<void>(`/api/admin/matches/${item.id}`, { method: 'DELETE', body: JSON.stringify({ confirmation: String(item.id) }) }), onSuccess: () => { message.success('匹配结果已删除'); setDeleting(null); queryClient.invalidateQueries({ queryKey: ['matches'] }) }, onError: (error: Error) => message.error(error.message) })
  return <>
    <PageTitle title="匹配结果" description="审查模型对论文与成员研究方向的关联判断" extra={<RefreshButton onClick={() => query.refetch()} loading={query.isFetching} />} />
    <div className="table-toolbar"><Space wrap><Input.Search allowClear placeholder="搜索论文或成员" onSearch={(value) => { setSearch(value); setPage(1) }} style={{ width: 320 }} /><Select allowClear placeholder="最低评分" value={minScore} onChange={(value) => { setMinScore(value); setPage(1) }} style={{ width: 150 }} options={[60, 65, 70, 80, 90].map((value) => ({ value, label: `${value} 分以上` }))} /><Select allowClear placeholder="匹配类型" value={matchType} onChange={(value) => { setMatchType(value); setPage(1) }} style={{ width: 140 }} options={Object.entries(MATCH_TYPE_LABELS).map(([value, meta]) => ({ value, label: meta.label }))} /></Space></div>
    <Table<Match> rowKey="id" loading={query.isPending} dataSource={query.data?.items} scroll={{ x: 1200 }} pagination={{ current: page, pageSize: 20, total: query.data?.total, showTotal: (total) => `共 ${total} 条匹配`, onChange: setPage }} columns={[
      { title: '论文', dataIndex: 'paper_title', width: 300, ellipsis: true },
      { title: '成员', key: 'member', width: 180, render: (_, row) => <div className="primary-cell"><b>{row.member_name || '未命名成员'}</b><span>{row.member_open_id}</span></div> },
      { title: '类型', dataIndex: 'match_type', width: 100, render: (value?: string) => { const meta = MATCH_TYPE_LABELS[value || 'precise'] || MATCH_TYPE_LABELS.precise; return <Tag color={meta.color}>{meta.label}</Tag> } },
      { title: '评分', dataIndex: 'score', width: 100, sorter: (a, b) => a.score - b.score, render: (value) => <span className={`score-badge score-${value >= 80 ? 'high' : value >= 65 ? 'mid' : 'low'}`}>{value}</span> },
      { title: '匹配词', dataIndex: 'matched_keywords', width: 200, render: (values: string[]) => values.map((value) => <Tag key={value}>{value}</Tag>) },
      { title: '判断理由', dataIndex: 'reason', ellipsis: true, render: (value) => <Typography.Text>{value}</Typography.Text> },
      { title: '生成时间', dataIndex: 'created_at', width: 165, render: (value) => dayjs(value).format('YYYY-MM-DD HH:mm') },
      { title: '操作', key: 'actions', fixed: 'right', width: 70, render: (_, row) => <Button type="text" danger icon={<DeleteOutlined />} title="删除匹配" onClick={() => setDeleting(row)} /> },
    ]} />
    {deleting && <DangerConfirm open title="删除匹配结果" description="只删除这条模型匹配，不会删除论文或成员。" expected={String(deleting.id)} loading={remove.isPending} onCancel={() => setDeleting(null)} onConfirm={() => remove.mutate(deleting)} />}
  </>
}
