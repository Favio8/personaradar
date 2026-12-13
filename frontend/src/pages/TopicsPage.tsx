import TopicKnowledgePanel from '../components/TopicKnowledgePanel'
import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { Alert, App, Button, Card, Checkbox, Collapse, Drawer, Dropdown, Empty, Form, Input, InputNumber, Modal, Pagination, Radio, Select, Space, Spin, Table, Tabs, Tag, Tooltip, Typography, Upload } from 'antd'
import { DownloadOutlined, PlusOutlined, SearchOutlined, SendOutlined, UploadOutlined } from '@ant-design/icons'
import { api, formatApiDetail, queryString } from '../api'
import { resolveApiUrl } from '../desktopBridge'
import { PageTitle, RefreshButton } from '../components/Common'
import Markdown from '../components/Markdown'
import { safeHttpUrl } from '../components/safeUrl'
import './TopicsPage.css'

interface Source { id: number; title: string; url: string; original_url?: string; kind: string; evidence: string; published_at: string | null; discovered_at?: string; provider?: string; fetched_at?: string; cache_status?: string; citable?: boolean; fetch_status?: string; support_role?: 'core' | 'background' | 'case_study'; provenance?: { mirror?: boolean }; quality?: { score1?: number; score2?: number; decision: string; reason: string }; event?: { related_source_ids: number[] }; authors?: string[]; venue?: string | null; year?: number | null; doi?: string | null; evidence_note?: string; source_layer?: string; citation_count?: number; relevance_score?: number }
interface Section { title: string; content: string; source_ids: number[] }
interface Delivery { id: string; target_type: string; target_id: string; target_name: string; status: string; error: string | null; updated_at: string }
interface AcademicDocumentInput { title: string; authors?: string[]; year?: number | null; venue?: string | null; doi?: string | null; abstract?: string | null; url?: string | null; keywords?: string[]; doc_type?: string | null; source?: string }
interface AcademicCoverage { total?: number; with_abstract?: number; imported?: number; open_metadata?: number; by_year?: Record<string, number>; by_type?: Record<string, number>; by_provider?: Record<string, number>; year_min?: number | null; year_max?: number | null; gaps?: string[] }
interface Report {
  id: string; topic: string; instructions: string; owner_name: string; source_types: string[]
  status: string; stage: string; error: string | null; created_at: string; can_retry: boolean
  mode?: string; academic_summary?: { keywords_zh?: string[]; keywords_en?: string[]; year_from?: number | null; year_to?: number | null; max_documents?: number; language?: string; providers?: string[]; imported_count?: number }
  report?: { summary: string; sections: Section[]; quality_review?: { checked: boolean; revision_count: number; scope: string } }; sources?: Source[]; warnings?: string[]; queries?: string[]; deliveries?: Delivery[]
  coverage?: AcademicCoverage; progress?: { discovered: number; citable: number }
  knowledge_expected?: boolean
  knowledge_base?: { id: string; status: string; entries: number; version: number } | null
  search_diagnostics?: { provider: string; reason?: string; cache?: string; count?: number }[]
  evidence_status?: string
  paid_usage?: PaidUsage[]
}
interface PaidUsage {
  provider: string; unit: string; used: number; sent: number; reused: number
  succeeded: number; unknown: number; expired: number; failed: number; in_flight: number
}
interface UsageTotals { used: number; sent: number; reused: number; reports: number; by_provider: PaidUsage[] }
interface Budget { provider?: string; unit?: string; date: string; limit: number; settled: number; unknown: number; remaining: number; blocked_reason?: string | null }
interface Discussion {
  id: string; author_name: string; author_role: string; kind: string; content: string; status: string
  answer: { answer?: string; source_ids?: number[] }; error: string | null; created_at: string; can_retry: boolean
  parent: { author_name: string; content: string } | null
}
interface Result<T> { items: T[]; total: number; capabilities?: { ai_news_enabled: boolean; academic_enabled?: boolean; knowledge_enabled?: boolean }; usage_totals?: UsageTotals }
interface Target { id: string; name: string }
interface CreateValues {
  topic: string
  instructions: string
  source_types: string[]
  mode?: 'web' | 'academic' | 'hybrid'
  academic?: {
    keywords_zh?: string[]
    keywords_en?: string[]
    year_from?: number
    year_to?: number
    max_documents?: number
    imported_documents?: AcademicDocumentInput[]
    import_job_id?: string
  }
}

const labels: Record<string, string> = {
  paper: '论文',
  web: '网页',
  news: '新闻',
  industry: '行业报告',
  ai_news: '近期 AI 资讯',
  academic: '学术文献',
}
const states: Record<string, [string, string]> = {
  queued: ['等待中', 'default'], running: ['处理中', 'processing'], sending: ['发送中', 'processing'],
  completed: ['已完成', 'success'], success: ['发送成功', 'success'], failed: ['失败', 'error'],
}
const busy = (status: string) => ['queued', 'running', 'sending'].includes(status)
const when = (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false })
const statusTag = (status: string) => <Tag color={states[status]?.[1]}>{states[status]?.[0] ?? status}</Tag>
const example: CreateValues = {
  topic: '感算一体研究进展', instructions: '从材料的角度、系统的角度，分别调研感算一体的进展及作用，说明代表性工作与局限。',
  source_types: ['paper', 'web', 'news', 'industry'],
}
const academicExample: CreateValues = {
  topic: '事件相机 3D/4D 重建研究综述',
  instructions: '面向新入学研究生写一篇介绍性综述：领域边界、发展脉络、方法分类、数据与基准、争议与开放问题、入门阅读路径。',
  source_types: ['academic'],
  mode: 'academic',
  academic: { keywords_zh: ['事件相机', '3D重建', '4D重建'], keywords_en: ['event camera', '3D reconstruction'], year_from: 2018, max_documents: 40 },
}

const providers: Record<string, string> = { tencent: '腾讯元宝搜索', tavily: 'Tavily' }
const providerName = (provider: string) => providers[provider] ?? provider
// Calls for Tencent, credits for Tavily; never mixed into one number.
const unitLabel = (unit?: string) => unit === 'credits' ? 'credits' : '次'

function breakdown(item: PaidUsage) {
  return [
    `成功 ${item.succeeded}`,
    `未确认 ${item.unknown}`,
    item.expired ? `回执过期 ${item.expired}` : '',
    item.failed ? `被拒 ${item.failed}` : '',
    item.in_flight ? `进行中 ${item.in_flight}` : '',
    `复用 ${item.reused}`,
  ].filter(Boolean).join(' · ')
}

function UsageTags({ usage, suffix = '' }: { usage?: PaidUsage[]; suffix?: string }) {
  if (!usage?.length) return <Typography.Text type="secondary">—</Typography.Text>
  return <Space size={4} wrap>{usage.map(item => (
    <Tooltip key={item.provider} title={`${providerName(item.provider)}：${breakdown(item)}`}>
      <Tag>{item.used} {unitLabel(item.unit)}{suffix}</Tag>
    </Tooltip>
  ))}</Space>
}

function SourceLinks({ ids, sources }: { ids: number[]; sources: Source[] }) {
  return <Space wrap size={8}>{[...new Set(ids)].map(id => {
    const source = sources.find(item => item.id === id)
    if (!source) return null
    const safeUrl = safeHttpUrl(source.url)
    return safeUrl
      ? <Typography.Link key={id} href={safeUrl} target="_blank" rel="noopener noreferrer">[{id}] {source.title}</Typography.Link>
      : <Typography.Text key={id}>[{id}] {source.title}</Typography.Text>
  })}</Space>
}

export default function TopicsPage({ member = false, personalWorkspace = false }: { member?: boolean; personalWorkspace?: boolean }) {
  const base = `/api/${member ? 'member' : 'admin'}/topics`
  const { message } = App.useApp()
  const client = useQueryClient()
  const [params, setParams] = useSearchParams()
  const selected = params.get('report')
  const [page, setPage] = useState(1)
  const [keyword, setKeyword] = useState('')
  const [status, setStatus] = useState('')
  const [createOpen, setCreateOpen] = useState(false)
  const [importedDocs, setImportedDocs] = useState<AcademicDocumentInput[]>([])
  const [importJobId, setImportJobId] = useState<string>()
  const [importErrors, setImportErrors] = useState<string[]>([])
  const [importing, setImporting] = useState(false)
  const prefilled = useRef(false)
  const [form] = Form.useForm<CreateValues>()
  const mode = Form.useWatch('mode', form)
  useEffect(() => {
    const title = params.get('title')
    if (!title || prefilled.current) return
    prefilled.current = true
    form.setFieldsValue({ topic: title.slice(0, 200), source_types: ['paper', 'ai_news'] })
    setCreateOpen(true)
  }, [params, form])
  const invalidate = () => client.invalidateQueries({ queryKey: ['topics', base] })
  const list = useQuery({
    queryKey: ['topics', base, 'list', page, keyword, status],
    queryFn: () => api<Result<Report>>(base + queryString({ page, q: keyword, status })),
    refetchInterval: query => query.state.data?.items.some(row => busy(row.status)) ? 4000 : false,
  })
  const create = useMutation({
    mutationFn: (values: CreateValues) => api<Report>(base, { method: 'POST', body: JSON.stringify(values) }),
    onSuccess: row => { setCreateOpen(false); form.resetFields(); setImportJobId(undefined); setImportedDocs([]); setImportErrors([]); setParams({ report: row.id }); void invalidate() },
    onError: (error: Error) => message.error(error.message),
  })
  const importFile = async (file: File) => {
    setImporting(true)
    setImportErrors([])
    try {
      const body = new FormData()
      body.append('file', file)
      const result = await api<{ job_id: string; items: AcademicDocumentInput[]; errors: string[]; total: number; format: string }>(`${base}/academic-import`, { method: 'POST', body })
      setImportJobId(result.job_id)
      setImportedDocs(result.items)
      setImportErrors(result.errors)
      message.success(`已解析 ${result.total} 条题录（${result.format.toUpperCase()}）`)
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setImporting(false)
    }
    return false
  }
  const submitCreate = async (values: CreateValues) => {
    if (values.mode === 'academic' || values.mode === 'hybrid') {
      if (importJobId) {
        try { await api(`${base}/academic-import/${importJobId}/confirm`, { method: 'POST' }) }
        catch (error) { message.error((error as Error).message); return }
      }
      create.mutate({
        ...values,
        source_types: values.mode === 'academic' ? ['academic'] : ['paper', 'web', 'news'],
        academic: { ...(values.academic ?? {}), ...(importJobId ? { import_job_id: importJobId } : { imported_documents: importedDocs }) },
      })
      return
    }
    create.mutate({ ...values, mode: 'web' })
  }
  const budget = useQuery({
    queryKey: ['paid-search-budget'],
    queryFn: () => api<Budget>('/api/admin/paid-search-budget'),
    enabled: !member,
  })
  const totals = list.data?.usage_totals
  const today = budget.data && budget.data.settled + budget.data.unknown
  // Calls and credits must never be summed into one number.
  const cumulative = totals
    ? totals.by_provider.filter(item => item.used > 0).map(item => `${item.used} ${unitLabel(item.unit)}`).join(' + ') || `0 ${unitLabel(totals.by_provider[0]?.unit)}`
    : ''
  const usageColumn = {
    title: '消耗', width: 110,
    render: (_: unknown, row: Report) => <UsageTags usage={row.paid_usage} />,
  }
  return <>
    <PageTitle title="主题查找" description="按提示词梳理研究进展，保留资料来源、评论与 AI 追问。" extra={<Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>新建调研</Button>} />
    {!member && (budget.data || totals) && <Card size="small" className="topic-usage">
      <Space wrap size={16}>
        {budget.data && <span>今日已用 <b>{today}</b> / 上限 {budget.data.limit} {unitLabel(budget.data.unit)} · 剩余 {budget.data.remaining}</span>}
        {totals && <span>累计 <b>{cumulative}</b> · 覆盖 {totals.reports} 份调研{totals.reused ? ` · 回执复用 ${totals.reused}` : ''}</span>}
        <Typography.Text type="secondary">北京时间 {budget.data?.date ?? '—'}；本地保护计数，实际账单以腾讯云控制台为准。</Typography.Text>
      </Space>
    </Card>}
    <Card>
      <Space wrap className="topic-filters">
        <Input.Search aria-label="搜索主题" placeholder="搜索主题或提示词" allowClear onSearch={value => { setKeyword(value); setPage(1) }} style={{ width: 260, maxWidth: '100%' }} />
        <Select aria-label="调研状态" value={status} style={{ width: 130 }} onChange={value => { setStatus(value); setPage(1) }} options={[{ value: '', label: '全部状态' }, ...['queued', 'running', 'completed', 'failed'].map(value => ({ value, label: states[value][0] }))]} />
        <RefreshButton onClick={() => { void invalidate() }} loading={list.isFetching} />
      </Space>
      {list.isError && <Alert type="error" title={list.error.message} showIcon />}
      <Table<Report> rowKey="id" dataSource={list.data?.items} loading={list.isPending} scroll={{ x: 650 }} locale={{ emptyText: <Empty description="还没有可查看的专题报告，点击「新建调研」开始" /> }} pagination={{ current: page, total: list.data?.total, pageSize: 20, showSizeChanger: false, onChange: setPage }} columns={[
        { title: '主题', dataIndex: 'topic', render: (value: string, row) => <Button type="link" className="topic-title-link" onClick={() => setParams({ report: row.id })}>{value}</Button> },
        { title: '创建人', dataIndex: 'owner_name', width: 110 },
        { title: '状态', dataIndex: 'status', width: 110, render: statusTag },
        ...(member ? [] : [usageColumn]),
        { title: '创建时间', dataIndex: 'created_at', width: 190, render: when },
        { title: '操作', width: 75, render: (_, row) => <Button type="link" onClick={() => setParams({ report: row.id })}>查看</Button> },
      ]} />
    </Card>
    <Modal title="新建主题调研" open={createOpen} onCancel={() => { setCreateOpen(false); setImportJobId(undefined) }} onOk={() => form.submit()} okText="开始调研" confirmLoading={create.isPending}>
      <Form form={form} layout="vertical" initialValues={{ source_types: example.source_types, mode: 'web', academic: { max_documents: 40, year_from: 2018, year_to: new Date().getFullYear() } }} onFinish={submitCreate}>
        <Space wrap>
          <Button type="link" icon={<SearchOutlined />} onClick={() => form.setFieldsValue(example)}>使用感算一体示例</Button>
          {!member && <Button type="link" onClick={() => form.setFieldsValue(academicExample)}>使用学术综述示例</Button>}
        </Space>
        {!member && <Form.Item name="mode" label="调研模式"><Radio.Group optionType="button" options={[{ label: '实时网页调研', value: 'web' }, { label: '学术综述', value: 'academic', disabled: list.data?.capabilities?.academic_enabled === false }, { label: '学术＋实时', value: 'hybrid', disabled: list.data?.capabilities?.academic_enabled === false }]} /></Form.Item>}
        <Form.Item name="topic" label="主题" rules={[{ required: true, whitespace: true, message: '请输入调研主题' }]}><Input maxLength={200} showCount placeholder="例如：感算一体研究进展" /></Form.Item>
        <Form.Item name="instructions" label="提示词" rules={[{ required: true, whitespace: true, message: '请描述调研角度和希望得到的内容' }]}><Input.TextArea rows={5} maxLength={4000} showCount placeholder="希望从哪些角度调研？关注哪些作用和局限？" /></Form.Item>
        {(mode === 'academic' || mode === 'hybrid') ? <>
          <Alert type="info" showIcon title="学术综述 P0：人工题录 + Crossref 开放元数据" description="CNKI 自动检索需要图书馆/知网书面授权，当前尚未接入。可先上传图书馆导出的 RIS/BibTeX/CSV；报告会标注摘要级证据与覆盖缺口。" />
          <Form.Item name={['academic', 'keywords_zh']} label="中文关键词" extra="至少填写中文或英文关键词之一，或上传题录。"><Select mode="tags" tokenSeparators={[',', '，', '、']} placeholder="输入后按回车，例如：事件相机、3D重建" /></Form.Item>
          <Form.Item name={['academic', 'keywords_en']} label="英文关键词"><Select mode="tags" tokenSeparators={[',', ';']} placeholder="输入后按回车，例如：event camera、3D reconstruction" /></Form.Item>
          <Space wrap>
            <Form.Item name={['academic', 'year_from']} label="起始年份"><InputNumber min={1900} max={2100} placeholder="2018" /></Form.Item>
            <Form.Item name={['academic', 'year_to']} label="结束年份"><InputNumber min={1900} max={2100} placeholder="2026" /></Form.Item>
            <Form.Item name={['academic', 'max_documents']} label="最多文献"><InputNumber min={5} max={100} /></Form.Item>
          </Space>
          <Form.Item label="导入题录（RIS/BibTeX/CSV）" extra="从图书馆检索后导出题录上传；不会自动访问 CNKI。">
            <Space wrap>
              <Upload accept=".ris,.bib,.bibtex,.csv,.tsv,.txt" showUploadList={false} beforeUpload={importFile} disabled={importing}>
                <Button icon={<UploadOutlined />} loading={importing}>上传题录文件</Button>
              </Upload>
              {!!importedDocs.length && <Tag color="green">已解析 {importedDocs.length} 条</Tag>}
            </Space>
          </Form.Item>
          {!!importedDocs.length && <Collapse items={[{ key: 'import-preview', label: `查看 ${importedDocs.length} 条导入预览（开始调研时确认）`, children: <Table<AcademicDocumentInput> size="small" dataSource={importedDocs} rowKey={r => `${r.doi || r.title}-${r.year}`} pagination={{ pageSize: 5 }} columns={[{ title: '标题', dataIndex: 'title' }, { title: '作者', dataIndex: 'authors', render: v => (v || []).join('、') }, { title: '年份', dataIndex: 'year' }, { title: '摘要', key: 'abstract', render: (_, r) => r.abstract ? '有' : '未提供' }]} /> }]} />}
          {!!importErrors.length && <Alert type="warning" showIcon title="部分题录未导入" description={importErrors.slice(0, 3).join('；')} />}
        </> : <Form.Item name="source_types" label="资料类型" extra="近期 AI 资讯默认不选。它覆盖 AI 行业近七天精选，可能不包含你的学术主题。" rules={[{ required: true, type: 'array', min: 1, message: '至少选择一种资料类型' }]}><Checkbox.Group options={Object.entries(labels).filter(([value]) => value !== 'academic').map(([value, label]) => ({ value, label, disabled: value === 'ai_news' && list.data?.capabilities?.ai_news_enabled === false }))} /></Form.Item>}
        <Typography.Paragraph type="secondary">{personalWorkspace ? '报告生成后可查看引用来源与导出。' : '报告生成后先预览，再选择发送。'}行业报告可能仅能获取公开摘要，会在来源中标注。</Typography.Paragraph>
      </Form>
    </Modal>
    {selected && <TopicDetail key={`${base}:${selected}`} id={selected} base={base} member={member} personalWorkspace={personalWorkspace} onClose={() => setParams({})} />}
  </>
}

function TopicDetail({ id, base, member, personalWorkspace, onClose }: { id: string; base: string; member: boolean; personalWorkspace: boolean; onClose: () => void }) {
  const { message } = App.useApp()
  const client = useQueryClient()
  const [tab, setTab] = useState('report')
  const [sendOpen, setSendOpen] = useState(false)
  const [targetType, setTargetType] = useState('chat')
  const [targetIds, setTargetIds] = useState<string[]>([])
  const [discussionPage, setDiscussionPage] = useState(1)
  const [kind, setKind] = useState('comment')
  const [content, setContent] = useState('')
  const [parent, setParent] = useState<Discussion | null>(null)
  const [postForm] = Form.useForm()
  const refresh = () => client.invalidateQueries({ queryKey: ['topics', base] })
  const errorHandler = (error: Error) => message.error(error.message)
  const detail = useQuery({
    queryKey: ['topics', base, id], queryFn: () => api<Report>(`${base}/${id}`), retry: false,
    refetchInterval: query => {
      const row = query.state.data
      return row && (busy(row.status) || row.deliveries?.some(d => busy(d.status))) ? 3000 : false
    },
  })
  const discussions = useQuery({
    queryKey: ['topics', base, id, 'discussions', discussionPage],
    queryFn: () => api<Result<Discussion>>(`${base}/${id}/discussions?page=${discussionPage}`),
    enabled: detail.data?.status === 'completed',
    refetchInterval: tab === 'discussion' ? 5000 : false,
  })
  const targets = useQuery({ queryKey: ['topics', base, 'targets'], queryFn: () => api<{ chats: Target[]; users: Target[] }>(`${base}/targets`), enabled: sendOpen && !member })
  const retry = useMutation({ mutationFn: () => api(`${base}/${id}/retry`, { method: 'POST' }), onSuccess: refresh, onError: errorHandler })
  const send = useMutation({
    mutationFn: () => api(`${base}/${id}/send`, { method: 'POST', body: JSON.stringify(member ? { target_type: 'user' } : { target_type: targetType, target_ids: targetIds }) }),
    onSuccess: () => { setSendOpen(false); setTab('deliveries'); void refresh(); message.success('发送请求已处理，请查看逐目标发送记录') }, onError: errorHandler,
  })
  const post = useMutation({
    mutationFn: () => api(`${base}/${id}/discussions`, { method: 'POST', body: JSON.stringify({ kind, content: content.trim(), parent_id: parent?.id ?? null }) }),
    onSuccess: () => { setContent(''); setParent(null); setDiscussionPage(1); postForm.resetFields(); void refresh() }, onError: errorHandler,
  })
  const retryAnswer = useMutation({ mutationFn: (discussionId: string) => api(`${base}/${id}/discussions/${discussionId}/retry`, { method: 'POST' }), onSuccess: refresh, onError: errorHandler })
  const row = detail.data
  const [exporting, setExporting] = useState(false)
  const exportReport = async (format: 'pdf' | 'docx') => {
    if (exporting) return
    setExporting(true)
    try {
      const response = await fetch(resolveApiUrl(`${base}/${id}/export?format=${format}`), { credentials: 'include' })
      if (!response.ok) {
        const error = await response.json().catch(() => null)
        throw new Error(formatApiDetail(error?.detail, '报告导出失败，请稍后重试'))
      }
      const contentType = response.headers.get('Content-Type') ?? ''
      if (contentType.includes('text/html')) {
        throw new Error('导出接口未返回文档文件，请确认本地后端已就绪')
      }
      const blob = await response.blob()
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      const encoded = response.headers.get('Content-Disposition')?.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
      link.href = url
      link.download = encoded ? decodeURIComponent(encoded) : `主题报告.${format}`
      document.body.appendChild(link)
      link.click()
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 30000)
      message.success(format === 'pdf' ? 'PDF 已开始下载' : 'Word 文档已开始下载')
    } catch (error) {
      message.error(error instanceof Error ? error.message : '报告导出失败')
    } finally {
      setExporting(false)
    }
  }
  const sources = row?.sources ?? []
  const academic = row?.mode === 'academic'
  const options = (targetType === 'chat' ? targets.data?.chats : targets.data?.users) ?? []
  const reportView = row && <div className="topic-reading">
    {row.evidence_status === 'changed' && <Alert type="warning" showIcon message="来源已更正或撤回，旧报告与回答已隐藏。请重新调研后再分享或追问。" />}
    {!!row.sources?.length && <Typography.Paragraph>可引用 {sources.filter(s => s.citable !== false).length} 条 · 未引用 {sources.filter(s => s.citable === false).length} 条</Typography.Paragraph>}
    {academic && row.coverage && <Card size="small" title="学术覆盖">
      <Space wrap size={[4, 4]}>
        <Tag>共 {row.coverage.total ?? 0} 篇</Tag>
        <Tag>摘要 {row.coverage.with_abstract ?? 0}</Tag>
        <Tag>人工导入 {row.coverage.imported ?? 0}</Tag>
        <Tag>Crossref {row.coverage.open_metadata ?? 0}</Tag>
        {row.coverage.year_min && <Tag>{row.coverage.year_min}-{row.coverage.year_max}</Tag>}
        {!!row.academic_summary?.imported_count && <Tag color="blue">已用导入 {row.academic_summary.imported_count} 条</Tag>}
      </Space>
      {!!row.academic_summary?.keywords_zh?.length && <div style={{ marginTop: 8 }}>中文关键词：{row.academic_summary.keywords_zh.map(item => <Tag key={item}>{item}</Tag>)}</div>}
      {!!row.coverage.gaps?.length && <Alert style={{ marginTop: 8 }} type="warning" showIcon title="覆盖缺口" description={row.coverage.gaps.join('；')} />}
    </Card>}
    {row.report?.quality_review?.checked && <Alert type="info" showIcon message="已完成要求与证据的模型审阅" description={row.report.quality_review.scope} />}
    {row.report?.summary && <Card title="调研摘要"><Markdown>{row.report.summary}</Markdown></Card>}
    {row.report?.sections?.map((section, index) => <Card key={index} title={`${index + 1}. ${section.title}`}>
      <Markdown>{section.content}</Markdown>
      <SourceLinks ids={section.source_ids} sources={sources} />
    </Card>)}
    {sources.length > 0 && <Card title={`参考资料（${sources.length}）`}>
      {sources.map(source => {
        const safeUrl = safeHttpUrl(source.url)
        const safeOrig = safeHttpUrl(source.original_url)
        return <div key={source.id} className="topic-source">
        {safeUrl
          ? <Typography.Link href={safeUrl} target="_blank" rel="noopener noreferrer">[{source.id}] {source.title}</Typography.Link>
          : <Typography.Text>[{source.id}] {source.title}</Typography.Text>}
        {safeOrig && <Typography.Link href={safeOrig} target="_blank" rel="noopener noreferrer"> · 阅读原文</Typography.Link>}
        {!!source.authors?.length && <div>{source.authors.slice(0, 5).join('、')}{source.venue ? ` · ${source.venue}` : ''}{source.year ? ` · ${source.year}` : ''}{source.citation_count ? ` · 被引 ${source.citation_count}` : ''}</div>}
        {source.quality && <div><Tag color={source.citable ? 'green' : 'orange'}>{source.citable ? '通过相关性校验' : '未用于正文'}</Tag>{source.quality.score1 != null && <span>两次评分：{source.quality.score1} / {source.quality.score2} · </span>}{source.quality.reason}</div>}
        {source.event && source.event.related_source_ids.length > 1 && <Typography.Text type="secondary">同一事实包含 {source.event.related_source_ids.length} 条可见来源</Typography.Text>}
        {source.discovered_at && <div>AIHOT 收录于 {when(source.discovered_at)}</div>}
        <div><Tag>{labels[source.kind]}</Tag><Typography.Text type="secondary">{source.evidence} · {source.published_at || '日期未知'}</Typography.Text></div>
        <Space wrap>
          {source.provider && <Tag>{source.provider}</Tag>}
          {source.evidence_note && <Tag>{source.evidence_note}</Tag>}
          {source.support_role && <Tag>{({ core: '核心依据', background: '背景资料', case_study: '应用案例' })[source.support_role]}</Tag>}
          {source.provenance?.mirror && <Tag color="orange">百科镜像，需核对原始来源</Tag>}
          {source.citable === false && <Tag color="orange">发现记录，未用于引用</Tag>}
          {source.cache_status === 'stale' && <Tag color="orange">来源暂不可用，使用旧缓存</Tag>}
          {source.cache_status === 'hit' && <Tag>缓存资料</Tag>}
          {source.fetched_at && <Typography.Text type="secondary">获取于 {new Date(source.fetched_at).toLocaleString()}</Typography.Text>}
          {source.fetch_status && source.fetch_status !== 'extracted' && <Tag>{({ challenge: '页面要求访问验证', access_restricted: '正文访问受限，可能需要登录或付费', encrypted: 'PDF 已加密', no_text: '未提取到足够文字，PDF 可能为扫描件', encoding_error: '正文编码异常', rate_limited: '正文来源限流', unsupported: '不支持的文档格式' } as Record<string, string>)[source.fetch_status] || '未取得可用正文'}</Tag>}
        </Space>
      </div>
      })}
    </Card>}
    <Collapse items={[{ key: 'instructions', label: '调研要求与检索说明', children: <>
      <Typography.Paragraph className="topic-prose">{row.instructions}</Typography.Paragraph>
      <Typography.Paragraph>检索词：{row.queries?.join(' / ') || '尚未生成'}</Typography.Paragraph>
      {row.warnings?.map((warning, index) => <Alert key={index} type="warning" title={warning} showIcon />)}
      {!!row.search_diagnostics?.length && <Collapse items={[{ key: 'diagnostics', label: '来源诊断详情', children: row.search_diagnostics.map((item, i) => <div key={i}>{item.provider}：{item.reason || `${item.count ?? 0} 条，${item.cache === 'hit' ? '命中缓存' : item.cache === 'stale' ? '旧缓存' : '实时检索'}`}</div>) }]} />}
    </> }]} />
  </div>
  const discussionView = <div className="topic-reading">
    <Alert type="info" showIcon title="评论和 AI 问答对所有可查看本报告的人可见；分享报告后，已有讨论也会一并可见。" description="AI 追问基于当前报告及已检索资料，不进行新的联网搜索。回复某条问答可继续该对话。" />
    <Card>
      {parent && <Alert title={`正在回复 ${parent.author_name}：${parent.content.slice(0, 100)}`} closable onClose={() => setParent(null)} />}
      <Form form={postForm} onFinish={() => post.mutate()}>
        <Radio.Group value={kind} onChange={event => setKind(event.target.value)} options={[{ label: '发表评论', value: 'comment' }, { label: '问 AI', value: 'question' }]} optionType="button" />
        <Form.Item name="content" rules={[{ required: true, whitespace: true, message: '请输入评论或问题' }]} style={{ marginTop: 16 }}>
          <Input.TextArea aria-label="评论或追问内容" value={content} onChange={event => setContent(event.target.value)} rows={4} maxLength={2000} showCount placeholder={kind === 'question' ? '例如：材料方案在系统集成中有哪些主要瓶颈？' : '写下看法，或回复其他人的讨论…'} />
        </Form.Item>
        <Button type="primary" htmlType="submit" disabled={row?.status !== 'completed' || (kind === 'question' && row.evidence_status === 'changed')} loading={post.isPending}>{kind === 'question' ? '提交 AI 追问' : '发表评论'}</Button>
      </Form>
    </Card>
    {discussions.isError && <Alert type="error" title={discussions.error.message} />}
    {discussions.isPending ? <Spin /> : !discussions.data?.items.length ? <Empty description="暂无讨论，分享你的想法或向 AI 提问" /> : discussions.data.items.map(item => <Card key={item.id}>
      <Space wrap><Typography.Text strong>{item.author_name}</Typography.Text><Tag>{item.author_role === 'admin' ? '导师' : '学生'}</Tag><Typography.Text type="secondary">{when(item.created_at)}</Typography.Text>{item.kind === 'question' && <Tag color="purple">AI 追问</Tag>}</Space>
      {item.parent && <blockquote>{item.parent.author_name}：{item.parent.content}</blockquote>}
      <Typography.Paragraph className="topic-prose">{item.content}</Typography.Paragraph>
      {item.kind === 'question' && <div className="topic-ai-answer"><Space><Typography.Text strong>AI 回答</Typography.Text>{statusTag(item.status)}</Space>
        {item.answer.answer && <><Markdown>{item.answer.answer}</Markdown><SourceLinks ids={item.answer.source_ids ?? []} sources={sources} /></>}
        {busy(item.status) && <Typography.Paragraph type="secondary">正在根据报告证据组织回答…</Typography.Paragraph>}
        {item.error && <Alert type="error" title={item.error} />}
        {item.status === 'failed' && item.can_retry && <Button onClick={() => retryAnswer.mutate(item.id)} loading={retryAnswer.isPending}>重试 AI 回答</Button>}
      </div>}
      <Button type="link" onClick={() => { setParent(item); setKind(item.kind === 'question' ? 'question' : 'comment'); document.querySelector('.topic-detail .ant-drawer-body')?.scrollTo({ top: 0, behavior: 'smooth' }) }}>回复</Button>
    </Card>)}
    <Pagination current={discussionPage} pageSize={20} total={discussions.data?.total ?? 0} showSizeChanger={false} onChange={setDiscussionPage} />
  </div>
  const deliveriesView = <div className="topic-reading">
    <Typography.Paragraph type="secondary">每个目标分别记录结果，已成功的目标不会重复发送。失败时可重新选择该目标发送。{member && '这里只显示私发给你的记录。'}</Typography.Paragraph>
    {!row?.deliveries?.length ? <Empty description="暂无发送记录" /> : row.deliveries.map(delivery => <Card key={delivery.id}>
      <Space wrap><Typography.Text strong>{delivery.target_name}</Typography.Text><Tag>{delivery.target_type === 'chat' ? '群发' : '私发'}</Tag>{statusTag(delivery.status)}</Space>
      <Typography.Paragraph type="secondary">{when(delivery.updated_at)}</Typography.Paragraph>
      {delivery.error && <Alert type="error" title={delivery.error} />}
      {delivery.status === 'failed' && <Button onClick={() => { setTargetType(delivery.target_type); setTargetIds([delivery.target_id]); setSendOpen(true) }}>重试发送</Button>}
    </Card>)}
  </div>
  const kbView = row && <TopicKnowledgePanel reportId={id} base={base} reportStatus={row.status} expected={row.knowledge_expected} />
  return <Drawer open onClose={onClose} title={row?.topic ?? '专题报告'} size="large" rootClassName="topic-detail-root" className="topic-detail" extra={<Space wrap><RefreshButton onClick={() => { void refresh() }} loading={detail.isFetching} /><Dropdown disabled={row?.status !== 'completed' || row?.evidence_status === 'changed' || exporting} trigger={['click']} menu={{ items: [{ key: 'pdf', label: 'PDF · 阅读和打印' }, { key: 'docx', label: 'Word · 可编辑文档' }], onClick: ({ key }) => { void exportReport(key as 'pdf' | 'docx') } }}><Button aria-label="导出报告" icon={<DownloadOutlined />} loading={exporting} disabled={row?.status !== 'completed' || row?.evidence_status === 'changed'}>导出报告</Button></Dropdown>{!personalWorkspace && <Button type="primary" icon={<SendOutlined />} disabled={row?.status !== 'completed'} onClick={() => { setTargetIds([]); setSendOpen(true) }}>{member ? '私发给自己' : '发送报告'}</Button>}</Space>}>
    {detail.isPending && <Spin />}
    {detail.isError && <Alert type="error" showIcon title={detail.error.message} />}
    {row && <>
      <Space wrap className="topic-meta">{statusTag(row.status)}<Typography.Text>{row.owner_name} · {when(row.created_at)}</Typography.Text>{row.source_types.map(type => <Tag key={type}>{labels[type]}</Tag>)}{!member && !!row.paid_usage?.length && <UsageTags usage={row.paid_usage} suffix="消耗" />}</Space>
      {busy(row.status) && <Alert type="info" showIcon title={row.stage} description="任务在后台运行，可以关闭页面，稍后从历史记录继续查看。" />}
      {row.error && <Alert type="error" showIcon title={row.error} action={row.can_retry ? <Button onClick={() => retry.mutate()} loading={retry.isPending}>重试调研</Button> : undefined} />}
      {!!row.warnings?.length && <Alert type="warning" showIcon title="部分资料存在覆盖或获取限制，请查看「调研要求与检索说明」。" />}
      <Tabs activeKey={tab} onChange={setTab} items={[{ key: 'report', label: '报告', children: reportView }, { key: 'kb', label: '主题知识库 · 资料与问答', children: kbView }, { key: 'discussion', label: '讨论与 AI 追问', disabled: row.status !== 'completed', children: discussionView }, { key: 'deliveries', label: '发送记录', children: deliveriesView }].filter(item => !personalWorkspace || !['kb', 'deliveries'].includes(item.key))} />
    </>}
    <Modal title={member ? '私发给自己' : '发送专题报告'} open={sendOpen} onCancel={() => setSendOpen(false)} onOk={() => send.mutate()} okText={member ? '确认私发给自己' : `确认发送（${targetIds.length}）`} confirmLoading={send.isPending} okButtonProps={{ disabled: !member && (!targetIds.length || targets.isError) }}>
      {member ? <Typography.Paragraph>将「{row?.topic}」发送到你自己的飞书私聊。</Typography.Paragraph> : <Space orientation="vertical" style={{ width: '100%' }}>
        <Radio.Group value={targetType} onChange={event => { setTargetType(event.target.value); setTargetIds([]) }} options={[{ label: '发送到群', value: 'chat' }, { label: '私发成员', value: 'user' }]} />
        {targets.isError && <Alert type="error" title={targets.error.message} />}
        <Select aria-label="选择接收对象" mode="multiple" placeholder={targetType === 'chat' ? '选择一个或多个飞书群' : '选择一个或多个成员'} style={{ width: '100%' }} value={targetIds} onChange={setTargetIds} loading={targets.isPending} options={options.map(option => ({ value: option.id, label: option.name }))} optionFilterProp="label" maxCount={50} />
        <Typography.Paragraph>接收对象：{targetIds.map(targetId => options.find(option => option.id === targetId)?.name ?? targetId).join('、') || '尚未选择'}</Typography.Paragraph>
        <Typography.Text type="secondary">接收者可查看完整报告及全部讨论。</Typography.Text>
      </Space>}
    </Modal>
  </Drawer>
}
