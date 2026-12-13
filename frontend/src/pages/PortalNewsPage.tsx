import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  Alert,
  Card,
  Collapse,
  DatePicker,
  Empty,
  Input,
  List,
  Pagination,
  Space,
  Spin,
  Tabs,
  Tag,
  Typography,
} from 'antd'
import { LinkOutlined } from '@ant-design/icons'
import type { Dayjs } from 'dayjs'
import { api } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import { safeHttpUrl } from '../components/safeUrl'
import type { PageResult, PortalMe, PortalNewsItem } from '../types'

interface Filters {
  chatId: string
  q: string
  range: [Dayjs | null, Dayjs | null] | null
  page: number
  pageSize: number
}

const initialFilters: Filters = { chatId: '', q: '', range: null, page: 1, pageSize: 20 }

export default function PortalNewsPage({ embedded = false }: { embedded?: boolean }) {
  const [filters, setFilters] = useState<Filters>(initialFilters)
  const [search, setSearch] = useState('')

  const meQuery = useQuery({ queryKey: ['portal-me'], enabled: !embedded, queryFn: () => api<PortalMe>('/api/member/auth/me') })

  const params = new URLSearchParams()
  if (filters.chatId) params.set('chat_id', filters.chatId)
  if (filters.q) params.set('q', filters.q)
  if (filters.range?.[0]) params.set('date_from', filters.range[0].startOf('day').toISOString())
  if (filters.range?.[1]) params.set('date_to', filters.range[1].endOf('day').toISOString())
  params.set('page', String(filters.page))
  params.set('page_size', String(filters.pageSize))

  const listQuery = useQuery({
    queryKey: ['portal-news', params.toString()],
    queryFn: () => api<PageResult<PortalNewsItem>>(`/api/member/news?${params.toString()}`),
  })

  const chats = meQuery.data?.chats ?? []
  const tabItems = [
    { key: '', label: '全部群' },
    ...chats.map((chat) => ({ key: chat.chat_id, label: chat.chat_name ?? chat.chat_id })),
  ]

  return (
    <div>
      {!embedded && <PageTitle
        title="历史资讯"
        description="回看你实际收到过的资讯卡片：群发为所在群的群卡内容，私信仅显示发给你的条目"
        extra={<RefreshButton onClick={() => listQuery.refetch()} loading={listQuery.isFetching} />}
      />}
      {!embedded && <Tabs
        activeKey={filters.chatId}
        items={tabItems}
        onChange={(key) => setFilters((prev) => ({ ...prev, chatId: key, page: 1 }))}
      />}
      <Card style={{ marginBottom: 16 }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
          <Input.Search
            allowClear
            placeholder="搜索标题 / 摘要关键词"
            style={{ width: 280, maxWidth: '100%' }}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            onSearch={(value) => setFilters((prev) => ({ ...prev, q: value.trim(), page: 1 }))}
          />
          <DatePicker.RangePicker
            style={{ width: 300, maxWidth: '100%', minWidth: 0 }}
            value={filters.range}
            onChange={(range) => setFilters((prev) => ({ ...prev, range, page: 1 }))}
          />
        </div>
      </Card>
      {listQuery.isPending ? (
        <div className="boot-screen"><Spin size="large" /></div>
      ) : listQuery.isError ? (
        <Alert type="error" showIcon message="加载资讯列表失败" description={(listQuery.error as Error).message} />
      ) : listQuery.data.items.length === 0 ? (
        <Card><Empty description={embedded ? '暂无研究资讯。扫描完成后会在这里更新。' : '还没有推送给你的资讯'} /></Card>
      ) : (
        <>
          <List
            dataSource={listQuery.data.items}
            renderItem={(item) => {
              const newsUrl = safeHttpUrl(item.news.url)
              const originalUrl = safeHttpUrl(item.news.original_url)
              const primaryUrl = originalUrl ?? newsUrl
              return (
              <Card style={{ marginBottom: 12 }} key={item.id}>
                <Space direction="vertical" style={{ width: '100%' }} size={8}>
                  <Space wrap align="center">
                    {newsUrl ? (
                      <Typography.Link href={newsUrl} target="_blank" rel="noopener noreferrer" strong style={{ fontSize: 16 }}>
                        {item.news.title}
                      </Typography.Link>
                    ) : (
                      <Typography.Text strong style={{ fontSize: 16 }}>
                        {item.news.title}
                      </Typography.Text>
                    )}
                    <Tag>{item.news.source_name}</Tag>
                    {item.news.source_kind === 'member_rss' ? (
                      <Tag color="purple">成员源</Tag>
                    ) : (
                      <Tag>官方源</Tag>
                    )}
                    {!embedded && item.chat_name && <Tag>{item.chat_name}</Tag>}
                    {item.score != null && <Tag color="gold">{embedded ? '匹配分' : item.qualification_recorded ? '发送时原始相关性' : '当前匹配分'} {item.score}</Tag>}
                  </Space>
                  <Typography.Text type="secondary">
                    {item.news.author ? `${item.news.author} · ` : ''}
                    {item.news.source_kind === 'lab_material'
                      ? <>人工供稿于 {item.news.submitted_at ? new Date(item.news.submitted_at).toLocaleString('zh-CN') : '待核实'}{item.news.original_year && <> · 原文年份 {item.news.original_year}</>}</>
                      : <>发布于 {item.news.published_at ? new Date(item.news.published_at).toLocaleString('zh-CN') : '待核实'}</>}
                    {!embedded && item.pushed_at && <> · 推送于 {new Date(item.pushed_at).toLocaleString('zh-CN')}</>}
                  </Typography.Text>
                  {item.reason && (
                    <Typography.Text><Tag color="cyan">推荐理由</Tag>{item.reason}</Typography.Text>
                  )}
                  {(item.news.withdrawn || item.news.correction_pending) && <Alert type="warning" message={embedded ? '来源已撤回或更正，旧摘要已隐藏。' : '来源已撤回或更正，旧摘要已隐藏；已发出的飞书卡片无法自动收回。'} />}
                  {!!item.news.alternate_sources?.length && <Collapse size="small" items={[{ key: 'sources', label: '同一事实的其他来源（' + item.news.alternate_sources.length + '）', children: <Space direction="vertical">{item.news.alternate_sources.map(source => { const srcUrl = safeHttpUrl(source.url); const srcOrig = safeHttpUrl(source.original_url); return <Space key={source.id} wrap>{srcUrl ? <Typography.Link href={srcUrl} target="_blank" rel="noopener noreferrer">{source.source_name} · {source.title}</Typography.Link> : <Typography.Text>{source.source_name} · {source.title}</Typography.Text>}{srcOrig && srcOrig !== srcUrl && <Typography.Link href={srcOrig} target="_blank" rel="noopener noreferrer">阅读原文</Typography.Link>}</Space> })}</Space> }]} />}
                  <Typography.Paragraph type="secondary" ellipsis={{ rows: 3, expandable: true, symbol: '展开' }} style={{ marginBottom: 0 }}>
                    {item.news.summary_zh || item.news.summary}
                  </Typography.Paragraph>
                  {item.news.provider === 'aihot' ? (
                    (newsUrl || originalUrl) ? (
                      <Space>
                        {newsUrl && (
                          <Typography.Link href={newsUrl} target="_blank" rel="noopener noreferrer">
                            <LinkOutlined /> AIHOT
                          </Typography.Link>
                        )}
                        {originalUrl && (
                          <Typography.Link href={originalUrl} target="_blank" rel="noopener noreferrer">
                            阅读原文
                          </Typography.Link>
                        )}
                      </Space>
                    ) : null
                  ) : primaryUrl ? (
                    <Typography.Link href={primaryUrl} target="_blank" rel="noopener noreferrer">
                      <LinkOutlined /> 原文
                    </Typography.Link>
                  ) : null}
                </Space>
              </Card>
              )
            }}
          />
          <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
            <Pagination
              current={listQuery.data.page}
              pageSize={listQuery.data.page_size}
              total={listQuery.data.total}
              showSizeChanger
              showTotal={(total) => `共 ${total} 条`}
              onChange={(page, pageSize) => setFilters((prev) => ({ ...prev, page, pageSize }))}
            />
          </div>
        </>
      )}
    </div>
  )
}
