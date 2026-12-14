import { useEffect, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Alert, App, Button, Card, Checkbox, Collapse, Empty, Input, List, Modal, Select, Space, Tag, Typography } from 'antd'
import { Link } from 'react-router-dom'
import { api, queryString } from '../api'
import { PageTitle } from '../components/Common'
import {
  buildHotPreviewSignature,
  HotPreviewTracker,
  isAbortError,
  resolveHotPreviewTargets,
  type HotPreviewTarget,
} from '../components/hotDeliveryGuard'
import HotTrendChart from '../components/HotTrendChart'
import { safeHttpUrl } from '../components/safeUrl'
import { newRequestUuid } from '../requestKey'

interface ReportLink { news_item_id: number; title: string; url: string; original_url?: string | null; source_name: string; provider?: string }
interface HotEntry {
  rank: number; event_id: string; title: string; summary: string; heat_index: string
  source_count: number; report_count: number; trend: string; trend_pct?: string | null
  first_report_at: string; latest_at: string; badges?: string[]; spark?: Array<number | null>; links?: ReportLink[]
}
interface HotListing {
  status?: string; entries?: HotEntry[]; empty_reason?: string; computed_at?: string
  snapshot_id?: string; stale?: boolean; partial?: boolean; warning?: string
  coverage?: { feeds: number; healthy: number; lagging: number; pending_items: number; note?: string
    diagnostics?: { recent_reports: number; events: number; qualified_events: number }
    details?: Array<{ feed_id: number; name: string; status: string; error_code?: string; last_success_at?: string }> }
}
interface Preview { preview_token: string; targets: Array<{ target_type: string; target_id: string; entries: HotEntry[]; excluded_event_ids: string[]; card?: { elements: Array<{ tag: string; content?: string; elements?: Array<{ content: string }> }> } }> }
interface Delivery extends HotPreviewTarget { id: string; status: string; error?: string; message_id?: string }
const categories = [['all', '全部'], ['ai-models', 'AI 模型'], ['ai-products', 'AI 产品'], ['industry', '行业'], ['paper', '论文'], ['tip', '技巧'], ['other', '其他']].map(([value, label]) => ({ value, label }))
const trends: Record<string, string> = { unknown: '历史不足，暂不比较', new: '新出现', up: '上升', down: '下降', flat: '持平' }
const statuses: Record<string, string> = { queued: '等待发送', sending: '发送中', sent: '已发送', deferred: '已延期', failed: '发送失败', unknown: '结果未知，需核验收据', cancelled: '已取消，请重新预览' }
const time = (value?: string) => value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) : '—'
const collectionStatuses: Record<string, string> = { healthy: '采集正常', stale: '采集落后', never_collected: '尚未成功采集', failed: '最近采集失败' }
const collectionErrors: Record<string, string> = { rate_limited: '上游限流，等待退避重试', upstream_denied: '上游拒绝访问', feed_unavailable: '订阅地址暂不可用', timeout: '请求超时', network: '网络连接失败', address_rejected: '地址安全校验未通过', tls: '安全连接校验失败', collection_failed: '采集失败' }

export default function HotTopicsPage({ member = false }: { member?: boolean }) {
  const { message } = App.useApp()
  const prefix = '/api/' + (member ? 'member' : 'admin') + '/hot'
  const [category, setCategory] = useState('all')
  const [search, setSearch] = useState('')
  const [q, setQ] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [sharing, setSharing] = useState(false)
  const [targetKeys, setTargetKeys] = useState<string[]>([])
  const [previewState, setPreviewState] = useState<{
    preview: Preview
    clientRequestId: string
    signature: string
  } | null>(null)
  const [deliveries, setDeliveries] = useState<Delivery[]>([])
  const [previewTracker] = useState(() => new HotPreviewTracker())
  const invalidatePreview = () => {
    previewTracker.invalidate()
    setPreviewState(null)
  }
  useEffect(() => () => previewTracker.invalidate(), [previewTracker])
  useEffect(() => { const timer = setTimeout(() => setQ(search.trim()), 400); return () => clearTimeout(timer) }, [search])
  const query = useQuery({
    queryKey: ['hot-ranking', member, category, q],
    queryFn: ({ signal }) => api<HotListing>(prefix + queryString({ category, q }), { signal }),
    retry: false, refetchInterval: current => current.state.data?.status === 'preparing' ? 3000 : false,
  })
  const targets = useQuery({
    queryKey: ['hot-targets', member], enabled: sharing,
    queryFn: ({ signal }) => api<{ chats: Array<{ id: string; name: string }>; users: Array<{ id: string; name: string }> }>(prefix + '/targets', { signal }),
  })
  const data = query.data
  const targetName = ({ target_type, target_id }: { target_type: string; target_id: string }) => {
    const options = target_type === 'chat' ? targets.data?.chats : targets.data?.users
    return options?.find(option => option.id === target_id)?.name || target_id
  }
  const previewTargets = resolveHotPreviewTargets(member, targetKeys, targets.data?.users)
  const previewSignature = buildHotPreviewSignature(data?.snapshot_id, selected, previewTargets)
  useEffect(() => {
    previewTracker.invalidate()
  }, [sharing, previewSignature, previewTracker])
  const recompute = useMutation({
    mutationFn: () => api(prefix + '/recompute', { method: 'POST' }),
    onSuccess: () => { void query.refetch() }, onError: (error: Error) => message.error(error.message),
  })
  const makePreview = useMutation({
    mutationFn: ({
      snapshotId,
      eventIds,
      resolvedTargets,
      signature,
    }: {
      snapshotId: string
      eventIds: string[]
      resolvedTargets: HotPreviewTarget[]
      signature: string
    }) => {
      const token = previewTracker.begin(signature)
      return api<Preview>(prefix + '/preview', {
        method: 'POST',
        signal: token.signal,
        body: JSON.stringify({
          snapshot_id: snapshotId,
          event_ids: eventIds,
          targets: resolvedTargets,
        }),
      }).then((value) => ({ value, generation: token.generation, signature: token.signature }))
    },
    onSuccess: ({ value, generation, signature }) => {
      if (!previewTracker.isCurrent(generation, signature)) return
      setPreviewState({ preview: value, clientRequestId: newRequestUuid(), signature })
    },
    onError: (error: Error) => {
      if (isAbortError(error)) return
      message.error(error.message)
    },
  })
  const send = useMutation({
    mutationFn: ({ previewToken, clientRequestId }: { previewToken: string; clientRequestId: string }) =>
      api<{ deliveries: Delivery[] }>(prefix + '/deliveries', {
        method: 'POST',
        body: JSON.stringify({ preview_token: previewToken, client_request_id: clientRequestId }),
      }),
    onSuccess: value => {
      previewTracker.invalidate()
      setDeliveries(value.deliveries)
      setSharing(false)
      setPreviewState(null)
    },
    onError: (error: Error) => message.error(error.message),
  })
  const receiptIds = deliveries.map(d => d.id)
  const receipts = useQuery({
    queryKey: ['hot-deliveries', member, receiptIds], enabled: receiptIds.length > 0,
    queryFn: async ({ signal }) => {
      const params = new URLSearchParams(receiptIds.map(id => ['ids', id]))
      const result = await api<{ deliveries: Delivery[] }>(prefix + '/deliveries?' + params, { signal })
      return result.deliveries
    },
    refetchInterval: current => !current.state.error && current.state.data?.some(d => ['queued', 'sending', 'deferred'].includes(d.status)) ? 3000 : false,
  })
  const activePreview = !data?.stale && !targets.isError && previewState?.signature === previewSignature ? previewState : null
  const preview = activePreview?.preview ?? null
  const entries = data?.entries ?? []
  return <>
    <PageTitle title="热点榜" description={member ? '我的订阅热点。基于本系统已收集且你可见的资讯计算。' : '基于本系统已收集的官方资讯源计算，热度是本地指数。'}
      extra={<Space wrap>
        <Button onClick={() => { setSelected([]); void query.refetch() }} loading={query.isFetching}>刷新</Button>
        {!member && <Button onClick={() => recompute.mutate()} loading={recompute.isPending}>重算本地榜单</Button>}
        <Button type="primary" disabled={!selected.length || !data?.snapshot_id || data.stale} onClick={() => { invalidatePreview(); setSharing(true) }}>
          {member ? '私发给自己' : '预览并分享'}（{selected.length}/5）
        </Button>
      </Space>} />
    <Space wrap style={{ marginBottom: 16 }}>
      <Select aria-label="热点分类" value={category} options={categories} style={{ width: 150 }} onChange={value => { setCategory(value); setSelected([]) }} />
      <Input aria-label="搜索热点" placeholder="搜索可见事件标题和摘要" maxLength={200} value={search} onChange={e => { setSearch(e.target.value); setSelected([]) }} allowClear style={{ maxWidth: '100%', width: 270 }} />
    </Space>
    {query.isError && <Alert type="error" showIcon message={query.error.message} />}
    {data?.status === 'preparing' && <Alert type="info" showIcon message="正在整理已收集资讯" description="计算完成后自动更新" />}
    {(data?.partial || data?.stale) && <Alert type="warning" showIcon message={data.stale ? '榜单已过期，请重算后发送' : data.coverage?.lagging ? '部分来源采集落后，历史比较可能不可用' : '部分内容仍在整理，完成后重新计算热点'} />}
    {data?.warning && <Alert type="warning" message={data.warning} />}
    {data?.coverage && <Typography.Paragraph type="secondary">
      {data.coverage.feeds} 个已启用源 · {data.coverage.healthy} 个健康 · {data.coverage.lagging} 个落后 · {data.coverage.pending_items} 条待整理。计算时间：{time(data.computed_at)}（北京时间）
      <br />待整理为零仅表示已入库内容处理完毕，不代表来源采集完整。
    </Typography.Paragraph>}
    {data?.coverage?.diagnostics && <Typography.Paragraph>
      可见范围近 48 小时：{data.coverage.diagnostics.recent_reports} 篇报道 · {data.coverage.diagnostics.events} 个已整理事件 · {data.coverage.diagnostics.qualified_events} 个满足两来源条件的事件
    </Typography.Paragraph>}
    {!!data?.coverage?.details?.length && <Collapse style={{ marginBottom: 16 }} items={[{ key: 'collection', label: '查看订阅来源采集状态', children: <List size="small" dataSource={data.coverage.details} renderItem={feed => <List.Item>
      <Space wrap><b>{feed.name}</b><span>{collectionStatuses[feed.status] ?? '状态待更新'}</span>
        {feed.error_code && <span>{collectionErrors[feed.error_code] ?? '采集失败'}</span>}
        <span>最近成功：{time(feed.last_success_at)}</span></Space>
    </List.Item>} /> }]} />}
    {entries.length ? <List dataSource={entries} renderItem={item => <List.Item style={{ display: 'block' }}>
      <Card size="small" style={{ borderColor: item.rank <= 3 ? '#faad14' : undefined }}>
        <Space align="start">
          <Checkbox aria-label={'选择 ' + item.title} checked={selected.includes(item.event_id)} disabled={selected.length >= 5 && !selected.includes(item.event_id)}
            onChange={e => setSelected(current => e.target.checked ? [...current, item.event_id] : current.filter(id => id !== item.event_id))} />
          <div style={{ minWidth: 0 }}>
            <Typography.Title level={4}><Link to={(member ? '/portal' : '') + '/hot/events/' + item.event_id}>{item.rank}. {item.title}</Link></Typography.Title>
            <Typography.Paragraph>{item.summary}</Typography.Paragraph>
            <Space wrap><Tag color="volcano">热度 {item.heat_index}</Tag><span>{item.source_count} 个来源 · {item.report_count} 篇文章</span>
              <span>{trends[item.trend] ?? item.trend}{item.trend_pct != null ? ' ' + item.trend_pct + '%' : ''}</span>
              {(item.badges ?? []).map(badge => <Tag key={badge}>{badge}</Tag>)}</Space>
            <Typography.Paragraph type="secondary">首报 {time(item.first_report_at)} · 最新 {time(item.latest_at)}</Typography.Paragraph>
            <HotTrendChart points={item.spark ?? []} endTime={data?.computed_at} />
            <Collapse items={[{ key: 'sources', label: '查看可见报道与原文', children: <Space orientation="vertical">
              {(item.links ?? []).map(link => {
                const linkUrl = safeHttpUrl(link.url)
                const origUrl = safeHttpUrl(link.original_url)
                const label = `${link.provider === 'aihot' ? 'AIHOT' : link.source_name}：${link.title}`
                return <span key={link.news_item_id}>
                  {linkUrl ? <a href={linkUrl} target="_blank" rel="noopener noreferrer">{label}</a> : label}
                  {origUrl && <> · <a href={origUrl} target="_blank" rel="noopener noreferrer">原文</a></>}
                </span>
              })}
            </Space> }]} />
          </div>
        </Space>
      </Card>
    </List.Item>} /> : data?.status !== 'preparing' && !query.isPending && <Empty description={data?.empty_reason ?? '当前筛选无热点'} />}
    <Typography.Paragraph type="secondary">口径：滚动 48 小时，24 小时半衰期，至少两个可识别来源；同一来源多篇报道只计一次。六小时趋势在连续健康观察时才比较。历史缺口保留为空；这不是 AIHOT 官方热度或全网讨论量。</Typography.Paragraph>
    {receipts.isError && <Alert type="warning" message="回执更新失败，下方显示上次状态" description={receipts.error.message}
      action={<Button loading={receipts.isFetching} onClick={() => void receipts.refetch()}>刷新回执</Button>} />}
    {(receipts.data ?? deliveries).map(d => <Alert key={d.id} type={d.status === 'sent' ? 'success' : d.status === 'failed' || d.status === 'unknown' ? 'warning' : 'info'} message={targetName(d) + ' · ' + (statuses[d.status] ?? d.status)} description={d.error}
      action={d.status === 'failed' && !receipts.isError ? <Button onClick={() => { void api(prefix + '/deliveries/' + d.id + '/retry', { method: 'POST' }).then(() => receipts.refetch()).catch((e: Error) => message.error(e.message)) }}>重试发送</Button> : undefined} />)}
    <Modal title={member ? '预览私发给自己' : '逐目标预览热点卡片'} open={sharing}
      closable={!send.isPending} maskClosable={!send.isPending} keyboard={!send.isPending}
      onCancel={() => { if (!send.isPending) { invalidatePreview(); setSharing(false) } }} footer={null}>
      {targets.isError && <Alert type="error" message={targets.error.message} />}
      {!member && <Select aria-label="接收目标" mode="multiple" maxCount={10} placeholder="选择接收目标，最多 10 个" style={{ width: '100%' }} disabled={send.isPending} value={targetKeys} onChange={keys => { invalidatePreview(); setTargetKeys(keys) }}
        options={[...(targets.data?.chats ?? []).map(t => ({ value: 'chat:' + t.id, label: '群：' + t.name })),
          ...(targets.data?.users ?? []).map(t => ({ value: 'user:' + t.id, label: '成员：' + t.name }))]} />}
      <Button style={{ marginTop: 12 }} disabled={send.isPending || targets.isPending || targets.isError || !data?.snapshot_id || data.stale || !selected.length || !previewTargets.length}
        onClick={() => {
          if (!data?.snapshot_id || !previewTargets.length || send.isPending) return
          invalidatePreview()
          makePreview.mutate({
            snapshotId: data.snapshot_id,
            eventIds: selected,
            resolvedTargets: previewTargets,
            signature: previewSignature,
          })
        }} loading={makePreview.isPending}>生成预览</Button>
      {preview?.targets.map(target => <Card key={target.target_type + ':' + target.target_id} title={targetName(target) + ' · ' + (target.target_type === 'chat' ? '群官方源热点' : '个人订阅热点')} style={{ marginTop: 12 }}>
        {target.excluded_event_ids.length > 0 && <Alert type="warning" message={target.excluded_event_ids.length + ' 个事件在接收范围不足两个来源，已剔除'} />}
        {target.entries.map(entry => <div key={entry.event_id}><b>{entry.rank}. {entry.title}</b><p>{entry.summary}</p><p>热度 {entry.heat_index} · {entry.source_count} 个来源</p></div>)}
        {target.card && <Collapse defaultActiveKey={['card']} items={[{ key: 'card', label: '将发送的卡片正文与链接', children: target.card.elements.map((element, i) => <Typography.Paragraph key={i} style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{element.content || element.elements?.map(e => e.content).join('\n')}</Typography.Paragraph>) }]} />}
      </Card>)}
      {activePreview && <Button type="primary" style={{ marginTop: 12 }} loading={send.isPending} disabled={makePreview.isPending}
        onClick={() => {
          if (!send.isPending) {
            send.mutate({
              previewToken: activePreview.preview.preview_token,
              clientRequestId: activePreview.clientRequestId,
            })
          }
        }}>确认发送以上预览</Button>}
    </Modal>
  </>
}
