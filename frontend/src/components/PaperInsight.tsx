import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Collapse, Drawer, Empty, List, Modal, Select, Space, Spin, Tag, Typography } from 'antd'
import { api } from '../api'
import { resolveApiUrl } from '../desktopBridge'
import { safeHttpUrl } from './safeUrl'
import { reviewLabels } from './paperInsightLabels'

export interface PaperInsight {
  id: number
  title: string
  authors: string[]
  abstract: string
  summary_zh: string | null
  url: string
  pdf_url: string | null
  source: string
  venue: string | null
  year: number
  lane: string
  citations: { provider: string; count: number; fetched_at: string | null }[]
  venue_evidence: { status: string; label: string; evidence_url: string } | null
  relevance_score?: number | null
  relevance_reason?: string | null
  classic_reason: string | null
  review_status: string
  review_error: string | null
  review_progress: number
  quality_score: number | null
  review_model: string | null
  review_rule_version: string | null
  review_created_at: string | null
  review_usage?: { calls?: number; duration_seconds?: number } | null
  document_url: string | null
  review: {
    sources?: { locator: string; url: string }[]
    paper_type: string
    dimensions: Record<string, {
      score: number | null
      reason: string
      confidence: string
      gaps: string[]
      evidence: { locator: string; quote: string }[]
    }>
    strengths: string[]
    concerns: string[]
    reading_advice: string
    severity: string
    assets: {
      url: string
      kind: string
      ownership: string
      purpose: string
      access_status: string
      checked_at: string | null
      evidence: { locator: string; quote: string }
    }[]
  } | null
  library_directions?: { direction_id: number; name: string; material_id: number }[]
  features: { review: boolean; library: boolean }
}

const dimensionLabels: Record<string, string> = {
  novelty: '创新性', method: '方法合理性', experiments: '实验与论证支撑',
  limitations: '局限性', reproducibility: '可复现性',
}
const assetLabels: Record<string, string> = {
  code: '代码', training: '训练入口', model: '模型', dataset: '数据集',
  config: '配置', environment: '环境', project: '项目主页',
}
const accessLabels: Record<string, string> = {
  verified: '已验证可访问', broken: '链接失效', restricted: '访问受限',
  unavailable: '暂时无法访问', pending: '待验证',
}
const ownershipLabels: Record<string, string> = {
  official: '作者资源', third_party: '第三方资源', unknown: '归属待核实',
}

export function PaperReviewDrawer({ paperId, member = true, onClose }: {
  paperId: number
  member?: boolean
  onClose: () => void
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const prefix = member ? '/api/member' : '/api/admin'
  const query = useQuery({
    queryKey: ['paper-insight', prefix, paperId],
    queryFn: () => api<PaperInsight>(`${prefix}/papers/${paperId}/review`),
    refetchInterval: (state) => ['queued', 'fetching', 'reviewing'].includes(state.state.data?.review_status ?? '') ? 5000 : false,
  })
  const retry = useMutation({
    mutationFn: () => api(`${prefix}/papers/${paperId}/review-retry`, { method: 'POST' }),
    onSuccess: () => {
      message.success('评审请求已记录')
      queryClient.invalidateQueries({ queryKey: ['paper-insight'] })
      queryClient.invalidateQueries({ queryKey: ['paper-discovery'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const data = query.data
  return <Drawer title="论文质量与可复现性" open onClose={onClose} width={760}>
    {query.isPending && <Spin />}
    {query.isError && <Alert type="error" showIcon title="加载评审失败" description={(query.error as Error).message} />}
    {data && <Space direction="vertical" size={18} style={{ width: '100%' }}>
      <Typography.Title level={4} style={{ margin: 0 }}>{data.title}</Typography.Title>
      <Space wrap>
        <Tag color={data.review_status === 'ready' ? 'green' : 'gold'}>{reviewLabels[data.review_status] ?? data.review_status}</Tag>
        {data.quality_score != null && <Tag color="blue">质量分 {data.quality_score.toFixed(1)}</Tag>}
        {safeHttpUrl(data.url) && <Typography.Link href={safeHttpUrl(data.url)} target="_blank" rel="noopener noreferrer">原文</Typography.Link>}
        {data.document_url && <Typography.Link href={resolveApiUrl(`${prefix}/papers/${paperId}/review/document`)}>下载评审全文</Typography.Link>}
        {data.features.review && <Button loading={retry.isPending} disabled={['queued', 'fetching', 'reviewing'].includes(data.review_status)} onClick={() => retry.mutate()}>请求评审 / 重试</Button>}
      </Space>
      {data.review_error && <Alert type="warning" showIcon title={data.review_error} />}
      {!member && data.review_usage && <Typography.Text type="secondary">模型调用 {data.review_usage.calls ?? 0} 次{data.review_usage.duration_seconds != null ? ` · 耗时 ${data.review_usage.duration_seconds} 秒` : ''}</Typography.Text>}
      {data.citations.map(row => <Typography.Text type="secondary" key={row.provider}>
        {row.provider} 被引 {row.count}{row.fetched_at ? ` · 统计于 ${new Date(row.fetched_at).toLocaleString('zh-CN')}` : ''}
      </Typography.Text>)}
      {data.review ? <>
        <Typography.Paragraph>{data.review.reading_advice}</Typography.Paragraph>
        <Collapse items={Object.entries(data.review.dimensions).map(([key, value]) => ({
          key, label: `${dimensionLabels[key] ?? key} · ${value.score == null ? '证据待补' : `${value.score}/5`}`,
          children: <Space direction="vertical" style={{ width: '100%' }}>
            <Typography.Paragraph>{value.reason}</Typography.Paragraph>
            {!!value.gaps.length && <Alert type="info" title={value.gaps.join('，')} />}
            {value.evidence.map((evidence, index) => <blockquote key={index} style={{ borderLeft: '3px solid #d9d9d9', paddingLeft: 12, margin: 0 }}>
              <EvidenceLocation locator={evidence.locator} sources={data.review?.sources} />
              <Typography.Paragraph style={{ marginBottom: 4 }}>{evidence.quote}</Typography.Paragraph>
            </blockquote>)}
          </Space>,
        }))} />
        <div><Typography.Title level={5}>主要优点</Typography.Title><List size="small" dataSource={data.review.strengths} renderItem={item => <List.Item>{item}</List.Item>} /></div>
        <div><Typography.Title level={5}>主要问题</Typography.Title><List size="small" dataSource={data.review.concerns} renderItem={item => <List.Item>{item}</List.Item>} /></div>
        <div style={{ width: '100%' }}>
          <Typography.Title level={5}>公开资源与检查依据</Typography.Title>
          {data.review.assets.length ? <List dataSource={data.review.assets} renderItem={(asset, index) => <List.Item key={index}>
            <Space direction="vertical" style={{ width: '100%', overflowWrap: 'anywhere' }}>
              <Space wrap><Tag>{assetLabels[asset.kind] ?? asset.kind}</Tag><Tag>{ownershipLabels[asset.ownership]}</Tag><Tag>{accessLabels[asset.access_status] ?? asset.access_status}</Tag></Space>
              {safeHttpUrl(asset.url) ? <Typography.Link href={safeHttpUrl(asset.url)} target="_blank" rel="noopener noreferrer">{asset.url}</Typography.Link> : <Typography.Text code>{asset.url}</Typography.Text>}
              <Typography.Text>{asset.purpose}</Typography.Text>
              <EvidenceLocation locator={asset.evidence.locator} sources={data.review?.sources} />
              <Typography.Text type="secondary">{asset.evidence.quote}</Typography.Text>
            </Space>
          </List.Item>} /> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="已检查材料中未发现公开资源" />}
        </div>
        <Typography.Text type="secondary">{data.review_model} · {data.review_rule_version}{data.review_created_at ? ` · ${new Date(data.review_created_at).toLocaleString('zh-CN')}` : ''}</Typography.Text>
      </> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="完整评审就绪后显示分项与原文依据" />}
    </Space>}
  </Drawer>
}

function EvidenceLocation({ locator, sources }: { locator: string; sources?: { locator: string; url: string }[] }) {
  const source = sources?.find(item => item.locator === locator)
  let label = locator
  if (locator.startsWith('pdf:')) label = `PDF 第 ${locator.slice(4)} 页`
  if (locator.startsWith('html:')) label = `HTML 段落 ${locator.slice(5)}`
  if (locator.startsWith('meta:')) label = `论文元数据 · ${locator.slice(5)}`
  if (source && safeHttpUrl(source.url)) return <Typography.Link href={safeHttpUrl(source.url)} target="_blank" rel="noopener noreferrer">资源页面依据</Typography.Link>
  return <Typography.Text type="secondary">{label}</Typography.Text>
}

interface DirectionOption { id: number; name: string; status: string }
interface ImportResult { directionId: number; name: string; status: 'pending' | 'created' | 'existing' | 'failed'; materialId?: number; error?: string }

async function activeDirections(): Promise<DirectionOption[]> {
  const all: DirectionOption[] = []
  let page = 1
  let total = 1
  while (all.length < total) {
    const data = await api<{ items: DirectionOption[]; total: number }>(`/api/member/lab-directions?status=active&page=${page}&page_size=50`)
    all.push(...data.items)
    total = data.total
    if (!data.items.length) break
    page += 1
  }
  return all
}

export function AddPaperToDirectionModal({ paperId, entryPoint = 'portal', onClose }: {
  paperId: number
  entryPoint?: string
  onClose: () => void
}) {
  const queryClient = useQueryClient()
  const [selected, setSelected] = useState<number[]>([])
  const [results, setResults] = useState<ImportResult[]>([])
  const directions = useQuery({ queryKey: ['active-contribution-directions'], queryFn: activeDirections })
  const paper = useQuery({ queryKey: ['paper-insight', '/api/member', paperId], queryFn: () => api<PaperInsight>(`/api/member/papers/${paperId}/review`) })
  const submit = useMutation({
    mutationFn: async (targets: number[]) => {
      for (const directionId of targets) {
        const name = directions.data?.find(item => item.id === directionId)?.name ?? String(directionId)
        setResults(previous => [...previous.filter(item => item.directionId !== directionId), { directionId, name, status: 'pending' }])
        let result: ImportResult
        try {
          const response = await api<{ created: { id: number }[]; skipped: { reason: string; material_id?: number }[] }>(`/api/member/lab-directions/${directionId}/materials`, {
            method: 'POST', body: JSON.stringify({ source_kind: 'library', paper_ids: [paperId], entry_point: entryPoint }),
          })
          const created = response.created[0]
          const skipped = response.skipped[0]
          if (created) result = { directionId, name, status: 'created', materialId: created.id }
          else if (skipped?.reason === 'duplicate') result = { directionId, name, status: 'existing', materialId: skipped.material_id }
          else result = { directionId, name, status: 'failed', error: '论文未找到或导入未完成' }
        } catch (error) {
          result = { directionId, name, status: 'failed', error: (error as Error).message }
        }
        setResults(previous => previous.map(item => item.directionId === directionId ? result : item))
      }
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['paper-insight'] })
      void queryClient.invalidateQueries({ queryKey: ['lab-direction'] })
      void queryClient.invalidateQueries({ queryKey: ['lab-directions'] })
      void queryClient.invalidateQueries({ queryKey: ['paper-discovery'] })
    },
  })
  const failed = results.filter(item => item.status === 'failed').map(item => item.directionId)
  const done = new Set(results.filter(item => ['created', 'existing'].includes(item.status)).map(item => item.directionId))
  const targets = failed.length ? failed : selected.filter(id => !done.has(id))
  return <Modal title="加入方向资料库" open onCancel={onClose} closable={!submit.isPending} keyboard={!submit.isPending} maskClosable={!submit.isPending} footer={<Space>
    <Button onClick={onClose} disabled={submit.isPending}>关闭</Button>
    <Button type="primary" loading={submit.isPending} disabled={!targets.length || !paper.data?.features.library} onClick={() => submit.mutate(targets)}>{failed.length ? '重试失败项' : '确认加入'}</Button>
  </Space>}>
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      {paper.isError && <Alert type="error" title={(paper.error as Error).message} />}
      <Typography.Text strong>{paper.data?.title ?? '正在读取论文'}</Typography.Text>
      <Typography.Text type="secondary">选择一个或多个进行中方向，确认后记录为你的共享贡献。</Typography.Text>
      {directions.isError && <Alert type="error" title={(directions.error as Error).message} />}
      <Select mode="multiple" style={{ width: '100%' }} placeholder="选择目标课题组方向" loading={directions.isPending} disabled={submit.isPending} value={selected} onChange={setSelected} options={directions.data?.map(item => ({ value: item.id, label: item.name }))} optionFilterProp="label" />
      {paper.data?.library_directions?.map(item => <Typography.Link key={item.direction_id} href={`/portal/lab-directions/${item.direction_id}`}>已在 {item.name} 中</Typography.Link>)}
      {!!results.length && <List dataSource={results} renderItem={item => <List.Item>
        <Space direction="vertical">
          <Space><Typography.Text>{item.name}</Typography.Text><Tag color={item.status === 'failed' ? 'red' : item.status === 'pending' ? 'gold' : 'green'}>{{ pending: '正在加入', created: '已加入', existing: '已存在', failed: '失败' }[item.status]}</Tag></Space>
          {item.error && <Typography.Text type="danger">{item.error}</Typography.Text>}
          {item.materialId && <Typography.Link href={`/portal/lab-directions/${item.directionId}`}>查看方向资料</Typography.Link>}
        </Space>
      </List.Item>} />}
    </Space>
  </Modal>
}
