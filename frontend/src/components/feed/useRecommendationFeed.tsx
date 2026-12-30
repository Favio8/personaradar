import { useEffect, useRef, useState } from 'react'
import { keepPreviousData, useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import dayjs from 'dayjs'
import { App, Button, Drawer } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { api } from '../../api'
import { isManagedWorkspace, resolveApiUrl } from '../../desktopBridge'
import { finishStartupPreview } from '../../startupPreview'
import type { PageResult, PortalRecommendation, ZoteroExportReceipt } from '../../types'
import { EvidenceAuditDrawer } from '../EvidenceShowcase'
import PaperAbstractDrawer from '../PaperAbstractDrawer'
import {
  buildDecisionTrail,
  evidenceImageUrl,
  formatDecisionModels,
  parseEvidenceReading,
  primaryVisualEvidence,
  SOURCE_DISPLAY_NAMES,
} from '../paperDecisionDisplay'
import { safeHttpUrl } from '../safeUrl'
import { noticeKey } from '../deliveryHelpers'
import { isoDateInTimezone } from '../newsArchiveHelpers'
import { isZoteroExportActive, isZoteroExportStale, latestExportByPaper, zoteroExportStatusMeta, zoteroReasonText } from '../zoteroDisplay'
import ZoteroSaveModal, { type ZoteroTarget } from './ZoteroSaveModal'

export type ReadState = 'unread' | 'all' | 'read'
export type TierFilter = 'all' | 'must_read' | 'visual' | 'downgraded'
export type CollectionFilter = 'all' | 'interested' | 'archived'
export type FeedbackAction = 'interested' | 'not_relevant'
type FeedPage = PageResult<PortalRecommendation> & {
  facets?: Record<TierFilter, number>
  collection_facets?: Record<CollectionFilter, number>
  window_fallback?: boolean
  window_date?: string | null
}

const PAGE_STEP = 20
/** The recommendations endpoint caps page_size at 100; older items live in the delivery history. */
const PAGE_LIMIT = 100
export const FEEDBACK_LABELS: Record<FeedbackAction, string> = { interested: '喜欢', not_relevant: '不感兴趣' }

export interface FeedOptions {
  /** Today's Feed: scope to today, automatically falling back to the latest push day if today is empty. */
  todayOnly?: boolean
  recentDays?: number
  initialFeed?: boolean
  defaultReadState?: ReadState
  /** Off while another tab is shown, so the list and receipt polling do not run unseen. */
  enabled?: boolean
  /** Preferred IANA timezone matching backend schedule_timezone. */
  timezone?: string
}

export interface ReceiptView {
  receipt: ZoteroExportReceipt
  label: string
  tone: 'ok' | 'writing' | 'partial' | 'failed'
  savedNotes: number
  expectedNotes: number
  reason: string | null
  /** An export is still being written, so a second export must wait. */
  busy: boolean
  /** Label for the Zotero button: a new save, a resumable retry, or a missing PDF. */
  actionLabel: string
}

/** Same status rules as the classic paper card receipt line. */
export function receiptView(receipt: ZoteroExportReceipt | undefined, now: number = Date.now()): ReceiptView | null {
  if (!receipt) return null
  const expectedNotes = receipt.notes_expected ?? 1
  const savedNotes = Number(Boolean(receipt.note_key)) + Number(Boolean(receipt.recommendation_note_key))
  const incomplete = receipt.status === 'succeeded' && (!receipt.item_key || savedNotes !== expectedNotes)
  const stale = isZoteroExportStale(receipt, now)
  const meta = incomplete ? { label: '回执不完整', active: false }
    : stale ? { label: '导出超时（可重试）', active: false }
    : receipt.status === 'running' && receipt.item_key
      ? { label: receipt.pdf_status === 'pending' ? '正在保存 PDF' : '正在整理笔记', active: true }
    : receipt.pdf_status === 'failed' && savedNotes === expectedNotes
      ? { label: '论文和笔记已保存，PDF 待补传', active: false }
      : zoteroExportStatusMeta(receipt.status)
  const tone = meta.active ? 'writing'
    : receipt.status === 'succeeded' && !incomplete && receipt.pdf_status !== 'failed' ? 'ok'
      : receipt.status === 'failed' ? 'failed' : 'partial'
  return {
    receipt, label: meta.label, tone, savedNotes, expectedNotes, busy: meta.active,
    reason: incomplete ? zoteroReasonText('readback_mismatch')
      : zoteroReasonText(receipt.error_code, receipt.error_message) ?? (stale ? '导出长时间未响应，可重新尝试存入 Zotero。' : null),
    actionLabel: stale || (receipt.retryable && ['partial', 'failed'].includes(receipt.status)) ? '重试续补'
      : receipt.item_key && ['failed', 'unavailable'].includes(receipt.pdf_status ?? '') ? '补传 PDF'
      : receipt.note_upgrade_available ? '更新笔记' : '存入 Zotero',
  }
}

/** Everything a compact layout shows about the model's verification of one recommendation. */
export function evidenceOf(item: PortalRecommendation) {
  const snapshot = item.decision ?? null
  const decision = snapshot?.decision ?? null
  const visual = snapshot ? primaryVisualEvidence(snapshot) : null
  const downgraded = Boolean(snapshot?.downgrade_reason)
  return {
    snapshot,
    decision,
    visual,
    reading: visual ? parseEvidenceReading(visual.observed) : null,
    cropUrl: snapshot?.document_id && visual ? evidenceImageUrl(item.id, visual, 'crop') : null,
    downgraded,
    corroborated: Boolean(decision?.critic_passed && !downgraded),
    trail: snapshot ? buildDecisionTrail(snapshot) : [],
    models: snapshot ? formatDecisionModels(snapshot) : [],
    mustRead: decision?.tier === 'must_read',
  }
}

export function tierLabel(item: PortalRecommendation): string {
  const snapshot = item.decision
  if (!snapshot) return '推荐'
  if (snapshot.downgrade_reason) return '降级速览'
  return snapshot.decision.tier === 'must_read' ? '精读' : '速览'
}

export function summaryOf(item: PortalRecommendation): string {
  return item.decision?.decision.summary_zh || item.paper.summary_zh || item.paper.abstract
}

export function venueOf(paper: PortalRecommendation['paper']): string {
  if (paper.venue) return paper.venue
  const parts = [SOURCE_DISPLAY_NAMES[paper.source] ?? paper.source]
  if (paper.categories.length > 0) parts.push(paper.categories[0])
  if (paper.published_at) parts.push(paper.published_at.slice(0, 7))
  return parts.join(' · ')
}

export function authorsOf(paper: PortalRecommendation['paper'], limit = 6): string {
  return paper.authors.slice(0, limit).join(', ') + (paper.authors.length > limit ? ' 等' : '')
}

/** Matches backend single-user feedback_actions semantics: interest actions are mutually exclusive. */
export function patchFeedbackActions(actions: string[], action: FeedbackAction): string[] {
  const rest = actions.filter(item => item !== 'interested' && item !== 'not_relevant')
  return [action, ...rest]
}

/**
 * Data and actions for the paper recommendation tab, shared by the compact layouts.
 * Query keys and endpoints match the classic cards so caches and invalidations stay in sync.
 */
export function useRecommendationFeed({ todayOnly, recentDays, initialFeed, defaultReadState = 'all', enabled = true, timezone }: FeedOptions) {
  const { message } = App.useApp()
  const client = useQueryClient()
  const [searchParams] = useSearchParams()
  const linked = Number(searchParams.get('recommendation'))
  const focused = Number.isSafeInteger(linked) && linked > 0
  const [readState, setReadStateValue] = useState<ReadState>(defaultReadState)
  const [tier, setTierValue] = useState<TierFilter>('all')
  const [collection, setCollectionValue] = useState<CollectionFilter>('all')
  const [query, setQueryValue] = useState('')
  const [direction, setDirectionValue] = useState<number>()
  const [range, setRangeValue] = useState<[string, string] | null>(null)
  const [pageSize, setPageSize] = useState(PAGE_STEP)
  const [reading, setReading] = useState<{ recId: number; asset: 'note' | 'pdf'; title: string; url: string } | null>(null)
  const [abstractItem, setAbstractItem] = useState<PortalRecommendation | null>(null)
  const [auditItem, setAuditItem] = useState<PortalRecommendation | null>(null)
  const [zoteroTarget, setZoteroTarget] = useState<ZoteroTarget | null>(null)
  const [prevEnabled, setPrevEnabled] = useState(enabled)
  if (prevEnabled !== enabled) {
    setPrevEnabled(enabled)
    if (!enabled) {
      setReading(null)
      setAbstractItem(null)
      setAuditItem(null)
      setZoteroTarget(null)
    }
  }

  const activeReading = enabled ? reading : null
  const activeAbstract = enabled ? abstractItem : null
  const activeAudit = enabled ? auditItem : null
  const activeZotero = enabled ? zoteroTarget : null

  const [page, setPage] = useState(1)

  // Filters that also scope "mark all as read", so the bulk action matches what is listed.
  const scope = new URLSearchParams()
  if (!focused && todayOnly) {
    scope.set('recent_days', '1')
    scope.set('fallback_latest', 'true')
  } else if (!focused && recentDays) {
    scope.set('recent_days', String(recentDays))
  }
  if (!focused && direction) scope.set('direction_id', String(direction))
  if (!focused && range) {
    scope.set('date_from', dayjs(range[0]).startOf('day').toISOString())
    scope.set('date_to', dayjs(range[1]).endOf('day').toISOString())
  }
  if (!focused && query) scope.set('q', query)
  if (!focused && tier !== 'all') scope.set('tier', tier)
  if (!focused && collection !== 'all') scope.set('collection', collection)
  const scopeQuery = scope.toString()
  const params = new URLSearchParams()
  if (focused) params.set('recommendation_id', String(linked))
  scope.forEach((value, key) => params.set(key, value))
  if (!focused && readState !== 'all') params.set('read_state', readState)
  params.set('status', 'pushed')
  params.set('page', String(focused ? 1 : page))
  params.set('page_size', String(pageSize))
  const listKey = params.toString()

  const list = useQuery({
    queryKey: ['portal-recommendations', listKey],
    queryFn: ({ signal }) => api<FeedPage>(`/api/member/recommendations?${listKey}`, { signal }),
    placeholderData: keepPreviousData,
    enabled,
  })
  const fallback = Boolean(!focused && list.data?.window_fallback)
  const fallbackDate = list.data?.window_date ?? null
  const hasScopedFilter = Boolean(query || tier !== 'all' || collection !== 'all' || direction || range)
  useEffect(() => {
    if (initialFeed && !list.isPending) finishStartupPreview()
  }, [initialFeed, list.isPending])

  const readingState = useMutation({
    mutationFn: ({ id, read }: { id: number; read: boolean; deferRefresh?: boolean }) =>
      api(`/api/member/radar/delivery/papers/${id}/reading`, { method: 'PUT', body: JSON.stringify({ read }) }),
    onMutate: async () => {
      await client.cancelQueries({
        queryKey: ['portal-recommendations'],
        predicate: q => q.queryKey[1] !== 'badge',
      })
    },
    onSuccess: (_, variables) => {
      if (variables.deferRefresh) {
        const stamp = variables.read ? new Date().toISOString() : null
        client.setQueriesData<FeedPage>({ queryKey: ['portal-recommendations'] }, old => (
          old && Array.isArray(old.items)
            ? { ...old, items: old.items.map(it => it.id === variables.id ? { ...it, read_at: stamp } : it) }
            : old
        ))
        // Keep this list stable while other cached views (read tab, facets, history) refetch later.
        void client.invalidateQueries({ queryKey: ['portal-recommendations'], refetchType: 'none' })
        void client.invalidateQueries({ queryKey: ['portal-recommendations', 'badge'] })
      } else {
        void client.invalidateQueries({ queryKey: ['portal-recommendations'] })
      }
      if (variables.read) void client.invalidateQueries({ queryKey: noticeKey })
    },
    onError: error => void message.error(error.message),
  })
  const markAllRead = useMutation({
    mutationFn: () => {
      if (!isManagedWorkspace()) return Promise.resolve({ marked: 0 })
      return api<{ marked: number }>(
        `/api/member/radar/delivery/papers/read-all${scopeQuery ? `?${scopeQuery}` : ''}`, { method: 'POST' })
    },
    onSuccess: res => {
      if (!isManagedWorkspace()) return
      setPageSize(PAGE_STEP)
      setPage(1)
      void client.invalidateQueries({ queryKey: ['portal-recommendations'] })
      void client.invalidateQueries({ queryKey: noticeKey })
      void message.success(res.marked > 0 ? `已将 ${res.marked} 篇论文标为已读` : '当前没有未读论文')
    },
    onError: error => void message.error(error.message),
  })
  const feedback = useMutation({
    mutationFn: (values: { paper_id: number; action: FeedbackAction }) =>
      api('/api/member/feedback', { method: 'POST', body: JSON.stringify(values) }),
    onMutate: async () => {
      await client.cancelQueries({
        queryKey: ['portal-recommendations'],
        predicate: q => q.queryKey[1] !== 'badge',
      })
    },
    onSuccess: (_data, values) => {
      client.setQueriesData<FeedPage>(
        { queryKey: ['portal-recommendations'] },
        old => (
          old && Array.isArray(old.items)
            ? {
                ...old,
                items: old.items.map(it => it.paper.id === values.paper_id
                  ? { ...it, feedback_actions: patchFeedbackActions(it.feedback_actions, values.action) }
                  : it),
              }
            : old
        ),
      )
      void message.success(`已记录「${FEEDBACK_LABELS[values.action]}」反馈`)
      const deferListRefetch = readState === 'unread' && !(collection === 'interested' && values.action === 'not_relevant')
      void client.invalidateQueries({
        queryKey: ['portal-recommendations'],
        refetchType: deferListRefetch ? 'none' : 'active',
      })
      for (const key of ['portal-overview', 'portal-bookmarks', 'portal-feedback-history', 'radar-profile-events']) {
        void client.invalidateQueries({ queryKey: [key] })
      }
    },
    onError: (error: Error) => void message.error(error.message),
  })

  const [currentDay, setCurrentDay] = useState(() => isoDateInTimezone(new Date(), timezone))
  const lastDayRef = useRef(currentDay)
  const lastTzRef = useRef(timezone)
  useEffect(() => {
    if (lastTzRef.current !== timezone) {
      lastTzRef.current = timezone
      const nextDay = isoDateInTimezone(new Date(), timezone)
      lastDayRef.current = nextDay
      setCurrentDay(nextDay)
    }
  }, [timezone])
  useEffect(() => {
    if (!enabled) return
    const checkRollover = () => {
      const nextDay = isoDateInTimezone(new Date(), timezone)
      if (nextDay !== lastDayRef.current) {
        lastDayRef.current = nextDay
        setCurrentDay(nextDay)
        void client.invalidateQueries({ queryKey: ['portal-recommendations'] })
      }
    }
    const onVisible = () => {
      if (document.visibilityState === 'visible') checkRollover()
    }
    const timer = window.setInterval(checkRollover, 60_000)
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('focus', checkRollover)
    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('focus', checkRollover)
    }
  }, [client, enabled, timezone])

  const exportsQuery = useQuery({
    queryKey: ['zotero-exports'], enabled,
    queryFn: ({ signal }) => api<{ items: ZoteroExportReceipt[] }>('/api/member/zotero/exports', { signal }),
    refetchInterval: q => q.state.data?.items?.some(item => isZoteroExportActive(item)) ? 2000 : false,
  })
  const recent = exportsQuery.data?.items
  const latest = latestExportByPaper(recent ?? [])
  // The history endpoint returns the latest 50 receipts across all papers.
  const olderPaperIds = recent && recent.length >= 50
    ? [...new Set(list.data?.items.map(item => item.paper.id))].filter(id => !latest[id]).sort((a, b) => a - b).slice(0, 100)
    : []
  const olderExports = useQuery({
    queryKey: ['zotero-exports', 'older', olderPaperIds], enabled: enabled && olderPaperIds.length > 0,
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
    enabled: enabled && activeOlderPaperIds.length > 0,
    queryFn: async ({ signal }) => (await api<{ items: ZoteroExportReceipt[] }>(
      `/api/member/zotero/exports?paper_ids=${activeOlderPaperIds.join(',')}`,
      { signal },
    )).items,
    refetchInterval: q => q.state.data?.some(item => isZoteroExportActive(item)) ? 2000 : false,
  })
  const olderData = olderExports.data
  const activeOlderData = activeOlderExports.data
  const byPaper = {
    ...latestExportByPaper(olderData ?? []),
    ...latestExportByPaper(activeOlderData ?? []),
    ...latest,
  }
  const regeneratingCount = useIsMutating({
    mutationKey: ['regenerate-note', activeReading?.recId ?? null],
    exact: true,
  })
  const isRegenerating = Boolean(activeReading && regeneratingCount > 0)
  const regenerateNote = useMutation({
    mutationKey: ['regenerate-note', activeReading?.recId ?? null],
    mutationFn: (recId: number) =>
      api<{ status: string; note_version?: string; has_deep_note?: boolean; table_comparisons_count?: number }>(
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
      void client.invalidateQueries({ queryKey: ['portal-recommendations'] })
      void client.invalidateQueries({ queryKey: ['zotero-exports'] })
      void message.success(res.has_deep_note ? '已基于本地全文重新生成精读笔记' : '已重新生成精读笔记')
    },
    onError: (error: Error) => void message.error(error.message),
  })
  const pendingExports = useRef(new Set<string>())
  useEffect(() => {
    if (!enabled) return
    const receipts = Object.values({
      ...latestExportByPaper(olderData ?? []),
      ...latestExportByPaper(activeOlderData ?? []),
      ...latestExportByPaper(recent ?? []),
    })
    if (receipts.some(item => pendingExports.current.has(item.export_id) && ['succeeded', 'partial'].includes(item.status) && item.item_key)) {
      void client.invalidateQueries({ queryKey: ['portal-recommendations'] })
      void client.invalidateQueries({ queryKey: ['radar-profile-events'] })
    }
    pendingExports.current = new Set(receipts.filter(item => isZoteroExportActive(item)).map(item => item.export_id))
  }, [enabled, recent, olderData, activeOlderData, client])

  const markRead = (item: PortalRecommendation) => {
    if (isManagedWorkspace() && !item.read_at && 'read_at' in item) readingState.mutate({ id: item.id, read: true, deferRefresh: true })
  }
  const resetPage = () => { setPageSize(PAGE_STEP); setPage(1) }
  const items = enabled ? list.data?.items ?? [] : []
  const total = list.data?.total ?? 0

  const overlays = <>
    {activeAbstract && <PaperAbstractDrawer key={activeAbstract.id} recId={activeAbstract.id}
      title={activeAbstract.paper.title} original={activeAbstract.paper.abstract}
      sourceUrl={activeAbstract.paper.url} onClose={() => setAbstractItem(null)} />}
    {activeZotero && <ZoteroSaveModal key={activeZotero.paperId} target={activeZotero} onClose={() => setZoteroTarget(null)} />}
    <Drawer title={activeReading?.title} open={!!activeReading}
      onClose={() => setReading(null)}
      extra={activeReading?.asset === 'note' && (
        <Button size="small" icon={<ReloadOutlined />} loading={isRegenerating} disabled={isRegenerating}
          onClick={() => { if (!isRegenerating && activeReading) regenerateNote.mutate(activeReading.recId) }}>
          {isRegenerating ? '正在重新生成…' : '重新生成笔记'}
        </Button>
      )}
      size="min(960px, 100vw)" zIndex={1010} push={false} destroyOnHidden>
      {activeReading && <iframe key={activeReading.url} className="radar-reading-frame" title={activeReading.title} src={activeReading.url} sandbox={activeReading.asset === 'note' ? '' : undefined} />}
    </Drawer>
    {activeAudit?.decision && <EvidenceAuditDrawer key={activeAudit.id} open recId={activeAudit.id}
      paperTitle={activeAudit.paper.title} snapshot={activeAudit.decision} embedded
      onClose={() => setAuditItem(null)}
      onOpenPdf={page => setReading({ recId: activeAudit.id, asset: 'pdf', title: activeAudit.paper.title,
        url: resolveApiUrl(`/api/member/radar/readings/${activeAudit.id}/pdf`) + (page ? `#page=${page}` : '') })}
      onOpenNote={() => setReading({ recId: activeAudit.id, asset: 'note', title: activeAudit.paper.title,
        url: resolveApiUrl(`/api/member/radar/readings/${activeAudit.id}/note`) })} />}
  </>

  return {
    list, items, total, focused, facets: list.data?.facets, collectionFacets: list.data?.collection_facets,
    hasMore: !focused && page === 1 && items.length < total && pageSize < PAGE_LIMIT,
    // Past 100 rows the list pages instead of growing; the endpoint caps page_size at 100.
    paged: !focused && (page > 1 || (pageSize >= PAGE_LIMIT && total > PAGE_LIMIT)),
    page, pageCount: Math.max(1, Math.ceil(total / pageSize)),
    goToPage: (value: number) => setPage(value),
    reachedLimit: !focused && items.length < total && pageSize >= PAGE_LIMIT,
    loadMore: () => setPageSize(size => Math.min(PAGE_LIMIT, size + PAGE_STEP)),
    readState, setReadState: (value: ReadState) => { setReadStateValue(value); resetPage() },
    tier, setTier: (value: TierFilter) => { setTierValue(value); resetPage() },
    collection, setCollection: (value: CollectionFilter) => { setCollectionValue(value); resetPage() },
    query, setQuery: (value: string) => { setQueryValue(value.trim()); resetPage() },
    hasScopedFilter, fallback, fallbackDate, currentDay,
    direction, setDirection: (value?: number) => { setDirectionValue(value); resetPage() },
    range, setRange: (value: [string, string] | null) => { setRangeValue(value); resetPage() },
    markAllRead, readingState, feedback, regenerateNote,
    receiptFor: (item: PortalRecommendation) => receiptView(byPaper[item.paper.id]),
    overlayOpen: Boolean(activeReading || activeAbstract || activeAudit || activeZotero),
    markRead,
    sendFeedback: (item: PortalRecommendation, action: FeedbackAction) => {
      if (feedback.isPending) return
      if (!item.feedback_actions.includes(action)) feedback.mutate({ paper_id: item.paper.id, action })
    },
    toggleRead: (item: PortalRecommendation) => {
      if (isManagedWorkspace()) readingState.mutate({ id: item.id, read: !item.read_at })
    },
    openReading: (item: PortalRecommendation, asset: 'note' | 'pdf', page?: number | null) => {
      markRead(item)
      setReading({ recId: item.id, asset, title: item.paper.title,
        url: resolveApiUrl(`/api/member/radar/readings/${item.id}/${asset}`) + (page ? `#page=${page}` : '') })
    },
    openAbstract: (item: PortalRecommendation) => { markRead(item); setAbstractItem(item) },
    openAudit: (item: PortalRecommendation) => { markRead(item); setAuditItem(item) },
    openZotero: (item: PortalRecommendation) => {
      const view = receiptView(byPaper[item.paper.id])
      if (view?.busy) return
      setZoteroTarget({ paperId: item.paper.id, recommendationId: item.id, title: item.paper.title, receipt: view?.receipt })
    },
    links: (item: PortalRecommendation) => ({
      paper: safeHttpUrl(item.paper.url),
      pdf: safeHttpUrl(item.paper.pdf_url),
      localPdf: Boolean(item.decision?.document_id),
    }),
    overlays,
  }
}

export type RecommendationFeed = ReturnType<typeof useRecommendationFeed>
