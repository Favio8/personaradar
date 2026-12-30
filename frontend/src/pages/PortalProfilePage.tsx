import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  App,
  Button,
  Card,
  Drawer,
  Empty,
  Form,
  Input,
  List,
  Modal,
  Select,
  Space,
  Spin,
  Switch,
  Tabs,
  Tag,
  Typography,
} from 'antd'
import {
  CompassOutlined,
  DeleteOutlined,
  PlusOutlined,
  SaveOutlined,
} from '@ant-design/icons'
import { useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import { guardedProfileNavigation } from '../components/profileNavigation'
import { safeHttpUrl } from '../components/safeUrl'
import PortalResearchDirectionsPage, { ProfileSummary } from './PortalResearchDirectionsPage'
import type {
  AcademicProfile,
  MemberNewsFeedOption,
  MemberNewsFeedsResponse,
  PortalFollow,
  PortalFollowMatch,
  PortalFollowSubmission,
  PortalProfileBundle,
} from '../types'

interface ProfileFormValues {
  classic_enabled: boolean
  research_direction: string
  keywords: string[]
  negative_keywords: string[]
}

const TAB_KEYS = ['directions', 'preferences', 'follows'] as const
type TabKey = (typeof TAB_KEYS)[number]
type EditableProfile = NonNullable<PortalProfileBundle['profile']>

function ProfileEditor({
  profile,
  hasConfirmed,
  directionsEnabled,
}: {
  profile: EditableProfile
  hasConfirmed: boolean
  directionsEnabled: boolean
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [form] = Form.useForm<ProfileFormValues>()

  useEffect(() => {
    form.setFieldsValue({
      classic_enabled: profile.classic_enabled ?? true,
      research_direction: profile.research_direction,
      keywords: profile.keywords,
      negative_keywords: profile.negative_keywords,
    })
  }, [form, profile])

  const save = useMutation({
    mutationFn: (values: ProfileFormValues) => {
      const payload: Record<string, unknown> = {
        classic_enabled: values.classic_enabled,
        keywords: values.keywords,
        negative_keywords: values.negative_keywords,
      }
      // Once a direction version is confirmed, the legacy text field must not
      // overwrite it (PRD 3.6). Keywords/global exclusions stay independent.
      if (!hasConfirmed) payload.research_direction = values.research_direction
      return api('/api/member/profile', {
        method: 'PUT',
        body: JSON.stringify(payload),
      })
    },
    onSuccess: () => {
      message.success('偏好已保存，立即对后续推荐生效')
      queryClient.invalidateQueries({ queryKey: ['portal-profile-bundle'] })
      queryClient.invalidateQueries({ queryKey: ['portal-profiles'] })
      queryClient.invalidateQueries({ queryKey: ['portal-overview'] })
      queryClient.invalidateQueries({ queryKey: ['academic-profile'] })
    },
    onError: (error: Error) => message.error(error.message),
  })

  return (
    <Card title="论文推荐偏好">
      <Form<ProfileFormValues> name={'portal-preferences-' + profile.member_profile_id} form={form} layout="vertical" onFinish={(values) => save.mutate(values)}>
      {!hasConfirmed && (profile.research_direction || !directionsEnabled) ? (
        <>
          <Form.Item
            name="research_direction"
            label="原有研究描述"
            extra="继续参与现有推荐；确认新的研究方向后，会改用你确认的版本。"
          >
            <Input.TextArea rows={3} maxLength={4000} showCount placeholder="例如：基于深度学习的医学影像分割" />
          </Form.Item>
        </>
      ) : null}
        <Form.Item name="keywords" label="额外感兴趣的关键词（选填）" extra="回车添加；保存后同步到你所在的各个群。">
          <Select mode="tags" open={false} suffixIcon={null} placeholder="例如 diffusion model、蛋白质结构预测" />
        </Form.Item>
        <Form.Item
          name="negative_keywords"
          label="所有方向都不想看的主题（选填）"
          extra="对你的所有方向生效。只针对某个方向的排除，请在该方向内填写。"
        >
          <Select mode="tags" open={false} suffixIcon={null} placeholder="不感兴趣的主题" />
        </Form.Item>
        {profile.classic_available && <Form.Item name="classic_enabled" label="接收每周经典回顾" valuePropName="checked" extra="每周一随所在群早间论文清单推荐，每人每群一篇，使用独立额度。">
          <Switch />
        </Form.Item>}
        <Button type="primary" htmlType="submit" icon={<SaveOutlined aria-hidden />} loading={save.isPending}>
          保存偏好
        </Button>
      </Form>
    </Card>
  )
}

type PaperSourcesDraft = {
  semantic_scholar: boolean
  pubmed: boolean
  openalex: boolean
}

function PaperSourcesEditor({
  sources,
}: {
  sources: PortalProfileBundle['paper_sources']
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState<PaperSourcesDraft | null>(null)
  const s2 = draft ? draft.semantic_scholar : sources.semantic_scholar
  const pubmed = draft ? draft.pubmed : sources.pubmed
  const openalex = draft ? draft.openalex : (sources.openalex ?? true)
  const updateDraft = (patch: Partial<PaperSourcesDraft>) => {
    setDraft({ semantic_scholar: s2, pubmed, openalex, ...patch })
  }
  const save = useMutation({
    mutationFn: (values: PaperSourcesDraft) =>
      api('/api/member/paper-sources', {
        method: 'PUT',
        body: JSON.stringify({
          arxiv: true,
          semantic_scholar: values.semantic_scholar,
          pubmed: values.pubmed,
          openalex: values.openalex,
        }),
      }),
    onSuccess: async () => {
      message.success('论文源偏好已保存')
      try {
        await queryClient.invalidateQueries({ queryKey: ['portal-profile-bundle'] })
      } finally {
        setDraft(null)
      }
    },
    onError: (error: Error) => message.error(error.message),
  })
  if (!sources.editable) return null
  return (
    <Card title="论文源" style={{ marginTop: 16 }}>
      <Space direction="vertical" size={10} style={{ width: '100%' }}>
        <Alert
          type="info"
          showIcon
          message={sources.customized ? '已自定义论文源' : '当前跟随群默认论文源'}
          description="arXiv 始终启用；关闭的源不会参与你的匹配。"
        />
        <div className="rd-follow-row">
          <Space>
            <Typography.Text strong>arXiv</Typography.Text>
            <Tag color="green">始终启用</Tag>
          </Space>
          <Switch checked disabled />
        </div>
        <div className="rd-follow-row">
          <Typography.Text strong>Semantic Scholar</Typography.Text>
          <Switch checked={s2} onChange={semantic_scholar => updateDraft({ semantic_scholar })} aria-label="启用 Semantic Scholar" />
        </div>
        {sources.openalex !== undefined && <div className="rd-follow-row">
          <Space><Typography.Text strong>OpenAlex</Typography.Text>{!sources.openalex_available && <Tag>服务待启用</Tag>}</Space>
          <Switch checked={openalex} onChange={value => updateDraft({ openalex: value })} aria-label="启用 OpenAlex" disabled={!sources.openalex_available} />
        </div>}
        <div className="rd-follow-row">
          <Typography.Text strong>PubMed</Typography.Text>
          <Switch checked={pubmed} onChange={value => updateDraft({ pubmed: value })} aria-label="启用 PubMed" />
        </div>
        <Button type="primary" icon={<SaveOutlined />} loading={save.isPending} onClick={() => save.mutate({ semantic_scholar: s2, pubmed, openalex })}>
          保存论文源
        </Button>
      </Space>
    </Card>
  )
}

function NewsFeedsEditor() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [enabled, setEnabled] = useState<Record<number, boolean>>({})
  const [addName, setAddName] = useState('')
  const [addUrl, setAddUrl] = useState('')
  const query = useQuery({
    queryKey: ['portal-news-feeds'],
    queryFn: () => api<MemberNewsFeedsResponse>('/api/member/news-feeds'),
  })

  const save = useMutation({
    mutationFn: (payload: {
      feeds: { feed_id: number; enabled: boolean }[]
      add_url?: string
      add_name?: string
      reset_to_default?: boolean
    }) =>
      api<MemberNewsFeedsResponse>('/api/member/news-feeds', {
        method: 'PUT',
        body: JSON.stringify(payload),
      }),
    onSuccess: (data, variables) => {
      message.success(variables.reset_to_default ? '已恢复后台默认资讯源' : '资讯源已保存')
      setAddName('')
      setAddUrl('')
      setEnabled({})
      queryClient.setQueryData(['portal-news-feeds'], data)
      queryClient.invalidateQueries({ queryKey: ['portal-overview'] })
    },
    onError: (error: Error) => message.error(error.message),
  })

  if (query.isPending) return <Card><Spin /></Card>
  if (query.isError) {
    return (
      <Alert
        type="error"
        showIcon
        message="加载资讯源失败"
        description={(query.error as Error).message}
      />
    )
  }

  const data = query.data
  const items = data.items

  const persist = (reset = false) => {
    save.mutate({
      feeds: items.map((item) => ({ feed_id: item.id, enabled: enabled[item.id] ?? item.enabled })),
      add_url: addUrl.trim() || undefined,
      add_name: addName.trim() || undefined,
      reset_to_default: reset,
    })
  }

  return (
    <Card title="资讯源" style={{ marginTop: 16 }}>
      {data.customized ? (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message="你已自定义资讯源"
          description="资讯推荐资格按你的勾选检查，群级绑定来源沿用该群订阅。后台停用的来源不会继续参与推荐。"
        />
      ) : (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message="当前跟随管理台默认资讯源"
          description="未保存前继承后台启用的默认来源；保存后按你的勾选检查推荐资格。方向人工供稿还需要符合所属方向的成员资格。"
        />
      )}
      {items.length === 0 ? (
        <Empty description="还没有可用的资讯源" />
      ) : (
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          {items.map((item: MemberNewsFeedOption) => (
            <div
              key={item.id}
              style={{ display: 'flex', justifyContent: 'space-between', gap: 12, alignItems: 'flex-start' }}
            >
              <div>
                <Space wrap>
                  <Typography.Text strong>{item.name}</Typography.Text>
                  {item.source_kind === 'lab_material' ? <Tag color="cyan">方向供稿</Tag> : item.is_member_added ? <Tag color="purple">自己添加</Tag> : <Tag>官方</Tag>}
                  {!item.feed_enabled && <Tag>后台已停用</Tag>}
                </Space>
                <div>
                  {(() => {
                    const feedHref = safeHttpUrl(item.homepage) ?? safeHttpUrl(item.url)
                    return feedHref ? (
                      <Typography.Link href={feedHref} target="_blank" rel="noopener noreferrer">
                        {item.url}
                      </Typography.Link>
                    ) : (
                      <Typography.Text type="secondary">{item.url}</Typography.Text>
                    )
                  })()}
                </div>
              </div>
              <Switch
                aria-label={'订阅 ' + item.name}
                disabled={save.isPending}
                checked={enabled[item.id] ?? item.enabled}
                onChange={(value) => setEnabled((prev) => ({ ...prev, [item.id]: value }))}
              />
            </div>
          ))}
        </Space>
      )}
      <Form layout="vertical" style={{ marginTop: 16 }}>
        <Form.Item label="添加 RSS" extra="已在目录中的地址只会加入订阅；新地址会进入抓取白名单。">
          <Space.Compact style={{ width: '100%' }}>
            <Input
              placeholder="名称（可选）"
              value={addName}
              onChange={(event) => setAddName(event.target.value)}
              style={{ width: '30%' }}
            />
            <Input
              placeholder="https://example.com/rss.xml"
              value={addUrl}
              onChange={(event) => setAddUrl(event.target.value)}
            />
          </Space.Compact>
        </Form.Item>
        <Space wrap>
          <Button type="primary" icon={<SaveOutlined />} loading={save.isPending} onClick={() => persist(false)}>
            保存资讯源
          </Button>
          <Button disabled={!data.customized} loading={save.isPending} onClick={() => persist(true)}>
            恢复后台默认
          </Button>
        </Space>
      </Form>
    </Card>
  )
}

const followKindLabels: Record<PortalFollow['kind'], string> = {
  author: '作者',
  venue: '会议/期刊',
  source: '实验室/网站/RSS',
}

function FollowRow({
  item,
  onToggle,
  onDelete,
  onSubmit,
  busy,
}: {
  item: PortalFollow
  onToggle: (enabled: boolean) => void
  onDelete: () => void
  onSubmit: () => void
  busy: boolean
}) {
  return (
    <div className="rd-follow-row">
      <div>
        <Space wrap>
          <Typography.Text strong>{item.display_name}</Typography.Text>
          <Tag>{followKindLabels[item.kind]}</Tag>
          {item.name_only && <Tag color="orange">仅姓名匹配</Tag>}
          {item.feed_id != null && <Tag color="blue">RSS #{item.feed_id}</Tag>}
          {item.metadata.web_watch === true && <Tag color="purple">网页监控</Tag>}
        </Space>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {item.kind === 'venue' ? `规范化：${item.canonical_key}` : item.canonical_key}
            {item.aliases.length > 0 ? ` · 别名：${item.aliases.join('、')}` : ''}
          </Typography.Text>
        </div>
      </div>
      <Space>
        <Button size="small" onClick={onSubmit} disabled={busy}>
          提交群级
        </Button>
        <Switch
          aria-label={`启用 ${item.display_name}`}
          checked={item.enabled}
          disabled={busy}
          onChange={onToggle}
        />
        <Button
          size="small"
          danger
          icon={<DeleteOutlined />}
          disabled={busy}
          onClick={onDelete}
        >
          取消
        </Button>
      </Space>
    </div>
  )
}

function FollowsEditor({
  enabled,
  chats,
}: {
  enabled: boolean
  chats: PortalProfileBundle['chats']
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [submitTarget, setSubmitTarget] = useState<PortalFollow | null>(null)
  const [form] = Form.useForm<{
    kind: PortalFollow['kind']
    display_name: string
    feed_url?: string
    homepage?: string
    s2_author_id?: string
  }>()
  const [submitForm] = Form.useForm<{ chat_id: string; reason?: string }>()
  const followsQuery = useQuery({
    queryKey: ['portal-follows'],
    queryFn: () => api<{ items: PortalFollow[] }>('/api/member/follows'),
    enabled,
  })
  const matchesQuery = useQuery({
    queryKey: ['portal-follow-matches'],
    queryFn: () =>
      api<{ items: PortalFollowMatch[] }>('/api/member/follows/matches?days=90&limit=30'),
    enabled,
  })
  const mySubmissionsQuery = useQuery({
    queryKey: ['portal-follow-submissions'],
    queryFn: () =>
      api<{ items: PortalFollowSubmission[] }>('/api/member/follow-submissions'),
    enabled,
  })
  const reviewQuery = useQuery({
    queryKey: ['portal-follow-reviews'],
    queryFn: () =>
      api<{ items: PortalFollowSubmission[] }>(
        '/api/member/follow-submissions/review',
      ),
    enabled,
  })
  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['portal-follows'] })
    queryClient.invalidateQueries({ queryKey: ['portal-follow-matches'] })
    queryClient.invalidateQueries({ queryKey: ['portal-follow-submissions'] })
    queryClient.invalidateQueries({ queryKey: ['portal-follow-reviews'] })
    queryClient.invalidateQueries({ queryKey: ['portal-profile-bundle'] })
    queryClient.invalidateQueries({ queryKey: ['portal-profiles'] })
    queryClient.invalidateQueries({ queryKey: ['portal-overview'] })
    queryClient.invalidateQueries({ queryKey: ['portal-news-feeds'] })
  }
  const create = useMutation({
    mutationFn: (values: {
      kind: PortalFollow['kind']
      display_name: string
      feed_url?: string
      homepage?: string
      s2_author_id?: string
    }) =>
      api<{ warnings: string[] }>('/api/member/follows', {
        method: 'POST',
        body: JSON.stringify({
          kind: values.kind,
          display_name: values.display_name.trim(),
          feed_url: values.feed_url?.trim() || undefined,
          homepage: values.homepage?.trim() || undefined,
          s2_author_id: values.s2_author_id?.trim() || undefined,
        }),
      }),
    onSuccess: (data) => {
      const warnings = data.warnings ?? []
      if (warnings.length > 0) message.warning(warnings.join('；'))
      else message.success('已添加关注')
      form.resetFields()
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const update = useMutation({
    mutationFn: ({ id, enabled: next }: { id: number; enabled: boolean }) =>
      api(`/api/member/follows/${id}`, {
        method: 'PATCH',
        body: JSON.stringify({ enabled: next }),
      }),
    onSuccess: invalidate,
    onError: (error: Error) => message.error(error.message),
  })
  const remove = useMutation({
    mutationFn: (id: number) =>
      api(`/api/member/follows/${id}`, { method: 'DELETE' }),
    onSuccess: invalidate,
    onError: (error: Error) => message.error(error.message),
  })
  const submitGroup = useMutation({
    mutationFn: (values: { chat_id: string; reason?: string }) =>
      api(`/api/member/follows/${submitTarget?.follow_id}/submit`, {
        method: 'POST',
        body: JSON.stringify({
          chat_id: values.chat_id,
          reason: values.reason?.trim() || undefined,
        }),
      }),
    onSuccess: () => {
      message.success('已提交群级关注，等待管理员或方向负责人审核')
      setSubmitTarget(null)
      submitForm.resetFields()
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const review = useMutation({
    mutationFn: (values: { id: number; approve: boolean }) =>
      api(`/api/member/follow-submissions/${values.id}/review`, {
        method: 'POST',
        body: JSON.stringify({ approve: values.approve }),
      }),
    onSuccess: (_data, values) => {
      message.success(values.approve ? '已通过' : '已驳回')
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })

  if (!enabled) {
    return <Alert type="info" showIcon message="个人关注来源功能尚未开启" />
  }
  if (followsQuery.isPending) return <Card><Spin /></Card>
  if (followsQuery.isError) {
    return (
      <Alert
        type="error"
        showIcon
        message="加载关注来源失败"
        description={(followsQuery.error as Error).message}
      />
    )
  }
  const items = followsQuery.data.items
  const groups: Array<{ kind: PortalFollow['kind']; title: string }> = [
    { kind: 'author', title: '关注作者' },
    { kind: 'venue', title: '关注会议/期刊' },
    { kind: 'source', title: '关注实验室/网站/RSS' },
  ]
  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      <Card title="添加关注来源">
        <Form
          form={form}
          layout="vertical"
          initialValues={{ kind: 'author' }}
          onFinish={(values) => {
            if (
              values.kind === 'source' &&
              !values.feed_url?.trim() &&
              !values.homepage?.trim()
            ) {
              message.error('请填写 RSS 地址或网站主页地址')
              return
            }
            create.mutate(values)
          }}
        >
          <Space wrap align="end" style={{ width: '100%' }}>
            <Form.Item name="kind" label="类型" style={{ minWidth: 160 }}>
              <Select
                options={groups.map((group) => ({
                  value: group.kind,
                  label: group.title,
                }))}
              />
            </Form.Item>
            <Form.Item
              name="display_name"
              label="名称"
              rules={[{ required: true, message: '请填写名称' }]}
              style={{ minWidth: 220, flex: 1 }}
            >
              <Input placeholder="作者姓名 / 会议或期刊名 / 实验室名称" />
            </Form.Item>
            <Form.Item noStyle shouldUpdate>
              {({ getFieldValue }) =>
                getFieldValue('kind') === 'source' ? (
                  <>
                    <Form.Item
                      name="feed_url"
                      label="RSS / Atom 地址（选填）"
                      style={{ minWidth: 260, flex: 1 }}
                    >
                      <Input placeholder="https://example.com/feed.xml" />
                    </Form.Item>
                    <Form.Item
                      name="homepage"
                      label="网站主页（无 RSS 时填写）"
                      style={{ minWidth: 260, flex: 1 }}
                    >
                      <Input placeholder="https://example.com/news" />
                    </Form.Item>
                  </>
                ) : null
              }
            </Form.Item>
            <Form.Item name="s2_author_id" label="S2 作者 ID（选填）" style={{ minWidth: 200 }}>
              <Input placeholder="用于减少同名作者误配" />
            </Form.Item>
            <Form.Item>
              <Button type="primary" htmlType="submit" icon={<PlusOutlined />} loading={create.isPending}>
                添加
              </Button>
            </Form.Item>
          </Space>
        </Form>
      </Card>
      {groups.map((group) => {
        const groupItems = items.filter((item) => item.kind === group.kind)
        return (
          <Card key={group.kind} title={`${group.title}（${groupItems.length}）`}>
            {groupItems.length === 0 ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无关注" />
            ) : (
              <Space direction="vertical" size={12} style={{ width: '100%' }}>
                {groupItems.map((item) => (
                  <FollowRow
                    key={item.follow_id}
                    item={item}
                    busy={update.isPending || remove.isPending}
                    onToggle={(next) =>
                      update.mutate({ id: item.follow_id, enabled: next })
                    }
                    onDelete={() => remove.mutate(item.follow_id)}
                    onSubmit={() => {
                      setSubmitTarget(item)
                      submitForm.resetFields()
                      submitForm.setFieldsValue({ chat_id: chats[0]?.chat_id })
                    }}
                  />
                ))}
              </Space>
            )}
          </Card>
        )
      })}
      <Card title="我的提交">
        {(mySubmissionsQuery.data?.items.length ?? 0) === 0 ? (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有提交过群级关注" />
        ) : (
          <List
            size="small"
            dataSource={mySubmissionsQuery.data?.items ?? []}
            renderItem={(item) => (
              <List.Item>
                <Space wrap>
                  <Tag>{followKindLabels[item.kind]}</Tag>
                  <Typography.Text strong>{item.display_name}</Typography.Text>
                  <Typography.Text type="secondary">{item.chat_name ?? item.chat_id}</Typography.Text>
                  <Tag color={item.status === 'approved' ? 'green' : item.status === 'rejected' ? 'red' : 'orange'}>
                    {item.status === 'approved' ? '已通过' : item.status === 'rejected' ? '已驳回' : '待审核'}
                  </Tag>
                  {item.review_note && <Typography.Text type="secondary">{item.review_note}</Typography.Text>}
                </Space>
              </List.Item>
            )}
          />
        )}
      </Card>
      {(reviewQuery.data?.items.length ?? 0) > 0 && (
        <Card title="待我审核">
          <List
            size="small"
            dataSource={reviewQuery.data?.items ?? []}
            renderItem={(item) => (
              <List.Item
                actions={[
                  <Button key="approve" type="primary" size="small" onClick={() => review.mutate({ id: item.id, approve: true })}>
                    通过
                  </Button>,
                  <Button key="reject" danger size="small" onClick={() => review.mutate({ id: item.id, approve: false })}>
                    驳回
                  </Button>,
                ]}
              >
                <Space wrap>
                  <Tag>{followKindLabels[item.kind]}</Tag>
                  <Typography.Text strong>{item.display_name}</Typography.Text>
                  <Typography.Text type="secondary">{item.chat_name ?? item.chat_id}</Typography.Text>
                  <Typography.Text type="secondary">{item.requested_by_open_id}</Typography.Text>
                </Space>
              </List.Item>
            )}
          />
        </Card>
      )}
      <Modal
        title={submitTarget ? `提交「${submitTarget.display_name}」到群级` : '提交群级关注'}
        open={submitTarget !== null}
        onCancel={() => setSubmitTarget(null)}
        onOk={() => submitForm.submit()}
        confirmLoading={submitGroup.isPending}
        okText="提交"
      >
        <Form form={submitForm} layout="vertical" onFinish={(values) => submitGroup.mutate(values)}>
          <Form.Item name="chat_id" label="目标群" rules={[{ required: true, message: '请选择群' }]}>
            <Select options={chats.map((chat) => ({ value: chat.chat_id, label: chat.chat_name ?? chat.chat_id }))} />
          </Form.Item>
          <Form.Item name="reason" label="提交理由（选填）">
            <Input.TextArea rows={3} maxLength={500} showCount />
          </Form.Item>
        </Form>
      </Modal>
      <Card title="关注命中（近 90 天）">
        {matchesQuery.isPending ? (
          <Spin />
        ) : (matchesQuery.data?.items.length ?? 0) === 0 ? (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无命中" />
        ) : (
          <List
            size="small"
            dataSource={matchesQuery.data?.items ?? []}
            renderItem={(item) => (
              <List.Item>
                <Space direction="vertical" size={4} style={{ width: '100%' }}>
                  {(() => {
                    const matchUrl = safeHttpUrl(item.url)
                    return matchUrl ? (
                      <Typography.Link href={matchUrl} target="_blank" rel="noopener noreferrer" strong>
                        {item.title}
                      </Typography.Link>
                    ) : (
                      <Typography.Text strong>{item.title}</Typography.Text>
                    )
                  })()}
                  <Space wrap>
                    {item.matched_follows.map((hit) => (
                      <Tag color="green" key={`${hit.kind}:${hit.key}`}>
                        {hit.kind === 'author' ? '作者' : '会议/期刊'}：{hit.display_name}
                      </Tag>
                    ))}
                    {item.venue && <Tag>{item.venue}</Tag>}
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      {item.authors.slice(0, 4).join(', ')}
                      {item.authors.length > 4 ? ' 等' : ''}
                    </Typography.Text>
                  </Space>
                </Space>
              </List.Item>
            )}
          />
        )}
      </Card>
    </Space>
  )
}

function PreferencesPanel({
  bundle,
  hasConfirmed,
  directionsEnabled,
}: {
  bundle: PortalProfileBundle
  hasConfirmed: boolean
  directionsEnabled: boolean
}) {
  if (bundle.profile === null) {
    return (
      <div className="rd-preferences">
        <Empty
          description={
            <Typography.Text type="secondary">
              你的账号还未关联任何飞书群画像；加入群聊后即可在这里维护关键词与偏好。研究方向仍可在“我的研究方向”中先行填写。
            </Typography.Text>
          }
        />
        <PaperSourcesEditor sources={bundle.paper_sources} />
        <NewsFeedsEditor />
      </div>
    )
  }
  return (
    <div className="rd-preferences">
      <ProfileEditor
        profile={bundle.profile}
        hasConfirmed={hasConfirmed}
        directionsEnabled={directionsEnabled}
      />
      <PaperSourcesEditor sources={bundle.paper_sources} />
      <Card title="所在群（只读）" style={{ marginTop: 16 }}>
        {bundle.chats.length === 0 ? (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="尚未加入任何群" />
        ) : (
          <Space wrap>
            {bundle.chats.map((chat) => (
              <Tag color={chat.enabled ? 'green' : 'default'} key={chat.chat_id}>
                {chat.chat_name ?? chat.chat_id}
                {chat.enabled ? ' · 推送中' : ' · 已停用'}
              </Tag>
            ))}
          </Space>
        )}
        <Typography.Paragraph type="secondary" style={{ marginTop: 8, marginBottom: 0 }}>
          群内推送与配额由管理员配置；画像与关键词对所有群生效。
        </Typography.Paragraph>
      </Card>
      <NewsFeedsEditor />
    </div>
  )
}

export default function PortalProfilePage() {
  const client = useQueryClient()
  const [searchParams, setSearchParams] = useSearchParams()
  const requested = searchParams.get('tab')
  const [summaryOpen, setSummaryOpen] = useState(requested === 'summary')
  const query = useQuery({
    queryKey: ['portal-profile-bundle'],
    queryFn: () => api<PortalProfileBundle>('/api/member/profile'),
  })
  const academic = useQuery({
    queryKey: ['academic-profile'],
    queryFn: () => api<AcademicProfile>('/api/member/academic-profile'),
  })
  const hasConfirmed = academic.data?.has_confirmed_directions ?? false
  const directionsEnabled = academic.data?.enabled ?? false
  const activeTab: TabKey = TAB_KEYS.includes(requested as TabKey)
    ? (requested as TabKey)
    : directionsEnabled
      ? 'directions'
      : 'preferences'
  const changeTab = (key: string) => {
    const next = new URLSearchParams(searchParams)
    next.set('tab', key)
    guardedProfileNavigation(() => setSearchParams(next, { replace: true }))
  }

  if (query.isPending || academic.isPending) return <div className="boot-screen"><Spin size="large" /></div>
  if (query.isError) {
    return <Alert type="error" showIcon message="加载画像失败" description={(query.error as Error).message} />
  }

  const bundle = query.data

  return (
    <div>
      <PageTitle
        title="我的画像"
        description="维护账号级研究方向、关注来源与资讯偏好；画像对所有群生效"
        extra={
          <Space wrap>
          {directionsEnabled && <Button onClick={() => guardedProfileNavigation(() => setSummaryOpen(true))}>查看生效画像</Button>}
          <RefreshButton
            onClick={() => {
              guardedProfileNavigation(() => {
                void query.refetch(); void academic.refetch()
                void client.invalidateQueries({ queryKey: ['research-directions'] })
                void client.invalidateQueries({ queryKey: ['research-direction'] })
              })
            }}
            loading={query.isFetching || academic.isFetching}
          /></Space>
        }
      />
      <Tabs
        activeKey={activeTab}
        onChange={changeTab}
        destroyOnHidden
        items={[
          ...(directionsEnabled ? [{
            key: 'directions',
            label: (
              <Space size={4}>
                <CompassOutlined />
                我的研究方向
              </Space>
            ),
            children: <PortalResearchDirectionsPage embedded />,
          }] : []),
          {
            key: 'preferences',
            label: '推荐偏好',
            children: (
              <PreferencesPanel
                bundle={bundle}
                hasConfirmed={hasConfirmed}
                directionsEnabled={directionsEnabled}
              />
            ),
          },
          ...(bundle.follows_enabled ? [{
            key: 'follows',
            label: '关注来源',
            children: <FollowsEditor enabled chats={bundle.chats} />,
          }] : []),
        ]}
      />
      <Drawer title="当前生效画像" open={summaryOpen} width={720} onClose={() => {
        setSummaryOpen(false)
        if (requested === 'summary') { const next = new URLSearchParams(searchParams); next.set('tab', 'directions'); setSearchParams(next, { replace: true }) }
      }}><ProfileSummary /></Drawer>
    </div>
  )
}
