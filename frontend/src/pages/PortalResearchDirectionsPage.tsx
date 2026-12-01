import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useBlocker } from 'react-router-dom'
import {
  Alert, App, Button, Card, Collapse, Descriptions, Drawer, Empty, Form, Input,
  Modal, Select, Space, Spin, Tag, Typography, Upload,
} from 'antd'
import { HistoryOutlined, PlusOutlined, SaveOutlined, ThunderboltOutlined } from '@ant-design/icons'
import { api, ApiError } from '../api'
import { PageTitle } from '../components/Common'
import { guardedProfileNavigation } from '../components/profileNavigation'
import './researchDirections.css'
import type {
  AcademicProfile, DirectionDetail, DirectionHistory, DirectionLimits, DirectionListResponse,
  DirectionPaper, DirectionStructured,
} from '../types'

const stateLabel: Record<string, string> = {
  draft: '草稿', generating: '正在整理', ready: '待确认', failed: '整理失败',
  confirmed: '已生效', confirmed_with_draft: '有未发布修改', archived: '已归档',
}
const parseLabel: Record<string, string> = {
  pending: '正在解析', resolved: '已识别', ambiguous: '请选择论文', failed: '解析失败', user_only: '本人提供',
}
const materialLabel: Record<string, string> = {
  title_only: '仅标题', metadata: '论文信息', abstract: '有摘要', fulltext_excerpt: '正文节选', user_abstract: '本人补充',
}
const basisLabel: Record<string, string> = {
  user_description: '本人描述', user_edit: '本人修改', paper_metadata: '论文信息',
  paper_abstract: '论文摘要', fulltext_excerpt: '正文节选', insufficient: '资料不足',
}
const fieldLabel: Record<string, string> = {
  normalized_name: '规范名称', normalized_name_en: '英文名称', overview: '方向概述',
  core_questions: '研究问题', methods: '方法', tasks: '任务', research_objects: '研究对象',
  keywords_zh: '中文关键词', keywords_en: '英文关键词', boundaries: '研究边界',
  matching_summary: '匹配摘要', excluded_topics: '排除主题', relation_type: '主要 / 关注',
}
const dateText = (date?: string | null) => date ? new Date(date).toLocaleString('zh-CN') : '尚未确认'
const textValue = (value: unknown): string => Array.isArray(value) ? value.join('、') : String(value ?? '')
function emptyStructured(): DirectionStructured {
  return {
    normalized_name: '', normalized_name_en: '', overview: '', core_questions: [], methods: [],
    tasks: [], research_objects: [], keywords_zh: [], keywords_en: [], boundaries: '',
    representative_papers: [], matching_summary: '', pending_items: [], conflicts: [], field_basis: {},
  }
}
interface Values {
  name: string
  description: string
  relation_type: 'primary' | 'focus'
  excluded_topics: string[]
  structured: DirectionStructured
}
function valuesOf(detail: DirectionDetail): Values {
  return JSON.parse(JSON.stringify({
    name: detail.draft.name, description: detail.draft.description,
    relation_type: detail.draft.relation_type, excluded_topics: detail.draft.excluded_topics,
    structured: { ...emptyStructured(), ...detail.draft.structured },
  })) as Values
}
function Tags({ items }: { items: string[] }) {
  return <Space wrap size={[4, 4]}>{items.map((item) => <Tag key={item}>{item}</Tag>)}</Space>
}
function errorText(error: unknown) {
  return error instanceof Error ? error.message : ''
}
function safeUrl(url: string | null | undefined) {
  return url && /^https?:\/\//i.test(url) ? url : undefined
}

function PaperCard({ paper, actions }: { paper: DirectionPaper; actions?: React.ReactNode }) {
  return (
    <article className="rd-paper">
      <div className="rd-paper-title">{paper.title || paper.raw_input}</div>
      <Typography.Text type="secondary">
        {[paper.authors.join(', '), paper.year].filter(Boolean).join(' · ') || '作者、年份暂缺'}
      </Typography.Text>
      <Space wrap size={[4, 4]} className="rd-paper-tags">
        <Tag color={paper.parse_status === 'failed' ? 'error' : paper.parse_status === 'ambiguous' ? 'warning' : undefined}>
          {parseLabel[paper.parse_status] ?? '待核对'}
        </Tag>
        <Tag>{materialLabel[paper.material_level] ?? '资料有限'}</Tag>
        {paper.verified && <Tag color="success">已核对</Tag>}
        {paper.duplicate_of && <Tag color="warning">与另一条重复，只计一篇</Tag>}
      </Space>
      {paper.parse_error && <Typography.Paragraph type="danger" className="rd-inline-note">{paper.parse_error}</Typography.Paragraph>}
      <Collapse ghost size="small" items={[{
        key: 'material', label: '查看标识符与材料',
        children: <Space direction="vertical" className="rd-full" size={6}>
          {paper.doi && <Typography.Text copyable>DOI：{paper.doi}</Typography.Text>}
          {paper.arxiv && <Typography.Text copyable>arXiv：{paper.arxiv}</Typography.Text>}
          {safeUrl(paper.url) && <Typography.Link href={safeUrl(paper.url)} target="_blank" rel="noreferrer">查看论文来源</Typography.Link>}
          <Typography.Text type="secondary">
            {paper.source === 'user_edit' || paper.source === 'manual' ? '本人提供，未经外部核验' : '材料来源：' + (paper.source || '暂缺')}
          </Typography.Text>
          <Typography.Paragraph style={{ whiteSpace: 'pre-wrap', marginBottom: 0 }}>
            {paper.abstract || '尚未取得摘要。可按标题核对，也可补充你对论文的理解；系统不会将补充内容标为出版原文。'}
          </Typography.Paragraph>
        </Space>,
      }]} />
      {actions && <div className="rd-paper-actions">{actions}</div>}
    </article>
  )
}

function ReadDescription({ structured, papers = [], excluded = [] }: {
  structured: DirectionStructured; papers?: DirectionPaper[]; excluded?: string[]
}) {
  return <Space direction="vertical" size={16} className="rd-full">
    <Descriptions column={1} size="small" items={
      Object.entries(fieldLabel).filter(([key]) => key !== 'relation_type' && key !== 'excluded_topics')
        .filter(([key]) => textValue(structured[key as keyof DirectionStructured]))
        .map(([key, label]) => ({
          key, label, children: <div className="rd-break">
            {textValue(structured[key as keyof DirectionStructured])}
            {structured.field_basis[key] && <div>
              <Typography.Text type="secondary" className="rd-caption">
                {basisLabel[structured.field_basis[key].source] ?? '本人核对'}{structured.field_basis[key].note ? ' · ' + structured.field_basis[key].note : ''}
              </Typography.Text>
            </div>}
          </div>,
        }))
    } />
    {excluded.length > 0 && <div><Typography.Text strong>本方向不推荐</Typography.Text><div><Tags items={excluded} /></div></div>}
    {structured.pending_items.length > 0 && <Alert type="info" showIcon title="资料仍有不足" description={<Tags items={structured.pending_items} />} />}
    {papers.length > 0 && <div><Typography.Title level={5}>代表论文</Typography.Title>{papers.map(paper => <PaperCard paper={paper} key={paper.id} />)}</div>}
  </Space>
}

export function ProfileSummary() {
  const query = useQuery({ queryKey: ['academic-profile'], queryFn: () => api<AcademicProfile>('/api/member/academic-profile') })
  if (query.isPending) return <Spin />
  if (query.isError) return <Alert type="error" showIcon title="加载生效画像失败" description={errorText(query.error)} />
  if (!query.data.enabled) return <Empty description="研究方向尚未开放，原有偏好仍可使用" />
  return <Space direction="vertical" className="rd-full" size={16}>
    <Typography.Paragraph type="secondary">这里仅展示你已确认的内容，正在编辑的草稿不会混入。</Typography.Paragraph>
    {!query.data.has_confirmed_directions ? <Empty description="还没有已确认的研究方向" /> : query.data.directions.map(item => (
      <Card key={item.direction_id} size="small" title={<Space wrap>
        <span>{item.structured.normalized_name}</span><Tag>{item.relation_type === 'primary' ? '主要方向' : '关注方向'}</Tag><Tag>v{item.version_no}</Tag>
      </Space>}>
        <Typography.Paragraph type="secondary">{dateText(item.confirmed_at)}确认</Typography.Paragraph>
        <ReadDescription structured={item.structured} papers={item.papers} excluded={item.excluded_topics} />
      </Card>
    ))}
  </Space>
}

function DirectionEditor({ detail, limits, lastActive, previousPrimary, fallback, recommendationsEnabled }: {
  detail: DirectionDetail; limits: DirectionLimits; lastActive: boolean; previousPrimary?: string; fallback: string; recommendationsEnabled: boolean
}) {
  const { message, modal } = App.useApp()
  const client = useQueryClient()
  const [form] = Form.useForm<Values>()
  const [paperForm] = Form.useForm<{ input_kind: string; value: string; title?: string; abstract?: string }>()
  const [editPaperForm] = Form.useForm<{ input_kind: string; value: string; title?: string; abstract?: string }>()
  const [dirty, setDirty] = useState(false)
  const blocker = useBlocker(({ currentLocation, nextLocation }) => dirty && currentLocation.pathname !== nextLocation.pathname && !nextLocation.pathname.endsWith('/login'))
  const dirtyRef = useRef(false)
  const baseline = useRef(detail)
  const [remote, setRemote] = useState(false)
  const [busy, setBusy] = useState(false)
  const [paperOpen, setPaperOpen] = useState(false)
  const [editingPaper, setEditingPaper] = useState<DirectionPaper | null>(null)
  const [uploadFile, setUploadFile] = useState<File | null>(null)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [activeOpen, setActiveOpen] = useState(false)
  const persistRef = useRef<(review?: boolean) => Promise<DirectionDetail>>(async () => detail)
  const watched = Form.useWatch((values: Values) => values, form) as Values | undefined
  const initial = valuesOf(detail)
  const current: Values = {
    name: watched?.name ?? initial.name, description: watched?.description ?? initial.description,
    relation_type: watched?.relation_type ?? initial.relation_type,
    excluded_topics: watched?.excluded_topics ?? initial.excluded_topics,
    structured: { ...initial.structured, ...watched?.structured },
  }
  const structured = { ...emptyStructured(), ...current.structured }
  const hasStructured = detail.draft.structured_source === 'ai' || detail.draft.structured_source === 'manual'
  const papers = detail.draft.papers ?? []
  const activeTask = detail.tasks.find(task => task.status === 'queued' || task.status === 'running')
  const archived = detail.archived
  const apply = (data: DirectionDetail) => {
    baseline.current = data
    dirtyRef.current = false
    setDirty(false)
    setRemote(false)
    form.setFieldsValue(valuesOf(data))
  }
  useEffect(() => {
    if (!dirtyRef.current) {
      baseline.current = detail
      form.setFieldsValue(valuesOf(detail))
    } else if (JSON.stringify(valuesOf(detail)) !== JSON.stringify(valuesOf(baseline.current))) {
      setRemote(true)
    } else {
      baseline.current = detail
    }
  }, [detail, form])
  const invalidate = () => {
    void client.invalidateQueries({ queryKey: ['research-directions'] })
    void client.invalidateQueries({ queryKey: ['academic-profile'] })
    void client.invalidateQueries({ queryKey: ['portal-overview'] })
  }
  const store = (data: DirectionDetail) => {
    apply(data)
    client.setQueryData(['research-direction', detail.id], data)
    invalidate()
  }
  const refresh = async () => {
    const data = await api<DirectionDetail>('/api/member/research-directions/' + detail.id)
    store(data)
    return data
  }
  const persist = async (review = false) => {
    await form.validateFields(['name'])
    const values = form.getFieldsValue(true) as Values
    const base = baseline.current
    const known = new Set(papers.map(paper => paper.id))
    const next = { ...emptyStructured(), ...values.structured }
    next.representative_papers = next.representative_papers.filter(paper => known.has(paper.ref_id))
    const changedStructure = JSON.stringify(next) !== JSON.stringify(valuesOf(base).structured)
    const data = await api<DirectionDetail>('/api/member/research-directions/' + detail.id, {
      method: 'PATCH',
      body: JSON.stringify({
        expected_revision: base.draft.revision, name: values.name, description: values.description,
        relation_type: values.relation_type, excluded_topics: values.excluded_topics ?? [],
        ...(changedStructure || base.draft.structured_source || review ? { structured: next } : {}),
        acknowledge_conflicts: review,
      }),
    }).catch((error: unknown) => {
      if (error instanceof ApiError && error.status === 409) {
        void client.invalidateQueries({ queryKey: ['research-direction', detail.id] })
      }
      throw error
    })
    store(data)
    return data
  }
  useEffect(() => { persistRef.current = persist })
  useEffect(() => {
    let promptOpen = false
    const beforeUnload = (event: BeforeUnloadEvent) => { if (dirtyRef.current) { event.preventDefault(); event.returnValue = '' } }
    const beforeLeave = (event: Event) => {
      if (!dirtyRef.current) return
      event.preventDefault()
      if (promptOpen) return
      promptOpen = true
      const proceed = (event as CustomEvent<{ proceed: () => void }>).detail.proceed
      const dialog = modal.confirm({
        title: '有未保存的修改',
        content: '可以先保存再离开，也可以放弃这次修改。',
        okText: '保存并继续', cancelText: '继续编辑',
        onOk: async () => {
          try { await persistRef.current(); promptOpen = false; dialog.destroy(); proceed() }
          catch (error) { message.error(errorText(error) || '请检查输入后再保存'); throw error }
        },
        onCancel: () => { promptOpen = false },
        footer: (_, { OkBtn, CancelBtn }) => <Space wrap>
          <Button danger onClick={() => { dirtyRef.current = false; setDirty(false); form.setFieldsValue(valuesOf(baseline.current)); setRemote(false); promptOpen = false; dialog.destroy(); proceed() }}>放弃修改</Button>
          <CancelBtn /><OkBtn />
        </Space>,
      })
    }
    window.addEventListener('beforeunload', beforeUnload)
    window.addEventListener('portal-before-leave', beforeLeave)
    return () => { window.removeEventListener('beforeunload', beforeUnload); window.removeEventListener('portal-before-leave', beforeLeave) }
  }, [modal, form, message])
  useEffect(() => {
    if (blocker.state !== 'blocked') return
    const dialog = modal.confirm({
      title: '有未保存的修改', content: '先保存再离开，或放弃这次修改。',
      okText: '保存并继续', cancelText: '继续编辑',
      onOk: async () => {
        try { await persistRef.current(); dialog.destroy(); blocker.proceed() }
        catch (error) { message.error(errorText(error) || '请检查输入后再保存'); throw error }
      },
      onCancel: () => blocker.reset(),
      footer: (_, { OkBtn, CancelBtn }) => <Space wrap>
        <Button danger onClick={() => { dirtyRef.current = false; setDirty(false); blocker.proceed(); dialog.destroy() }}>放弃修改</Button>
        <CancelBtn /><OkBtn />
      </Space>,
    })
    return () => dialog.destroy()
  }, [blocker, modal, message])
  async function perform(action: () => Promise<unknown>) {
    setBusy(true)
    try { await action() } catch (error) { const text = errorText(error); if (text) message.error(text) } finally { setBusy(false) }
  }
  const generate = () => {
    const start = () => perform(async () => {
      const saved = await persist()
      await api('/api/member/research-directions/' + detail.id + '/generate', {
        method: 'POST', body: JSON.stringify({ expected_revision: saved.draft.revision }),
      })
      await refresh()
      message.success('填写内容已保存，正在整理；完成后可修改说明，再点击“确认方向”')
    })
    if (hasStructured) {
      modal.confirm({ title: '重新整理这份说明？', content: '将替换尚未发布的说明。你已经确认的版本继续生效。', okText: '重新整理', cancelText: '保留当前说明', onOk: start })
    } else void start()
  }
  const confirm = () => perform(async () => {
    const needsReview = hasStructured && (detail.draft.stale || structured.conflicts.length > 0 || dirtyRef.current || detail.draft.structured_source === 'manual')
    const saved = await persist(needsReview)
    const result = await api<{ direction: DirectionDetail }>('/api/member/research-directions/' + detail.id + '/confirm', {
      method: 'POST', body: JSON.stringify({ expected_revision: saved.draft.revision, acknowledge_conflicts: true }),
    })
    store(result.direction)
    message.success(recommendationsEnabled ? '方向已确认，后续推荐将使用这份内容' : '方向已确认并保存')
  })
  const paperAction = (action: (saved: DirectionDetail) => Promise<unknown>) => perform(async () => {
    const saved = await persist()
    await action(saved)
    await refresh()
  })
  const addPaper = () => perform(async () => {
    const input = await paperForm.validateFields()
    const saved = await persist()
    if (input.input_kind === 'pdf_upload') {
      if (!uploadFile) throw new Error('请选择 PDF 文件')
      await api('/api/member/research-directions/' + detail.id + '/papers/upload?expected_revision=' + saved.draft.revision, {
        method: 'POST', headers: { 'Content-Type': 'application/pdf', 'X-Filename': encodeURIComponent(uploadFile.name), 'X-Filename-Encoding': 'utf-8' },
        body: uploadFile,
      })
    } else {
      await api('/api/member/research-directions/' + detail.id + '/papers', {
        method: 'POST', body: JSON.stringify({ expected_revision: saved.draft.revision, input_kind: input.input_kind, value: input.value }),
      })
    }
    setPaperOpen(false); paperForm.resetFields(); setUploadFile(null)
    await refresh()
    message.success('材料已保存，解析完成后请核对论文')
  })
  const history = useQuery({
    queryKey: ['research-direction-history', detail.id], enabled: historyOpen,
    queryFn: () => api<DirectionHistory>('/api/member/research-directions/' + detail.id + '/history'),
    staleTime: 0,
  })
  const fieldBasis = (field: string) => {
    const basis = detail.draft.structured?.field_basis?.[field]
    return basis ? <Typography.Text type="secondary" className="rd-caption">{basisLabel[basis.source] ?? '待核对'}</Typography.Text> : undefined
  }
  const count = detail.draft.verified_paper_count
  const max = limits.confirm_max_papers ?? 3
  const generateReason = current.description.trim().length < (limits.description_min ?? 20) ? '请补充研究描述，至少 ' + (limits.description_min ?? 20) + ' 个字' : ''
  const confirmReason = !current.name.trim() ? '请填写方向名称' : generateReason || (activeTask ? '说明仍在整理，请等待完成' : papers.some(paper => !paper.verified || paper.duplicate_of) ? '请核对或移除已添加的论文' : count > max ? '代表论文最多保留 ' + max + ' 篇' : hasStructured && (!structured.normalized_name.trim() || !structured.matching_summary.trim()) ? '请补全说明中的规范名称和匹配摘要' : '')
  const openPaper = () => { paperForm.resetFields(); setUploadFile(null); setPaperOpen(true) }
  const tagSelect = (field: keyof DirectionStructured, label: string, extra?: string) => (
    <Form.Item key={field} name={['structured', field]} label={label} extra={extra ?? fieldBasis(field)}>
      <Select mode="tags" open={false} suffixIcon={null} tokenSeparators={['；']} placeholder="回车添加；没有依据时可留空" />
    </Form.Item>
  )
  return <div className="rd-editor">
    <div className="rd-editor-heading">
      <div className="rd-break"><Typography.Title level={4}>{detail.draft.name}</Typography.Title>
        <Space wrap size={[4, 4]}>
          <Tag color={detail.state === 'failed' ? 'error' : detail.state === 'confirmed' ? 'success' : detail.state === 'generating' ? 'processing' : ['ready', 'confirmed_with_draft'].includes(detail.state) ? 'warning' : undefined}>{stateLabel[detail.state]}</Tag>
          <span className="rd-caption">{archived ? '已停止参与新推荐，历史版本保留' : detail.active_version ? recommendationsEnabled ? '推荐仍以 v' + detail.active_version.version_no + ' 为依据' : '已确认 v' + detail.active_version.version_no + '，推荐接入暂未开启' : '草稿尚未用于推荐'}</span>
          {dirty && <Tag color="warning">未保存</Tag>}
        </Space>
      </div>
      <Space size={4} wrap>
        {detail.active_version && <Button size="small" onClick={() => setActiveOpen(true)}>生效说明</Button>}
        <Button size="small" icon={<HistoryOutlined aria-hidden />} onClick={() => setHistoryOpen(true)}>历史</Button>
        {archived ? <Button size="small" loading={busy} onClick={() => void perform(async () => {
          await api('/api/member/research-directions/' + detail.id + '/restore', { method: 'POST' }); await refresh()
        })}>恢复为草稿</Button> : <Button size="small" type="text" danger disabled={busy} onClick={() => modal.confirm({
          title: '归档“' + detail.draft.name + '”？',
          content: lastActive ? '这是最后一个生效方向，归档后将使用：' + fallback + '。历史推荐会保留。' : '此方向不再参与后续推荐，其他方向和历史推荐会保留。',
          okText: '确认归档', onOk: () => paperAction(async () => { await api('/api/member/research-directions/' + detail.id + '/archive', { method: 'POST' }) }),
        })}>归档</Button>}
      </Space>
    </div>
    {remote && <Alert type="warning" showIcon title="后台内容已更新，你的编辑已保留" description="保存时会核对版本，避免覆盖其他页面的修改。" action={<Button size="small" onClick={() => modal.confirm({ title: '加载后台最新内容？', content: '本页尚未保存的修改会被放弃。', onOk: () => apply(detail) })}>加载最新内容</Button>} />}
    {activeTask && <Alert type="info" showIcon icon={<Spin size="small" />} title={activeTask.phase === 'queued' ? '等待整理' : '正在整理方向说明'} description="结果完成后会显示在这里，当前生效版本保持不变。" />}
    {detail.draft.generation_error && <Alert type="error" showIcon title="这次整理未完成" description={detail.draft.generation_error} />}
    {hasStructured && detail.draft.stale && !activeTask && <Alert type="warning" showIcon title="材料已变化，请核对下方说明" description="可以重新整理，也可以修改现有说明，核对后点击“确认方向”。" />}
    <Form name={'rd-editor-' + detail.id} form={form} layout="vertical" initialValues={valuesOf(detail)} disabled={busy || archived} onValuesChange={() => { dirtyRef.current = true; setDirty(true) }}>
      <section className="rd-step-content">
        <Typography.Title level={5}>基础信息</Typography.Title>
        <div className="rd-two-fields">
          <Form.Item name="name" label="方向名称" rules={[{ required: true, whitespace: true, message: '请填写方向名称' }]}><Input maxLength={limits.name_max ?? 100} placeholder="用自己的话描述研究方向" /></Form.Item>
          <Form.Item name="relation_type" label="关注程度"><Select options={[{ value: 'focus', label: '关注方向' }, { value: 'primary', label: '主要方向' }]} /></Form.Item>
        </div>
        <Form.Item name="description" label="简单说说你在研究什么" extra={'研究的问题、常用方法、关注的场景，都可以写在这里；至少 ' + (limits.description_min ?? 20) + ' 个字。'}>
          <Input.TextArea autoSize={{ minRows: 3, maxRows: 7 }} maxLength={limits.description_max ?? 1500} placeholder="例如：研究事件相机在边缘设备上的目标检测，关注低功耗与低时延，暂不关注自动驾驶规划。" />
        </Form.Item>
        <Form.Item name="excluded_topics" label="这个方向暂不关注什么（选填）" extra="仅限制本方向；所有方向都不想看的主题，请到“推荐偏好”设置。">
          <Select mode="tags" open={false} suffixIcon={null} placeholder="回车添加" />
        </Form.Item>
        <div className="rd-section-heading"><Typography.Title level={5}>代表论文（选填）</Typography.Title><span className="rd-caption">已核对 {count} 篇，最多 {max} 篇</span></div>
        {papers.length === 0 && <Typography.Paragraph type="secondary">可以直接确认方向；添加论文能帮助 AI 更准确地细化说明。</Typography.Paragraph>}
        {papers.map(paper => <PaperCard key={paper.id} paper={paper} actions={<Space wrap size={6}>
          {!paper.verified && paper.parse_status !== 'pending' && paper.parse_status !== 'ambiguous' && paper.parse_status !== 'failed' && !paper.duplicate_of &&
            <Button size="small" onClick={() => void paperAction(saved => api('/api/member/research-directions/' + detail.id + '/papers/verify', {
              method: 'POST', body: JSON.stringify({ expected_revision: saved.draft.revision, ref_id: paper.id, verified: true }),
            }))}>核对无误</Button>}
          {paper.parse_status === 'ambiguous' && paper.candidates.map((candidate, index) => <Button key={index} size="small" className="rd-candidate" onClick={() => void paperAction(saved => api('/api/member/research-directions/' + detail.id + '/papers/verify', {
            method: 'POST', body: JSON.stringify({ expected_revision: saved.draft.revision, ref_id: paper.id, candidate_index: index, verified: true }),
          }))}><span>{candidate.title}</span><small>{[candidate.authors?.join(', '), candidate.year, candidate.doi].filter(Boolean).join(' · ')}</small></Button>)}
          <Button size="small" onClick={() => { editPaperForm.setFieldsValue({ input_kind: paper.input_kind, value: paper.raw_input, title: paper.title ?? '', abstract: paper.abstract ?? '' }); setEditingPaper(paper) }}>修改 / 补充</Button>
          {paper.parse_status === 'failed' && <Button size="small" onClick={() => void paperAction(saved => api('/api/member/research-directions/' + detail.id + '/papers/' + paper.id + '/resolve?expected_revision=' + saved.draft.revision, { method: 'POST' }))}>重试解析</Button>}
          <Button size="small" danger type="text" onClick={() => modal.confirm({
            title: '从草稿移除这篇论文？', content: '已有生效版本和论文库中的原记录都会保留。', okText: '移除',
            onOk: () => paperAction(saved => api('/api/member/research-directions/' + detail.id, { method: 'PATCH', body: JSON.stringify({ expected_revision: saved.draft.revision, removed_ref_ids: [paper.id] }) })),
          })}>移除</Button>
        </Space>} />)}
        <Button icon={<PlusOutlined aria-hidden />} block onClick={openPaper}>添加代表论文</Button>
      </section>
      {hasStructured && <section className="rd-step-content rd-structured-editor">
        <Typography.Title level={5}>方向说明</Typography.Title>
        <Typography.Paragraph type="secondary">已保存在后台，可直接修改；认可当前内容后，点击“确认方向”保存生效。</Typography.Paragraph>
        {structured.pending_items.length > 0 && <Alert type="info" showIcon title="需要你核对" description={<Tags items={structured.pending_items} />} />}
        {structured.conflicts.length > 0 && <Alert type="warning" showIcon title="请留意这些差异" description={<Tags items={structured.conflicts} />} />}
        <Form.Item name={['structured', 'normalized_name']} label="规范名称" extra={fieldBasis('normalized_name')}><Input maxLength={120} /></Form.Item>
        <Form.Item name={['structured', 'overview']} label="方向概述" extra={fieldBasis('overview')}><Input.TextArea autoSize={{ minRows: 2, maxRows: 5 }} maxLength={600} /></Form.Item>
        {tagSelect('core_questions', '核心研究问题')}
        <div className="rd-two-fields">{tagSelect('methods', '方法')}{tagSelect('tasks', '任务')}</div>
        <Form.Item name={['structured', 'boundaries']} label="研究边界" extra="包括哪些内容，暂不包括哪些内容。"><Input.TextArea autoSize={{ minRows: 2, maxRows: 5 }} maxLength={600} /></Form.Item>
        <Form.Item name={['structured', 'matching_summary']} label="匹配摘要" extra="给推荐系统的一小段说明，请与上面的问题、方法和边界保持一致。"><Input.TextArea autoSize={{ minRows: 3, maxRows: 6 }} maxLength={600} /></Form.Item>
        <Collapse items={[{ key: 'more', label: '补充英文名、关键词与研究对象（选填）', forceRender: true, children: <>
          <Form.Item name={['structured', 'normalized_name_en']} label="英文名称"><Input maxLength={160} /></Form.Item>
          {tagSelect('research_objects', '研究对象')}
          {tagSelect('keywords_zh', '中文关键词')}
          {tagSelect('keywords_en', '英文关键词')}
        </> }]} />
      </section>}
      {current.relation_type === 'primary' && previousPrimary && <Typography.Paragraph type="secondary">确认后将作为主要方向，原“{previousPrimary}”改为关注方向。</Typography.Paragraph>}
    </Form>
    {!archived && <div className="rd-actions">
      <div className="rd-action-buttons">
        <Button icon={<SaveOutlined aria-hidden />} loading={busy} onClick={() => void perform(async () => { await persist(); message.success(detail.active_version ? '修改已保存，确认生效后才会替换当前推荐方向' : '草稿已保存，可稍后继续；确认生效后才会用于推荐') })}>保存草稿</Button>
        <Button icon={<ThunderboltOutlined aria-hidden />} loading={busy || Boolean(activeTask)} disabled={Boolean(generateReason) || Boolean(activeTask)} onClick={generate}>AI 整理说明</Button>
        <Button type="primary" loading={busy} disabled={Boolean(confirmReason)} onClick={() => void confirm()}>确认方向</Button>
      </div>
      <span className="rd-caption" role="status">{confirmReason || '“保存草稿”留待下次继续；“确认方向”保存并生效。AI 整理和代表论文都可选。'}</span>
    </div>}
    <Modal title="添加代表论文" open={paperOpen} onCancel={() => setPaperOpen(false)} okText="添加并解析" confirmLoading={busy} onOk={() => void addPaper()} destroyOnHidden>
      <Form name={'rd-paper-add-' + detail.id} form={paperForm} layout="vertical" initialValues={{ input_kind: 'title' }}>
        <Form.Item name="input_kind" label="输入方式"><Select virtual={false} options={[
          { value: 'title', label: '标题' }, { value: 'doi', label: 'DOI' }, { value: 'arxiv', label: 'arXiv 编号或链接' },
          { value: 'url', label: '公开论文链接' }, { value: 'pdf_url', label: '公开 PDF 链接' }, { value: 'pdf_upload', label: '上传 PDF' },
        ]} /></Form.Item>
        <Form.Item noStyle shouldUpdate={(a, b) => a.input_kind !== b.input_kind}>{({ getFieldValue }) => getFieldValue('input_kind') === 'pdf_upload' ? <Form.Item label="PDF 文件" extra={'不超过 ' + (limits.max_upload_mb ?? 20) + ' MiB；原文件在解析后短期清理，不作长期保存。'}>
          <Upload accept=".pdf,application/pdf" maxCount={1} beforeUpload={file => {
            if (file.size > (limits.max_upload_mb ?? 20) * 1024 * 1024) { message.error('文件超过大小上限'); return Upload.LIST_IGNORE }
            setUploadFile(file); return false
          }} onRemove={() => setUploadFile(null)}><Button>选择 PDF 文件</Button></Upload>
        </Form.Item> : <Form.Item name="value" label="论文标题、标识符或链接" rules={[{ required: true, whitespace: true, message: '请填写论文信息' }]}><Input.TextArea autoSize={{ minRows: 2, maxRows: 4 }} /></Form.Item>}</Form.Item>
      </Form>
    </Modal>
    <Modal title="修改论文信息" open={Boolean(editingPaper)} onCancel={() => setEditingPaper(null)} okText="保存并重新核对" confirmLoading={busy} onOk={() => void perform(async () => {
      const values = await editPaperForm.validateFields()
      const saved = await persist()
      await api('/api/member/research-directions/' + detail.id + '/papers/' + editingPaper?.id, {
        method: 'PATCH', body: JSON.stringify({ ...values, expected_revision: saved.draft.revision }),
      })
      setEditingPaper(null); await refresh()
    })}>
      <Form name={'rd-paper-edit-' + detail.id} form={editPaperForm} layout="vertical">
        {editingPaper?.input_kind !== 'pdf_upload' && <Form.Item name="value" label="原始输入" extra="修改后重新识别论文；只补充内容时保留原输入。"><Input.TextArea autoSize={{ minRows: 2, maxRows: 4 }} /></Form.Item>}
        <Form.Item name="title" label="补充或修正标题"><Input /></Form.Item>
        <Form.Item name="abstract" label="补充摘要或你的理解" extra="将标记为本人补充，不覆盖论文库中的出版原文。"><Input.TextArea autoSize={{ minRows: 3, maxRows: 7 }} maxLength={4000} /></Form.Item>
      </Form>
    </Modal>
    <Drawer title="当前生效说明" open={activeOpen} onClose={() => setActiveOpen(false)} width={680}>
      {detail.active_version && <><Typography.Paragraph type="secondary">v{detail.active_version.version_no} · {dateText(detail.active_version.confirmed_at)}确认</Typography.Paragraph>
        <ReadDescription structured={detail.active_version.structured} papers={detail.active_version.papers} excluded={detail.active_version.excluded_topics} /></>}
    </Drawer>
    <Drawer title="版本与修改记录" open={historyOpen} onClose={() => setHistoryOpen(false)} width={680}>
      {history.isPending ? <Spin /> : history.isError ? <Alert type="error" title="历史加载失败" description={errorText(history.error)} /> : history.data && <>
        <Collapse items={history.data.versions.map((version, index) => {
          const previous = history.data.versions[index + 1]
          const changes = Object.entries(fieldLabel).filter(([key]) => textValue((previous?.structured as unknown as Record<string, unknown>)?.[key]) !== textValue((version.structured as unknown as Record<string, unknown>)[key]))
          return { key: version.id, label: 'v' + version.version_no + ' · ' + dateText(version.confirmed_at), children: <>
            {previous && <Typography.Paragraph type="secondary">本次变更：{changes.map(([, label]) => label).join('、') || '材料或关注程度更新'}</Typography.Paragraph>}
            <ReadDescription structured={version.structured} papers={version.papers} excluded={version.excluded_topics} />
          </> }
        })} />
        {history.data.versions.length === 0 && <Empty description="还没有确认版本" />}
        <Typography.Title level={5}>最近操作</Typography.Title>
        {history.data.events.map(event => <p key={event.id} className="rd-caption">{dateText(event.created_at)} · {({
          create: '创建草稿', save: '保存修改', confirm: '确认发布', archive: '归档', restore: '恢复为草稿',
          generate: '开始整理', generate_success: '整理完成', generate_failed: '整理未完成',
          paper_add: '添加材料', paper_verify: '核对论文', paper_remove: '移除材料', paper_edit: '补充论文', relation_change: '关注程度调整',
        } as Record<string, string>)[event.action] ?? '更新方向'}</p>)}
      </>}
    </Drawer>
  </div>
}

export default function PortalResearchDirectionsPage({ embedded = false }: { embedded?: boolean }) {
  const { message } = App.useApp()
  const client = useQueryClient()
  const [selected, setSelected] = useState<number | null>(null)
  const [createOpen, setCreateOpen] = useState(false)
  const [createForm] = Form.useForm<{ name: string; description: string }>()
  const [creating, setCreating] = useState(false)
  const list = useQuery({ queryKey: ['research-directions', 'all'], queryFn: () => api<DirectionListResponse>('/api/member/research-directions?include_archived=true') })
  const profiles = useQuery({ queryKey: ['portal-profiles'], queryFn: () => api<{ research_direction: string; keywords: string[] }[]>('/api/member/profiles') })
  const currentId = selected ?? (list.data?.items.find(item => !item.archived) ?? list.data?.items[0])?.id ?? null
  const detail = useQuery({
    queryKey: ['research-direction', currentId],
    queryFn: () => api<DirectionDetail>('/api/member/research-directions/' + currentId), enabled: currentId !== null,
    refetchInterval: query => query.state.data?.tasks.some(task => task.status === 'queued' || task.status === 'running')
      || query.state.data?.draft.papers.some(paper => paper.parse_status === 'pending') ? 1500 : false,
  })
  if (list.isPending) return <Spin />
  if (list.isError) return <Alert type="error" showIcon title="加载方向失败" description={errorText(list.error)} action={<Button onClick={() => void list.refetch()}>重试</Button>} />
  if (!list.data.enabled) return <Empty description="研究方向尚未开放，原有偏好仍可使用" />
  const active = list.data.items.filter(item => !item.archived)
  const archived = list.data.items.filter(item => item.archived)
  const current = detail.data
  const primary = list.data.items.find(item => item.id !== currentId && !item.archived && item.active_version?.relation_type === 'primary')
  const fallback = profiles.data?.map(profile => profile.research_direction || profile.keywords.join('、')).filter(Boolean).join('；') || '现有通用推荐规则'
  const choose = (id: number) => guardedProfileNavigation(() => setSelected(id))
  const create = async () => {
    setCreating(true)
    try {
      const values = await createForm.validateFields()
      const data = await api<{ id: number }>('/api/member/research-directions', { method: 'POST', body: JSON.stringify({ ...values, relation_type: 'focus', excluded_topics: [] }) })
      await client.invalidateQueries({ queryKey: ['research-directions'] })
      setSelected(data.id); setCreateOpen(false); createForm.resetFields()
      message.success('草稿已创建，可以直接确认方向，也可以先用 AI 整理说明')
    } catch (error) { const text = errorText(error); if (text) message.error(text) } finally { setCreating(false) }
  }
  const choice = (items: typeof active) => items.map(item => (
    <button key={item.id} className={'rd-direction-choice' + (item.id === currentId ? ' is-selected' : '')} aria-pressed={item.id === currentId} onClick={() => choose(item.id)}>
      <span>{item.name}</span><small>{item.active_version?.relation_type === 'primary' && !item.archived ? '主要 · ' : ''}{stateLabel[item.state]}{item.active_version ? ' · v' + item.active_version.version_no : ''}</small>
    </button>
  ))
  return <div className="research-directions">
    {!embedded && <PageTitle title="我的研究方向" description="填写材料，核对说明，再确认生效" />}
    <div className="rd-toolbar">
      <Typography.Text type="secondary">方向与代表论文由你统一维护，确认后才更新画像。</Typography.Text>
      <Button type="primary" icon={<PlusOutlined aria-hidden />} disabled={active.length >= (list.data.limits.max_directions ?? 10)} onClick={() => guardedProfileNavigation(() => setCreateOpen(true))}>新增方向</Button>
    </div>
    <div className="rd-mobile-picker"><Select virtual={false} aria-label="选择研究方向" value={currentId} className="rd-full" onChange={choose} options={list.data.items.map(item => ({ value: item.id, label: item.name + ' · ' + stateLabel[item.state] }))} placeholder="选择一个方向" /></div>
    <div className="rd-layout">
      <aside className="rd-sidebar">
        <Typography.Title level={5}>我的方向</Typography.Title>
        {active.length ? choice(active) : <Typography.Paragraph type="secondary">先创建一个方向</Typography.Paragraph>}
        {archived.length > 0 && <Collapse ghost items={[{ key: 'archived', label: '已归档（' + archived.length + '）', children: choice(archived) }]} />}
      </aside>
      <main className="rd-main">
        {current && <DirectionEditor key={current.id} detail={current} limits={list.data.limits}
          recommendationsEnabled={list.data.recommendations_enabled !== false}
          previousPrimary={primary?.active_version?.structured.normalized_name || primary?.name}
          lastActive={Boolean(current.active_version) && active.filter(item => item.active_version).length === 1}
          fallback={fallback} />}
        {!current && (detail.isError ? <Alert type="error" title="加载方向失败" description={errorText(detail.error)} /> : currentId !== null ? <Spin /> : <Card><Empty description="用一个方向和几篇论文，告诉系统你的研究兴趣"><Button type="primary" onClick={() => setCreateOpen(true)}>创建第一个方向</Button></Empty></Card>)}
      </main>
    </div>
    <Modal title="新增研究方向" destroyOnHidden open={createOpen} onCancel={() => setCreateOpen(false)} okText="创建草稿" confirmLoading={creating} onOk={() => void create()}>
      <Form name="rd-create" form={createForm} layout="vertical">
        <Form.Item name="name" label="方向名称" rules={[{ required: true, whitespace: true, message: '请填写方向名称' }, { min: list.data.limits.name_min ?? 2 }]}><Input maxLength={list.data.limits.name_max ?? 100} placeholder="例如：事件相机的低功耗目标检测" /></Form.Item>
        <Form.Item name="description" label="简单说说你在研究什么（可稍后补充）"><Input.TextArea autoSize={{ minRows: 3, maxRows: 6 }} maxLength={list.data.limits.description_max ?? 1500} /></Form.Item>
      </Form>
    </Modal>
  </div>
}
