import { useEffect, useRef } from 'react'
import { Alert, Button, Drawer, Spin } from 'antd'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'
import { serviceWaitText } from '../desktopBridge'
import PaperAbstractText from './PaperAbstractText'
import { safeHttpUrl } from './safeUrl'
import { useWorkspaceRuntime } from './workspaceRuntime'

interface AbstractResult {
  original: string
  source_hash: string | null
  status: 'not_requested' | 'queued' | 'running' | 'completed' | 'failed' | 'unavailable'
  translation: string | null
  error: string | null
}

export default function PaperAbstractDrawer({ recId, title, original, sourceUrl, onClose }: {
  recId: number; title: string; original: string; sourceUrl: string; onClose: () => void
}) {
  const path = '/api/member/radar/abstracts/' + recId
  const client = useQueryClient()
  const key = ['recommendation-abstract', recId] as const
  const automatic = useRef<string | null>(null)
  const translationWait = serviceWaitText(useWorkspaceRuntime(), 'interactive')
  const query = useQuery({
    queryKey: key,
    queryFn: () => api<AbstractResult>(path),
    retry: false,
    refetchOnMount: 'always',
    refetchInterval: ({ state }) => ['queued', 'running'].includes(state.data?.status ?? '') ? 1800 : false,
  })
  const start = useMutation({
    mutationFn: () => api<AbstractResult>(path, { method: 'POST' }),
    onMutate: async () => {
      await client.cancelQueries({ queryKey: key })
    },
    onSuccess: result => client.setQueryData(key, result),
  })
  const sourceVersion = query.data?.source_hash
  const status = query.data?.status
  const translate = start.mutate
  useEffect(() => {
    if (
      !translationWait &&
      !query.isFetching &&
      query.isFetchedAfterMount &&
      status === 'not_requested' &&
      sourceVersion &&
      automatic.current !== sourceVersion
    ) {
      automatic.current = sourceVersion
      translate()
    }
  }, [status, sourceVersion, translate, translationWait, query.isFetching, query.isFetchedAfterMount])

  const source = query.data?.original ?? original
  const safeSourceUrl = safeHttpUrl(sourceUrl)
  const waiting = start.isPending || status === 'queued' || status === 'running'
  return <Drawer title="完整摘要" open size="min(1040px, 100vw)" push={false} onClose={onClose}>
    <h3 className="abstract-paper-title">{title}</h3>
    {source ? <div className="abstract-columns">
      <section aria-label="摘要原文">
        <h4>摘要原文</h4>
        <PaperAbstractText text={source} />
      </section>
      <section aria-label="中文译文">
        <h4>中文译文</h4>
        {status === 'completed' && query.data?.translation && <PaperAbstractText text={query.data.translation} lang="zh-CN" />}
        {waiting && <p role="status"><Spin size="small" /> {status === 'queued' ? '等待模型处理…' : '正在翻译完整摘要…'}</p>}
        {query.isPending && !waiting && <p role="status">正在读取翻译状态…</p>}
        {status === 'not_requested' && translationWait && <p role="status">{translationWait}</p>}
        {status === 'not_requested' && !waiting && !translationWait && !query.error && !start.error && (
          <p><Button type="primary" size="small" onClick={() => translate()}>翻译完整摘要</Button></p>
        )}
        {(query.error || start.error || status === 'failed') && <Alert
          type="warning" showIcon
          title={query.error?.message ?? start.error?.message ?? query.data?.error ?? '中文翻译未完成'}
          action={<Button size="small" disabled={waiting || (!query.isError && Boolean(translationWait))} onClick={() => {
            if (query.isError) void query.refetch()
            else translate()
          }}>重试</Button>}
        />}
      </section>
    </div> : <Alert type="info" showIcon title="来源暂无可用摘要"
      action={safeSourceUrl && <Button type="link" href={safeSourceUrl} target="_blank" rel="noopener noreferrer">打开原文</Button>}
    />}
  </Drawer>
}
