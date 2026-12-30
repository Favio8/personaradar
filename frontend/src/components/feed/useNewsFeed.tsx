import { useRef, useState } from 'react'
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient, type InfiniteData } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { App } from 'antd'
import { api } from '../../api'
import { serviceWaitText } from '../../desktopBridge'
import { topicRuleFor, type TopicRule } from '../newsArchiveHelpers'
import type { HistoryDatesPage, Story } from '../SubscriptionNews'
import { useWorkspaceRuntime } from '../workspaceRuntime'

export type NewsView = 'unread' | 'latest' | 'interested' | 'archive'
type NewsPage = { items: Story[]; has_more: boolean; timezone?: string; topics: TopicRule[] }

const root = '/api/member/radar/delivery'
// Every key starts with 'subscription-news', so the classic news view and these lists invalidate each other.
const newsKey = ['subscription-news'] as const

export const NEWS_VIEWS: { value: NewsView; label: string }[] = [
  { value: 'latest', label: '最新' },
  { value: 'unread', label: '未读' },
  { value: 'interested', label: '感兴趣' },
  { value: 'archive', label: '归档' },
]

export function dedupeNewsItems<T extends { id: number }>(items: T[]): T[] {
  const seen = new Set<number>()
  const unique: T[] = []
  for (const item of items) {
    if (seen.has(item.id)) continue
    seen.add(item.id)
    unique.push(item)
  }
  return unique
}

/** Data and actions for the compact news layouts; endpoints and messages match SubscriptionNews. */
export function useNewsFeed({ enabled = true }: { enabled?: boolean } = {}) {
  const { message } = App.useApp()
  const client = useQueryClient()
  const [params, setParams] = useSearchParams()
  const linked = Number(params.get('news'))
  const [view, setViewValue] = useState<NewsView>('latest')
  const [query, setQueryValue] = useState('')
  const [selectedDate, setSelectedDateValue] = useState<string | null>(null)
  const [datesPage, setDatesPageValue] = useState(1)
  const markingReadRef = useRef<Set<number>>(new Set())
  const refreshWait = serviceWaitText(useWorkspaceRuntime(), 'news')

  const showingDateIndex = view === 'archive' && selectedDate === null
  const apiView = view === 'archive' ? 'history' : view

  const historyDates = useQuery({
    queryKey: [...newsKey, 'history-dates', datesPage, query],
    enabled: enabled && view === 'archive',
    queryFn: ({ signal }) => {
      const search = new URLSearchParams({ page: String(datesPage), page_size: '30' })
      if (query) search.set('q', query)
      return api<HistoryDatesPage>(`${root}/news/history-dates?${search.toString()}`, { signal })
    },
    placeholderData: keepPreviousData,
    refetchInterval: showingDateIndex ? 30_000 : false,
    refetchIntervalInBackground: false,
  })

  const listKey = [...newsKey, 'compact', apiView, query, view === 'archive' ? (selectedDate ?? '') : ''] as const
  const list = useInfiniteQuery({
    queryKey: listKey,
    enabled: enabled && !showingDateIndex,
    initialPageParam: 1,
    queryFn: ({ pageParam, signal }) => {
      const search = new URLSearchParams({ view: apiView, page: String(pageParam) })
      if (query) search.set('q', query)
      if (view === 'archive' && selectedDate) search.set('date', selectedDate)
      return api<NewsPage>(`${root}/news?${search.toString()}`, { signal })
    },
    getNextPageParam: (last, pages) => last.has_more ? pages.length + 1 : undefined,
    placeholderData: keepPreviousData,
    refetchInterval: q => (q.state.data?.pages.length ?? 0) > 1 ? 60_000 : 20_000,
    refetchIntervalInBackground: false,
  })
  const linkedStory = useQuery({
    queryKey: [...newsKey, linked],
    enabled: enabled && linked > 0,
    queryFn: ({ signal }) => api<NewsPage>(`${root}/news?item_id=${linked}`, { signal }),
    retry: false,
  })

  const patch = (id: number, change: Partial<Story>, targetLinked?: number) => {
    client.setQueriesData<InfiniteData<NewsPage>>(
      { queryKey: [...newsKey, 'compact'] },
      old => old && Array.isArray(old.pages)
        ? { ...old, pages: old.pages.map(page => ({ ...page, items: page.items.map(item => item.id === id ? { ...item, ...change } : item) })) }
        : old,
    )
    const linkedId = targetLinked ?? linked
    if (linkedId > 0) {
      client.setQueryData<NewsPage>([...newsKey, linkedId], old => old && {
        ...old, items: old.items.map(item => item.id === id ? { ...item, ...change } : item),
      })
    }
  }
  const reading = useMutation({
    mutationFn: ({ id, read, feedback }: {
      id: number; read?: boolean; feedback?: 'interested' | 'hidden' | 'clear'; quiet?: boolean; linkedId?: number
    }) =>
      api(`${root}/news/${id}/reading`, { method: 'PUT', body: JSON.stringify({ read, feedback }) }),
    onMutate: async () => {
      await client.cancelQueries({ queryKey: newsKey })
    },
    onSuccess: (_, variables) => {
      if (variables.read !== undefined) patch(variables.id, { read_at: variables.read ? new Date().toISOString() : null }, variables.linkedId)
      if (variables.feedback !== undefined) {
        patch(variables.id, { feedback: variables.feedback === 'clear' ? null : variables.feedback }, variables.linkedId)
        if (variables.feedback === 'hidden' && view !== 'archive') {
          client.setQueriesData<InfiniteData<NewsPage>>(
            {
              queryKey: [...newsKey, 'compact'],
              predicate: q => q.queryKey[2] !== 'history',
            },
            old => old && Array.isArray(old.pages)
              ? { ...old, pages: old.pages.map(page => ({ ...page, items: page.items.filter(item => item.id !== variables.id) })) }
              : old,
          )
        }
        if (variables.feedback === 'interested') void message.success('已标记为感兴趣，可在「感兴趣」查看')
        else if (variables.feedback === 'hidden') void message.success('已隐藏这条资讯，可在「归档」按日期恢复')
        else void message.success('已更新标记')
      }
      // Keep the visible unread list stable so hiding/starring does not evict the next item just marked read.
      const deferActiveRefetch = Boolean(variables.quiet || (variables.feedback !== undefined && view === 'unread'))
      void client.invalidateQueries({ queryKey: newsKey, refetchType: deferActiveRefetch ? 'none' : 'active' })
      void client.invalidateQueries({ queryKey: [...newsKey, 'badge'] })
    },
    onSettled: (_, __, variables) => {
      markingReadRef.current.delete(variables.id)
    },
    onError: error => void message.error(error.message),
  })
  const markAllRead = useMutation({
    mutationFn: () => {
      const search = new URLSearchParams({ view: apiView })
      if (query) search.set('q', query)
      if (view === 'archive' && selectedDate) search.set('date', selectedDate)
      return api<{ marked: number }>(`${root}/news/read-all?${search.toString()}`, { method: 'POST' })
    },
    onSuccess: res => {
      void client.invalidateQueries({ queryKey: newsKey })
      void message.success(res.marked > 0 ? `已将 ${res.marked} 条资讯标为已读` : '当前没有未读资讯')
    },
    onError: error => void message.error(error.message),
  })
  const topic = useMutation({
    mutationFn: ({ item_id, label, preference }: { item_id?: number; label: string; preference: 'followed' | 'blocked' | 'clear' }) =>
      api(`${root}/news-topics`, { method: 'PUT', body: JSON.stringify({ item_id, label, preference }) }),
    onSuccess: (_, change) => {
      void client.invalidateQueries({ queryKey: newsKey })
      if (change.preference === 'followed') void message.success(`已关注主题「${change.label}」，匹配资讯将显示在「感兴趣」`)
      else if (change.preference === 'blocked') void message.success(`已屏蔽主题「${change.label}」`)
      else void message.success(`已取消主题规则「${change.label}」`)
    },
    onError: error => void message.error(error.message),
  })
  const refresh = useMutation({
    mutationFn: () => api(`${root}/refresh`, { method: 'POST' }),
    onSuccess: () => void message.success('正在检查订阅源，有更新时列表会自动刷新'),
    onError: error => void message.error(error.message),
  })

  const pages = list.data?.pages ?? []
  const items = showingDateIndex ? [] : dedupeNewsItems(pages.flatMap(page => page.items))
  const rules = pages[0]?.topics ?? historyDates.data?.topics ?? []
  const linkedItem = linked > 0 ? linkedStory.data?.items[0] : undefined
  const archiveDates = historyDates.data?.dates ?? []
  const selectedDateIndex = selectedDate ? archiveDates.findIndex(row => row.date === selectedDate) : -1
  const newerDate = selectedDateIndex > 0 ? archiveDates[selectedDateIndex - 1].date : null
  const olderDate = selectedDateIndex >= 0 && selectedDateIndex < archiveDates.length - 1 ? archiveDates[selectedDateIndex + 1].date : null
  const selectedBucket = selectedDateIndex >= 0 ? archiveDates[selectedDateIndex] : null

  const clearLink = () => {
    if (linked > 0) {
      const next = new URLSearchParams(params)
      next.delete('news')
      setParams(next, { replace: true })
    }
  }

  return {
    list, items, rules, view, query, refreshWait, linkedItem,
    historyDates, archiveDates, showingDateIndex, selectedDate, datesPage,
    selectedBucket, newerDate, olderDate,
    timezone: pages[0]?.timezone ?? historyDates.data?.timezone,
    linkedFailed: linked > 0 && linkedStory.isError,
    clearLink,
    setView: (value: NewsView) => {
      setViewValue(value)
      if (value !== 'archive') setSelectedDateValue(null)
      if (value === 'archive') setDatesPageValue(1)
    },
    setSelectedDate: (value: string | null) => {
      clearLink()
      setSelectedDateValue(value)
    },
    setDatesPage: (value: number) => setDatesPageValue(value),
    setQuery: (value: string) => {
      clearLink()
      setQueryValue(value.trim())
      setDatesPageValue(1)
    },
    hasUnread: items.some(item => !item.read_at),
    markAllRead, refresh, topic, reading,
    markRead: (item: Story) => {
      if (item.read_at || markingReadRef.current.has(item.id)) return
      markingReadRef.current.add(item.id)
      reading.mutate({ id: item.id, read: true, quiet: true, linkedId: linked })
    },
    toggleRead: (item: Story) => reading.mutate({ id: item.id, read: !item.read_at, linkedId: linked }),
    toggleFeedback: (item: Story, feedback: 'interested' | 'hidden') =>
      reading.mutate({ id: item.id, feedback: item.feedback === feedback ? 'clear' : feedback, linkedId: linked }),
    topicState: (label: string) => topicRuleFor(label, rules),
  }
}

export type NewsFeed = ReturnType<typeof useNewsFeed>
