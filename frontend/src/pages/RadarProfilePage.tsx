import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Card, Empty, Form, List, Select, Space, Spin, Tag, Typography } from 'antd'
import { api } from '../api'
import { PageTitle } from '../components/Common'
import type { PortalProfileBundle } from '../types'

interface Interest { name: string; weight: number; expires_at?: string }
interface Layer { directions?: Interest[]; negative_topics?: Interest[] }
interface ProfileEvents {
  layers: { explicit: Layer; inferred: Layer; temporary: Layer }
  events: { id: number; type: string; created_at: string; topics?: string[]; query?: string; weight_delta?: number | null }[]
}
type EditableProfile = NonNullable<PortalProfileBundle['profile']>
interface ProfileEdit { directions: string[]; keywords: string[] }

const layerNames = { explicit: '显式研究方向', inferred: '推断兴趣', temporary: '临时关注' } as const
const eventNames: Record<string, string> = {
  search: '文献检索', admin_update: '调整画像', feedback_interested: '喜欢',
  feedback_not_relevant: '不感兴趣', feedback_deep_dive: '深度解读',
  feedback_comment: '正向点评', feedback_comment_negative: '负向点评',
}

function ProfileEditor({ profile }: { profile: EditableProfile }) {
  const { message } = App.useApp()
  const client = useQueryClient()
  const save = useMutation({
    mutationFn: (values: ProfileEdit) => api<PortalProfileBundle>('/api/member/profile', {
      method: 'PUT', body: JSON.stringify({
        research_direction: (values.directions ?? []).map(value => value.trim()).filter(Boolean).join('\n'),
        keywords: (values.keywords ?? []).map(value => value.trim()).filter(Boolean),
      }),
    }),
    onSuccess: data => {
      client.setQueryData(['portal-profile-bundle'], data)
      void client.invalidateQueries({ queryKey: ['radar-profile-events'] })
      void client.invalidateQueries({ queryKey: ['paper-search-keyword-options'] })
      void message.success('已保存科研画像')
    },
  })
  return (
    <Card title="编辑显式兴趣">
      <Form<ProfileEdit> layout="vertical" initialValues={{
        directions: profile.research_direction.split(/[,，;；\n]+/).map(value => value.trim()).filter(Boolean),
        keywords: profile.keywords,
      }} onFinish={value => save.mutate(value)}>
        <Form.Item name="directions" label="研究方向" extra="输入一个方向并按回车添加。" rules={[{
          validator: (_, values: string[] | undefined) => (values ?? []).join('\n').length <= 4000
            ? Promise.resolve() : Promise.reject(new Error('研究方向合计不能超过 4000 字符')),
        }]}>
          <Select mode="tags" tokenSeparators={[',', '，']} placeholder="例如 LLM Agents" />
        </Form.Item>
        <Form.Item name="keywords" label="关键词" extra="点击标签上的删除按钮可移除关键词。"
          rules={[{ type: 'array', max: 100, message: '最多保留 100 个关键词' }]}>
          <Select mode="tags" tokenSeparators={[',', '，']} placeholder="例如 Tool Use" />
        </Form.Item>
        {save.isError && <Alert type="error" title={save.error.message} />}
        <Button type="primary" htmlType="submit" loading={save.isPending}>保存画像</Button>
      </Form>
    </Card>
  )
}

export default function RadarProfilePage() {
  const profile = useQuery({ queryKey: ['portal-profile-bundle'], queryFn: () => api<PortalProfileBundle>('/api/member/profile') })
  const history = useQuery({ queryKey: ['radar-profile-events'], queryFn: () => api<ProfileEvents>('/api/member/radar/profile-events') })
  return (
    <div className="radar-panel">
      <PageTitle title="动态科研画像" description={profile.data?.profile?.display_name ?? '本地学者'} />
      {(profile.isError || history.isError) && <Alert type="error" title={profile.error?.message ?? history.error?.message} />}
      {(profile.isPending || history.isPending) && <Spin />}
      {profile.data?.profile && <ProfileEditor key={profile.data.profile.member_profile_id} profile={profile.data.profile} />}
      {history.data && <>
        <div className="radar-layers">
          {Object.entries(layerNames).map(([key, title]) => {
            const layer = history.data.layers[key as keyof ProfileEvents['layers']]
            const rows = [
              ...(layer?.directions ?? []).map(interest => ({ ...interest, negative: false })),
              ...(layer?.negative_topics ?? []).map(interest => ({ ...interest, negative: true })),
            ]
            return <Card key={key} title={title} size="small">
              {rows.length ? <Space wrap>{rows.map(interest => <Tag key={`${interest.name}:${interest.negative}`}
                color={interest.negative ? 'volcano' : 'cyan'} title={interest.expires_at ? `到期于 ${interest.expires_at}` : undefined}>
                {interest.name} {interest.negative ? '−' : ''}{interest.weight.toFixed(2)}
              </Tag>)}</Space> : <Typography.Text type="secondary">暂无主题</Typography.Text>}
            </Card>
          })}
        </div>
        <Card title="近期行为与权重变化">
          <List dataSource={history.data.events} rowKey={event => String(event.id)}
            locale={{ emptyText: <Empty description="喜欢、不感兴趣和文献检索会记录在这里。" /> }}
            renderItem={event => {
              const raw = event.weight_delta
              const negative = ['feedback_not_relevant', 'feedback_comment_negative'].includes(event.type)
              const delta = typeof raw === 'number' && negative ? -Math.abs(raw) : raw
              return <List.Item>
                <List.Item.Meta title={<Space wrap>{eventNames[event.type] ?? event.type}
                  {typeof delta === 'number' && <Tag color={delta < 0 ? 'volcano' : 'green'}>
                    {delta > 0 ? '+' : ''}{delta.toFixed(2)}
                  </Tag>}
                </Space>} description={event.query || event.topics?.join('、')} />
                <Typography.Text type="secondary">{new Date(event.created_at).toLocaleString('zh-CN')}</Typography.Text>
              </List.Item>
            }} />
        </Card>
      </>}
    </div>
  )
}
