import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  App,
  Button,
  Drawer,
  Form,
  Input,
  InputNumber,
  Radio,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  TimePicker,
  Typography,
} from 'antd'
import { DeleteOutlined, EditOutlined, NotificationOutlined, PlusOutlined, SendOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { DangerConfirm, PageTitle, RefreshButton, StatusTag } from '../components/Common'
import type { Chat, DirectionTemplate, PageResult } from '../types'

const ARXIV_CATEGORY_OPTIONS = [
  'cs.AI',
  'cs.CL',
  'cs.CV',
  'cs.HC',
  'cs.IR',
  'cs.LG',
  'cs.RO',
  'eess.IV',
  'eess.SP',
  'q-bio.NC',
  'q-bio.QM',
  'stat.ML',
].map((value) => ({ value, label: value }))

type ChatForm = Omit<
  Chat,
  | 'id'
  | 'created_at'
  | 'updated_at'
  | 'push_time'
  | 'news_push_time'
  | 'push_config'
  | 'direction_config'
> & {
  push_time: dayjs.Dayjs
  news_push_time: dayjs.Dayjs
  news_enabled: boolean
  night_enabled: boolean
  night_range: [dayjs.Dayjs, dayjs.Dayjs]
  min_interval_minutes: number
  push_mode: 'group' | 'direct'
  news_push_mode: 'group' | 'direct'
  realtime_enabled: boolean
  template_id?: string
  direction_keywords: string[]
  arxiv_categories: string[]
  source_semantic_scholar: boolean
  source_pubmed: boolean
}

export default function ChatsPage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [page, setPage] = useState(1)
  const [search, setSearch] = useState('')
  const [editing, setEditing] = useState<Chat | null | undefined>(undefined)
  const [deleting, setDeleting] = useState<Chat | null>(null)
  const [digestingChatId, setDigestingChatId] = useState<number | null>(null)
  const [newsDigestingChatId, setNewsDigestingChatId] = useState<number | null>(null)
  const [form] = Form.useForm<ChatForm>()
  const query = useQuery({
    queryKey: ['chats', page, search],
    queryFn: () =>
      api<PageResult<Chat>>(`/api/admin/chats${queryString({ page, page_size: 20, search })}`),
  })
  const templates = useQuery({
    queryKey: ['direction-templates'],
    queryFn: () => api<{ items: DirectionTemplate[] }>('/api/admin/direction-templates'),
  })

  const buildDirectionConfig = (values: ChatForm) => ({
    template_id: values.template_id || undefined,
    keywords: values.direction_keywords || [],
    arxiv_categories: values.arxiv_categories || [],
    sources: {
      semantic_scholar: values.source_semantic_scholar !== false,
      pubmed: Boolean(values.source_pubmed),
    },
  })

  const save = useMutation({
    mutationFn: (values: ChatForm) => {
      const {
        night_enabled,
        night_range,
        min_interval_minutes,
        push_mode,
        news_push_mode,
        realtime_enabled,
        template_id,
        direction_keywords,
        arxiv_categories,
        source_semantic_scholar,
        source_pubmed,
        ...rest
      } = values
      const body = {
        ...rest,
        push_time: values.push_time.format('HH:mm:ss'),
        news_push_time: values.news_push_time.format('HH:mm:ss'),
        news_enabled: values.news_enabled !== false,
        push_config: {
          night_silence: {
            enabled: night_enabled,
            start: night_range?.[0]?.format('HH:mm') || '22:00',
            end: night_range?.[1]?.format('HH:mm') || '08:00',
          },
          min_interval_minutes: min_interval_minutes ?? 5,
          push_mode: push_mode || 'group',
          news_push_mode: news_push_mode || 'group',
          realtime_enabled,
        },
        direction_config: buildDirectionConfig(values),
      }
      return editing
        ? api<Chat>(`/api/admin/chats/${editing.id}`, {
            method: 'PATCH',
            body: JSON.stringify(body),
          })
        : api<Chat>('/api/admin/chats', { method: 'POST', body: JSON.stringify(body) })
    },
    onSuccess: () => {
      message.success(editing ? '群组配置已更新' : '群组已创建')
      setEditing(undefined)
      form.resetFields()
      queryClient.invalidateQueries({ queryKey: ['chats'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const remove = useMutation({
    mutationFn: (chat: Chat) =>
      api<void>(`/api/admin/chats/${chat.id}`, {
        method: 'DELETE',
        body: JSON.stringify({ confirmation: chat.chat_name || chat.chat_id }),
      }),
    onSuccess: () => {
      message.success('群组及关联数据已永久删除')
      setDeleting(null)
      queryClient.invalidateQueries({ queryKey: ['chats'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const digest = useMutation({
    mutationFn: (chat: Chat) => api(`/api/admin/chats/${chat.id}/digest`, { method: 'POST' }),
    onSuccess: () => {
      message.success('推荐任务已进入队列')
      queryClient.invalidateQueries({ queryKey: ['jobs'] })
    },
    onError: (error: Error) => message.error(error.message),
    onSettled: () => setDigestingChatId(null),
  })
  const newsDigest = useMutation({
    mutationFn: (chat: Chat) => api(`/api/admin/chats/${chat.id}/news-digest`, { method: 'POST' }),
    onSuccess: () => {
      message.success('资讯推送任务已进入队列')
      queryClient.invalidateQueries({ queryKey: ['jobs'] })
    },
    onError: (error: Error) => message.error(error.message),
    onSettled: () => setNewsDigestingChatId(null),
  })
  const applyTemplate = useMutation({
    mutationFn: ({ chatId, templateId }: { chatId: number; templateId: string }) =>
      api<Chat>(`/api/admin/chats/${chatId}/apply-template`, {
        method: 'POST',
        body: JSON.stringify({ template_id: templateId }),
      }),
    onSuccess: (chat) => {
      message.success('已应用方向模板')
      queryClient.invalidateQueries({ queryKey: ['chats'] })
      openEditor(chat)
    },
    onError: (error: Error) => message.error(error.message),
  })

  const openEditor = (chat: Chat | null) => {
    setEditing(chat)
    const night = chat?.push_config?.night_silence
    const direction = chat?.direction_config
    form.setFieldsValue(
      chat
        ? ({
            ...chat,
            push_time: dayjs(chat.push_time, 'HH:mm:ss'),
            news_push_time: dayjs(chat.news_push_time || '10:00:00', 'HH:mm:ss'),
            news_enabled: chat.news_enabled !== false,
            night_enabled: night?.enabled !== false,
            night_range: [
              dayjs(night?.start || '22:00', 'HH:mm'),
              dayjs(night?.end || '08:00', 'HH:mm'),
            ],
            min_interval_minutes: chat.push_config?.min_interval_minutes ?? 5,
            push_mode: chat.push_config?.push_mode === 'direct' ? 'direct' : 'group',
            news_push_mode: chat.push_config?.news_push_mode === 'direct' ? 'direct' : 'group',
            realtime_enabled: chat.push_config?.realtime_enabled !== false,
            template_id: direction?.template_id,
            direction_keywords: direction?.keywords || [],
            arxiv_categories: direction?.arxiv_categories || [],
            source_semantic_scholar: direction?.sources?.semantic_scholar !== false,
            source_pubmed: Boolean(direction?.sources?.pubmed),
          } as ChatForm)
        : ({
            chat_id: '',
            chat_name: null,
            tenant_key: null,
            enabled: true,
            timezone: 'Asia/Shanghai',
            push_time: dayjs('09:00:00', 'HH:mm:ss'),
            news_push_time: dayjs('10:00:00', 'HH:mm:ss'),
            news_enabled: true,
            night_enabled: true,
            night_range: [dayjs('22:00', 'HH:mm'), dayjs('08:00', 'HH:mm')],
            min_interval_minutes: 5,
            push_mode: 'group',
            news_push_mode: 'group',
            realtime_enabled: true,
            direction_keywords: [],
            arxiv_categories: [],
            source_semantic_scholar: true,
            source_pubmed: false,
          } as ChatForm),
    )
  }

  const onApplyTemplateLocal = () => {
    const templateId = form.getFieldValue('template_id') as string | undefined
    if (!templateId) {
      message.warning('请先选择方向模板')
      return
    }
    if (editing?.id) {
      applyTemplate.mutate({ chatId: editing.id, templateId })
      return
    }
    const template = templates.data?.items.find((item) => item.template_id === templateId)
    if (!template) {
      message.error('模板不存在')
      return
    }
    form.setFieldsValue({
      template_id: template.template_id,
      direction_keywords: template.keywords,
      arxiv_categories: template.arxiv_categories,
      source_semantic_scholar: template.sources?.semantic_scholar !== false,
      source_pubmed: Boolean(template.sources?.pubmed),
    })
    message.success('已填入模板，保存后生效')
  }

  return (
    <>
      <PageTitle
        title="飞书群"
        description="管理接入群组、方向 DNA、推送时间和运行状态"
        extra={
          <>
            <RefreshButton onClick={() => query.refetch()} loading={query.isFetching} />
            <Button type="primary" icon={<PlusOutlined />} onClick={() => openEditor(null)}>
              新增群组
            </Button>
          </>
        }
      />
      <div className="table-toolbar">
        <Input.Search
          allowClear
          placeholder="搜索群名称或 Chat ID"
          onSearch={(value) => {
            setSearch(value)
            setPage(1)
          }}
          style={{ width: 320 }}
        />
      </div>
      <Table<Chat>
        rowKey="id"
        loading={query.isPending}
        dataSource={query.data?.items}
        scroll={{ x: 1200 }}
        pagination={{
          current: page,
          pageSize: 20,
          total: query.data?.total,
          showTotal: (total) => `共 ${total} 个群组`,
          onChange: setPage,
        }}
        columns={[
          {
            title: '群组',
            key: 'name',
            width: 240,
            render: (_, row) => (
              <div className="primary-cell">
                <b>{row.chat_name || '未命名群组'}</b>
                <span>{row.chat_id}</span>
              </div>
            ),
          },
          {
            title: '状态',
            dataIndex: 'enabled',
            width: 90,
            render: (value) => <StatusTag status={value ? 'enabled' : 'disabled'} />,
          },
          {
            title: '方向模板',
            key: 'template',
            width: 140,
            render: (_, row) => row.direction_config?.template_id || '—',
          },
          {
            title: '群关键词',
            key: 'keywords',
            ellipsis: true,
            render: (_, row) => (row.direction_config?.keywords || []).join('、') || '—',
          },
          { title: '时区', dataIndex: 'timezone', width: 140 },
          {
            title: '论文推送',
            dataIndex: 'push_time',
            width: 100,
            render: (value) => value.slice(0, 5),
          },
          {
            title: '资讯推送',
            key: 'news_push',
            width: 120,
            render: (_, row) =>
              row.news_enabled === false ? (
                <Tag>关闭</Tag>
              ) : (
                (row.news_push_time || '10:00:00').slice(0, 5)
              ),
          },
          {
            title: '资讯方式',
            key: 'news_push_mode',
            width: 90,
            render: (_, row) =>
              row.push_config?.news_push_mode === 'direct' ? (
                <Tag color="purple">私信</Tag>
              ) : (
                <Tag>群发</Tag>
              ),
          },
          {
            title: '推送方式',
            key: 'push_mode',
            width: 100,
            render: (_, row) =>
              row.push_config?.push_mode === 'direct' ? (
                <Tag color="purple">私信</Tag>
              ) : (
                <Tag>群发</Tag>
              ),
          },
          {
            title: '更新时间',
            dataIndex: 'updated_at',
            width: 160,
            render: (value) => dayjs(value).format('YYYY-MM-DD HH:mm'),
          },
          {
            title: '操作',
            key: 'actions',
            fixed: 'right',
            width: 230,
            render: (_, row) => (
              <Space>
                <Button
                  type="text"
                  icon={<SendOutlined />}
                  title="立即推荐论文"
                  loading={digestingChatId === row.id}
                  disabled={digest.isPending && digestingChatId !== row.id}
                  onClick={() => {
                    setDigestingChatId(row.id)
                    digest.mutate(row)
                  }}
                />
                <Button
                  type="text"
                  icon={<NotificationOutlined />}
                  title="立即推资讯"
                  loading={newsDigestingChatId === row.id}
                  disabled={newsDigest.isPending && newsDigestingChatId !== row.id}
                  onClick={() => {
                    setNewsDigestingChatId(row.id)
                    newsDigest.mutate(row)
                  }}
                />
                <Button type="text" icon={<EditOutlined />} title="编辑" onClick={() => openEditor(row)} />
                <Button
                  type="text"
                  danger
                  icon={<DeleteOutlined />}
                  title="永久删除"
                  onClick={() => setDeleting(row)}
                />
              </Space>
            ),
          },
        ]}
      />
      <Drawer
        title={editing ? '编辑群组' : '新增群组'}
        open={editing !== undefined}
        onClose={() => setEditing(undefined)}
        width={560}
        extra={
          <Button type="primary" onClick={() => form.submit()} loading={save.isPending}>
            保存
          </Button>
        }
      >
        <Form form={form} layout="vertical" onFinish={(values) => save.mutate(values)} requiredMark="optional">
          <Form.Item name="chat_name" label="群组名称">
            <Input maxLength={255} />
          </Form.Item>
          <Form.Item name="chat_id" label="Chat ID" rules={[{ required: true, message: '请输入飞书 Chat ID' }]}>
            <Input disabled={Boolean(editing)} />
          </Form.Item>
          <Form.Item name="tenant_key" label="租户标识">
            <Input />
          </Form.Item>
          <Form.Item name="timezone" label="时区" rules={[{ required: true }]}>
            <Select
              showSearch
              options={['Asia/Shanghai', 'Asia/Hong_Kong', 'Asia/Tokyo', 'UTC'].map((value) => ({
                value,
              }))}
            />
          </Form.Item>
          <Form.Item name="push_time" label="论文推送时间" rules={[{ required: true }]}>
            <TimePicker format="HH:mm" minuteStep={5} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="news_push_time" label="资讯推送时间" rules={[{ required: true }]}>
            <TimePicker format="HH:mm" minuteStep={5} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="news_enabled" label="启用资讯推送" valuePropName="checked">
            <Switch checkedChildren="启用" unCheckedChildren="停用" />
          </Form.Item>
          <Form.Item name="news_push_mode" label="资讯消息发送方式" rules={[{ required: true }]}>
            <Radio.Group>
              <Radio.Button value="group">群发（群内卡片）</Radio.Button>
              <Radio.Button value="direct">私信（按成员生效源单独发）</Radio.Button>
            </Radio.Group>
          </Form.Item>
          <Typography.Paragraph type="secondary" style={{ marginTop: -8 }}>
            资讯推昨日新讯，不按研究方向卡死。群发使用后台默认官方源；私信按每位成员在门户勾选的资讯源过滤。
          </Typography.Paragraph>
          <Form.Item name="enabled" label="启用推荐" valuePropName="checked">
            <Switch checkedChildren="启用" unCheckedChildren="停用" />
          </Form.Item>

          <Typography.Title level={5} style={{ marginTop: 8 }}>
            方向 DNA（群级粗方向）
          </Typography.Title>
          <Typography.Paragraph type="secondary" style={{ marginTop: 0 }}>
            群 DNA 用于圈定候选海域；同学细方向仍通过飞书「我的方向是」设置，匹配按人打分。
          </Typography.Paragraph>
          <Form.Item name="template_id" label="方向模板">
            <Select
              allowClear
              placeholder="选择模板"
              loading={templates.isPending}
              options={(templates.data?.items || []).map((item) => ({
                value: item.template_id,
                label: `${item.label}（${item.template_id}）`,
              }))}
            />
          </Form.Item>
          <Form.Item>
            <Button onClick={onApplyTemplateLocal} loading={applyTemplate.isPending}>
              应用模板到表单
            </Button>
          </Form.Item>
          <Form.Item name="direction_keywords" label="群关键词">
            <Select mode="tags" placeholder="回车添加短语，如 event camera" tokenSeparators={[',']} />
          </Form.Item>
          <Form.Item name="arxiv_categories" label="arXiv 分类">
            <Select mode="multiple" options={ARXIV_CATEGORY_OPTIONS} placeholder="留空则由模型按成员方向选择" />
          </Form.Item>
          <Form.Item name="source_semantic_scholar" label="启用 Semantic Scholar" valuePropName="checked">
            <Switch checkedChildren="开" unCheckedChildren="关" />
          </Form.Item>
          <Form.Item name="source_pubmed" label="启用 PubMed" valuePropName="checked">
            <Switch checkedChildren="开" unCheckedChildren="关" />
          </Form.Item>

          <Typography.Title level={5} style={{ marginTop: 8 }}>
            推送方式
          </Typography.Title>
          <Form.Item name="push_mode" label="推荐消息发送方式" rules={[{ required: true }]}>
            <Radio.Group>
              <Radio.Button value="group">群发（群内卡片 + @同学）</Radio.Button>
              <Radio.Button value="direct">私信（单独发给对应同学）</Radio.Button>
            </Radio.Group>
          </Form.Item>
          <Typography.Paragraph type="secondary" style={{ marginTop: -8 }}>
            私信模式仅作用于每日推荐与实时推荐；需机器人应用对成员可见（飞书后台可用范围），
            私信发送失败时自动回退为群内卡片。周报、告警等仍发送到群。
          </Typography.Paragraph>

          <Typography.Title level={5} style={{ marginTop: 8 }}>
            推送节流
          </Typography.Title>
          <Form.Item name="night_enabled" label="夜间静默" valuePropName="checked">
            <Switch checkedChildren="开启" unCheckedChildren="关闭" />
          </Form.Item>
          <Form.Item name="night_range" label="静默时段" rules={[{ required: true, message: '请选择静默时段' }]}>
            <TimePicker.RangePicker format="HH:mm" minuteStep={5} order={false} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="min_interval_minutes" label="同群最小推送间隔（分钟）" rules={[{ required: true }]}>
            <InputNumber min={1} max={120} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="realtime_enabled" label="白天实时高分推" valuePropName="checked">
            <Switch checkedChildren="开启" unCheckedChildren="关闭" />
          </Form.Item>
          <Typography.Paragraph type="secondary">
            关闭后仅按上方每日推送时间推送一次，白天命中高分论文时不再实时推送，但仍会持续收录论文进入每日推送。系统将在推送时间前 30 分钟准备论文；静默期内卡片进入队列，次日静默结束后发送。停用群组后不会创建新的定时任务。
          </Typography.Paragraph>
        </Form>
      </Drawer>
      {deleting && (
        <DangerConfirm
          open
          title="永久删除群组"
          description="成员画像、匹配、任务与推送记录将一并删除，此操作无法撤销。"
          expected={deleting.chat_name || deleting.chat_id}
          loading={remove.isPending}
          onCancel={() => setDeleting(null)}
          onConfirm={() => remove.mutate(deleting)}
        />
      )}
    </>
  )
}
