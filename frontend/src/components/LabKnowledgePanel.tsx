import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Card, Collapse, Empty, Input, Modal, Select, Space, Tag, Typography } from 'antd'
import { ApiError, api, queryString } from '../api'
import { newRequestKey } from '../requestKey'
import { safeHttpUrl } from './safeUrl'
import type { LabMaterialItem, LabMaterialListResponse } from '../types'

type Claim = { text: string; evidence_ids: string[] }
type Content = {
  conclusions: Claim[]
  conditions: Claim[]
  disagreements: Claim[]
  open_questions: string[]
}
type Evidence = {
  id: string
  material_id: number
  quote: string
  locator: string
  title: string
  has_file: boolean
  source_url: string | null
}
type Version = {
  id: string
  number: number
  status: string
  question: string
  revision: number
  error?: string
  content?: Content
  evidence?: Evidence[]
  sources?: number[]
}
type EntryList = {
  items: { id: string; latest: Version }[]
  can_manage: boolean
  has_more: boolean
}
type EntryDetail = { id: string; version: Version; versions: Pick<Version, 'id' | 'number' | 'status'>[] }

const statusLabels: Record<string, string> = {
  queued: '排队中', running: '生成中', draft: '草稿', failed: '生成失败',
  published: '已发布', stale: '待复核',
}
const claimSections = [
  ['conclusions', '目前的结论'], ['conditions', '适用条件'], ['disagreements', '不同结果'],
] as const

function SourceLink({ base, source }: { base: string; source: Evidence }) {
  const url = source.has_file ? `${base}/materials/${source.material_id}/file` : safeHttpUrl(source.source_url)
  return url
    ? <a href={url} target="_blank" rel="noopener noreferrer">{source.title}</a>
    : <Typography.Text>{source.title}</Typography.Text>
}

function NewVersion({
  base, entryId, version, onDone, onCancel,
}: {
  base: string
  entryId?: string
  version?: Version
  onDone: (entryId: string, versionId: string) => void
  onCancel: () => void
}) {
  const [question, setQuestion] = useState(version?.question ?? '')
  const [materials, setMaterials] = useState<Array<{ value: number; label: string }>>([])
  const [search, setSearch] = useState('')
  const [requestKey] = useState(newRequestKey)
  const query = useQuery({
    queryKey: ['lab-knowledge-source-search', base, search],
    queryFn: () => api<LabMaterialListResponse>(
      `${base}/materials${queryString({ status: 'ready', q: search, page_size: 30 })}`,
    ),
  })
  const create = useMutation({
    mutationFn: () => api<{ id: string; version_id: string }>(
      entryId ? `${base}/knowledge-entries/${entryId}/versions` : `${base}/knowledge-entries`, {
        method: 'POST',
        body: JSON.stringify({
          question, material_ids: materials.map((item) => item.value), request_key: requestKey,
        }),
      },
    ),
    onSuccess: (data) => onDone(data.id, data.version_id),
  })
  function label(item: LabMaterialItem) {
    return item.source_kind !== 'library' && !item.has_file && !item.excerpt
      ? `${item.title}（待补正文）` : item.title
  }
  return (
    <Modal
      open title={entryId ? '生成下一版' : '生成知识条目'} okText="生成草稿"
      onCancel={onCancel} onOk={() => create.mutate()} confirmLoading={create.isPending}
      okButtonProps={{ disabled: question.trim().length < 3 || materials.length < 2 }}
    >
      <Space vertical style={{ width: '100%' }}>
        <Input.TextArea
          aria-label="研究问题" placeholder="输入想用这些资料回答的研究问题"
          value={question} onChange={(event) => setQuestion(event.target.value)} maxLength={400}
        />
        <Select
          aria-label="方向资料" mode="multiple" labelInValue filterOption={false} maxCount={8} virtual={false}
          placeholder="搜索并选择 2–8 份方向资料" style={{ width: '100%' }} value={materials}
          onChange={setMaterials} onSearch={setSearch} loading={query.isFetching}
          options={(query.data?.items ?? []).map((item) => ({
            value: item.id, label: label(item),
            disabled: item.source_kind !== 'library' && !item.has_file && !item.excerpt,
          }))}
        />
        {(query.error || create.error) && (
          <Alert type="error" title={(create.error || query.error)?.message} />
        )}
      </Space>
    </Modal>
  )
}

function DraftEditor({
  initial, evidence, pending, onSave,
}: { initial: Content; evidence: Evidence[]; pending: boolean; onSave: (value: Content) => void }) {
  const [content, setContent] = useState(initial)
  const options = evidence.map((item) => ({ value: item.id, label: `${item.title} · ${item.locator}` }))
  return (
    <Space vertical style={{ width: '100%' }}>
      {claimSections.map(([section, title]) => (
        <Card size="small" key={section} title={title}>
          <Space vertical style={{ width: '100%' }}>
            {content[section].map((claim, index) => (
              <Space vertical key={index} style={{ width: '100%' }}>
                <Input.TextArea aria-label={`${title} ${index + 1}`} maxLength={1500} value={claim.text}
                  onChange={(event) => setContent({
                    ...content, [section]: content[section].map((item, i) =>
                      i === index ? { ...item, text: event.target.value } : item),
                  })} />
                <Select aria-label="选择引用" mode="multiple" maxCount={8} options={options} optionFilterProp="label"
                  style={{ width: '100%' }} value={claim.evidence_ids}
                  onChange={(evidence_ids: string[]) => setContent({
                    ...content, [section]: content[section].map((item, i) =>
                      i === index ? { ...item, evidence_ids } : item),
                  })} />
                <Button size="small" onClick={() => setContent({
                  ...content, [section]: content[section].filter((_, i) => i !== index),
                })}>移除本条</Button>
              </Space>
            ))}
            <Button size="small" disabled={content[section].length >= 12} onClick={() => setContent({
              ...content, [section]: [...content[section], { text: '', evidence_ids: [] }],
            })}>添加一条</Button>
          </Space>
        </Card>
      ))}
      <label htmlFor="lab-knowledge-questions">待验证问题（每行一条）</label>
      <Input.TextArea id="lab-knowledge-questions" defaultValue={initial.open_questions.join('\n')}
        onChange={(event) => setContent({
          ...content, open_questions: event.target.value.split('\n').map((line) => line.trim()).filter(Boolean),
        })} />
      <Button type="primary" loading={pending} onClick={() => onSave(content)}>保存草稿</Button>
    </Space>
  )
}

export default function LabKnowledgePanel({ directionId, member }: { directionId: number; member: boolean }) {
  const base = `/api/${member ? 'member' : 'admin'}/lab-directions/${directionId}`
  const endpoint = `${base}/knowledge-entries`
  const cache = useQueryClient()
  const [offset, setOffset] = useState(0)
  const [entryId, setEntryId] = useState<string>()
  const [versionId, setVersionId] = useState<string>()
  const [generate, setGenerate] = useState<'new' | 'next'>()
  const [editing, setEditing] = useState(false)
  const [confirmPublish, setConfirmPublish] = useState(false)
  const list = useQuery({
    queryKey: [endpoint, offset],
    queryFn: () => api<EntryList>(`${endpoint}?offset=${offset}`),
    retry: (attempt, error) => !(error instanceof ApiError && error.status === 404) && attempt < 2,
    refetchInterval: (query) => query.state.data?.items.some(
      ({ latest }) => latest.status === 'queued' || latest.status === 'running',
    ) ? 2500 : false,
  })
  const detail = useQuery({
    queryKey: [endpoint, 'detail', entryId, versionId],
    enabled: Boolean(entryId),
    queryFn: () => api<EntryDetail>(`${endpoint}/${entryId}${queryString({ version_id: versionId })}`),
    refetchInterval: (query) => ['queued', 'running'].includes(query.state.data?.version.status ?? '') ? 2500 : false,
  })
  const version = detail.data?.version
  const change = useMutation({
    mutationFn: ({ action, content }: { action: 'edit' | 'publish' | 'retry'; content?: Content }) =>
      api(`${endpoint}/${entryId}/versions/${version?.id}${action === 'edit' ? '' : `/${action}`}`, {
        method: action === 'edit' ? 'PATCH' : 'POST', body: JSON.stringify({ revision: version?.revision, content }),
      }),
    onSuccess: () => {
      setEditing(false)
      setConfirmPublish(false)
      void cache.invalidateQueries({ queryKey: [endpoint] })
    },
  })
  if (list.error instanceof ApiError && list.error.status === 404) return null
  const canManage = list.data?.can_manage === true
  const isLatest = version?.id === detail.data?.versions[0]?.id
  const content = version?.content?.conclusions ? version.content : undefined
  const sources = version?.evidence ?? []
  return (
    <Card title="知识条目" loading={list.isLoading}
      extra={canManage && <Button type="primary" onClick={() => setGenerate('new')}>新建知识条目</Button>}>
      {list.error && <Alert type="error" title={list.error.message} />}
      {!list.error && list.data?.items.length === 0 && <Empty description="暂无知识条目" />}
      <Space vertical style={{ width: '100%' }}>
        {list.data?.items.map((entry) => (
          <Space key={entry.id} wrap>
            <Button type="link" onClick={() => { setEntryId(entry.id); setVersionId(undefined); change.reset() }}>
              {entry.latest.question}
            </Button>
            <Tag>{statusLabels[entry.latest.status]}</Tag>
          </Space>
        ))}
        {(offset > 0 || list.data?.has_more) && <Space>
          <Button disabled={!offset} onClick={() => setOffset(offset - 20)}>上一页</Button>
          <Button disabled={!list.data?.has_more} onClick={() => setOffset(offset + 20)}>下一页</Button>
        </Space>}
      </Space>
      <Modal open={Boolean(entryId)} title={version?.question ?? '知识条目'} footer={null}
        onCancel={() => { setEntryId(undefined); setEditing(false); change.reset() }} width={780}>
        {detail.error && <Alert type="error" title={detail.error.message} />}
        {version && <Space vertical style={{ width: '100%' }}>
          <Space wrap>
            <Select aria-label="版本" virtual={false} value={version.id} onChange={(id) => {
              setVersionId(id); setEditing(false); change.reset()
            }} options={detail.data?.versions.map((item) => ({
              value: item.id, label: `第 ${item.number} 版 · ${statusLabels[item.status]}`,
            }))} />
            <Tag>{statusLabels[version.status]}</Tag>
            {canManage && isLatest && ['published', 'stale', 'failed'].includes(version.status) &&
              <Button onClick={() => setGenerate('next')}>生成下一版</Button>}
            {canManage && isLatest && version.status === 'failed' &&
              <Button loading={change.isPending} onClick={() => change.mutate({ action: 'retry' })}>重试</Button>}
            {canManage && isLatest && version.status === 'draft' && <>
              <Button onClick={() => setEditing(!editing)}>{editing ? '取消编辑' : '编辑草稿'}</Button>
              <Button type="primary" disabled={editing} onClick={() => setConfirmPublish(true)}>确认发布</Button>
              <Button disabled={editing} onClick={() => setGenerate('next')}>重新选择资料</Button>
            </>}
          </Space>
          {version.error && <Alert type="warning" title={version.error} />}
          {change.error && <Alert type="error" title={change.error.message} />}
          {content && editing && <DraftEditor key={`${version.id}:${version.revision}`} initial={content}
            evidence={sources} pending={change.isPending}
            onSave={(value) => change.mutate({ action: 'edit', content: value })} />}
          {content && !editing && <>
            {claimSections.map(([section, title]) => content[section].length > 0 && (
              <div key={section}>
                <Typography.Title level={5}>{title}</Typography.Title>
                <ul>{content[section].map((claim, index) => <li key={index}>
                  {claim.text} {claim.evidence_ids.map((id) => <Tag key={id}>{id}</Tag>)}
                </li>)}</ul>
              </div>
            ))}
            {content.open_questions.length > 0 && <div>
              <Typography.Title level={5}>待验证问题</Typography.Title>
              <ul>{content.open_questions.map((item, index) => <li key={index}>{item}</li>)}</ul>
            </div>}
          </>}
          {!!sources.length && <Collapse items={sources.filter((source) =>
            version.status !== 'published' || (content && claimSections.some(([section]) =>
              content[section].some((claim) => claim.evidence_ids.includes(source.id)),
            ))).map((source) => ({
            key: source.id,
            label: `${source.id} · ${source.title} · ${source.locator}`,
            children: <><blockquote>{source.quote}</blockquote><SourceLink base={base} source={source} /></>,
          }))} />}
        </Space>}
      </Modal>
      {generate && <NewVersion base={base} entryId={generate === 'next' ? entryId : undefined}
        version={generate === 'next' ? version : undefined} onCancel={() => setGenerate(undefined)}
        onDone={(id, nextVersionId) => {
          setGenerate(undefined); setEntryId(id); setVersionId(nextVersionId); setEditing(false)
          void cache.invalidateQueries({ queryKey: [endpoint] })
        }} />}
      <Modal open={confirmPublish} title="发布这个版本？" okText="发布版本" cancelText="取消"
        onCancel={() => setConfirmPublish(false)} confirmLoading={change.isPending}
        onOk={() => change.mutate({ action: 'publish' })}>
        <Typography.Paragraph>有资料读取权限的组员将看到该版本。请确认结论和引用已核对。</Typography.Paragraph>
        {change.error && <Alert type="error" title={change.error.message} />}
      </Modal>
    </Card>
  )
}
