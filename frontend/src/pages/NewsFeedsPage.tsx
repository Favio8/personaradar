import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, App, Button, Drawer, Form, Input, Modal, Select, Space, Switch, Table, Tag, Typography } from 'antd'
import { DeleteOutlined, EditOutlined, PlusOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { DangerConfirm, PageTitle, RefreshButton, StatusTag } from '../components/Common'
import { safeHttpUrl } from '../components/safeUrl'
import type { NewsFeed, PageResult } from '../types'

type FeedForm = {
  name: string
  url: string
  homepage?: string | null
  source_kind: string
  enabled: boolean
}

type NoticeForm = {
  external_kind: 'item' | 'story'
  external_id: string
  action: 'corrected' | 'withdrawn'
  reason: string
  reference_url?: string
  confirmation: string
}

function isAihotFeed(url: string) {
  try { return new URL(url).hostname === 'aihot.news' } catch { return false }
}

export default function NewsFeedsPage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [page, setPage] = useState(1)
  const [search, setSearch] = useState('')
  const [sourceKind, setSourceKind] = useState('official_rss')
  const [editing, setEditing] = useState<NewsFeed | null | undefined>(undefined)
  const [deleting, setDeleting] = useState<NewsFeed | null>(null)
  const [form] = Form.useForm<FeedForm>()
  const [noticeFeed, setNoticeFeed] = useState<NewsFeed | null>(null)
  const [noticeForm] = Form.useForm<NoticeForm>()
  const feedUrl = Form.useWatch('url', form)
  const notice = useMutation({
    mutationFn: (values: NoticeForm) => api('/api/admin/news-source-notices', {
      method: 'POST', body: JSON.stringify({ ...values, provider: 'aihot', reference_url: values.reference_url || null }),
    }),
    onSuccess: () => {
      message.success('来源通知已记录，相关资讯、主题和热点已失效')
      setNoticeFeed(null)
      queryClient.invalidateQueries({ queryKey: ['news-feeds'] })
      queryClient.invalidateQueries({ queryKey: ['hot'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const query = useQuery({
    queryKey: ['news-feeds', page, search, sourceKind],
    queryFn: () =>
      api<PageResult<NewsFeed>>(
        `/api/admin/news-feeds${queryString({ page, page_size: 50, search, source_kind: sourceKind })}`,
      ),
  })

  const save = useMutation({
    mutationFn: (values: FeedForm) => {
      const body = {
        ...values,
        homepage: values.homepage || null,
        source_kind: values.source_kind || 'official_rss',
      }
      return editing
        ? api<NewsFeed>(`/api/admin/news-feeds/${editing.id}`, {
            method: 'PATCH',
            body: JSON.stringify(body),
          })
        : api<NewsFeed>('/api/admin/news-feeds', {
            method: 'POST',
            body: JSON.stringify(body),
          })
    },
    onSuccess: () => {
      message.success(editing ? '资讯源已更新' : '资讯源已添加')
      setEditing(undefined)
      form.resetFields()
      queryClient.invalidateQueries({ queryKey: ['news-feeds'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const toggle = useMutation({
    mutationFn: (feed: NewsFeed) =>
      api<NewsFeed>(`/api/admin/news-feeds/${feed.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ enabled: !feed.enabled }),
      }),
    onSuccess: (feed) => {
      message.success(feed.enabled ? '已启用该资讯源' : '已停用该资讯源')
      queryClient.invalidateQueries({ queryKey: ['news-feeds'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const remove = useMutation({
    mutationFn: (feed: NewsFeed) =>
      api<void>(`/api/admin/news-feeds/${feed.id}`, {
        method: 'DELETE',
        body: JSON.stringify({ confirmation: feed.name || feed.url }),
      }),
    onSuccess: () => {
      message.success('资讯源已删除')
      setDeleting(null)
      queryClient.invalidateQueries({ queryKey: ['news-feeds'] })
    },
    onError: (error: Error) => message.error(error.message),
  })

  const openEditor = (feed: NewsFeed | null) => {
    setEditing(feed)
    form.resetFields()
    form.setFieldsValue(
      feed
        ? {
            name: feed.name,
            url: feed.url,
            homepage: feed.homepage,
            source_kind: feed.source_kind,
            enabled: feed.enabled,
          }
        : { source_kind: 'official_rss', enabled: true },
    )
  }

  return (
    <>
      <PageTitle
        title="资讯源"
        description="维护官方 AI RSS 目录；启用的源会入库，并作为成员未自定义时的默认勾选。成员自建源单独筛选。"
        extra={
          <>
            <RefreshButton onClick={() => query.refetch()} loading={query.isFetching} />
            <Button type="primary" icon={<PlusOutlined />} onClick={() => openEditor(null)}>
              添加源
            </Button>
          </>
        }
      />
      <div className="table-toolbar">
        <Input.Search
          allowClear
          placeholder="搜索名称或 RSS 地址"
          onSearch={(value) => {
            setSearch(value)
            setPage(1)
          }}
          style={{ width: 360 }}
        />
        <Select
          value={sourceKind}
          style={{ width: 160 }}
          options={[
            { value: 'official_rss', label: '官方源' },
            { value: 'member_rss', label: '成员添加' },
            { value: 'lab_material', label: '方向供稿' },
            { value: 'all', label: '全部' },
          ]}
          onChange={(value) => {
            setSourceKind(value)
            setPage(1)
          }}
        />
      </div>
      <Table<NewsFeed>
        rowKey="id"
        loading={query.isPending}
        dataSource={query.data?.items}
        scroll={{ x: 1100 }}
        pagination={{
          current: page,
          pageSize: 50,
          total: query.data?.total,
          showTotal: (total) => `共 ${total} 个资讯源`,
          onChange: setPage,
        }}
        columns={[
          {
            title: '名称',
            dataIndex: 'name',
            width: 220,
            render: (value, row) => (
              <div className="primary-cell">
                <b>{value}</b>
                {row.url === 'https://aihot.news/feed.xml' && <Tag color="blue">含论文分类</Tag>}
                <span>
                  {row.source_kind === 'lab_material' ? <Tag color="cyan">方向供稿</Tag> : row.source_kind === 'member_rss' ? (
                    <Tag color="purple">成员添加</Tag>
                  ) : (
                    <Tag>官方</Tag>
                  )}
                </span>
              </div>
            ),
          },
          {
            title: 'RSS',
            dataIndex: 'url',
            ellipsis: true,
            render: (value, row) => {
              const safeUrl = safeHttpUrl(row.homepage) ?? safeHttpUrl(value)
              return safeUrl ? (
                <Typography.Link href={safeUrl} target="_blank" rel="noopener noreferrer">
                  {value}
                </Typography.Link>
              ) : (
                <Typography.Text>{value}</Typography.Text>
              )
            },
          },
          {
            title: '状态',
            dataIndex: 'enabled',
            width: 110,
            render: (value) => <StatusTag status={value ? 'enabled' : 'disabled'} />,
          },
          {
            title: '最近抓取',
            dataIndex: 'last_fetched_at',
            width: 170,
            render: (value) => (value ? dayjs(value).format('YYYY-MM-DD HH:mm') : '—'),
          },
          {
            title: '来源健康',
            width: 240,
            render: (_, row) => <Space orientation="vertical" size={0}>
              <span>成功：{row.last_success_at ? dayjs(row.last_success_at).format('MM-DD HH:mm') : '尚未成功'}</span>
              <span>下次：{row.next_fetch_at ? dayjs(row.next_fetch_at).format('MM-DD HH:mm') : '待调度'}</span>
              <span>连续失败 {row.fetch_failures ?? 0} 次{row.etag ? ' · 已启用条件请求' : ''}</span>
              <span>近七天参与同事实归并 {row.recent_grouped_items ?? 0} 条</span>
              {row.url.includes('/category/paper.xml') && <Typography.Text type="secondary">与总精选重叠，展示时去重</Typography.Text>}
            </Space>,
          },
          {
            title: '最近错误',
            dataIndex: 'last_error',
            ellipsis: true,
            render: (value) =>
              value ? (
                <Tag color="error" title={value}>
                  {value}
                </Tag>
              ) : (
                <Typography.Text type="secondary">—</Typography.Text>
              ),
          },
          {
            title: '操作',
            key: 'actions',
            fixed: 'right',
            width: 240,
            render: (_, row) => (
              <Space>
                <Switch
                  size="small"
                  checked={row.enabled}
                  loading={toggle.isPending}
                  onChange={() => toggle.mutate(row)}
                />
                <Button
                  type="text"
                  icon={<EditOutlined />}
                  title="编辑"
                  disabled={row.source_kind === 'lab_material'}
                  onClick={() => openEditor(row)}
                />
                <Button
                  type="text"
                  danger
                  icon={<DeleteOutlined />}
                  title="永久删除"
                  onClick={() => setDeleting(row)}
                />
                {isAihotFeed(row.url) && <Button size="small" onClick={() => {
                  noticeForm.resetFields()
                  noticeForm.setFieldsValue({ external_kind: 'item', action: 'corrected' })
                  setNoticeFeed(row)
                }}>记录更正/撤回</Button>}
              </Space>
            ),
          },
        ]}
      />
      <Drawer
        title={editing ? '编辑资讯源' : '添加资讯源'}
        open={editing !== undefined}
        onClose={() => setEditing(undefined)}
        width={520}
        extra={
          <Button type="primary" onClick={() => form.submit()} loading={save.isPending}>
            保存
          </Button>
        }
      >
        <Form
          form={form}
          layout="vertical"
          onFinish={(values) => save.mutate(values)}
          requiredMark="optional"
        >
          <Form.Item name="name" label="名称" rules={[{ required: true, message: '请输入名称' }]}>
            <Input maxLength={255} />
          </Form.Item>
          <Form.Item
            name="url"
            label="RSS 地址"
            rules={[{ required: true, message: '请输入 RSS 地址' }, { type: 'url' }]}
          >
            <Input placeholder="https://" />
          </Form.Item>
          {feedUrl?.includes('/feed/category/paper.xml') && <Alert type="info" showIcon message="论文分类与总精选重叠；允许订阅，展示时会去重。" />}
          <Form.Item name="homepage" label="主页" rules={[{ type: 'url' }]}>
            <Input placeholder="可选" />
          </Form.Item>
          <Form.Item name="source_kind" label="来源类型">
            <Input disabled />
          </Form.Item>
          <Form.Item name="enabled" label="启用抓取" valuePropName="checked">
            <Switch checkedChildren="启用" unCheckedChildren="停用" />
          </Form.Item>
        </Form>
      </Drawer>
      <Modal title="记录来源更正/撤回" open={!!noticeFeed}
        onCancel={() => setNoticeFeed(null)} onOk={() => noticeForm.submit()}
        okText="确认记录" confirmLoading={notice.isPending}>
        <Alert type="warning" showIcon style={{ marginBottom: 16 }} message="相关旧摘要将隐藏，并停止新投递和追问。已发出的飞书卡片无法自动召回。" />
        <Form form={noticeForm} layout="vertical" onFinish={values => notice.mutate(values)}>
          <Form.Item name="external_kind" label="资料类型" rules={[{ required: true }]}>
            <Select options={[{ value: 'item', label: '资讯条目' }, { value: 'story', label: '事件综述' }]} />
          </Form.Item>
          <Form.Item name="external_id" label="AIHOT 条目或事件 ID" rules={[{ required: true }]}>
            <Input maxLength={255} />
          </Form.Item>
          <Form.Item name="action" label="动作" rules={[{ required: true }]}>
            <Select options={[{ value: 'corrected', label: '更正' }, { value: 'withdrawn', label: '撤回' }]} />
          </Form.Item>
          <Form.Item name="reason" label="原因" rules={[{ required: true }]}><Input.TextArea maxLength={2000} /></Form.Item>
          <Form.Item name="reference_url" label="通知链接" rules={[{ type: 'url' }]}><Input /></Form.Item>
          <Form.Item name="confirmation" label="再次输入相同 ID 确认" dependencies={['external_id']}
            rules={[{ required: true }, ({ getFieldValue }) => ({ validator(_, value) {
              return value === getFieldValue('external_id') ? Promise.resolve() : Promise.reject(new Error('两次 ID 必须一致'))
            } })]}><Input maxLength={255} /></Form.Item>
        </Form>
      </Modal>
      {deleting && (
        <DangerConfirm
          open
          title="永久删除资讯源"
          description="该源下已抓取的资讯条目也会一并删除，此操作无法撤销。"
          expected={deleting.name || deleting.url}
          loading={remove.isPending}
          onCancel={() => setDeleting(null)}
          onConfirm={() => remove.mutate(deleting)}
        />
      )}
    </>
  )
}
