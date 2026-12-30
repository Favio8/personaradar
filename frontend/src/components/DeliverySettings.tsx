import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { DisclosureChevron } from './DisclosureChevron'
import { Alert, App, Button, Card, Checkbox, Input, Select, Space, Spin, Switch, Tag, Typography } from 'antd'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'
import { desktopAutostart, isTauriDesktop } from '../desktopBridge'
import DailyScanSettings from './DailyScanSettings'
import {
  deliveryEndpoint as endpoint,
  deliveryKey,
  deliveryTime,
  noticeKey,
  type DeliveryPreferences as Preferences,
  type DeliveryStatus,
} from './deliveryHelpers'
import { collectionOptions, loadZoteroCollections } from './zoteroDisplay'

type RuleEdit = { enabled: boolean; direction?: number; collection?: string }

export default function DeliverySettings() {
  const client = useQueryClient()
  const navigate = useNavigate()
  const { message } = App.useApp()
  const settings = useQuery({
    queryKey: deliveryKey,
    queryFn: ({ signal }) => api<DeliveryStatus>(endpoint, { signal }),
    retry: false,
    refetchInterval: 20_000,
  })
  const data = settings.data
  const [draft, setDraft] = useState<Preferences | null>(null)
  const [ruleEdit, setRuleEdit] = useState<RuleEdit | null>(null)
  const [feedUrl, setFeedUrl] = useState('')
  const selected = draft ?? data?.preferences
  const rule = ruleEdit ?? {
    enabled: Boolean(selected?.archive_rule),
    direction: selected?.archive_rule?.direction_id,
    collection: selected?.archive_rule?.collection_key,
  }
  const library = useQuery({
    queryKey: ['zotero-collections'], queryFn: loadZoteroCollections,
    enabled: rule.enabled, retry: false,
  })
  const directory = library.data
  const knownRule = selected?.archive_rule
  const unavailableRule = rule.enabled && ruleEdit === null && knownRule && directory && (
    directory.mode !== knownRule.mode || directory.library_id !== knownRule.library_id ||
    !directory.items.some(folder => folder.key === knownRule.collection_key && folder.can_write)
  )
  const writableCollection = Boolean(
    rule.collection &&
    directory?.items.some(folder => folder.key === rule.collection && folder.can_write),
  )
  const desiredRule = !rule.enabled ? null : ruleEdit === null ? (unavailableRule ? undefined : knownRule)
    : directory?.can_write && (directory.mode === 'local' || directory.mode === 'web') &&
      rule.direction && rule.collection && writableCollection ? {
        direction_id: rule.direction, collection_key: rule.collection,
        library_id: directory.library_id, mode: directory.mode,
      } : undefined
  const save = useMutation({
    mutationFn: (values: Preferences) => api<DeliveryStatus>(endpoint, { method: 'PUT', body: JSON.stringify(values) }),
    onMutate: async () => {
      await client.cancelQueries({ queryKey: deliveryKey })
    },
    onSuccess: response => {
      client.setQueryData(deliveryKey, response)
      setDraft(null)
      setRuleEdit(null)
      void message.success('已保存推送设置')
    },
  })
  const updateFeeds = useMutation({
    mutationFn: ({ toggle, add }: { toggle?: number; add?: string }) => api('/api/member/news-feeds', {
      method: 'PUT',
      body: JSON.stringify({
        feeds: (data?.sources ?? []).map(source => ({
          feed_id: source.id, enabled: toggle === source.id ? !source.enabled : source.enabled,
        })),
        add_url: add,
      }),
    }),
    onSuccess: async (_, values) => {
      if (values.add) setFeedUrl('')
      await client.invalidateQueries({ queryKey: deliveryKey })
      void message.success(values.add ? '已添加来源' : '已更新来源')
    },
  })
  const preview = useMutation({
    mutationFn: (url: string) => api<{ items: { title: string }[] }>(endpoint + '/preview', {
      method: 'POST', body: JSON.stringify({ url }),
    }),
  })
  const refresh = useMutation({
    mutationFn: () => api(endpoint + '/refresh', { method: 'POST' }),
    onSuccess: () => void message.success('已提交检查，来源状态会自动刷新'),
  })
  const sample = useMutation({
    mutationFn: () => api(endpoint + '/notices/test', { method: 'POST' }),
    onSuccess: () => {
      void message.success('测试提醒已加入消息记录')
      void client.invalidateQueries({ queryKey: noticeKey })
    },
  })
  const startup = useQuery({
    queryKey: ['desktop-autostart'], queryFn: () => desktopAutostart(),
    enabled: isTauriDesktop(), retry: false,
  })
  const changeStartup = useMutation({
    mutationFn: desktopAutostart,
    onSuccess: enabled => client.setQueryData(['desktop-autostart'], enabled),
  })
  const error = settings.error ?? save.error ?? updateFeeds.error ?? refresh.error ?? sample.error ?? changeStartup.error
  const retryAction = settings.error ? <Button size="small" onClick={() => void settings.refetch()}>重试</Button> : undefined
  if (!data || !selected) return error ? <Alert type="error" showIcon title={error.message} action={retryAction} /> : <Spin />
  const resetMutationErrors = () => { save.reset(); updateFeeds.reset(); sample.reset() }
  const change = (next: Partial<Preferences>) => { resetMutationErrors(); setDraft({ ...selected, ...next }) }
  const updateRule = (next: RuleEdit) => { resetMutationErrors(); setRuleEdit(next) }
  const dirs = data.directions.map(item => ({ value: item.direction_id, label: item.name }))
  const feishuConnected = Boolean(data.feishu_connected)
  const feishuStatusHint = feishuConnected
    ? <Space wrap size={6}>
      <Tag color="success">{data.feishu_mode === 'webhook' ? '飞书群 Webhook 已连接' : '飞书私聊已连接'}</Tag>
      {data.feishu_mode === 'app' && data.feishu_worker_online && <Tag color="processing">卡片反馈在线</Tag>}
    </Space>
    : <Space wrap size={6}>
      <Tag>未连接飞书</Tag>
      <Button type="link" size="small" style={{ paddingInline: 0 }}
        onClick={() => navigate('/settings?tab=connections#feishu-connection')}>
        前往连接飞书
      </Button>
    </Space>
  const canSave = desiredRule !== undefined && (draft || ruleEdit) &&
    (!selected.news_enabled || /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(selected.news_time))

  return <div className="radar-panel">
    {error && <Alert type="warning" showIcon title={error.message} action={retryAction} />}
    <DailyScanSettings independent />
    <Card title="论文推送范围" className="ink-card">
      <Space orientation="vertical" style={{ width: '100%' }}>
        <Select mode="multiple" style={{ width: '100%' }} aria-label="参与论文推送的方向"
          placeholder="全部已确认方向" options={dirs} value={selected.paper_directions}
          onChange={paper_directions => change({ paper_directions })} allowClear />
        <Checkbox checked={selected.paper_desktop} onChange={e => change({ paper_desktop: e.target.checked })}>论文桌面提醒</Checkbox>
        <Checkbox checked={Boolean(selected.paper_feishu)} disabled={!feishuConnected}
          onChange={e => change({ paper_feishu: e.target.checked })}>定时论文推送同步到飞书</Checkbox>
        <Checkbox checked={Boolean(selected.manual_scan_feishu)} disabled={!feishuConnected}
          onChange={e => change({ manual_scan_feishu: e.target.checked })}>手动扫描论文也同步到飞书</Checkbox>
        {feishuStatusHint}
      </Space>
    </Card>
    <Card title="资讯推送" className="ink-card">
      <Space orientation="vertical" style={{ width: '100%' }}>
        <Space wrap>
          <Checkbox checked={selected.news_enabled} onChange={e => change({ news_enabled: e.target.checked })}>每日定时汇总</Checkbox>
          <Input type="time" aria-label="资讯推送时间" value={selected.news_time} disabled={!selected.news_enabled}
            style={{ width: 140 }} onChange={e => change({ news_time: e.target.value })} />
        </Space>
        <Checkbox checked={selected.realtime} onChange={e => change({ realtime: e.target.checked })}>发现新资讯即提醒</Checkbox>
        <Select aria-label="资讯提醒范围" options={[
          { value: 'subscriptions', label: '所有订阅更新' },
          { value: 'followed_topics', label: '仅提醒已关注的资讯主题' },
        ]} value={selected.audience === 'profile' ? 'subscriptions' : selected.audience} disabled={!selected.realtime && !selected.news_enabled}
        onChange={audience => change({ audience })} />
        <Checkbox checked={selected.news_desktop} onChange={e => change({ news_desktop: e.target.checked })}>资讯桌面提醒</Checkbox>
        <Checkbox checked={Boolean(selected.news_feishu)} disabled={!feishuConnected}
          onChange={e => change({ news_feishu: e.target.checked })}>每日资讯汇总同步到飞书</Checkbox>
        <Checkbox checked={Boolean(selected.realtime_feishu)} disabled={!feishuConnected}
          onChange={e => change({ realtime_feishu: e.target.checked })}>发现新资讯聚合推送到飞书</Checkbox>
        {!feishuConnected && feishuStatusHint}
        <Typography.Text type="secondary">
          {data.news_schedule.next_run_at
            ? '下次汇总 · ' + deliveryTime(data.news_schedule.next_run_at, data.timezone)
            : '定时汇总已关闭'}
        </Typography.Text>
        {data.news_schedule.status === 'prepared' && <Tag>已准备，待推送</Tag>}
        {data.news_schedule.status === 'empty' && <Tag>本次暂无新推荐</Tag>}
        {data.news_schedule.last_error && <Alert type="warning" title={data.news_schedule.last_error} />}
      </Space>
    </Card>
    <Card title="按方向自动归档" className="ink-card">
      <Space orientation="vertical" style={{ width: '100%' }}>
        <Checkbox checked={rule.enabled} onChange={e => updateRule({ ...rule, enabled: e.target.checked })}>启用一个方向的 Zotero 自动归档</Checkbox>
        {rule.enabled && <>
          <Select aria-label="自动归档方向" placeholder="选择已确认方向" options={dirs}
            value={rule.direction} onChange={direction => updateRule({ ...rule, direction })} />
          <Select aria-label="自动归档分类" placeholder="选择可写分类或子分类"
            options={directory?.can_write ? collectionOptions(directory.items) : []}
            value={rule.collection} loading={library.isFetching}
            onChange={collection => updateRule({ ...rule, collection })} />
          {(library.error || (directory && !directory.can_write)) && <Alert type="warning"
            title="请先在连接设置中授权 Zotero 写入" />}
          {unavailableRule && <Alert type="warning" title="当前归档目标已不可用，请重新选择分类" />}
          <Typography.Text type="secondary">仅归档命中该方向且通过精读核查的论文。方向规则启用时优先于全局归档。</Typography.Text>
        </>}
      </Space>
    </Card>
    <Space wrap>
      <Button type="primary" loading={save.isPending} disabled={!canSave} onClick={() => {
        if (desiredRule !== undefined) {
          save.mutate({
            ...selected,
            paper_feishu: Boolean(selected.paper_feishu),
            manual_scan_feishu: Boolean(selected.manual_scan_feishu),
            news_feishu: Boolean(selected.news_feishu),
            realtime_feishu: Boolean(selected.realtime_feishu),
            archive_rule: desiredRule,
          })
        }
      }}>保存推送设置</Button>
      {isTauriDesktop() && <>
        <Select aria-label="桌面提醒样式" value={selected.reminder_style ?? 'overlay'} style={{ width: 188 }}
          options={[{ value: 'overlay', label: 'PersonaRadar 右下角提醒' }, { value: 'system', label: 'Windows 系统通知' }]}
          onChange={reminder_style => change({ reminder_style })} />
        <Button loading={sample.isPending} onClick={() => { resetMutationErrors(); sample.mutate() }}>发送测试提醒</Button>
        <Checkbox checked={startup.data === true} disabled={startup.isPending || Boolean(startup.error)}
          onChange={e => changeStartup.mutate(e.target.checked)}>随 Windows 登录启动</Checkbox>
      </>}
    </Space>
    <Card title="资讯源" className="ink-card" extra={<Button loading={refresh.isPending} onClick={() => refresh.mutate()}>立即检查</Button>}>
      <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
        {data.sources.filter(source => source.preset || source.enabled || !source.feed_enabled).map(source => (
          <div key={source.id} className="delivery-feed-row">
            <Space wrap>
              <strong>{source.name}</strong>
              {source.preset && <Tag>预置</Tag>}
              {source.daily_issue && <Tag>新一期发布时提醒</Tag>}
              {source.failed && <Tag color="warning">最近检查失败</Tag>}
              <Switch aria-label={'启用 ' + source.name} checked={source.enabled && source.feed_enabled}
                disabled={updateFeeds.isPending || !source.feed_enabled}
                onChange={() => { resetMutationErrors(); updateFeeds.mutate({ toggle: source.id }) }} />
            </Space>
            <Typography.Text type="secondary">最近成功 · {deliveryTime(source.last_success_at, data.timezone)}
              {'　'}最新内容 · {deliveryTime(source.latest_item_at, data.timezone)}
              {'　'}下次可检查 · {deliveryTime(source.next_fetch_at, data.timezone)}</Typography.Text>
          </div>
        ))}
        {data.sources.some(source => !source.preset && !source.enabled && source.feed_enabled) && (
          <details><summary><DisclosureChevron /><span>其他可启用来源</span></summary>
            <Space wrap>{data.sources.filter(source => !source.preset && !source.enabled && source.feed_enabled)
              .map(source => <Button key={source.id} disabled={updateFeeds.isPending}
                onClick={() => { resetMutationErrors(); updateFeeds.mutate({ toggle: source.id }) }}>启用 {source.name}</Button>)}</Space>
          </details>
        )}
        <Space wrap>
          <Input aria-label="RSS 或 Atom 地址" value={feedUrl} maxLength={1000}
            placeholder="添加 RSS 或 Atom 地址" onChange={e => { setFeedUrl(e.target.value); preview.reset(); resetMutationErrors() }} />
          <Button disabled={!feedUrl.trim()} loading={preview.isPending} onClick={() => { resetMutationErrors(); preview.mutate(feedUrl.trim()) }}>预览</Button>
          <Button disabled={!preview.isSuccess || preview.variables !== feedUrl.trim()} loading={updateFeeds.isPending}
            onClick={() => { resetMutationErrors(); updateFeeds.mutate({ add: feedUrl.trim() }) }}>添加来源</Button>
        </Space>
        {preview.error && <Alert type="warning" showIcon title={preview.error.message} />}
        {preview.data && <ul>{preview.data.items.map((item, index) => <li key={index}>{item.title}</li>)}</ul>}
      </Space>
    </Card>
  </div>
}
