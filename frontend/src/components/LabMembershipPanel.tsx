import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Card, Drawer, Form, Input, Select, Space, Tag, Typography } from 'antd'
import { api } from '../api'
import type { LabDirectionItem } from '../types'

type Profile = { overview?: string; keywords?: string[]; excluded_topics?: string[]; boundaries?: string }

export default function LabMembershipPanel({ direction, admin = false, compact = false }: { direction: LabDirectionItem; admin?: boolean; compact?: boolean }) {
  const client = useQueryClient()
  const { message } = App.useApp()
  const [editing, setEditing] = useState(false)
  const [form] = Form.useForm<Profile>()
  const base = `/api/${admin ? 'admin' : 'member'}/lab-directions/${direction.id}`
  const refresh = () => {
    client.invalidateQueries({ queryKey: ['lab-directions'] })
    client.invalidateQueries({ queryKey: ['lab-direction'] })
    client.invalidateQueries({ queryKey: ['lab-recommendation-profile'] })
  }
  const membership = useMutation({
    mutationFn: () => api(`${base}/membership`, { method: direction.joined_by_me ? 'DELETE' : 'PUT' }),
    onSuccess: () => { message.success(direction.joined_by_me ? '已退出该方向' : '已加入，将结合此方向推荐论文和资讯'); refresh() },
    onError: (e: Error) => message.error(e.message),
  })
  const save = useMutation({
    mutationFn: (values: Profile) => api(`${base}/recommendation-profile`, { method: 'PATCH', body: JSON.stringify(values) }),
    onSuccess: () => { message.success('方向推荐画像已更新'); setEditing(false); refresh() },
    onError: (e: Error) => message.error(e.message),
  })
  const rebuild = useMutation({
    mutationFn: () => api(`${base}/recommendation-profile/rebuild`, { method: 'POST' }),
    onSuccess: () => { message.success('已提交画像更新任务'); refresh() },
    onError: (e: Error) => message.error(e.message),
  })
  const profileQuery = useQuery({
    queryKey: ['lab-recommendation-profile', admin, direction.id],
    queryFn: () => api<NonNullable<LabDirectionItem['recommendation_profile']>>(`${base}/recommendation-profile`),
    enabled: !compact && !!direction.recommendation_profile,
    refetchInterval: q => ['pending', 'building'].includes(q.state.data?.status ?? '') ? 5000 : false,
  })
  const profile = profileQuery.data ?? direction.recommendation_profile
  const sourceNames = (key: string) => {
    const field = key.split(':')[0]
    if (profile?.overrides && field in profile.overrides) return '负责人修正'
    const ids = profile?.field_sources?.[key] ?? []
    return ids.map(id => id === 0 ? '方向名称与简介' : profile?.materials.find(m => m.id === id)?.title).filter(Boolean).join('；') || '方向名称与简介'
  }
  const members = <Space wrap>
    <Typography.Text type="secondary">成员 {direction.member_count ?? 0} 人</Typography.Text>
    {(direction.members ?? []).map(m => <Tag key={m.account_id}>{m.display_name}{m.is_owner ? '（负责人）' : ''}{m.is_me ? '（我）' : ''}</Tag>)}
    {compact && (direction.member_count ?? 0) > (direction.members?.length ?? 0) && <Typography.Text type="secondary">查看详情了解全部成员</Typography.Text>}
    {!admin && direction.member_count !== undefined && (direction.can_join || direction.can_leave) && <Button size={compact ? 'small' : 'middle'} type={direction.joined_by_me ? 'default' : 'primary'} loading={membership.isPending}
      onClick={event => { event.stopPropagation(); membership.mutate() }}>{direction.joined_by_me ? '退出方向' : '加入方向'}</Button>}
  </Space>
  if (compact) return direction.member_count === undefined ? null : <div style={{ marginTop: 12 }}>{members}</div>
  return <>
    {direction.member_count !== undefined && <Card size="small" title="方向成员" style={{ marginBottom: 16 }}>
      {members}<Typography.Paragraph type="secondary" style={{ marginTop: 10, marginBottom: 0 }}>可同时加入多个方向。加入后结合个人画像和方向推荐；退出不会删除已上传资料。</Typography.Paragraph>
    </Card>}
    {profile && <Card size="small" title="方向推荐画像" style={{ marginBottom: 16 }} extra={(admin || direction.can_edit) && direction.status === 'active' && <Space>
      <Button loading={rebuild.isPending} onClick={() => rebuild.mutate()}>重新提炼</Button>
      <Button onClick={() => { form.setFieldsValue(profile.payload); setEditing(true) }}>修正画像</Button>
    </Space>}>
      <Space wrap><Tag>{profile.source === 'materials' ? `生效版本 v${profile.version}` : '基于名称和简介'}</Tag>
        <Typography.Text type="secondary">采用资料 {profile.coverage.included}/{profile.coverage.total}</Typography.Text>
      </Space>
      {(profile.status === 'pending' || profile.status === 'building') && <Alert style={{ marginTop: 10 }} type="info" title="正在等待或更新方向画像，暂按当前有效内容推荐。" />}
      {profile.status === 'failed' && <Alert style={{ marginTop: 10 }} type="warning" title="自动提炼未成功，已使用方向名称、简介及人工修正。" />}
      <Typography.Paragraph style={{ marginTop: 12 }} title={`依据：${sourceNames('overview')}`}>{profile.payload.overview || direction.description}</Typography.Paragraph>
      <Space wrap>{(profile.payload.keywords ?? []).map(k => <Tag key={k} title={`依据：${sourceNames(`keywords:${k}`)}`}>{k}</Tag>)}</Space>
      {!!profile.payload.excluded_topics?.length && <p>方向边界：{profile.payload.excluded_topics.join('、')}</p>}
      {!!profile.materials.length && <Typography.Paragraph type="secondary" style={{ marginTop: 10 }}>参考资料：{profile.materials.slice(0, 6).map(m => m.title).join('；')}{profile.materials.length > 6 ? '…' : ''}</Typography.Paragraph>}
      <Typography.Text type="secondary">资料变化后自动更新并生效；负责人修正会保留。</Typography.Text>
    </Card>}
    <Drawer title="修正方向推荐画像" open={editing} onClose={() => setEditing(false)} width={560}>
      <Form form={form} layout="vertical" onFinish={v => save.mutate(v)}>
        <Form.Item name="overview" label="方向说明"><Input.TextArea rows={5} maxLength={1600} /></Form.Item>
        <Form.Item name="keywords" label="关键词"><Select mode="tags" tokenSeparators={['，', ',']} /></Form.Item>
        <Form.Item name="excluded_topics" label="本方向排除主题"><Select mode="tags" tokenSeparators={['，', ',']} /></Form.Item>
        <Form.Item name="boundaries" label="方向边界"><Input.TextArea rows={3} maxLength={1000} /></Form.Item>
        <Button type="primary" htmlType="submit" loading={save.isPending}>保存并生效</Button>
      </Form>
    </Drawer>
  </>
}
