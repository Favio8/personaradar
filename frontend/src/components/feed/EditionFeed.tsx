import { useRef, useState, type CSSProperties } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { Alert, Button, Empty, Input, Spin } from 'antd'
import { CheckCircleOutlined, CloseOutlined, WarningOutlined } from '@ant-design/icons'
import { api } from '../../api'
import InkSealMark from '../BrandMark'
import { safeHttpUrl } from '../safeUrl'
import type { PortalRecommendation } from '../../types'
import { EvidenceCrop, PaperDetails, ReceiptNote } from './feedParts'
import { formatShortTime, READ_STATES, tierOptions, type FeedChrome, type FeedTab } from './feedModel'
import {
  authorsOf,
  evidenceOf,
  summaryOf,
  tierLabel,
  useRecommendationFeed,
  venueOf,
  type FeedOptions,
  type RecommendationFeed,
} from './useRecommendationFeed'
import './feedLayouts.css'

const DIGITS = '〇一二三四五六七八九'
const chineseNumber = (value: number) => value <= 10 ? (value === 10 ? '十' : DIGITS[value])
  : value < 20 ? `十${DIGITS[value % 10]}` : `${DIGITS[Math.floor(value / 10)]}十${value % 10 ? DIGITS[value % 10] : ''}`

/** 二〇二六年十二月九日 · 星期三, in the voice of a printed masthead. */
function mastheadDate(date: Date): string {
  const year = [...String(date.getFullYear())].map(digit => DIGITS[Number(digit)]).join('')
  const weekday = date.toLocaleDateString('zh-CN', { weekday: 'long' })
  return `${year}年${chineseNumber(date.getMonth() + 1)}月${chineseNumber(date.getDate())}日 · ${weekday}`
}

interface Interest { name: string; weight: number }
interface ProfileEvents { layers?: Record<string, { directions?: Interest[] } | undefined> }

/** Strongest positive interests across the explicit, inferred and temporary profile layers. */
function ProfileWeights() {
  const events = useQuery({ queryKey: ['radar-profile-events'], queryFn: () => api<ProfileEvents>('/api/member/radar/profile-events') })
  const merged = new Map<string, { weight: number; temporary: boolean }>()
  for (const [layer, value] of Object.entries(events.data?.layers ?? {})) {
    for (const interest of value?.directions ?? []) {
      const weight = Math.abs(interest.weight)
      const known = merged.get(interest.name)
      if (!known || weight > known.weight) merged.set(interest.name, { weight, temporary: layer === 'temporary' })
    }
  }
  const rows = [...merged.entries()].sort((a, b) => b[1].weight - a[1].weight).slice(0, 5)
  if (!rows.length) return null
  return <section>
    <h4>你的画像<Link to="/profile">由反馈更新</Link></h4>
    <ul className="fe-weights">{rows.map(([name, row], index) => <li key={name} data-hot={index < 2 || undefined}>
      <span>{name}{row.temporary && <small> 临时</small>}</span>
      <i style={{ '--w': `${Math.min(100, row.weight * 100)}%` } as CSSProperties} />
    </li>)}</ul>
  </section>
}

interface NewsStory { id: number; title: string; source: string; url: string | null; published_at: string }

function NewsBrief({ onOpen }: { onOpen: () => void }) {
  // Same key as the news tab's first "latest" page, so both views share one cache entry.
  const news = useQuery({
    queryKey: ['subscription-news', 'latest', 1, '', '', ''],
    queryFn: () => api<{ items: NewsStory[] }>('/api/member/radar/delivery/news?view=latest&page=1'),
  })
  const items = news.data?.items?.slice(0, 4) ?? []
  if (!items.length) return null
  return <section>
    <h4>简讯<button type="button" onClick={onOpen}>全部资讯</button></h4>
    <ul className="fe-brief">{items.map(story => {
      const url = safeHttpUrl(story.url)
      return <li key={story.id}>
        {url ? <a href={url} target="_blank" rel="noopener noreferrer">{story.title}</a> : story.title}
        <small>{story.source} · {formatShortTime(story.published_at)}</small>
      </li>
    })}</ul>
  </section>
}

function Lede({ item, feed }: { item: PortalRecommendation; feed: RecommendationFeed }) {
  const evidence = evidenceOf(item)
  const { decision, snapshot, visual, reading } = evidence
  const links = feed.links(item)
  const receipt = feed.receiptFor(item)
  const readReason = decision?.must_read_reason?.trim()
  const distinctReadReason = readReason && readReason !== item.reason?.trim() ? readReason : ''
  const liked = item.feedback_actions.includes('interested')
  const dismissed = item.feedback_actions.includes('not_relevant')
  const paragraphs = [
    item.reason && { key: 'reason', label: '为什么是你', text: item.reason },
    distinctReadReason && { key: 'read', label: '为什么精读', text: distinctReadReason },
    decision?.core_method && { key: 'method', label: '方法', text: decision.core_method },
    ...(decision?.key_results.slice(0, 2).map((text, index) => ({ key: `result-${index}`, label: index ? '' : '结果', text })) ?? []),
  ].filter((part): part is { key: string; label: string; text: string } => Boolean(part))
  const figure = visual && <figure className="fe-figure">
    <EvidenceCrop className="fe-figure-crop" url={evidence.cropUrl} onClick={() => feed.openAudit(item)}
      alt={`${visual.locator} 第 ${visual.page} 页裁剪图`} />
    <figcaption>
      <b>图 1</b>{'\u3000'}{visual.locator}，第 {visual.page} 页。
      {reading ? <>本机视觉模型读取「{reading.row} · {reading.metric}」为 <strong>{reading.value}</strong>。</> : visual.observed}
      {evidence.corroborated
        ? <span className="feed-ok"> <CheckCircleOutlined aria-hidden /> 与原文一致</span>
        : <span className="feed-warn"> <WarningOutlined aria-hidden /> 待复核</span>}
    </figcaption>
  </figure>
  return <article className="fe-lede" key={item.id}>
    <div className="fe-kicker"><span>头版 · {tierLabel(item)}</span><span>{venueOf(item.paper)}</span>
      <span>推荐于 {formatShortTime(item.recommended_at)}</span></div>
    <h3 className="fe-headline">{links.paper
      ? <a href={links.paper} target="_blank" rel="noopener noreferrer" onClick={() => feed.markRead(item)}>{item.paper.title}</a>
      : item.paper.title}</h3>
    <p className="fe-stand">{summaryOf(item)}</p>
    <div className="fe-byline">
      <span>{authorsOf(item.paper, 8)}</span>
      <span className="fe-byline-links">
        {links.paper && <a href={links.paper} target="_blank" rel="noopener noreferrer" onClick={() => feed.markRead(item)}>原文</a>}
        {links.localPdf && <button type="button" onClick={() => feed.openReading(item, 'pdf', visual?.page)}>本地 PDF</button>}
        {links.pdf && <a href={links.pdf} target="_blank" rel="noopener noreferrer" onClick={() => feed.markRead(item)}>PDF</a>}
        <button type="button" onClick={() => feed.openAbstract(item)}>中英摘要</button>
      </span>
    </div>
    {(paragraphs.length > 0 || figure) && <div className="fe-body" data-columns={paragraphs.length + (figure ? 2 : 0) > 2 || undefined}>
      {paragraphs.slice(0, 1).map(part => <p key={part.key}>{part.text}</p>)}
      {figure}
      {paragraphs.slice(1).map(part => <p key={part.key}>{part.label && <b>{part.label}{'\u3000'}</b>}{part.text}</p>)}
      {evidence.downgraded && <p className="feed-warn">防幻觉降级：{snapshot?.downgrade_reason}</p>}
    </div>}
    <div className="fe-actions">
      <button type="button" aria-pressed={liked} data-active={liked || undefined} onClick={() => feed.sendFeedback(item, 'interested')}>
        {liked ? '♥ 已喜欢' : '♡ 喜欢'}</button>
      <button type="button" aria-pressed={dismissed} data-active={dismissed || undefined} onClick={() => feed.sendFeedback(item, 'not_relevant')}>
        {dismissed ? '已标记不感兴趣' : '不感兴趣'}</button>
      {evidence.mustRead && <button type="button" onClick={() => feed.openReading(item, 'note')}>阅读笔记</button>}
      {'read_at' in item && <button type="button" onClick={() => feed.toggleRead(item)}>{item.read_at ? '标为未读' : '标为已读'}</button>}
      <button type="button" className="fe-zotero" data-done={receipt?.tone === 'ok' || undefined} disabled={receipt?.busy}
        onClick={() => feed.openZotero(item)}>
        {receipt?.tone === 'ok' ? '已归入 Zotero · 再存一份' : `${receipt?.actionLabel ?? '归入 Zotero'} →`}</button>
    </div>
    {receipt && <ReceiptNote view={receipt} />}
    <PaperDetails item={item} feed={feed} className="fe-more" />
  </article>
}

function Margin({ item, feed, chrome }: { item: PortalRecommendation; feed: RecommendationFeed; chrome: FeedChrome }) {
  const evidence = evidenceOf(item)
  const decision = evidence.decision
  return <aside className="fe-margin" aria-label="页边">
    <div className="fe-score"><b>{Math.round(item.score)}</b><span>匹配分<br />按你确认的画像</span></div>
    {evidence.trail.length > 0 && <section>
      <h4>页边 · 取证记录{item.decision && <button type="button" onClick={() => feed.openAudit(item)}>完整核验</button>}</h4>
      <ol className="fe-notes">{evidence.trail.map(step => <li key={step.key} data-tone={step.tone}>
        <span><b>{step.label}</b> {step.detail}</span>
      </li>)}</ol>
    </section>}
    {!!decision?.topic_fit.length && <section>
      <h4>课题结合点</h4>
      <div className="feed-tags">{decision.topic_fit.map((topic, index) => <span key={index}>{topic}</span>)}</div>
    </section>}
    {chrome.managed && <ProfileWeights />}
    {chrome.managed && <NewsBrief onOpen={() => chrome.setTab('news')} />}
    {evidence.models.length > 0 && <section>
      <h4>本条编辑</h4>
      <div className="feed-models">{evidence.models.map(model => <code key={model}>{model}</code>)}</div>
    </section>}
  </aside>
}

function Front({ feed, chrome, onPromote, leadId }: {
  feed: RecommendationFeed; chrome: FeedChrome; onPromote: (id: number) => void; leadId: number | null
}) {
  const [search, setSearch] = useState(feed.query)
  const items = feed.items
  const lead = items.find(item => item.id === leadId) ?? items[0] ?? null
  const rest = items.filter(item => item !== lead)
  const tiers = tierOptions(feed)
  const unreadEmpty = feed.readState === 'unread' && !feed.hasScopedFilter
  const showMarkAll = !feed.focused && items.some(item => !item.read_at && 'read_at' in item)
  const filters = <div className="fe-filters">
    <div className="fe-seg" role="group" aria-label="阅读状态筛选">
      {READ_STATES.map(option => <button key={option.value} type="button" aria-pressed={feed.readState === option.value}
        onClick={() => feed.setReadState(option.value)}>{option.label}</button>)}
    </div>
    {tiers.length > 0 && <div className="fe-seg" role="group" aria-label="按核验分级筛选">
      {tiers.map(option => <button key={option.value} type="button" data-tone={option.tone}
        aria-pressed={feed.tier === option.value} onClick={() => feed.setTier(option.value)}>{option.label}</button>)}
    </div>}
    <Input variant="underlined" allowClear aria-label="在本期中搜索" placeholder="在推荐中搜索…" value={search} className="fe-search"
      onChange={event => { setSearch(event.target.value); if (!event.target.value) feed.setQuery('') }}
      onPressEnter={() => feed.setQuery(search)} />
  </div>

  if (feed.list.isPending) return <div className="fe-state"><Spin /></div>
  if (feed.list.isError) return <Alert type="error" showIcon title="加载论文列表失败" description={feed.list.error.message} />
  if (!lead) return <div className="fe-state">
    {filters}
    <Empty description={unreadEmpty
      ? '本期推荐已全部读完。可切换到「已读」回看，更早的在「往期」。'
      : feed.hasScopedFilter ? '当前筛选条件下没有推荐记录'
      : chrome.emptyHint ?? '本期还没有论文。在版末写下研究目标即可开始扫描。'}>
      {unreadEmpty && <Button size="small" onClick={() => feed.setReadState('read')}>查看已读</Button>}
      {unreadEmpty && chrome.onOpenHistory && <Button size="small" type="primary" onClick={chrome.onOpenHistory}>查看往期</Button>}
      {feed.hasScopedFilter && <Button size="small" onClick={() => { feed.setTier('all'); feed.setQuery(''); setSearch('') }}>清除筛选</Button>}
      {!unreadEmpty && !feed.hasScopedFilter && chrome.emptyHint && <Link to="/search">前往主题检索</Link>}
    </Empty>
  </div>
  return <>
    <section className="fe-front">
      <Lede item={lead} feed={feed} />
      <Margin item={lead} feed={feed} chrome={chrome} />
    </section>
    <section className="fe-rest" aria-label="本期其余">
      <header><h4>本期其余 <span className="feed-muted">{rest.length ? '点击任一篇换到头版' : '本期只有这一篇'}</span></h4>{filters}</header>
      {rest.length > 0 && <div className="fe-cards">{rest.map((item, index) => {
        const evidence = evidenceOf(item)
        return <button key={item.id} type="button" className="fe-card" data-read={Boolean(item.read_at) || undefined}
          data-dismissed={item.feedback_actions.includes('not_relevant') || undefined} onClick={() => onPromote(item.id)}>
          <span className="fe-card-no">{String(index + 2).padStart(2, '0')}</span>
          <span className="fe-card-kicker">{tierLabel(item)} · <b>{Math.round(item.score)}</b>
            {evidence.visual && evidence.corroborated && <span className="feed-ok"> · 已核验</span>}
            {!item.read_at && 'read_at' in item && <span> · 未读</span>}</span>
          <span className="fe-card-title">{item.paper.title}</span>
          <span className="fe-card-summary">{summaryOf(item)}</span>
        </button>
      })}</div>}
      <footer className="fe-rest-foot">
        <span className="feed-muted">共 {feed.total} 篇</span>
        {feed.query && <button type="button" className="fc-chip" onClick={() => { feed.setQuery(''); setSearch('') }}>
          搜索：{feed.query} <CloseOutlined /></button>}
        {feed.hasMore && <Button size="small" type="text" loading={feed.list.isFetching} onClick={feed.loadMore}>加载更多</Button>}
        {feed.reachedLimit && chrome.onOpenHistory && <Button size="small" type="link" onClick={chrome.onOpenHistory}>更早的在往期</Button>}
        {showMarkAll && <Button size="small" type="text" loading={feed.markAllRead.isPending} onClick={() => feed.markAllRead.mutate()}>
          {feed.hasScopedFilter ? '筛选结果标为已读' : '全部标为已读'}</Button>}
      </footer>
    </section>
  </>
}

/** Layout B: a front page edited for one reader, with margin notes for the evidence trail. */
export default function EditionFeed({ chrome, feedOptions }: { chrome: FeedChrome; feedOptions: FeedOptions }) {
  const feed = useRecommendationFeed({ ...feedOptions, enabled: chrome.tab === 'papers' })
  const [leadId, setLeadId] = useState<number | null>(null)
  const top = useRef<HTMLDivElement>(null)
  const items = feed.items
  const verified = items.filter(item => { const evidence = evidenceOf(item); return evidence.visual && evidence.corroborated }).length
  const editor = items.find(item => item.decision)?.decision?.text_model
  const dateLine = mastheadDate(new Date())
  const line = chrome.scanLine
  const tabs: { key: FeedTab; label: string }[] = [
    { key: 'papers', label: '今日' },
    ...(chrome.managed ? [{ key: 'history' as const, label: '往期' }] : []),
    { key: 'news', label: '资讯' },
  ]
  return <div className="feed-edition" ref={top}>
    {feed.overlays}
    <div className="fe-top">
      <span>{dateLine}</span>
      <nav aria-label="推送内容">{tabs.map(tab => <button key={tab.key} type="button"
        aria-pressed={chrome.tab === tab.key} onClick={() => chrome.setTab(tab.key)}>{tab.label}</button>)}</nav>
      <div className="fe-top-actions">{chrome.topActions}</div>
    </div>
    <header className="fe-mast">
      <button type="button" className="fe-mast-side" onClick={chrome.openScan} disabled={!line} aria-label="查看最近一次扫描过程">
        {line ? <>
          <span><span className="feed-dot" data-tone={line.tone} />{line.at ? `${line.at} ` : ''}<b>{line.label}</b></span>
          {line.summary && <span>{line.summary}</span>}
        </> : <span>尚未扫描</span>}
      </button>
      <div className="fe-nameplate">
        <div><InkSealMark className="fe-seal" /><h2>研究晨报</h2></div>
        <p>PersonaRadar · 按你的科研画像编辑</p>
      </div>
      <div className="fe-mast-side fe-mast-right">
        {editor && <span>本期主编 <b>{editor}</b></span>}
        <span>核验 <b>{verified}</b> 处原文图表</span>
      </div>
    </header>
    <div className="fe-rule" aria-hidden="true" />
    {chrome.notices}
    {chrome.scanBar}
    {chrome.tab === 'papers'
      ? <Front feed={feed} chrome={chrome} leadId={leadId}
        onPromote={id => { setLeadId(id); top.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }} />
      : <div className="fe-tab-body">{chrome.tab === 'history' ? chrome.historyTab : chrome.newsTab}</div>}
    {chrome.tab === 'papers' && <section className="fe-colophon" aria-label="设定下期目标">
      <div className="fe-next">
        <label htmlFor="fe-goal">下一期，请替我留意</label>
        <input id="fe-goal" value={chrome.goal} maxLength={500} placeholder="例如：事件相机光流"
          onChange={event => chrome.setGoal(event.target.value)}
          onKeyDown={event => {
            if (event.key === 'Enter' && !event.nativeEvent.isComposing && !chrome.blockedReason && !chrome.scanning) chrome.runScan()
          }} />
        <span>。</span>
        <Button loading={chrome.scanning} disabled={Boolean(chrome.blockedReason)} title={chrome.blockedReason || undefined}
          onClick={chrome.runScan}>立即扫描</Button>
        <div className="fe-next-hint">
          {chrome.blockedReason ? <span className="feed-warn">{chrome.blockedReason}</span> : <span>留空则沿用当前画像</span>}
          {!chrome.goal.trim() && chrome.presets.map(preset => <button key={preset.label} type="button"
            onClick={() => chrome.setGoal(preset.goal)}>{preset.label}</button>)}
        </div>
      </div>
      <div className="fe-imprint">{chrome.schedule}</div>
    </section>}
  </div>
}
