import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  App,
  Button,
  Empty,
  Input,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import {
  DeleteOutlined,
  DownloadOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import type {
  LabDirectionItem,
  LabMaterialItem,
  LabMaterialListResponse,
  LabMaterialKind,
  LabMaterialProcessing,
} from '../types'
import { LabMaterialKindTag, LabMaterialStatusTag } from './LabStatusTags'
import MaterialAddModal from './MaterialAddModal'
import MaterialEditModal from './MaterialEditModal'
import { PaperReviewDrawer } from './PaperInsight'
import MaterialCandidateControls from './MaterialCandidateControls'
import { safeHttpUrl } from './safeUrl'

const kindOptions: { value: LabMaterialKind; label: string }[] = [
  { value: 'paper', label: '论文' },
  { value: 'blog', label: '博客' },
  { value: 'news', label: '新闻' },
  { value: 'report', label: '报告' },
  { value: 'other', label: '其他' },
]

const statusOptions: { value: LabMaterialProcessing; label: string }[] = [
  { value: 'ready', label: '已就绪' },
  { value: 'extracting', label: '解析中' },
  { value: 'uploaded', label: '排队解析' },
  { value: 'failed', label: '解析失败' },
]

const sourceLabels: Record<string, string> = {
  pdf_upload: 'PDF 上传',
  url: '链接抓取',
  manual: '手动录入',
  library: '论文库导入',
}

const kindSourceLabels: Record<string, string> = {
  user: '本人设置',
  auto: '自动判断',
  ai: 'AI 判断',
  library: '论文库',
}

const fetchFallbackLabels: Record<string, string> = {
  direct_short_body: '直接抓取正文过短',
  direct_timeout: '直接抓取超时',
  direct_private_resolution: '公网域名在本地解析到内网',
  direct_http_error: '直接抓取被站点拒绝',
  direct_network_error: '直接抓取网络失败',
  firecrawl_provider_unavailable: 'Firecrawl 不可用，保留直接抓取结果',
  firecrawl_empty_body: 'Firecrawl 未返回正文',
  firecrawl_budget_exhausted: 'Firecrawl 配额已用完',
  firecrawl_challenge: 'Firecrawl 被目标站点拒绝',
  firecrawl_rate_limited: 'Firecrawl 被限流',
  firecrawl_provider_error: 'Firecrawl 抓取失败',
}

export default function LabMaterialPanel({
  direction,
  member,
  onChanged,
}: {
  direction: LabDirectionItem
  member: boolean
  onChanged?: () => void
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [q, setQ] = useState('')
  const [reviewPaper, setReviewPaper] = useState<number | null>(null)
  const [kind, setKind] = useState<LabMaterialKind>()
  const [status, setStatus] = useState<LabMaterialProcessing>()
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(10)
  const [addOpen, setAddOpen] = useState(false)
  const [editing, setEditing] = useState<LabMaterialItem | null>(null)
  const base = `/api/${member ? 'member' : 'admin'}/lab-directions/${direction.id}`
  const writable = direction.status === 'active'

  const query = useQuery({
    queryKey: ['lab-materials', member, direction.id, kind, status, q, page, pageSize],
    queryFn: () =>
      api<LabMaterialListResponse>(
        `${base}/materials${queryString({ kind, status, q, page, page_size: pageSize })}`,
      ),
    refetchInterval: (current) => {
      const data = current.state.data as LabMaterialListResponse | undefined
      const pending = data?.items.some(
        (item) =>
          item.processing_status === 'uploaded' ||
          item.processing_status === 'extracting' ||
          (item.processing_status === 'ready' &&
            (item.ai_status === 'pending' || item.ai_status === 'running')),
      )
      return pending ? 5000 : false
    },
  })

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['lab-materials'] })
    queryClient.invalidateQueries({ queryKey: ['lab-direction'] })
    queryClient.invalidateQueries({ queryKey: ['lab-directions'] })
    onChanged?.()
  }

  const hadPending = useRef(false)
  useEffect(() => {
    const pending = Boolean(
      query.data?.items.some(
        (item) =>
          item.processing_status === 'uploaded' ||
          item.processing_status === 'extracting' ||
          (item.processing_status === 'ready' &&
            (item.ai_status === 'pending' || item.ai_status === 'running')),
      ),
    )
    if (hadPending.current && !pending) {
      queryClient.invalidateQueries({ queryKey: ['lab-direction'] })
      queryClient.invalidateQueries({ queryKey: ['lab-directions'] })
      onChanged?.()
    }
    hadPending.current = pending
  }, [onChanged, query.data, queryClient])

  const remove = useMutation({
    mutationFn: (item: LabMaterialItem) => api(`${base}/materials/${item.id}`, { method: 'DELETE' }),
    onSuccess: () => {
      message.success('资料已删除')
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })

  const retry = useMutation({
    mutationFn: (item: LabMaterialItem) =>
      api(`${base}/materials/${item.id}/retry`, { method: 'POST' }),
    onSuccess: () => {
      message.success('已重新提交处理')
      invalidate()
    },
    onError: (error: Error) => message.error(error.message),
  })

  const download = (item: LabMaterialItem) => {
    window.open(`${base}/materials/${item.id}/file`, '_blank', 'noopener,noreferrer')
  }

  return (
    <>
      <div className="table-toolbar">
        <Space wrap>
          <Input.Search
            allowClear
            placeholder="搜索标题、DOI、摘要或标签"
            style={{ width: 300 }}
            onSearch={(value) => {
              setQ(value)
              setPage(1)
            }}
          />
          <Select
            allowClear
            placeholder="资料类型"
            style={{ width: 130 }}
            value={kind}
            options={kindOptions}
            onChange={(value) => {
              setKind(value)
              setPage(1)
            }}
          />
          <Select
            allowClear
            placeholder="处理状态"
            style={{ width: 140 }}
            value={status}
            options={statusOptions}
            onChange={(value) => {
              setStatus(value)
              setPage(1)
            }}
          />
          <Button
            type="primary"
            icon={<PlusOutlined />}
            disabled={!writable}
            onClick={() => setAddOpen(true)}
          >
            添加资料
          </Button>
          {!writable && <Typography.Text type="secondary">方向已归档，只读</Typography.Text>}
        </Space>
      </div>
      {query.isError && (
        <Alert type="error" showIcon message={(query.error as Error).message} style={{ marginBottom: 12 }} />
      )}
      <Table<LabMaterialItem>
        rowKey="id"
        loading={query.isPending}
        dataSource={query.data?.items}
        scroll={{ x: 1560 }}
        locale={{ emptyText: <Empty description="暂无资料，添加第一篇资料" /> }}
        pagination={{
          current: page,
          pageSize,
          total: query.data?.total,
          showSizeChanger: true,
          showTotal: (total) => `共 ${total} 条资料`,
          onChange: (nextPage, nextSize) => {
            setPage(nextPage)
            setPageSize(nextSize)
          },
        }}
        expandable={{
          expandedRowRender: (item) => (
            <div className="lab-material-expanded">
              {item.paper_id != null && <Button size="small" onClick={() => setReviewPaper(item.paper_id)}>全文评审与公开资源</Button>}
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                类型来源：{kindSourceLabels[item.kind_source] ?? '自动判断'}
              </Typography.Text>
              {item.fetch_provider && (
                <Typography.Text type="secondary" style={{ fontSize: 12, marginLeft: 12 }}>
                  抓取方式：{item.fetch_provider === 'firecrawl' ? 'Firecrawl' : '直接抓取'}
                  {item.fetch_fallback
                    ? `（${fetchFallbackLabels[item.fetch_fallback] ?? item.fetch_fallback}）`
                    : ''}
                </Typography.Text>
              )}
              {item.summary_zh && (
                <Typography.Paragraph>
                  <b>中文摘要：</b>
                  {item.summary_zh}
                </Typography.Paragraph>
              )}
              {item.abstract && (
                <Typography.Paragraph ellipsis={{ rows: 4, expandable: true, symbol: '展开' }}>
                  <b>摘要：</b>
                  {item.abstract}
                </Typography.Paragraph>
              )}
              {item.tags.length > 0 && (
                <Space wrap>
                  {item.tags.map((tag) => (
                    <Tag key={tag}>{tag}</Tag>
                  ))}
                </Space>
              )}
              {item.error_message && <Alert type="warning" showIcon message={item.error_message} />}
              {item.duplicate_of_material_id && (
                <Alert
                  type="info"
                  showIcon
                  message="解析发现与已有资料重复，请负责人核对是否需要删除。"
                />
              )}
            </div>
          ),
        }}
        columns={[
          {
            title: '类型',
            dataIndex: 'kind',
            width: 80,
            render: (value: LabMaterialKind) => <LabMaterialKindTag kind={value} />,
          },
          {
            title: '标题',
            dataIndex: 'title',
            width: 420,
            render: (_, row) => {
              const safeUrl = safeHttpUrl(row.url)
              return (
              <div>
                {safeUrl ? (
                  <Typography.Link href={safeUrl} target="_blank" rel="noopener noreferrer">
                    {row.title}
                  </Typography.Link>
                ) : (
                  <Typography.Text strong>{row.title}</Typography.Text>
                )}
                <div>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {row.doi ? `DOI ${row.doi}` : row.venue || sourceLabels[row.source_kind]}
                  </Typography.Text>
                </div>
              </div>
              )
            },
          },
          {
            title: '作者 / 年份',
            key: 'authors',
            width: 180,
            render: (_, row) => (
              <div>
                <div>{row.authors.slice(0, 3).join(', ') || '作者未知'}</div>
                <Typography.Text type="secondary">{row.year || '—'}</Typography.Text>
              </div>
            ),
          },
          {
            title: '来源',
            dataIndex: 'source_kind',
            width: 120,
            render: (value: string) => sourceLabels[value] ?? value,
          },
          {
            title: '状态',
            key: 'status',
            width: 190,
            render: (_, row) => (
              <Space orientation="vertical" size={6}>
                <LabMaterialStatusTag processing={row.processing_status} ai={row.ai_status} error={row.error_message} />
                <MaterialCandidateControls material={row} member={member} writable={writable} />
              </Space>
            ),
          },
          {
            title: '贡献人',
            key: 'contributor',
            width: 120,
            render: (_, row) => row.contributor?.display_name || '管理员',
          },
          {
            title: '更新时间',
            dataIndex: 'updated_at',
            width: 150,
            render: (value: string) => dayjs(value).format('YYYY-MM-DD HH:mm'),
          },
          {
            title: '操作',
            key: 'actions',
            fixed: 'right',
            width: 170,
            render: (_, row) => (
              <Space size={2}>
                {row.has_file && (
                  <Tooltip title="下载 PDF">
                    <Button type="text" icon={<DownloadOutlined />} onClick={() => download(row)} />
                  </Tooltip>
                )}
                {row.can_edit && (
                  <Tooltip title="编辑">
                    <Button type="text" icon={<EditOutlined />} onClick={() => setEditing(row)} />
                  </Tooltip>
                )}
                {row.can_retry && (
                  <Tooltip title="重试">
                    <Button
                      type="text"
                      icon={<ReloadOutlined />}
                      loading={retry.isPending}
                      onClick={() => retry.mutate(row)}
                    />
                  </Tooltip>
                )}
                {row.can_delete && (
                  <Popconfirm
                    title="删除这条资料？"
                    description="删除后列表与下载不可见，30 天后清理文件。"
                    okText="删除"
                    okButtonProps={{ danger: true }}
                    cancelText="取消"
                    onConfirm={() => remove.mutate(row)}
                  >
                    <Button type="text" danger icon={<DeleteOutlined />} />
                  </Popconfirm>
                )}
              </Space>
            ),
          },
        ]}
      />
      <MaterialAddModal
        open={addOpen}
        directionId={direction.id}
        member={member}
        onClose={() => setAddOpen(false)}
        onSuccess={invalidate}
      />
      {reviewPaper != null && <PaperReviewDrawer paperId={reviewPaper} member={member} onClose={() => setReviewPaper(null)} />}
      <MaterialEditModal
        open={Boolean(editing)}
        directionId={direction.id}
        member={member}
        material={editing}
        onClose={() => setEditing(null)}
        onSaved={invalidate}
      />
    </>
  )
}
