import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Card, List, Select, Space, Spin, Tag, Typography } from 'antd'
import { api } from '../api'
import PortalResearchDirectionsPage from './PortalResearchDirectionsPage'
import { PageTitle } from '../components/Common'
import { setDirtySource } from '../components/leaveGuard'
import type { PortalProfileBundle } from '../types'

interface Interest { name: string; weight: number; expires_at?: string }
interface Layer { directions?: Interest[]; negative_topics?: Interest[] }
interface ProfileEvents {
  layers: { explicit: Layer; inferred: Layer; temporary: Layer }
  events: { id: number; type: string; created_at: string; topics?: string[]; query?: string; weight_delta?: number | null }[]
}
type EditableProfile = NonNullable<PortalProfileBundle['profile']>
type TopicField = 'keywords' | 'negative_keywords'

const layerNames = { explicit: '显式研究方向', inferred: '推断兴趣', temporary: '临时关注' } as const
const eventNames: Record<string, string> = {
  search: '文献检索', admin_update: '调整画像', feedback_interested: '喜欢',
  feedback_not_relevant: '不感兴趣', feedback_deep_dive: '深度解读',
  feedback_comment: '正向点评', feedback_comment_negative: '负向点评',
  zotero_saved: 'Zotero 归档',
}
const fieldMeta: Record<TopicField, { label: string; help: string; placeholder: string }> = {
  keywords: {
    label: '补充关键词', placeholder: '例如 Tool Use，回车添加',
    help: '方向之外也想留意的主题，会参与匹配排序。',
  },
  negative_keywords: {
    label: '排除词', placeholder: '例如 Autonomous Driving，回车添加',
    help: '所有方向都不想看的主题，命中后不推荐。只限某个方向时，请在该方向中填写。',
  },
}
const clean = (values: string[]) => [...new Set(values.map(value => value.trim()).filter(Boolean))]
const same = (a: string[], b: string[]) => a.length === b.length && a.every((value, index) => value === b[index])

/** One independently saved topic list; unsaved edits register with the page leave guard. */
function TopicListField({ profile, field }: { profile: EditableProfile; field: TopicField }) {
  const { message } = App.useApp()
  const client = useQueryClient()
  const meta = fieldMeta[field]
  const saved = profile[field] ?? []
  const [draft, setDraft] = useState<string[] | null>(null)
  const value = draft ?? saved
  const cleaned = clean(value)
  const dirty = draft !== null && !same(cleaned, saved)
  const tooMany = cleaned.length > 100
  const save = useMutation({
    mutationFn: (values: string[]) => api<PortalProfileBundle>('/api/member/profile', {
      method: 'PUT', body: JSON.stringify({ [field]: clean(values) }),
    }),
    onSuccess: data => {
      client.setQueryData(['portal-profile-bundle'], data)
      setDraft(null)
      void client.invalidateQueries({ queryKey: ['radar-profile-events'] })
      void client.invalidateQueries({ queryKey: ['paper-search-keyword-options'] })
    },
  })
  const { mutateAsync } = save
  useEffect(() => {
    const key = 'profile-' + field
    setDirtySource(key, dirty ? {
      label: meta.label,
      inPage: false,
      save: () => {
        if (clean(value).length > 100) {
          return Promise.reject(new Error(`${meta.label}最多保留 100 项，请删减后再保存`))
        }
        return mutateAsync(value)
      },
      discard: () => setDraft(null),
    } : null)
    return () => setDirtySource(key, null)
  }, [dirty, field, meta.label, mutateAsync, value])
  const id = 'radar-' + field
  return <div className="ink-pref-row">
    <div className="ink-pref-head">
      <label htmlFor={id}>{meta.label}</label>
      {dirty && <Tag color="warning">未保存</Tag>}
    </div>
    <div className="ink-pref-control">
      <Select id={id} mode="tags" value={value} onChange={values => { setDraft(values); save.reset() }}
        tokenSeparators={[',', '，', '\n']} open={false} suffixIcon={null} placeholder={meta.placeholder}
        status={tooMany ? 'error' : undefined} aria-describedby={id + '-help'} />
      <Space size={6}>
        {dirty && <Button onClick={() => { setDraft(null); save.reset() }} disabled={save.isPending}>撤销</Button>}
        <Button type="primary" disabled={!dirty || tooMany} loading={save.isPending}
          onClick={() => save.mutate(value, { onSuccess: () => void message.success('已保存' + meta.label) })}>保存</Button>
      </Space>
    </div>
    <span id={id + '-help'} className="ink-pref-help">{tooMany ? '最多保留 100 项' : meta.help}</span>
    {save.isError && <Alert type="error" showIcon title={save.error.message} />}
  </div>
}

function PreferenceCard({ profile }: { profile: EditableProfile }) {
  return <Card title="推荐偏好" className="ink-card ink-pref-card">
    <TopicListField profile={profile} field="keywords" />
    <TopicListField profile={profile} field="negative_keywords" />
  </Card>
}

function LearningPanels({ data }: { data: ProfileEvents }) {
  const [nowMs] = useState(() => Date.now())
  const layers = Object.entries(layerNames).map(([key, title]) => {
    const layer = data.layers[key as keyof ProfileEvents['layers']]
    const rows = [
      ...(layer?.directions ?? []).map(interest => ({ ...interest, negative: false })),
      ...(layer?.negative_topics ?? []).map(interest => ({ ...interest, negative: true })),
    ]
    return { key, title, rows }
  }).filter(layer => layer.rows.length > 0)
  if (!layers.length && !data.events.length) {
    return <Card className="ink-card ink-learning-empty" size="small">
      <Typography.Text type="secondary">画像学习记录会在你喜欢、不感兴趣或检索论文后出现，并显示每次权重变化。</Typography.Text>
    </Card>
  }
  return <>
    {layers.length > 0 && <div className="radar-layers">
      {layers.map(({ key, title, rows }) => <Card key={key} title={title} size="small" className="ink-layer">
        <ul className="ink-weights">{rows.map(interest => {
          const expiresAtMs = interest.expires_at ? Date.parse(interest.expires_at) : Number.NaN
          const daysLeft = Number.isFinite(expiresAtMs)
            ? Math.max(0, Math.ceil((expiresAtMs - nowMs) / 86_400_000))
            : null
          return <li key={`${interest.name}:${interest.negative}`}
            data-negative={interest.negative} title={interest.expires_at ? `到期于 ${interest.expires_at}` : undefined}>
            <span className="ink-weight-name">
              {interest.name}
              {daysLeft !== null && <span className="ink-expiry-pill">剩余 {daysLeft} 天</span>}
            </span>
            <span className="ink-weight-bar" aria-hidden="true"><i style={{ width: `${Math.min(100, Math.abs(interest.weight) * 100)}%` }} /></span>
            <span className="ink-weight-value">{interest.negative ? '−' : '+'}{Math.abs(interest.weight).toFixed(2)}</span>
          </li>
        })}</ul>
      </Card>)}
    </div>}
    {data.events.length > 0 && <Card title="近期行为与权重变化" className="ink-card">
      <List dataSource={data.events} rowKey={event => String(event.id)} renderItem={event => {
        const raw = event.weight_delta
        const negative = ['feedback_not_relevant', 'feedback_comment_negative'].includes(event.type)
        const delta = typeof raw === 'number' && negative ? -Math.abs(raw) : raw
        return <List.Item>
          <List.Item.Meta title={<Space wrap>{eventNames[event.type] ?? event.type}
            {typeof delta === 'number' && <span className="ink-delta" data-negative={delta < 0}>
              {delta > 0 ? '+' : ''}{delta.toFixed(2)}
            </span>}
          </Space>} description={event.query || event.topics?.join('、')} />
          <span className="ink-event-time">{new Date(event.created_at).toLocaleString('zh-CN')}</span>
        </List.Item>
      }} />
    </Card>}
  </>
}

export default function RadarProfilePage() {
  const profile = useQuery({ queryKey: ['portal-profile-bundle'], queryFn: () => api<PortalProfileBundle>('/api/member/profile') })
  const history = useQuery({ queryKey: ['radar-profile-events'], queryFn: () => api<ProfileEvents>('/api/member/radar/profile-events') })
  const own = profile.data?.profile
  return (
    <div className="radar-panel radar-profile">
      <PageTitle title="动态科研画像" description={own?.display_name === '本地学者' ? undefined : own?.display_name ?? undefined} />
      {profile.isError && <Alert type="error" showIcon title="画像加载失败" description={profile.error.message}
        action={<Button onClick={() => void profile.refetch()}>重试</Button>} />}
      <PortalResearchDirectionsPage embedded personal />
      {profile.isPending ? <Spin /> : own && <PreferenceCard key={own.member_profile_id} profile={own} />}
      {history.isError && <Alert type="warning" showIcon title="画像学习记录暂时无法读取" description={history.error.message}
        action={<Button onClick={() => void history.refetch()}>重试</Button>} />}
      {history.data && <LearningPanels data={history.data} />}
    </div>
  )
}
