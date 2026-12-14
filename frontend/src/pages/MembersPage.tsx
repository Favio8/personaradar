import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { App, Button, Drawer, Form, Input, Select, Space, Switch, Table, Tabs, Tag, Timeline, Tooltip, Typography } from 'antd'
import { DeleteOutlined, EditOutlined, EyeOutlined, PlusOutlined, SendOutlined, SyncOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { DangerConfirm, PageTitle, RefreshButton, StatusTag } from '../components/Common'
import { buildMemberSaveRequest, isSameEditorTarget, isSameSelectedId } from '../components/memberEditorGuard'
import type { AcademicProfileState, Chat, Member, MemberAcademicPaper, MemberAcademicProfile, MemberAcademicStatus, PageResult, ProfileData, ProfileEventItem, ProfileTopic } from '../types'

type MemberForm = Omit<Member, 'id' | 'chat_name' | 'chats' | 'created_at' | 'updated_at' | 'last_recommended_at' | 'recent_recommendation_count' | 'profile_data'>

const eventLabels: Record<string, string> = {
  admin_update: '画像更新',
  search: '搜索',
  feedback_interested: '感兴趣',
  feedback_deep_dive: '深入阅读',
  feedback_not_relevant: '不相关',
  profile_decay: '日衰减',
}

function TopicTags({ items, color }: { items?: ProfileTopic[]; color?: string }) {
  if (!items?.length) return <Typography.Text type="secondary">暂无</Typography.Text>
  return (
    <Space wrap size={[4, 4]}>
      {items.map((item) => (
        <Tag color={color} key={`${item.name}-${item.weight}`}>
          {item.name}
          <Typography.Text type="secondary" style={{ marginLeft: 4 }}>
            {item.weight.toFixed(2)}
          </Typography.Text>
        </Tag>
      ))}
    </Space>
  )
}

function ProfileLayers({ data }: { data?: ProfileData | null }) {
  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <div>
        <Typography.Text strong>显式层（explicit）</Typography.Text>
        <div style={{ marginTop: 8 }}>
          <div>方向</div>
          <TopicTags items={data?.explicit?.directions} color="blue" />
          <div style={{ marginTop: 8 }}>排除</div>
          <TopicTags items={data?.explicit?.negative_topics} />
        </div>
      </div>
      <div>
        <Typography.Text strong>推断层（inferred）</Typography.Text>
        <div style={{ marginTop: 8 }}>
          <div>方向</div>
          <TopicTags items={data?.inferred?.directions} color="green" />
          <div style={{ marginTop: 8 }}>排除</div>
          <TopicTags items={data?.inferred?.negative_topics} color="orange" />
        </div>
      </div>
      <div>
        <Typography.Text strong>临时层（temporary）</Typography.Text>
        <div style={{ marginTop: 8 }}>
          <TopicTags items={data?.temporary?.directions} color="purple" />
        </div>
      </div>
    </Space>
  )
}

const academicStatusMeta: Record<AcademicProfileState, { color?: string; label: string }> = {
  confirmed: { color: 'green', label: '已确认' },
  generating: { color: 'blue', label: '生成中' },
  failed: { color: 'red', label: '生成失败' },
  draft: { color: 'orange', label: '草稿' },
  none: { label: '未提交' },
  unbound: { label: '未绑定账号' },
}

const draftStatusLabels: Record<string, string> = {
  draft: '草稿',
  generating: '整理中',
  ready: '已整理待确认',
  failed: '整理失败',
}

function AcademicStatusTag({ status }: { status?: MemberAcademicStatus }) {
  if (!status) return <Typography.Text type="secondary">—</Typography.Text>
  const meta = academicStatusMeta[status.state] ?? { label: status.state }
  const text = status.state === 'confirmed' && status.version_no ? `${meta.label} v${status.version_no}` : meta.label
  const detail = [
    status.direction_name,
    status.confirmed_at ? `确认于 ${dayjs(status.confirmed_at).format('YYYY-MM-DD HH:mm')}` : null,
    status.generation_error ? `失败：${status.generation_error}` : null,
  ].filter(Boolean).join(' · ')
  return (
    <Tooltip title={detail || undefined}>
      <Tag color={meta.color}>{text}</Tag>
    </Tooltip>
  )
}

function PaperList({ papers, empty }: { papers?: MemberAcademicPaper[]; empty: string }) {
  if (!papers?.length) return <Typography.Text type="secondary">{empty}</Typography.Text>
  return (
    <ul style={{ margin: '4px 0 0 18px', padding: 0 }}>
      {papers.slice(0, 5).map((paper, index) => (
        <li key={`${paper.doi || paper.title || 'paper'}-${index}`}>
          {paper.title || '未命名论文'}
          {paper.year ? `（${paper.year}）` : ''}
          {paper.verified ? ' · 已核对' : ''}
          {paper.parse_status === 'failed' ? ' · 解析失败' : ''}
        </li>
      ))}
    </ul>
  )
}

function AcademicProfilePanel({ data }: { data: MemberAcademicProfile }) {
  if (!data.account) {
    return <div className="empty-state">该成员未绑定组员账号；组员需先获得账号并在门户确认研究方向。</div>
  }
  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <div>
        <Typography.Text strong>组员账号</Typography.Text>
        <div>
          学号：{data.account.username}
          {data.account.display_name ? ` · ${data.account.display_name}` : ''}
        </div>
        <Typography.Text type="secondary">
          {data.account.enabled ? '启用' : '停用'} · 最近登录{' '}
          {data.account.last_login_at ? dayjs(data.account.last_login_at).format('YYYY-MM-DD HH:mm') : '—'}
        </Typography.Text>
      </div>
      <div>
        <Typography.Text strong>当前状态</Typography.Text>
        <div style={{ marginTop: 4 }}>
          <AcademicStatusTag status={data.status} />
          {data.status.direction_name ? <span style={{ marginLeft: 8 }}>{data.status.direction_name}</span> : null}
        </div>
        {data.status.generation_error ? (
          <Typography.Text type="danger">生成失败：{data.status.generation_error}</Typography.Text>
        ) : null}
      </div>
      {data.directions.length ? (
        data.directions.map((direction) => (
          <div key={direction.id} style={{ borderTop: '1px solid var(--line, #eee)', paddingTop: 12 }}>
            <Space wrap size={[4, 4]}>
              <Typography.Text strong>{direction.name || '未命名方向'}</Typography.Text>
              {direction.is_active_primary ? <Tag color="blue">主要方向</Tag> : null}
              <Tag>{direction.relation_type === 'primary' ? '主方向' : '关注方向'}</Tag>
              <Tag color={direction.active_version ? 'green' : direction.draft_status === 'failed' ? 'red' : 'orange'}>
                {direction.active_version ? `已确认 v${direction.active_version.version_no}` : draftStatusLabels[direction.draft_status] || direction.draft_status}
              </Tag>
            </Space>
            {direction.description ? (
              <Typography.Paragraph type="secondary" style={{ marginTop: 6, marginBottom: 0 }}>
                {direction.description}
              </Typography.Paragraph>
            ) : null}
            {direction.active_version ? (
              <div style={{ marginTop: 8 }}>
                <div>
                  生效版本 v{direction.active_version.version_no} · 确认于{' '}
                  {direction.active_version.confirmed_at ? dayjs(direction.active_version.confirmed_at).format('YYYY-MM-DD HH:mm') : '—'}
                </div>
                {direction.active_version.excluded_topics?.length ? (
                  <div style={{ marginTop: 4 }}>
                    排除：
                    {direction.active_version.excluded_topics.map((topic) => (
                      <Tag key={topic} style={{ marginLeft: 4 }}>{topic}</Tag>
                    ))}
                  </div>
                ) : null}
                <div style={{ marginTop: 6 }}>
                  代表论文（{direction.active_version.papers?.length ?? 0}）：
                  <PaperList papers={direction.active_version.papers} empty="未附带代表论文" />
                </div>
              </div>
            ) : (
              <Typography.Text type="secondary">尚未确认生效版本，当前推荐仍按旧画像关键词匹配。</Typography.Text>
            )}
            <div style={{ marginTop: 8 }}>
              <Typography.Text type="secondary">
                草稿：{draftStatusLabels[direction.draft_status] || direction.draft_status} · {direction.draft.paper_count} 篇材料
              </Typography.Text>
              {direction.draft.generation_error ? (
                <div>
                  <Typography.Text type="danger">AI 整理失败：{direction.draft.generation_error}</Typography.Text>
                </div>
              ) : null}
            </div>
            {direction.tasks.length ? (
              <div style={{ marginTop: 8 }}>
                <Typography.Text type="secondary">最近生成任务：</Typography.Text>
                {direction.tasks.map((task) => (
                  <div key={task.id}>
                    {task.status} / {task.phase}
                    {task.error_code ? ` · ${task.error_code}` : ''} · {dayjs(task.created_at).format('YYYY-MM-DD HH:mm')}
                  </div>
                ))}
              </div>
            ) : null}
          </div>
        ))
      ) : (
        <div className="empty-state">该成员尚未在门户提交任何研究方向草稿。</div>
      )}
      {data.archived_count ? (
        <Typography.Text type="secondary">另有 {data.archived_count} 个已归档方向（组员可在门户恢复）。</Typography.Text>
      ) : null}
      <Typography.Text type="secondary">只读视图：修改研究方向请在组员门户的「我的研究方向」中操作。</Typography.Text>
    </Space>
  )
}

export default function MembersPage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [page, setPage] = useState(1)
  const [search, setSearch] = useState('')
  const [chatId, setChatId] = useState<string>()
  const [editing, setEditing] = useState<Member | null | undefined>(undefined)
  const [detail, setDetail] = useState<Member | null>(null)
  const [deleting, setDeleting] = useState<Member | null>(null)
  const [digestingMemberId, setDigestingMemberId] = useState<number | null>(null)
  const [form] = Form.useForm<MemberForm>()
  const query = useQuery({ queryKey: ['members', page, search, chatId], queryFn: ({ signal }) => api<PageResult<Member>>(`/api/admin/members${queryString({ page, page_size: 20, search, chat_id: chatId })}`, { signal }) })
  const chats = useQuery({ queryKey: ['chat-options'], queryFn: ({ signal }) => api<PageResult<Chat>>('/api/admin/chats?page_size=100', { signal }) })
  const events = useQuery({
    queryKey: ['member-profile-events', detail?.id],
    queryFn: ({ signal }) => api<{ items: ProfileEventItem[]; total: number }>(`/api/admin/members/${detail!.id}/profile-events?limit=50`, { signal }),
    enabled: Boolean(detail?.id),
  })
  const academicProfile = useQuery({
    queryKey: ['member-academic-profile', detail?.id],
    queryFn: ({ signal }) => api<MemberAcademicProfile>(`/api/admin/members/${detail!.id}/academic-profile`, { signal }),
    enabled: Boolean(detail?.id),
  })
  const save = useMutation({
    mutationFn: ({ memberId, values }: { memberId: number | null; values: MemberForm }) => {
      const request = buildMemberSaveRequest(memberId)
      return api(request.path, { method: request.method, body: JSON.stringify(values) })
    },
    onSuccess: (_data, { memberId }) => {
      message.success(buildMemberSaveRequest(memberId).successMessage)
      setEditing((current) => isSameEditorTarget(current, memberId) ? undefined : current)
      queryClient.invalidateQueries({ queryKey: ['members'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const remove = useMutation({
    mutationFn: (member: Member) => api<void>(`/api/admin/members/${member.id}`, { method: 'DELETE', body: JSON.stringify({ confirmation: member.name || member.open_id }) }),
    onSuccess: (_data, member) => {
      message.success('成员画像已永久删除')
      setDeleting((current) => (isSameSelectedId(current, member.id) ? null : current))
      setDetail((current) => (isSameSelectedId(current, member.id) ? null : current))
      setEditing((current) => isSameSelectedId(current, member.id) ? undefined : current)
      queryClient.invalidateQueries({ queryKey: ['members'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const digest = useMutation({
    mutationFn: (member: Member) => api(`/api/admin/members/${member.id}/digest`, { method: 'POST' }),
    onSuccess: () => { message.success('该成员的推荐任务已进入队列'); queryClient.invalidateQueries({ queryKey: ['jobs'] }) },
    onError: (error: Error) => message.error(error.message),
    onSettled: () => setDigestingMemberId(null),
  })
  const syncMembers = useMutation({
    mutationFn: (chat: Chat) => api<{ total: number; created: number; updated: number }>(`/api/admin/chats/${chat.id}/sync-members`, { method: 'POST' }),
    onSuccess: (result) => { message.success(`同步完成：群内 ${result.total} 人，新增画像 ${result.created} 个，更新昵称 ${result.updated} 个`); queryClient.invalidateQueries({ queryKey: ['members'] }) },
    onError: (error: Error) => message.error(error.message),
  })
  const selectedChat = chats.data?.items.find((chat) => chat.chat_id === chatId)
  const openEditor = (member: Member | null) => {
    if (save.isPending) return
    setEditing(member)
    form.resetFields()
    form.setFieldsValue(member ? { ...member } : { enabled: true, keywords: [], negative_keywords: [], research_direction: '' })
  }
  const closeEditor = () => {
    if (save.isPending) return
    setEditing(undefined)
    form.resetFields()
  }

  return (
    <>
      <PageTitle title="成员画像" description="维护研究方向、订阅词与排除词；系统会从搜索与反馈事件学习分层画像" extra={<><RefreshButton onClick={() => query.refetch()} loading={query.isFetching} /><Button type="primary" icon={<PlusOutlined />} onClick={() => openEditor(null)}>新增成员</Button></>} />
      <Tabs
        activeKey={chatId ?? 'all'}
        onChange={(key) => { setChatId(key === 'all' ? undefined : key); setPage(1) }}
        items={[{ key: 'all', label: '全部群组' }, ...(chats.data?.items.map((chat) => ({ key: chat.chat_id, label: chat.chat_name || chat.chat_id })) ?? [])]}
      />
      <div className="table-toolbar">
        <Space wrap>
          <Input.Search allowClear placeholder="搜索姓名、方向或 Open ID" onSearch={(value) => { setSearch(value); setPage(1) }} style={{ width: 320 }} />
          <Button icon={<SyncOutlined />} disabled={!selectedChat} loading={syncMembers.isPending} onClick={() => selectedChat && syncMembers.mutate(selectedChat)}>从飞书同步群成员</Button>
          {!selectedChat && <Typography.Text type="secondary">切换到具体群组后，可一键同步该群成员与群昵称</Typography.Text>}
        </Space>
      </div>
      <Table<Member>
        rowKey="id" loading={query.isPending} dataSource={query.data?.items} scroll={{ x: 1560 }}
        pagination={{ current: page, pageSize: 20, total: query.data?.total, showTotal: (total) => `共 ${total} 位成员`, onChange: setPage }}
        columns={[
          { title: '成员', key: 'identity', width: 220, render: (_, row) => <div className="primary-cell"><b>{row.name || '未命名成员'}</b><span>{row.open_id}</span></div> },
          { title: '所属群', key: 'chat', width: 220, render: (_, row) => (row.chats?.length ? <Space size={4} wrap>{row.chats.map(chat => <Tag color="geekblue" key={chat.chat_id}>{chat.chat_name || chat.chat_id}</Tag>)}</Space> : <Tag color="geekblue">{row.chat_name || row.chat_id}</Tag>) },
          { title: '状态', dataIndex: 'enabled', width: 85, render: (value) => <StatusTag status={value ? 'enabled' : 'disabled'} /> },
          { title: '学术画像', key: 'academic_profile', width: 120, render: (_, row) => <AcademicStatusTag status={row.academic_profile} /> },
          { title: '研究方向', dataIndex: 'research_direction', width: 280, ellipsis: true, render: (value) => value || '未设置' },
          { title: '订阅关键词', dataIndex: 'keywords', width: 300, render: (values: string[]) => values.length ? values.slice(0, 4).map((value) => <Tag key={value}>{value}</Tag>) : '—' },
          { title: '排除词', dataIndex: 'negative_keywords', width: 220, render: (values: string[]) => values.length ? values.slice(0, 3).map((value) => <Tag color="default" key={value}>{value}</Tag>) : '—' },
          { title: '近 24 小时推荐', dataIndex: 'recent_recommendation_count', width: 130, render: (value) => `${value} 篇` },
          { title: '最近推荐', dataIndex: 'last_recommended_at', width: 165, render: (value) => value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '尚未推荐' },
          { title: '更新时间', dataIndex: 'updated_at', width: 165, render: (value) => dayjs(value).format('YYYY-MM-DD HH:mm') },
          {
            title: '操作', key: 'actions', fixed: 'right', width: 190, render: (_, row) => (
              <Space>
                <Button type="text" icon={<EyeOutlined />} title="画像详情" onClick={() => setDetail(row)} />
                <Button type="text" icon={<SendOutlined />} title="给该成员推荐" loading={digestingMemberId === row.id} disabled={!row.enabled || (!row.research_direction && !row.keywords.length) || (digest.isPending && digestingMemberId !== row.id)} onClick={() => { setDigestingMemberId(row.id); digest.mutate(row) }} />
                <Button type="text" icon={<EditOutlined />} title="编辑" onClick={() => openEditor(row)} />
                <Button type="text" danger icon={<DeleteOutlined />} title="永久删除" onClick={() => setDeleting(row)} />
              </Space>
            ),
          },
        ]}
      />
      <Drawer title={editing ? '编辑成员画像' : '新增成员'} open={editing !== undefined} closable={!save.isPending} maskClosable={!save.isPending} keyboard={!save.isPending} onClose={closeEditor} width={560} extra={<Button type="primary" onClick={() => form.submit()} loading={save.isPending}>保存</Button>}>
        <Form form={form} layout="vertical" disabled={save.isPending} onFinish={(values) => { if (!save.isPending && editing !== undefined) save.mutate({ memberId: editing?.id ?? null, values }) }} requiredMark="optional">
          <Form.Item name="chat_id" label="所属群组" rules={[{ required: true }]}><Select disabled={Boolean(editing)} options={chats.data?.items.map((chat) => ({ value: chat.chat_id, label: chat.chat_name || chat.chat_id }))} /></Form.Item>
          <div className="form-grid"><Form.Item name="name" label="姓名"><Input /></Form.Item><Form.Item name="open_id" label="飞书 Open ID" rules={[{ required: true }]}><Input disabled={Boolean(editing)} /></Form.Item></div>
          <Form.Item name="user_id" label="飞书 User ID"><Input /></Form.Item>
          <Form.Item name="research_direction" label="研究方向"><Input.TextArea rows={4} maxLength={4000} showCount /></Form.Item>
          <Form.Item name="keywords" label="订阅关键词"><Select mode="tags" tokenSeparators={[',', '，', '、']} placeholder="输入后按回车" /></Form.Item>
          <Form.Item name="negative_keywords" label="排除关键词"><Select mode="tags" tokenSeparators={[',', '，', '、']} placeholder="输入后按回车" /></Form.Item>
          <Form.Item name="enabled" label="启用匹配" valuePropName="checked"><Switch checkedChildren="启用" unCheckedChildren="停用" /></Form.Item>
        </Form>
      </Drawer>
      <Drawer
        title={detail ? `${detail.name || '成员'} · 画像详情` : '画像详情'}
        open={Boolean(detail)}
        onClose={() => setDetail(null)}
        width={640}
      >
        {detail && (
          <Tabs
            items={[
              {
                key: 'layers',
                label: '分层画像',
                children: <ProfileLayers data={detail.profile_data} />,
              },
              {
                key: 'academic',
                label: '学术画像（只读）',
                children: academicProfile.isPending ? (
                  <div className="empty-state">加载学术画像中…</div>
                ) : academicProfile.data ? (
                  <AcademicProfilePanel data={academicProfile.data} />
                ) : (
                  <div className="empty-state">暂无学术画像数据</div>
                ),
              },
              {
                key: 'events',
                label: `画像演化 (${events.data?.total ?? 0})`,
                children: events.isPending ? (
                  <div className="empty-state">加载事件中…</div>
                ) : events.data?.items.length ? (
                  <Timeline
                    items={events.data.items.map((event) => ({
                      children: (
                        <div>
                          <div>
                            <b>{eventLabels[event.event_type] || event.event_type}</b>
                            <Typography.Text type="secondary" style={{ marginLeft: 8 }}>
                              {dayjs(event.created_at).format('YYYY-MM-DD HH:mm')}
                            </Typography.Text>
                          </div>
                          <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
                            {event.payload ? JSON.stringify(event.payload) : '—'}
                          </Typography.Paragraph>
                        </div>
                      ),
                    }))}
                  />
                ) : (
                  <div className="empty-state">暂无画像事件。更新研究方向、搜索论文后会出现。</div>
                ),
              },
            ]}
          />
        )}
      </Drawer>
      {deleting && <DangerConfirm open title="永久删除成员" description="成员画像以及关联匹配结果将被删除，此操作无法撤销。" expected={deleting.name || deleting.open_id} loading={remove.isPending} onCancel={() => setDeleting(null)} onConfirm={() => remove.mutate(deleting)} />}
    </>
  )
}
