import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Card, Drawer, Empty, Input, Select, Space, Spin, Table, Tag, Typography, Upload } from 'antd'
import { api } from '../api'
import { resolveApiUrl } from '../desktopBridge'
import Markdown from './Markdown'
import { safeHttpUrl } from './safeUrl'

interface Resource { id: string; source_id: number; title: string; kind: string; status: string; url: string; final_url?: string; file_format?: string; has_file: boolean; error?: string; content?: string; pages?: number; metadata?: { doi?: string; authors?: string[] | string; year?: number | string; venue?: string } }
interface Citation { resource_id: string; source_id: number; title: string; locator: string; excerpt?: string }
interface Answer { id: string; question?: string; answer: string; insufficient_evidence: boolean; citations: Citation[]; version?: number }
interface Payload { enabled: boolean; can_manage: boolean; knowledge_base: { version_id: string; version: number; status: string; error?: string } | null; resources: Resource[]; versions: { id: string; version: number; status: string }[]; answers?: Answer[] }
const types: Record<string, string> = { paper: '论文', blog: '博客', article: '文章', news: '新闻', report: '报告', other: '其他' }
const statuses: Record<string, string> = { pending: '待获取', queued: '排队获取', fetching: '获取中', pdf: '已保存 PDF', html: '已保存正文', abstract: '仅摘要/页面文字', snippet: '仅搜索摘要', metadata: '仅题录', failed: '获取失败', restricted: '访问受限', cancelled: '旧任务已停止' }
const busy = (status?: string) => status === 'queued' || status === 'building'

export default function TopicKnowledgePanel({ reportId, base, reportStatus, expected = false }: { reportId: string; base: string; reportStatus: string; expected?: boolean }) {
  const [versionId, setVersionId] = useState<string>()
  const [kind, setKind] = useState<string>()
  const [q, setQ] = useState('')
  const [question, setQuestion] = useState('')
  const [scopeId, setScopeId] = useState<string>()
  const [selected, setSelected] = useState<string>()
  const [page, setPage] = useState<number>()
  const [latestAnswer, setLatestAnswer] = useState<Answer>()
  const client = useQueryClient()
  const { message } = App.useApp()
  const path = `${base}/${reportId}/knowledge-base`
  const query = useQuery({
    queryKey: ['topic-kb', base, reportId, versionId],
    queryFn: () => api<Payload>(path + (versionId ? `?version_id=${versionId}` : '')),
    refetchInterval: state => busy(state.state.data?.knowledge_base?.status) || (!state.state.data?.knowledge_base && (reportStatus === 'running' || (expected && state.state.data?.enabled))) ? 4000 : false,
  })
  const resource = useQuery({
    queryKey: ['topic-resource', base, reportId, selected],
    queryFn: () => api<Resource>(`${path}/resources/${selected}`), enabled: !!selected,
  })
  const rebuild = useMutation({
    mutationFn: () => api(`${path}/rebuild`, { method: 'POST' }),
    onSuccess: () => { setVersionId(undefined); setSelected(undefined); setLatestAnswer(undefined); client.invalidateQueries({ queryKey: ['topic-kb'] }); message.success('已开始建立新版本，将复用已有资料') },
    onError: (e: Error) => message.error(e.message),
  })
  const ask = useMutation({
    mutationFn: (text: string) => api<Answer>(`${path}/ask?version_id=${query.data?.knowledge_base?.version_id}`, { method: 'POST', body: JSON.stringify({ question: text, resource_id: scopeId }) }),
    onSuccess: (answer, text) => { setLatestAnswer({ ...answer, question: text }); client.invalidateQueries({ queryKey: ['topic-kb'] }) },
    onError: (e: Error) => message.error(e.message),
  })
  const upload = useMutation({
    mutationFn: (file: File) => api(`${path}/resources/${selected}/file`, { method: 'POST', headers: { 'Content-Type': 'application/pdf' }, body: file }),
    onSuccess: () => { setSelected(undefined); setVersionId(undefined); setLatestAnswer(undefined); client.invalidateQueries({ queryKey: ['topic-kb'] }); message.success('PDF 已保存到新版本') },
    onError: (e: Error) => message.error(e.message),
  })
  const openResource = (id: string, locator?: string) => { setSelected(id); setPage(Number(locator?.match(/PDF 第 (\d+) 页/)?.[1]) || undefined) }
  if (query.isPending) return <Spin />
  if (query.isError) return <Alert type="error" showIcon title={query.error.message} />
  const data = query.data
  if (!data) return null
  const current = data.knowledge_base
  const resources = data.resources.filter(r => (!kind || r.kind === kind) && (!q || r.title.toLowerCase().includes(q.toLowerCase())))
  const answers = [...(latestAnswer && !data.answers?.some(a => a.id === latestAnswer.id) ? [latestAnswer] : []), ...(data.answers ?? [])]
  return <Space direction="vertical" size="middle" style={{ width: '100%' }}>
    <Space wrap>
      <Typography.Text strong>本次主题知识库</Typography.Text>
      {current && <Tag>{busy(current.status) ? '资料整理中' : current.status === 'partial' ? '部分资料可用' : current.status === 'empty' ? '证据待补充' : '资料已就绪'}</Tag>}
      {!!data.versions.length && <Select style={{ width: 160 }} value={current?.version_id} options={data.versions.map(v => ({ value: v.id, label: `版本 v${v.version}` }))} onChange={id => { setVersionId(id); setSelected(undefined); setScopeId(undefined); setLatestAnswer(undefined) }} />}
      {data.can_manage && data.enabled && <Button loading={rebuild.isPending} disabled={reportStatus !== 'completed' || busy(current?.status)} onClick={() => rebuild.mutate()}>{current ? '更新知识库' : '从本次报告建立知识库'}</Button>}
    </Space>
    {!data.enabled && <Alert type="info" title="主题知识库尚未开启，已有报告仍可正常查看。" />}
    {!current && <Empty description={reportStatus === 'completed' ? '本次报告尚未建立知识库' : '报告完成后将整理本次资料'} />}
    {current && <>
      {current.error && <Alert type="warning" title={current.error} />}
      <Typography.Paragraph type="secondary">论文、博客和文章按本次搜索归档。下载按钮只提供实际保存的内容；仅有摘要或访问受限的资料会明确标记。</Typography.Paragraph>
      <Space wrap><Input.Search allowClear placeholder="搜索库内资料标题" onSearch={setQ} style={{ width: 280 }} /><Select allowClear placeholder="全部资料类型" value={kind} onChange={setKind} style={{ width: 160 }} options={Object.entries(types).map(([value, label]) => ({ value, label }))} /></Space>
      <Table<Resource> rowKey="id" size="small" dataSource={resources} pagination={{ pageSize: 10, hideOnSinglePage: true }} scroll={{ x: 740 }} columns={[
        { title: '类型', dataIndex: 'kind', width: 80, render: value => types[value] ?? value },
        { title: '资料', dataIndex: 'title', render: (value, row) => <Button type="link" style={{ whiteSpace: 'normal', height: 'auto', textAlign: 'left' }} onClick={() => openResource(row.id)}>{value}</Button> },
        { title: '内容状态', dataIndex: 'status', width: 150, render: value => <Tag color={value === 'pdf' || value === 'html' ? 'green' : value === 'failed' ? 'red' : 'default'}>{statuses[value] ?? value}</Tag> },
        { title: '操作', key: 'actions', width: 200, render: (_, row) => { const external = safeHttpUrl(row.url); return <Space wrap><Button size="small" onClick={() => openResource(row.id)}>打开</Button>{row.has_file && <a href={resolveApiUrl(`${path}/resources/${row.id}/file`)}>{row.file_format === 'pdf' ? '下载 PDF' : '下载已存内容'}</a>}{external && <a href={external} target="_blank" rel="noopener noreferrer">原站</a>}</Space> } },
      ]} />
      <Card size="small" title="基于本库资料提问">
        <Select allowClear aria-label="提问范围" placeholder="整个知识库" value={scopeId} onChange={setScopeId} style={{ width: '100%', marginBottom: 10 }} options={data.resources.map(r => ({ value: r.id, label: r.title }))} />
        <Input.TextArea rows={3} maxLength={500} value={question} onChange={e => setQuestion(e.target.value)} placeholder="例如：这些研究中，影响稳定性的主要因素有哪些？" />
        <Button style={{ marginTop: 10 }} type="primary" loading={ask.isPending} disabled={!question.trim() || !data.enabled || !['ready', 'partial'].includes(current.status)} onClick={() => ask.mutate(question.trim())}>提问</Button>
        <Typography.Paragraph type="secondary" style={{ marginTop: 10 }}>回答仅使用当前版本中可用的资料。没有依据时会明确提示，不自动联网补充。</Typography.Paragraph>
        {answers.map(answer => <Card key={answer.id} size="small" style={{ marginTop: 12 }} title={answer.question || '回答'}>
          {answer.insufficient_evidence && <Tag color="orange">库内证据不足</Tag>}<Markdown>{answer.answer}</Markdown>
          <Space direction="vertical">{answer.citations.map((c, i) => <Button key={`${c.resource_id}-${i}`} type="link" style={{ height: 'auto', whiteSpace: 'normal' }} onClick={() => openResource(c.resource_id, c.locator)}>[{i + 1}] {c.title} · {c.locator}</Button>)}</Space>
        </Card>)}
      </Card>
    </>}
    <Drawer width="min(100vw, 1000px)" title={resource.data?.title || '知识库资料'} open={!!selected} onClose={() => setSelected(undefined)}>
      {resource.isPending && <Spin />}{resource.isError && <Alert type="error" title={resource.error.message} />}
      {resource.data && <>
        <Space wrap><Tag>{statuses[resource.data.status] ?? resource.data.status}</Tag>{safeHttpUrl(resource.data.url) && <a href={safeHttpUrl(resource.data.url)} target="_blank" rel="noopener noreferrer">访问原站</a>}{resource.data.has_file && <a href={resolveApiUrl(`${path}/resources/${resource.data.id}/file`)}>下载{resource.data.file_format === 'pdf' ? ' PDF' : '已存正文/摘要'}</a>}</Space>
        <Button style={{ marginTop: 10 }} onClick={() => { setScopeId(resource.data?.id); setSelected(undefined) }}>针对这篇资料提问</Button>
        <Typography.Paragraph type="secondary" style={{ marginTop: 10 }}>{[Array.isArray(resource.data.metadata?.authors) ? resource.data.metadata.authors.join('、') : resource.data.metadata?.authors, resource.data.metadata?.year, resource.data.metadata?.venue, resource.data.metadata?.doi && `DOI：${resource.data.metadata.doi}`].filter(Boolean).join(' · ')}</Typography.Paragraph>
        {resource.data.error && <Alert style={{ margin: '12px 0' }} type="warning" title={resource.data.error} />}
        {data.can_manage && data.enabled && !busy(current?.status) && <div style={{ margin: '12px 0' }}><Upload showUploadList={false} accept="application/pdf,.pdf" beforeUpload={file => { upload.mutate(file); return false }}><Button loading={upload.isPending}>补传此资料的 PDF</Button></Upload><Typography.Text type="secondary"> 请核对文件与此资料一致，并在有权使用的范围内上传。</Typography.Text></div>}
        {resource.data.file_format === 'pdf' && resource.data.has_file ? <iframe title="论文预览" src={resolveApiUrl(`${path}/resources/${resource.data.id}/file?inline=true${page ? `#page=${page}` : ''}`)} style={{ width: '100%', height: '75vh', border: '1px solid #ddd', marginTop: 12 }} /> : <div style={{ marginTop: 16 }}><Markdown>{resource.data.content || '尚未取得可阅读正文，可访问原站或补传 PDF。'}</Markdown></div>}
      </>}
    </Drawer>
  </Space>
}
