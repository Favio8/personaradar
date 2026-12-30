import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { DisclosureChevron } from '../components/DisclosureChevron'
import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Collapse,
  DatePicker,
  Empty,
  Input,
  List,
  Modal,
  Pagination,
  Drawer,
  Segmented,
  Select,
  Space,
  Spin,
  Tabs,
  Tag,
  Tooltip,
  TreeSelect,
  Typography,
  App,
} from 'antd'
import {
  BookOutlined,
  CheckOutlined,
  CommentOutlined,
  DislikeOutlined,
  FolderAddOutlined,
  LikeOutlined,
  LinkOutlined,
  ReadOutlined,
  ReloadOutlined,
} from '@ant-design/icons'
import type { Dayjs } from 'dayjs'
import { api } from '../api'
import { resolveApiUrl, serviceWaitText } from '../desktopBridge'
import { safeHttpUrl } from '../components/safeUrl'
import { finishStartupPreview } from '../startupPreview'
import { useWorkspaceRuntime } from '../components/workspaceRuntime'
import { PageTitle, RefreshButton, StatusTag } from '../components/Common'
import { sentimentTags } from '../components/sentimentTags'
import PaperAbstractDrawer from '../components/PaperAbstractDrawer'
import { AddPaperToDirectionModal, PaperReviewDrawer } from '../components/PaperInsight'
import { EvidenceAuditDrawer, EvidenceStrip } from '../components/EvidenceShowcase'
import {
  decisionTierMeta,
  deduplicateReasonAgainstSummary,
  formatDecisionModels,
  formatEvidenceLocator,
  isSameProse,
  readableMethod,
  SOURCE_DISPLAY_NAMES,
  visualReviewStageLabel,
} from '../components/paperDecisionDisplay'
import { noticeKey } from '../components/deliveryHelpers'
import { buildZoteroExportInit, isZoteroExportActive, isZoteroExportStale, latestExportByPaper, loadZoteroCollections, refreshZoteroCollections, zoteroCollectionTree, zoteroExportStatusMeta, zoteroReasonText } from '../components/zoteroDisplay'
import { newRequestKey } from '../requestKey'
import { formatIsoDayLabel } from '../components/feed/feedModel'
import type { CollectionFilter } from '../components/feed/useRecommendationFeed'
import type { PageResult, PaperComment, PortalMe, PortalRecommendation, ZoteroExportReceipt } from '../types'

const channelOptions = [
  { value: 'digest', label: '每日精选' },
  { value: 'realtime', label: '实时推送' },
  { value: 'explore', label: '探索推荐' },
]

const statusOptions = [
  { value: 'pushed', label: '已推送' },
  { value: 'selected', label: '待推送' },
  { value: 'skipped', label: '已跳过' },
  { value: 'failed', label: '推送失败' },
]

const feedbackButtons = [
  { action: 'interested', label: '有用', icon: <LikeOutlined />, color: '#3F7D5A' },
  { action: 'not_relevant', label: '无关', icon: <DislikeOutlined />, color: '#C8372D' },
  { action: 'read_later', label: '收藏', icon: <BookOutlined />, color: '#1F3A5F' },
  { action: 'deep_dive', label: '深度解读', icon: <ReadOutlined />, color: '#6B4E7A' },
] as const

function paperVenue(paper: PortalRecommendation['paper']): string {
  if (paper.venue) return paper.venue
  const parts = [SOURCE_DISPLAY_NAMES[paper.source] ?? paper.source]
  if (paper.categories.length > 0) parts.push(paper.categories[0])
  if (paper.published_at) parts.push(paper.published_at.slice(0, 7))
  return parts.join(' · ')
}

interface Filters {
  chatId: string
  q: string
  channel?: string
  status?: string
  range: [Dayjs | null, Dayjs | null] | null
  page: number
  pageSize: number
}

const initialFilters: Filters = { chatId: '', q: '', range: null, page: 1, pageSize: 20 }

type TierFilter = 'all' | 'must_read' | 'visual' | 'downgraded'
type TierFacets = Record<TierFilter, number>
type CollectionFacets = Record<CollectionFilter, number>
type RecommendationPage = PageResult<PortalRecommendation> & {
  facets?: TierFacets
  collection_facets?: CollectionFacets
  window_fallback?: boolean
  window_date?: string | null
}

function PaperCommentSection({
  paperId,
  onCommentAdded,
}: {
  paperId: number
  onCommentAdded: () => void
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState('')

  const commentsQuery = useQuery({
    queryKey: ['portal-comments', paperId],
    queryFn: () =>
      api<{ items: PaperComment[]; total: number }>(`/api/member/comments?paper_id=${paperId}`),
  })

  const submit = useMutation({
    mutationFn: (content: string) =>
      api('/api/member/comments', {
        method: 'POST',
        body: JSON.stringify({ paper_id: paperId, content }),
      }),
    onSuccess: () => {
      message.success('点评已提交，组内成员可见，并将用于改进推荐')
      setDraft('')
      queryClient.invalidateQueries({ queryKey: ['portal-comments', paperId] })
      onCommentAdded()
    },
    onError: (error: Error) => message.error(error.message),
  })

  const comments = commentsQuery.data?.items ?? []

  return (
    <div style={{ marginTop: 8, padding: '8px 12px', background: '#F8F4EA', border: '1px solid #EDE6D8', borderRadius: 4 }}>
      <Space direction="vertical" style={{ width: '100%' }} size={8}>
        {commentsQuery.isPending ? (
          <Spin size="small" />
        ) : comments.length === 0 ? (
          <Typography.Text type="secondary">还没有点评，来写第一条吧</Typography.Text>
        ) : (
          comments.map((comment) => {
            const tag = comment.sentiment ? sentimentTags[comment.sentiment] : undefined
            return (
              <div key={comment.id}>
                <Space size={6} wrap>
                  <Typography.Text strong>{comment.member_name}</Typography.Text>
                  {tag && <Tag color={tag.color}>{tag.label}</Tag>}
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {new Date(comment.created_at).toLocaleString('zh-CN')}
                  </Typography.Text>
                </Space>
                <Typography.Paragraph style={{ marginBottom: 4 }}>
                  {comment.content}
                </Typography.Paragraph>
              </div>
            )
          })
        )}
        <Input.TextArea
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder="写下你的点评（组内共享，并帮助推荐更准）"
          maxLength={1000}
          autoSize={{ minRows: 2, maxRows: 5 }}
        />
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {draft.length} / 1000
          </Typography.Text>
          <Button
            type="primary"
            size="small"
            loading={submit.isPending}
            disabled={draft.trim().length === 0}
            onClick={() => submit.mutate(draft.trim())}
          >
            提交点评
          </Button>
        </div>
      </Space>
    </div>
  )
}

export default function PortalPapersPage({
  embedded = false,
  emptyHint,
  todayOnly = false,
  recentDays,
  historyAfterDays,
  directions,
  initialFeed,
  defaultReadState = 'all',
  onOpenHistory,
}: {
  embedded?: boolean
  emptyHint?: string
  todayOnly?: boolean
  recentDays?: number
  /** Delivery history: hide the papers the home feed already shows for this many days. */
  historyAfterDays?: number
  directions?: { direction_id: number; name: string }[]
  initialFeed?: boolean
  defaultReadState?: 'all' | 'unread' | 'read'
  onOpenHistory?: () => void
}) {
  const [searchParams, setSearchParams] = useSearchParams()
  const [libraryPaper, setLibraryPaper] = useState<number | null>(null)
  const [reviewPaper, setReviewPaper] = useState<number | null>(null)
  const parsedPaper = Number(searchParams.get('paper_id'))
  const linkedPaper = Number.isSafeInteger(parsedPaper) && parsedPaper > 0 ? parsedPaper : null
  const targetLibraryPaper = libraryPaper ?? (searchParams.get('action') === 'add-to-direction' ? linkedPaper : null)
  const targetReviewPaper = reviewPaper ?? (searchParams.get('action') === 'review' ? linkedPaper : null)
  const closeLinkedAction = () => setSearchParams(previous => {
    const next = new URLSearchParams(previous)
    next.delete('action')
    next.delete('paper_id')
    return next
  }, { replace: true })
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [filters, setFilters] = useState<Filters>(initialFilters)
  const [search, setSearch] = useState('')
  const [direction, setDirection] = useState<number>()
  const [includeRecent, setIncludeRecent] = useState(false)
  const [commentPanels, setCommentPanels] = useState<Record<number, boolean>>({})

  const [reading, setReading] = useState<{ recId: number; asset: 'note' | 'pdf'; title: string; url: string } | null>(null)
  const [auditItem, setAuditItem] = useState<PortalRecommendation | null>(null)
  const [collectionFilter, setCollectionState] = useState<CollectionFilter>('all')
  const [readState, setReadStateValue] = useState<'all' | 'unread' | 'read'>(defaultReadState)
  // Every server-side filter change returns to page 1 so the list never lands past its end.
  const setCollectionFilter = (value: CollectionFilter) => {
    setCollectionState(value)
    setFilters(previous => ({ ...previous, page: 1 }))
  }
  const setReadState = (value: 'all' | 'unread' | 'read') => {
    setReadStateValue(value)
    setFilters(previous => ({ ...previous, page: 1 }))
  }
  const [abstractPaper, setAbstractPaper] = useState<PortalRecommendation | null>(null)
  const [zoteroPaper, setZoteroPaper] = useState<{
    id: number; recommendationId: number; title: string; receipt?: ZoteroExportReceipt
  } | null>(null)
  const [collectionKey, setCollectionKey] = useState<string>()
  const collections = useQuery({
    queryKey: ['zotero-collections'], queryFn: loadZoteroCollections, retry: false,
    enabled: !embedded || zoteroPaper !== null,
  })
  const library = collections.data
  const canShowExport = embedded || library?.can_write === true
  const exportHistoryEnabled = embedded || Boolean(library && library.mode !== 'disabled')
  const folders = library?.items ?? []
  const retryReceipt = zoteroPaper?.receipt
  const retryKey = retryReceipt?.retryable && retryReceipt.mode === library?.mode && retryReceipt.library_id === library?.library_id
    ? retryReceipt.collection_key
    : undefined
  const destinationKey = collectionKey ?? retryKey ?? library?.default_collection_key
  const selectedFolder = folders.find(folder => folder.key === destinationKey && folder.can_write)
  const refreshFolders = useMutation({
    mutationFn: refreshZoteroCollections,
    onSuccess: data => {
      queryClient.setQueryData(['zotero-collections'], data)
      void queryClient.invalidateQueries({ queryKey: ['zotero-settings'] })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const archiveWait = serviceWaitText(useWorkspaceRuntime(), 'interactive')
  const canSaveToZotero = Boolean(!archiveWait && library?.can_write && selectedFolder && !collections.isFetching && !refreshFolders.isPending && !collections.isError)
  const connectionIssue = collections.error?.message
    ?? zoteroReasonText(library?.reason_code, library?.error_message)
    ?? '当前资料库没有可写权限。'
  const exportsQuery = useQuery({
    queryKey: ['zotero-exports'], enabled: exportHistoryEnabled,
    queryFn: ({ signal }) => api<{ items: ZoteroExportReceipt[] }>('/api/member/zotero/exports', { signal }),
    refetchInterval: query => query.state.data?.items?.some(item => isZoteroExportActive(item)) ? 2000 : false,
  })
  const exportRequest = useRef<{ signature: string; key: string } | null>(null)
  const storePaper = useMutation({
    mutationFn: ({ paperId, target, recommendationId }: { paperId: number; target: string; recommendationId: number }) => {
      const signature = `${paperId}:${target}`
      if (exportRequest.current?.signature !== signature) {
        exportRequest.current = { signature, key: newRequestKey() }
      }
      return api<ZoteroExportReceipt>(`/api/member/papers/${paperId}/zotero`,
        buildZoteroExportInit(target, exportRequest.current.key, recommendationId))
    },
    onSuccess: receipt => {
      exportRequest.current = null
      queryClient.setQueryData<{ items: ZoteroExportReceipt[] }>(['zotero-exports'], old => ({
        items: [receipt, ...(old?.items ?? []).filter(item => item.export_id !== receipt.export_id)],
      }))
      setZoteroPaper(current => current?.id === receipt.paper_id ? null : current)
    },
    onError: error => message.error(error.message),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ['zotero-exports'] })
      void queryClient.invalidateQueries({ queryKey: ['portal-recommendations'] })
    },
  })

  const meQuery = useQuery({ queryKey: ['portal-me'], enabled: !embedded, queryFn: () => api<PortalMe>('/api/member/auth/me') })

  const params = new URLSearchParams()
  const linkedRecommendation = embedded ? Number(searchParams.get('recommendation')) : 0
  const focused = Number.isSafeInteger(linkedRecommendation) && linkedRecommendation > 0
  // Filters that also scope "mark all as read", so the bulk action matches what is listed.
  const scope = new URLSearchParams()
  if (!focused && todayOnly) {
    scope.set('recent_days', '1')
    scope.set('fallback_latest', 'true')
  } else if (!focused && recentDays) {
    scope.set('recent_days', String(recentDays))
  }
  if (!focused && historyAfterDays && !includeRecent) {
    scope.set('exclude_recent_days', String(historyAfterDays))
  }
  if (!focused && direction) scope.set('direction_id', String(direction))
  // A notification link targets one recommendation, so earlier search filters must not hide it.
  if (!focused && filters.q) scope.set('q', filters.q)
  if (!focused && embedded && collectionFilter !== 'all') scope.set('collection', collectionFilter)
  if (!focused && filters.range?.[0]) scope.set('date_from', filters.range[0].startOf('day').toISOString())
  if (!focused && filters.range?.[1]) scope.set('date_to', filters.range[1].endOf('day').toISOString())
  const scopeQuery = scope.toString()
  const hasScopedFilter = Boolean(filters.q || filters.range || direction || collectionFilter !== 'all')
  if (focused) params.set('recommendation_id', String(linkedRecommendation))
  scope.forEach((value, key) => params.set(key, value))
  if (!focused && embedded && readState !== 'all') params.set('read_state', readState)
  if (filters.chatId) params.set('chat_id', filters.chatId)
  if (filters.channel) params.set('channel', filters.channel)
  const status = embedded ? 'pushed' : filters.status
  if (status) params.set('status', status)
  params.set('page', String(focused ? 1 : filters.page))
  params.set('page_size', String(filters.pageSize))

  const listQuery = useQuery({
    queryKey: ['portal-recommendations', params.toString()],
    queryFn: ({ signal }) => api<RecommendationPage>(`/api/member/recommendations?${params.toString()}`, { signal }),
  })
  useEffect(() => {
    if (initialFeed && !listQuery.isPending) finishStartupPreview()
  }, [initialFeed, listQuery.isPending])
  const readingState = useMutation({
    mutationFn: ({ id, read }: { id: number; read: boolean; deferRefresh?: boolean }) =>
      api(`/api/member/radar/delivery/papers/${id}/reading`, { method: 'PUT', body: JSON.stringify({ read }) }),
    onSuccess: (_, variables) => {
      if (variables.deferRefresh) {
        const stamp = variables.read ? new Date().toISOString() : null
        queryClient.setQueryData<RecommendationPage>(
          ['portal-recommendations', params.toString()],
          old => old ? {
            ...old,
            items: old.items.map(it => it.id === variables.id ? { ...it, read_at: stamp } : it),
          } : old,
        )
        // Keep this list stable, but let other cached views (read tab, facets, history) refetch.
        void queryClient.invalidateQueries({ queryKey: ['portal-recommendations'], refetchType: 'none' })
        void queryClient.invalidateQueries({ queryKey: ['portal-recommendations', 'badge'] })
      } else {
        void queryClient.invalidateQueries({ queryKey: ['portal-recommendations'] })
      }
      if (variables.read) void queryClient.invalidateQueries({ queryKey: noticeKey })
    },
    onError: error => void message.error(error.message),
  })
  const markAllPapersRead = useMutation({
    mutationFn: () => api<{ marked: number }>(
      `/api/member/radar/delivery/papers/read-all${scopeQuery ? `?${scopeQuery}` : ''}`,
      { method: 'POST' },
    ),
    onSuccess: res => {
      // The unread list shrinks after a bulk mark, so return to a page that still exists.
      setFilters(previous => ({ ...previous, page: 1 }))
      void queryClient.invalidateQueries({ queryKey: ['portal-recommendations'] })
      void queryClient.invalidateQueries({ queryKey: noticeKey })
      void message.success(res.marked > 0 ? `已将 ${res.marked} 篇论文标为已读` : '当前没有未读论文')
    },
    onError: error => void message.error(error.message),
  })
  const markRead = (item: PortalRecommendation) => {
    if (embedded && !item.read_at && 'read_at' in item) {
      readingState.mutate({ id: item.id, read: true, deferRefresh: true })
    }
  }
  const recent = exportsQuery.data?.items
  const latest = latestExportByPaper(recent ?? [])
  // The history endpoint returns the latest 50 receipts across all papers.
  const olderPaperIds = recent && recent.length >= 50
    ? [...new Set(listQuery.data?.items.map(item => item.paper.id))].filter(id => !latest[id]).sort((a, b) => a - b).slice(0, 100)
    : []
  const olderExports = useQuery({
    queryKey: ['zotero-exports', 'older', olderPaperIds], enabled: exportHistoryEnabled && olderPaperIds.length > 0,
    queryFn: async ({ signal }) => (await api<{ items: ZoteroExportReceipt[] }>(
      `/api/member/zotero/exports?paper_ids=${olderPaperIds.join(',')}`,
      { signal },
    )).items,
  })
  const activeOlderPaperIds = (olderExports.data ?? [])
    .filter(item => isZoteroExportActive(item))
    .map(item => item.paper_id)
    .sort((a, b) => a - b)
  const activeOlderExports = useQuery({
    queryKey: ['zotero-exports', 'older-active', activeOlderPaperIds],
    enabled: exportHistoryEnabled && activeOlderPaperIds.length > 0,
    queryFn: async ({ signal }) => (await api<{ items: ZoteroExportReceipt[] }>(
      `/api/member/zotero/exports?paper_ids=${activeOlderPaperIds.join(',')}`,
      { signal },
    )).items,
    refetchInterval: query => query.state.data?.some(item => isZoteroExportActive(item)) ? 2000 : false,
  })
  const olderData = olderExports.data
  const activeOlderData = activeOlderExports.data
  const byPaper = {
    ...latestExportByPaper(olderData ?? []),
    ...latestExportByPaper(activeOlderData ?? []),
    ...latest,
  }
  const regeneratingCount = useIsMutating({
    mutationKey: ['regenerate-note', reading?.recId ?? null],
    exact: true,
  })
  const isRegenerating = Boolean(reading && regeneratingCount > 0)
  const regenerateNote = useMutation({
    mutationKey: ['regenerate-note', reading?.recId ?? null],
    mutationFn: (recId: number) =>
      api<{ status: string; note_version?: string; has_deep_note?: boolean }>(
        `/api/member/radar/readings/${recId}/note/regenerate`,
        { method: 'POST' },
      ),
    onSuccess: (res, recId) => {
      const base = resolveApiUrl(`/api/member/radar/readings/${recId}/note`)
      setReading(current =>
        current && current.recId === recId && current.asset === 'note'
          ? { ...current, url: `${base}?_v=${Date.now()}` }
          : current,
      )
      void queryClient.invalidateQueries({ queryKey: ['portal-recommendations'] })
      void queryClient.invalidateQueries({ queryKey: ['zotero-exports'] })
      void message.success(res.has_deep_note ? '已基于本地全文重新生成精读笔记' : '已重新生成精读笔记')
    },
    onError: (error: Error) => void message.error(error.message),
  })
  const previous = useRef(new Set<string>())
  useEffect(() => {
    if (!exportHistoryEnabled) return
    const receipts = Object.values({
      ...latestExportByPaper(olderData ?? []),
      ...latestExportByPaper(activeOlderData ?? []),
      ...latestExportByPaper(recent ?? []),
    })
    if (receipts.some(item => previous.current.has(item.export_id) && ['succeeded', 'partial'].includes(item.status) && item.item_key)) {
      void queryClient.invalidateQueries({ queryKey: ['portal-recommendations'] })
      void queryClient.invalidateQueries({ queryKey: ['radar-profile-events'] })
    }
    previous.current = new Set(receipts.filter(item => isZoteroExportActive(item)).map(item => item.export_id))
  }, [exportHistoryEnabled, recent, olderData, activeOlderData, queryClient])
  const actions = embedded ? feedbackButtons.slice(0, 2).map((button, index) => ({
    ...button, label: index === 0 ? '喜欢' : '不感兴趣',
  })) : feedbackButtons

  const feedback = useMutation({
    mutationFn: (values: { paper_id: number; action: string }) =>
      api('/api/member/feedback', { method: 'POST', body: JSON.stringify(values) }),
    onSuccess: (_data, values) => {
      const label = actions.find((item) => item.action === values.action)?.label ?? values.action
      message.success(`已记录「${label}」反馈`)
      queryClient.invalidateQueries({ queryKey: ['portal-recommendations'] })
      queryClient.invalidateQueries({ queryKey: ['portal-overview'] })
      queryClient.invalidateQueries({ queryKey: ['portal-bookmarks'] })
      queryClient.invalidateQueries({ queryKey: ['portal-feedback-history'] })
      queryClient.invalidateQueries({ queryKey: ['radar-profile-events'] })
    },
    onError: (error: Error) => message.error(error.message),
  })

  const cancelBookmark = useMutation({
    mutationFn: (paperId: number) => api(`/api/member/bookmarks/${paperId}`, { method: 'DELETE' }),
    onSuccess: () => {
      message.success('已取消收藏')
      queryClient.invalidateQueries({ queryKey: ['portal-recommendations'] })
      queryClient.invalidateQueries({ queryKey: ['portal-bookmarks'] })
      queryClient.invalidateQueries({ queryKey: ['portal-feedback-history'] })
    },
    onError: (error: Error) => message.error(error.message),
  })

  const chats = meQuery.data?.chats ?? []
  const tabItems = [
    { key: '', label: '全部群' },
    ...chats.map((chat) => ({ key: chat.chat_id, label: chat.chat_name ?? chat.chat_id })),
  ]

  return (
    <div>
      {abstractPaper && <PaperAbstractDrawer key={abstractPaper.id} recId={abstractPaper.id}
        title={abstractPaper.paper.title} original={abstractPaper.paper.abstract}
        sourceUrl={abstractPaper.paper.url} onClose={() => setAbstractPaper(null)} />}
      {zoteroPaper && <Modal title="存入 Zotero" open
        okText="保存到所选分类" cancelText="取消"
        confirmLoading={storePaper.isPending}
        okButtonProps={{ disabled: !canSaveToZotero, title: archiveWait }}
        cancelButtonProps={{ disabled: storePaper.isPending }}
        closable={!storePaper.isPending}
        maskClosable={!storePaper.isPending}
        onCancel={() => { if (!storePaper.isPending) setZoteroPaper(null) }}
        onOk={() => {
          if (canSaveToZotero && selectedFolder) {
            storePaper.mutate({
              paperId: zoteroPaper.id, target: selectedFolder.key,
              recommendationId: zoteroPaper.recommendationId,
            })
          }
        }}>
        <p className="zotero-destination-title">{zoteroPaper.title}</p>
        <Typography.Paragraph type="secondary">有可核验全文时，同步保存 PDF 附件。</Typography.Paragraph>
        {collections.isPending ? <Spin /> : library?.can_write && !collections.isError ? (
          <>
            <TreeSelect
              aria-label="Zotero 目标分类"
              placeholder="选择分类或子分类"
              style={{ width: '100%' }}
              treeData={zoteroCollectionTree(folders)}
              showSearch={{ treeNodeFilterProp: 'path' }}
              treeLine
              value={selectedFolder?.key}
              onChange={setCollectionKey}
              loading={collections.isFetching || refreshFolders.isPending}
              notFoundContent="没有找到 Zotero 分类"
            />
            {selectedFolder && <p className="zotero-destination-path">{selectedFolder.path}</p>}
          </>
        ) : <Alert type="warning" showIcon title={connectionIssue} />}
        <Space wrap className="zotero-destination-actions">
          <Button size="small" onClick={() => refreshFolders.mutate()} loading={collections.isFetching || refreshFolders.isPending}>刷新分类</Button>
          {embedded && <Link to="/settings?tab=connections" onClick={() => setZoteroPaper(null)}>Zotero 连接设置</Link>}
        </Space>
      </Modal>}
      {!embedded && targetLibraryPaper != null && <AddPaperToDirectionModal key={targetLibraryPaper} paperId={targetLibraryPaper} entryPoint={linkedPaper === targetLibraryPaper ? 'feishu' : 'portal'} onClose={() => { setLibraryPaper(null); closeLinkedAction() }} />}
      {!embedded && targetReviewPaper != null && <PaperReviewDrawer key={targetReviewPaper} paperId={targetReviewPaper} onClose={() => { setReviewPaper(null); closeLinkedAction() }} />}
      {!embedded && <PageTitle
        title="历史论文"
        description="所有历史推荐的论文，按群分类，支持搜索与筛选，可直接反馈兴趣"
        extra={<RefreshButton onClick={() => listQuery.refetch()} loading={listQuery.isFetching} />}
      />}
      {!embedded && <Tabs
        activeKey={filters.chatId}
        items={tabItems}
        onChange={(key) => setFilters((prev) => ({ ...prev, chatId: key, page: 1 }))}
      />}
      {embedded ? <div className="ink-paper-filters" role="search">
        <Segmented<'unread' | 'all' | 'read'>
          aria-label="阅读状态筛选"
          value={readState}
          options={[
            { label: '未读', value: 'unread' },
            { label: '全部', value: 'all' },
            { label: '已读', value: 'read' },
          ]}
          onChange={value => setReadState(value)}
        />
        <Input.Search
          allowClear
          aria-label="搜索推荐论文"
          placeholder="搜索标题 / 摘要关键词"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          onSearch={(value) => setFilters((prev) => ({ ...prev, q: value.trim(), page: 1 }))}
        />
        <DatePicker.RangePicker
          aria-label="推荐日期"
          value={filters.range}
          onChange={(range) => setFilters((prev) => ({ ...prev, range, page: 1 }))}
        />
        {historyAfterDays ? <Checkbox checked={includeRecent}
          onChange={event => { setIncludeRecent(event.target.checked); setFilters(previous => ({ ...previous, page: 1 })) }}>
          包含最近 {historyAfterDays} 天
        </Checkbox> : null}
        {directions && <Select allowClear aria-label="按研究方向筛选" placeholder="全部研究方向" value={direction}
          options={directions.map(item => ({ label: item.name, value: item.direction_id }))}
          onChange={value => { setDirection(value); setFilters(previous => ({ ...previous, page: 1 })) }} />}
        {!focused && listQuery.data?.items.some(item => !item.read_at && 'read_at' in item) && (
          <Button onClick={() => markAllPapersRead.mutate()} loading={markAllPapersRead.isPending}
            title={hasScopedFilter ? '只标记符合当前筛选条件的论文' : undefined}>
            {hasScopedFilter ? '筛选结果标为已读' : '全部标为已读'}
          </Button>
        )}
      </div> : <Card style={{ marginBottom: 16 }}>
        <Space wrap>
          <Input.Search
            allowClear
            placeholder="搜索标题 / 摘要关键词"
            style={{ width: 260 }}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            onSearch={(value) => setFilters((prev) => ({ ...prev, q: value.trim(), page: 1 }))}
          />
          <Select
            allowClear
            placeholder="推送渠道"
            style={{ width: 140 }}
            options={channelOptions}
            value={filters.channel}
            onChange={(value) => setFilters((prev) => ({ ...prev, channel: value, page: 1 }))}
          />
          <Select
            allowClear
            placeholder="推送状态"
            style={{ width: 140 }}
            options={statusOptions}
            value={filters.status}
            onChange={(value) => setFilters((prev) => ({ ...prev, status: value, page: 1 }))}
          />
          <DatePicker.RangePicker
            value={filters.range}
            onChange={(range) => setFilters((prev) => ({ ...prev, range, page: 1 }))}
          />
        </Space>
      </Card>}
      {embedded && !focused && (() => {
        const facets = listQuery.data?.collection_facets
        const pill = (value: CollectionFilter, label: string) => (
          <button type="button" className="ink-tier-pill"
            aria-pressed={collectionFilter === value} data-active={collectionFilter === value || undefined}
            onClick={() => setCollectionFilter(value)}>
            {label}{facets ? ` (${facets[value]})` : ''}
          </button>
        )
        return (
          <div className="ink-tier-filter-bar" role="group" aria-label="按分类筛选">
            {pill('all', '全部')}
            {pill('interested', '感兴趣')}
            {pill('archived', '已归档')}
          </div>
        )
      })()}
      {embedded && !focused && listQuery.data?.window_fallback && (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 12 }}
          title={`今天暂无新推送，已自动展示最近一次推送${listQuery.data.window_date ? `（${formatIsoDayLabel(listQuery.data.window_date)}）` : ''}。`}
          action={onOpenHistory && <Button size="small" type="link" onClick={onOpenHistory}>查看推送历史</Button>}
        />
      )}
      {/* Readers live outside the list so a refetch that empties it does not close them. */}
      <Drawer title={reading?.title} open={!!reading}
        onClose={() => setReading(null)}
        extra={reading?.asset === 'note' && (
          <Button size="small" icon={<ReloadOutlined />} loading={isRegenerating} disabled={isRegenerating}
            onClick={() => { if (!isRegenerating && reading) regenerateNote.mutate(reading.recId) }}>
            {isRegenerating ? '正在重新生成…' : '重新生成笔记'}
          </Button>
        )}
        size="min(960px, 100vw)" zIndex={1010} destroyOnHidden>
        {reading && <iframe key={reading.url} className="radar-reading-frame" title={reading.title} src={reading.url} sandbox={reading.asset === 'note' ? '' : undefined} />}
      </Drawer>
      {auditItem?.decision && (
        <EvidenceAuditDrawer
          key={auditItem.id}
          open
          recId={auditItem.id}
          paperTitle={auditItem.paper.title}
          snapshot={auditItem.decision}
          embedded={embedded}
          onClose={() => setAuditItem(null)}
          onOpenPdf={page => {
            markRead(auditItem)
            setReading({
              recId: auditItem.id,
              asset: 'pdf',
              title: auditItem.paper.title,
              url: resolveApiUrl('/api/member/radar/readings/' + auditItem.id + '/pdf') + (page ? '#page=' + page : ''),
            })
          }}
          onOpenNote={() => {
            markRead(auditItem)
            setReading({
              recId: auditItem.id,
              asset: 'note',
              title: auditItem.paper.title,
              url: resolveApiUrl('/api/member/radar/readings/' + auditItem.id + '/note'),
            })
          }}
        />
      )}
      {listQuery.isPending ? (
        <div className="boot-screen"><Spin size="large" /></div>
      ) : listQuery.isError ? (
        <Alert type="error" showIcon message="加载论文列表失败" description={(listQuery.error as Error).message} />
      ) : (() => {
        const visibleItems = listQuery.data.items
        const hasActiveFilter = !focused && Boolean(filters.q || filters.range || direction || filters.channel || filters.status || collectionFilter !== 'all')
        if (visibleItems.length === 0) {
          const unreadEmpty = embedded && readState === 'unread' && !hasActiveFilter
          return (
            <Card><Empty description={unreadEmpty
              ? '当前未读论文已全部阅读完毕，可切换到「全部」或「已读」回看。'
              : collectionFilter === 'interested'
              ? '暂无标记为「感兴趣」的论文。点击「喜欢」即可收入此处。'
              : collectionFilter === 'archived'
              ? '暂无已归档到 Zotero 的论文。点击「存入 Zotero」即可归档。'
              : hasActiveFilter ? '当前筛选条件下没有推荐记录'
              : historyAfterDays && !includeRecent ? `最近 ${historyAfterDays} 天的推送在「今日推送」中，这里暂时没有更早的记录。`
              : embedded ? emptyHint ?? '还没有论文推荐。填写研究目标即可开始扫描。' : '没有符合条件的推荐记录'}>
              <Space wrap>
                {unreadEmpty && <Button size="small" onClick={() => setReadState('all')}>查看全部</Button>}
                {historyAfterDays && !includeRecent ? <Button size="small" onClick={() => setIncludeRecent(true)}>包含最近 {historyAfterDays} 天</Button> : null}
                {unreadEmpty && onOpenHistory && <Button size="small" type="primary" onClick={onOpenHistory}>查看推送历史</Button>}
                {collectionFilter !== 'all' && <Button size="small" onClick={() => setCollectionFilter('all')}>查看全部推荐</Button>}
                {listQuery.data.page > 1 && listQuery.data.total > 0 && <Button size="small"
                  onClick={() => setFilters(previous => ({ ...previous, page: 1 }))}>回到第一页</Button>}
                {embedded && emptyHint && collectionFilter === 'all' && !unreadEmpty && <Link to="/search">前往主题检索</Link>}
              </Space>
            </Empty></Card>
          )
        }
        return (
        <>
          <List
            dataSource={visibleItems}
            renderItem={(item) => {
              const snapshot = item.decision
              const decision = snapshot?.decision
              const tier = decision && decisionTierMeta(decision.tier)
              const paperId = item.paper.id
              const paperUrl = safeHttpUrl(item.paper.url)
              const pdfUrl = safeHttpUrl(item.paper.pdf_url)
              const openReading = (asset: 'note' | 'pdf', page?: number | null) => {
                markRead(item)
                setReading({ recId: item.id, asset, title: item.paper.title,
                  url: resolveApiUrl('/api/member/radar/readings/' + item.id + '/' + asset) + (page ? '#page=' + page : '') })
              }
              const receipt = byPaper[paperId]
              const expectedNotes = receipt?.notes_expected ?? 1
              const savedNotes = Number(Boolean(receipt?.note_key)) + Number(Boolean(receipt?.recommendation_note_key))
              const incomplete = receipt?.status === 'succeeded' && (!receipt.item_key || savedNotes !== expectedNotes)
              const stale = receipt ? isZoteroExportStale(receipt) : false
              const meta = receipt && (incomplete ? { label: '回执不完整', color: 'warning', active: false }
                : stale ? { label: '导出超时（可重试）', color: 'warning', active: false }
                : receipt.status === 'running' && receipt.item_key
                  ? { label: receipt.pdf_status === 'pending' ? '正在保存 PDF' : '正在整理笔记', color: 'processing', active: true }
                : receipt.pdf_status === 'failed' && savedNotes === expectedNotes
                  ? { label: '论文和笔记已保存，PDF 待补传', color: 'warning', active: false }
                  : zoteroExportStatusMeta(receipt.status))
              const reason = incomplete ? zoteroReasonText('readback_mismatch')
                : zoteroReasonText(receipt?.error_code, receipt?.error_message) ?? (stale ? '导出长时间未响应，可重新尝试存入 Zotero。' : null)
              const mustRead = decision?.tier === 'must_read'
              const readReason = decision?.must_read_reason?.trim()
              const summaryText = decision?.summary_zh || item.paper.summary_zh || item.paper.abstract
              const distinctReadReason = readReason && !isSameProse(readReason, item.reason) && !isSameProse(readReason, summaryText) ? readReason : ''
              const formattedReason = deduplicateReasonAgainstSummary(item.reason, summaryText).text
              const directionEvidence = Boolean(item.direction_evidence?.length) && <Collapse size="small" ghost items={[{
                key: 'directions', label: '查看方向与版本依据', children: item.direction_evidence?.map(hit => <div key={hit.direction_id}>
                  <Space wrap><Typography.Text strong>{hit.direction_name}</Typography.Text>
                    {hit.version_no != null && <Tag>v{hit.version_no}</Tag>}
                    {hit.confirmed_at && <Typography.Text type="secondary">{new Date(hit.confirmed_at).toLocaleString('zh-CN')}确认</Typography.Text>}
                  </Space>
                  <Typography.Paragraph style={{ marginBottom: 6 }}>{hit.reason}</Typography.Paragraph>
                  <Space wrap>{hit.hit_concepts.map(concept => <Tag key={concept}>{concept}</Tag>)}</Space>
                </div>),
              }]} />
              const readingReasons = decision && snapshot && <>
                {distinctReadReason && <div className="ink-why-line">
                  <span className="ink-label">精读理由</span>
                  <Typography.Text>{distinctReadReason}</Typography.Text>
                </div>}
                {decision.topic_fit.length > 0 && <div className="ink-fit">
                  <span className="ink-label">课题结合点</span>
                  {decision.topic_fit.map((topic, index) => <Tag key={index}>{topic}</Tag>)}
                </div>}
                {snapshot.downgrade_reason && <span className="ink-downgrade">降级原因：{snapshot.downgrade_reason}</span>}
              </>
              const receiptTone = receipt && meta && (meta.active ? 'writing'
                : receipt.status === 'succeeded' && !incomplete && receipt.pdf_status !== 'failed' ? 'ok'
                  : receipt.status === 'failed' ? 'failed' : 'partial')
              return <Card className="ink-paper desktop-reading-card" key={item.id} data-tier={decision?.tier}
                data-read={Boolean(item.read_at) || undefined} data-receipt={receiptTone || undefined}>
                <section className="ink-paper-head">
                  <div className="ink-paper-title-row">
                    {mustRead && <span className="ink-seal" role="img" aria-label={tier?.label ?? '值得精读'} title={tier?.label}>精读</span>}
                    <div className="ink-paper-title-main">
                      {paperUrl ? <Typography.Link className="ink-paper-title" href={paperUrl} target="_blank" rel="noopener noreferrer" onClick={() => markRead(item)}>
                        {item.paper.title}
                      </Typography.Link> : <Typography.Text className="ink-paper-title" strong>{item.paper.title}</Typography.Text>}
                      <Space wrap size={[6, 6]} className="ink-paper-tags">
                        {item.read_at && <Tag>已读</Tag>}
                        {embedded && [...new Set([...(item.paper.keywords ?? []), ...item.paper.categories])].slice(0, 3).map(tag => <Tag key={tag}>{tag}</Tag>)}
                        {tier && !mustRead && <Tag color={tier.color}>{tier.label}</Tag>}
                        {!embedded && <StatusTag status={item.status} />}
                        {item.content_lane === 'classic' && <Tag color="purple">经典回顾</Tag>}
                        {!embedded && <Tag color="blue">{channelOptions.find((option) => option.value === item.channel)?.label ?? item.channel}</Tag>}
                        {!embedded && item.chat_name && <Tag>{item.chat_name}</Tag>}
                      </Space>
                    </div>
                    <div className="ink-score" aria-label={`匹配分 ${Math.round(item.score)}，满分 100`}>
                      <small>匹配分</small><b>{Math.round(item.score)}</b>
                    </div>
                  </div>
                  <Typography.Text className="ink-paper-meta">
                    {item.paper.authors.slice(0, 6).join(', ')}
                    {item.paper.authors.length > 6 ? ' 等' : ''}
                    {' · '}出处：{paperVenue(item.paper)}
                    {' · '}推荐于 {new Date(item.recommended_at).toLocaleString('zh-CN')}
                    {!embedded && item.pushed_at && <> · 推送于 {new Date(item.pushed_at).toLocaleString('zh-CN')}</>}
                  </Typography.Text>
                  {!embedded && formattedReason && (
                    <p className="ink-paper-reason"><span className="ink-label">推荐理由</span>{formattedReason}</p>
                  )}
                  {!embedded && directionEvidence}
                  <Typography.Paragraph className="ink-paper-summary" ellipsis={embedded
                    ? { rows: 2 }
                    : { rows: 2, expandable: true, symbol: '展开' }}>
                    {decision?.summary_zh || item.paper.summary_zh || item.paper.abstract}
                  </Typography.Paragraph>
                </section>
                {decision && snapshot && (
                  <EvidenceStrip
                    recId={item.id}
                    snapshot={snapshot}
                    embedded={embedded}
                    onInspect={() => { markRead(item); setAuditItem(item) }}
                    onOpenPdf={page => openReading('pdf', page)}
                  />
                )}
                {!embedded && decision && snapshot && (distinctReadReason || decision.topic_fit.length > 0 || snapshot.downgrade_reason) &&
                  <section className="ink-paper-why">{readingReasons}</section>}
                {(embedded || (decision && snapshot)) && <section className="ink-paper-evidence"><Collapse ghost size="small" className="ink-evidence-collapse" items={[{
                  key: 'evidence',
                  label: <span className="ink-evidence-label">
                    <span>{embedded ? '展开详情' : '方法、结果与原文证据'}</span>
                    {!!decision?.evidence.length && <span className="ink-step-muted">{decision.evidence.length} 处定位</span>}
                    {decision && <span className="ink-chip" data-tone={decision.critic_passed ? 'ok' : 'warn'}>
                      {decision.critic_passed ? '质检通过' : '质检未通过'}
                    </span>}
                  </span>,
                  children: <>
                  {embedded && <>
                    {formattedReason && <p className="ink-paper-reason"><span className="ink-label">推荐理由</span>{formattedReason}</p>}
                    {summaryText && !isSameProse(summaryText, formattedReason) && (
                      <Typography.Paragraph className="ink-paper-summary">
                        {summaryText}
                      </Typography.Paragraph>
                    )}
                    {readingReasons}
                    {directionEvidence}
                  </>}
                  {decision && snapshot ? <>
                  {(readableMethod(decision.core_method) || decision.key_results.length > 0) && <div className="ink-method-grid">
                    {readableMethod(decision.core_method) && <div>
                      <span className="ink-label">关键方法</span>
                      <p>{readableMethod(decision.core_method)}</p>
                    </div>}
                    {decision.key_results.length > 0 && <div>
                      <span className="ink-label">关键实验结果</span>
                      <ul className="radar-detail-list">{decision.key_results.map((result, index) => <li key={index}>{result}</li>)}</ul>
                    </div>}
                  </div>}
                  {decision.evidence.length > 0 && <div>
                    <span className="ink-label" style={{ marginTop: 12 }}>原文定位证据</span>
                    <ul className="ink-evidence">{decision.evidence.map((ev, index) => <li key={index}>
                      {embedded && ev.page && snapshot.document_id
                        ? <button className="ink-evidence-pill" onClick={() => openReading('pdf', ev.page)}>{formatEvidenceLocator(ev)}</button>
                        : <span className="ink-evidence-pill">{formatEvidenceLocator(ev)}</span>}
                      <span>{ev.observed}</span>
                    </li>)}</ul>
                  </div>}
                  {!!snapshot.visual_review?.length && <details>
                    <summary className="ink-label"><DisclosureChevron /><span>图表核查过程</span></summary>
                    <ol className="radar-detail-list">{snapshot.visual_review.map((step, stepIndex) => <li key={`${step.stage}-${stepIndex}`}>
                      <strong>{visualReviewStageLabel(step.stage)} · 第 {step.pages.join('、')} 页</strong>
                      {step.target_page && <span> · 选中第 {step.target_page} 页补查</span>}
                      {step.action === 'stop' && <span> · 停止补查</span>}
                      {step.outcome === 'confirmed' && <span> · 已核对读数</span>}
                      {step.reason && <p>{step.reason}</p>}
                    </li>)}</ol>
                  </details>}
                  <div className="ink-critic">
                    {decision.critic_reason && <span><span className="ink-label">质检理由</span>{decision.critic_reason}</span>}
                    {formatDecisionModels(snapshot).map(model => <code key={model} className="ink-model-tag">{model}</code>)}
                  </div>
                  </> : Boolean(item.paper.contributions?.length) && <>
                    <span className="ink-label">核心贡献</span>
                    <ul className="radar-detail-list">{item.paper.contributions?.map((contribution, index) =>
                      <li key={index}>{contribution}</li>)}</ul>
                  </>}
                  </>,
                }]} /></section>}
                <section className="ink-paper-actions">
                  <div className="ink-actions-left">
                    {!embedded && <Button size="small" onClick={() => setReviewPaper(item.paper.id)}>质量与可复现性</Button>}
                    {!embedded && <Button size="small" onClick={() => setLibraryPaper(item.paper.id)}>加入方向资料库</Button>}
                    {embedded && mustRead && <Button size="small" icon={<ReadOutlined />} onClick={() => openReading('note')}>阅读笔记</Button>}
                    {embedded && snapshot?.document_id && <Button size="small" onClick={() => openReading('pdf')}>本地 PDF</Button>}
                    {actions.map(({ action, label, icon, color }) => {
                      const active = item.feedback_actions.includes(action)
                      return (
                        <Tooltip key={action} title={active && action === 'read_later' ? '点击取消收藏' : active ? '已反馈' : `反馈：${label}`}>
                          <Button
                            size="small"
                            icon={icon}
                            type={active ? 'primary' : 'default'}
                            aria-pressed={active}
                            style={active ? undefined : { color }}
                            loading={(feedback.isPending && feedback.variables?.paper_id === item.paper.id && feedback.variables?.action === action) || (action === 'read_later' && cancelBookmark.isPending && cancelBookmark.variables === item.paper.id)}
                            onClick={() => active && action === 'read_later' ? cancelBookmark.mutate(item.paper.id) : feedback.mutate({ paper_id: item.paper.id, action })}
                          >
                            {active && action === 'read_later' ? '已收藏' : label}
                          </Button>
                        </Tooltip>
                      )
                    })}
                    {paperUrl && <Button size="small" type="link" icon={<LinkOutlined />} href={paperUrl} target="_blank" rel="noopener noreferrer" onClick={() => markRead(item)}>原文</Button>}
                    {embedded && <Button size="small" onClick={() => { markRead(item); setAbstractPaper(item) }}>查看中英文摘要</Button>}
                    {embedded && item.read_at && <Button size="small" type="link" onClick={() => readingState.mutate({ id: item.id, read: false })}>标为未读</Button>}
                    {embedded && !item.read_at && 'read_at' in item && <Button size="small" type="link" onClick={() => readingState.mutate({ id: item.id, read: true })}>标为已读</Button>}
                    {pdfUrl && (
                      <Button size="small" type="link" icon={<LinkOutlined />} href={pdfUrl} target="_blank" rel="noopener noreferrer" onClick={() => markRead(item)}>PDF</Button>
                    )}
                    {!embedded && <Button
                      size="small"
                      type={commentPanels[item.paper.id] ? 'primary' : 'link'}
                      ghost={commentPanels[item.paper.id]}
                      icon={<CommentOutlined />}
                      onClick={() =>
                        setCommentPanels((prev) => ({ ...prev, [item.paper.id]: !prev[item.paper.id] }))
                      }
                    >
                      点评{item.comment_count > 0 ? ` ${item.comment_count}` : ''}
                    </Button>}
                  </div>
                  {canShowExport && <div className="ink-actions-right">
                    <Button size="small" type="primary" icon={<FolderAddOutlined />}
                      loading={storePaper.isPending && storePaper.variables?.paperId === paperId}
                      disabled={(storePaper.isPending && storePaper.variables?.paperId === paperId) || meta?.active}
                      onClick={() => {
                        setCollectionKey(undefined)
                        setZoteroPaper({
                          id: paperId, recommendationId: item.id, title: item.paper.title, receipt,
                        })
                      }}>
                      {stale || (receipt?.retryable && ['partial', 'failed'].includes(receipt.status)) ? '重试续补'
                        : receipt?.item_key && ['failed', 'unavailable'].includes(receipt.pdf_status ?? '') ? '补传 PDF'
                        : receipt?.note_upgrade_available ? '更新笔记' : '存入 Zotero'}
                    </Button>
                  </div>}
                </section>
                {!embedded && commentPanels[item.paper.id] && (
                  <PaperCommentSection
                    paperId={item.paper.id}
                    onCommentAdded={() =>
                      queryClient.invalidateQueries({ queryKey: ['portal-recommendations'] })
                    }
                  />
                )}
                {receipt && meta && <>
                  <div className="ink-receipt-line" data-tone={receiptTone} role="status">
                    {receiptTone === 'ok'
                      ? <span className="ink-receipt-keys"><CheckOutlined aria-hidden /> {meta.label} · {savedNotes} 份笔记</span>
                      : <>
                        <span className="ink-chip" data-tone={receiptTone === 'writing' ? 'active' : receiptTone === 'failed' ? 'error' : 'warn'}>{meta.label}</span>
                        {receipt.item_key && <span>论文条目已保存 · 笔记 {savedNotes}/{expectedNotes}</span>}
                      </>}
                    <Typography.Text type="secondary">{receipt.collection_path}</Typography.Text>
                    <Tag>{receipt.mode === 'web' ? 'Zotero 在线库' : 'Zotero 本地库'}</Tag>
                    {receipt.item_key && <Typography.Link
                      href={resolveApiUrl('/api/member/zotero/exports/' + receipt.export_id + '/open')}
                      target="_blank" rel="noopener noreferrer">打开 Zotero 条目</Typography.Link>}
                    {receipt.pdf_status === 'saved' && <Tag color="green">PDF 已附入</Tag>}
                    {receipt.pdf_status === 'pending' && <Tag>PDF 待处理</Tag>}
                    {receipt.pdf_status === 'unavailable' && <Tag color="gold">PDF 未取得</Tag>}
                    {receipt.pdf_status === 'failed' && <Tag color="gold">PDF 待补传</Tag>}
                    {receipt.pdf_detail && <Typography.Text type="secondary">{receipt.pdf_detail}</Typography.Text>}
                    {reason && reason !== receipt.pdf_detail && <Typography.Text type="warning">{reason}</Typography.Text>}
                  </div>
                  <div className="ink-receipt-bar" data-tone={receiptTone} aria-hidden="true" />
                </>}
              </Card>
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
        )
      })()}
    </div>
  )
}
