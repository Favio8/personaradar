import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Card, Collapse, Empty, Input, List, Pagination, Select, Space, Spin, Tabs, Tag, Typography } from 'antd'
import { api } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import { AddPaperToDirectionModal, PaperReviewDrawer } from '../components/PaperInsight'
import { reviewLabels } from '../components/paperInsightLabels'
import type { PaperInsight } from '../components/PaperInsight'
import { safeHttpUrl } from '../components/safeUrl'
import './paperDiscovery.css'

interface CatalogResponse { items: PaperInsight[]; total: number; page: number; page_size: number }
interface CatalogStatus {
  enabled: boolean
  review_enabled: boolean
  gate_enabled: boolean
  classics_enabled: boolean
  openalex_configured: boolean
  review_states: Record<string, number>
  budgets: { purpose: string; date: string; count: number }[]
  search_usage: { by_scope: { scope_kind: string; by_provider: { provider: string; used: number; reused: number }[] }[] }
  source_pauses: { provider: string; status: string; until: string }[]
  paper_search_receipts: { id: string; provider: string; scope_kind: string; scope_id: string; generation: number; status: string; requested_at: string; reused: number; credits: number }[]
}

export default function PaperDiscoveryPage({ member = true }: { member?: boolean }) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [lane, setLane] = useState('recent')
  const [q, setQ] = useState('')
  const [direction, setDirection] = useState<string>()
  const [year, setYear] = useState<number>()
  const [reviewStatus, setReviewStatus] = useState<string>()
  const [sort, setSort] = useState('relevance')
  const [page, setPage] = useState(1)
  const [reviewPaper, setReviewPaper] = useState<number | null>(null)
  const [libraryPaper, setLibraryPaper] = useState<number | null>(null)
  const prefix = member ? '/api/member' : '/api/admin'
  const updates = useQuery({ queryKey: ['research-updates-meta', member], queryFn: () => api<{ search_enabled: boolean }>(`${prefix}/research-updates/meta`) })
  const catalog = useQuery({
    queryKey: ['paper-discovery', prefix, lane, q, direction, year, reviewStatus, sort, page],
    queryFn: () => {
      const params = new URLSearchParams({ lane, q, sort, page: String(page), page_size: '20' })
      if (direction) {
        const [kind, id] = direction.split(':')
        params.set('direction_kind', kind)
        params.set('direction_id', id)
      }
      if (year) params.set('year', String(year))
      if (reviewStatus) params.set('review_status', reviewStatus)
      return api<CatalogResponse>(`${prefix}/paper-discovery?${params}`)
    },
  })
  const labs = useQuery({
    queryKey: ['paper-discovery-directions', prefix],
    queryFn: () => api<{ items: { id: number; name: string }[] }>(`${prefix}/lab-directions?status=active&page_size=50`),
  })
  const personal = useQuery({
    queryKey: ['paper-discovery-personal-directions'], enabled: member,
    queryFn: () => api<{ items: { id: number; name: string }[] }>('/api/member/research-directions'),
  })
  const status = useQuery({
    queryKey: ['paper-discovery-status'], enabled: !member,
    queryFn: () => api<CatalogStatus>('/api/admin/paper-discovery/status'),
  })
  const run = useMutation({
    mutationFn: () => api('/api/admin/paper-discovery/run', { method: 'POST' }),
    onSuccess: () => {
      message.success('论文发现任务已入队，可在任务页查看进度')
      queryClient.invalidateQueries({ queryKey: ['paper-discovery-status'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const directionOptions = [
    ...(personal.data?.items ?? []).map(item => ({ value: `personal:${item.id}`, label: `个人 · ${item.name}` })),
    ...(labs.data?.items ?? []).map(item => ({ value: `lab:${item.id}`, label: `课题组 · ${item.name}` })),
  ]
  return <>
    <PageTitle title="论文发现与经典回顾" description="按方向查找会议论文与历史工作，查看全文评审和公开资源。" extra={<Space wrap>
      {member && updates.data?.search_enabled && <Button href="/portal/paper-search">关键词精准检索</Button>}
      {!member && <Button loading={run.isPending} onClick={() => run.mutate()}>运行发现任务</Button>}
      <RefreshButton onClick={() => catalog.refetch()} loading={catalog.isFetching} />
    </Space>} />
    {!member && status.data && <Card style={{ marginBottom: 16 }}>
      <Space wrap>
        <Tag color={status.data.enabled ? 'green' : 'default'}>扩源{status.data.enabled ? '已启用' : '待启用'}</Tag>
        <Tag color={status.data.gate_enabled ? 'green' : 'default'}>全文发送校验{status.data.gate_enabled ? '已启用' : '待启用'}</Tag>
        <Tag>OpenAlex {status.data.openalex_configured ? '密钥分页' : '匿名首屏'}</Tag>
        {Object.entries(status.data.review_states).map(([key, count]) => <Tag key={key}>{reviewLabels[key] ?? key} {count}</Tag>)}
      </Space>
      <CollapseBudgets budgets={status.data.budgets} />
      {status.data.source_pauses.map(pause => <Alert key={pause.provider} type="warning" showIcon style={{ marginTop: 12 }} title={`${pause.provider} 来源暂停至 ${new Date(pause.until).toLocaleString('zh-CN')}，可在任务详情核对来源原因`} />)}
      <Space wrap style={{ marginTop: 8 }}>
        {status.data.search_usage.by_scope.map(scope => scope.by_provider.map(provider => <Tag key={`${scope.scope_kind}:${provider.provider}`}>
          {({ topic_report: '主题调研', paper_discovery: '论文扩源', paper_review: '全文评审' } as Record<string, string>)[scope.scope_kind] ?? scope.scope_kind} · {provider.provider} 消耗 {provider.used} · 复用 {provider.reused}
        </Tag>))}
      </Space>
      <Collapse style={{ marginTop: 12 }} items={[{ key: 'receipts', label: '最近论文任务检索回执', children: <List size="small" dataSource={status.data.paper_search_receipts} renderItem={receipt => <List.Item key={receipt.id}>
        <Space direction="vertical" size={2} style={{ overflowWrap: 'anywhere' }}>
          <Typography.Text>{receipt.provider} · {receipt.scope_kind} · {receipt.status} · 消耗 {receipt.credits} · 复用 {receipt.reused}</Typography.Text>
          <Typography.Text type="secondary" copyable>{receipt.scope_id}</Typography.Text>
          <Typography.Text type="secondary">第 {receipt.generation} 代 · {new Date(receipt.requested_at).toLocaleString('zh-CN')}</Typography.Text>
        </Space>
      </List.Item>} /> }]} />
    </Card>}
    <Card style={{ marginBottom: 16 }}>
      <Tabs activeKey={lane} onChange={value => { setLane(value); setPage(1) }} items={[{ key: 'recent', label: '近一年会议论文' }, { key: 'classic', label: '经典回顾' }]} />
      <div className="paper-discovery-filters">
        <Input.Search placeholder="检索标题、摘要或 DOI" allowClear onSearch={value => { setQ(value); setPage(1) }} />
        <Select allowClear showSearch placeholder="选择研究方向" value={direction} options={directionOptions} optionFilterProp="label" onChange={value => { setDirection(value); setPage(1) }} />
        <Select allowClear showSearch placeholder="发表年份" value={year} options={Array.from({ length: new Date().getFullYear() - 1799 }, (_, index) => new Date().getFullYear() - index).map(value => ({ value, label: String(value) }))} onChange={value => { setYear(value); setPage(1) }} />
        <Select allowClear placeholder="全文评审状态" value={reviewStatus} options={Object.entries(reviewLabels).map(([value, label]) => ({ value, label }))} onChange={value => { setReviewStatus(value); setPage(1) }} />
        <Select aria-label="论文排序" value={sort} options={[{ value: 'relevance', label: '相关性与质量' }, { value: 'year_asc', label: '年份从早到晚' }, { value: 'year_desc', label: '年份从晚到早' }]} onChange={value => { setSort(value); setPage(1) }} />
      </div>
    </Card>
    {catalog.isPending && <Spin />}
    {catalog.isError && <Alert type="error" showIcon title="论文发现加载失败" description={(catalog.error as Error).message} />}
    {catalog.data && (catalog.data.items.length ? <>
      <List dataSource={catalog.data.items} renderItem={item => {
        const safeUrl = safeHttpUrl(item.url)
        return <Card key={item.id} style={{ marginBottom: 12 }}>
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          {safeUrl
            ? <Typography.Link href={safeUrl} target="_blank" rel="noopener noreferrer" strong style={{ fontSize: 17 }}>{item.title}</Typography.Link>
            : <Typography.Text strong style={{ fontSize: 17 }}>{item.title}</Typography.Text>}
          <Space wrap><Tag>{item.year}</Tag>{item.venue && <Tag>{item.venue}</Tag>}<Tag>{item.source}</Tag><Tag color={item.review_status === 'ready' ? 'green' : 'gold'}>{reviewLabels[item.review_status] ?? item.review_status}</Tag>{item.quality_score != null && <Tag color="blue">质量分 {item.quality_score.toFixed(1)}</Tag>}{item.relevance_score != null && <Tag>相关性 {item.relevance_score}</Tag>}</Space>
          <Typography.Text type="secondary">{item.authors.slice(0, 6).join('、')}</Typography.Text>
          {item.citations.map(row => <Typography.Text type="secondary" key={row.provider}>{row.provider} 被引 {row.count}{row.fetched_at ? ` · 统计于 ${new Date(row.fetched_at).toLocaleDateString('zh-CN')}` : ''}</Typography.Text>)}
          {item.relevance_reason && <Typography.Paragraph style={{ marginBottom: 0 }}>{item.relevance_reason}</Typography.Paragraph>}
          {lane === 'classic' && <Typography.Text type="secondary">{item.classic_reason}</Typography.Text>}
          <Typography.Paragraph ellipsis={{ rows: 3, expandable: true }} style={{ marginBottom: 0 }}>{item.summary_zh || item.abstract}</Typography.Paragraph>
          <Space wrap>
            <Button onClick={() => setReviewPaper(item.id)}>质量与可复现性</Button>
            {member && item.features.library && <Button type="primary" onClick={() => setLibraryPaper(item.id)}>加入方向资料库</Button>}
          </Space>
        </Space>
      </Card>
      }} />
      <Pagination current={page} total={catalog.data.total} pageSize={20} showSizeChanger={false} onChange={setPage} />
    </> : <Card><Empty description="暂未发现符合条件的论文，后台按方向持续补充候选。" /></Card>)}
    {reviewPaper != null && <PaperReviewDrawer key={reviewPaper} paperId={reviewPaper} member={member} onClose={() => setReviewPaper(null)} />}
    {libraryPaper != null && <AddPaperToDirectionModal key={libraryPaper} paperId={libraryPaper} entryPoint="discovery" onClose={() => setLibraryPaper(null)} />}
  </>
}

function CollapseBudgets({ budgets }: { budgets: CatalogStatus['budgets'] }) {
  return <div style={{ marginTop: 12 }}><Space wrap>{budgets.slice(0, 8).map(row => <Typography.Text type="secondary" key={`${row.purpose}:${row.date}`}>{row.date} · {row.purpose} · {row.count} 次</Typography.Text>)}</Space></div>
}
