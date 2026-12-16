import { useState, type CSSProperties, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router-dom'
import { Alert, Button, DatePicker, Drawer, Empty, Input, List, Popover, Select, Spin, Tag } from 'antd'
import { ArrowLeftOutlined, CalendarOutlined, CheckCircleOutlined, CloseOutlined, LeftOutlined, RightOutlined, WarningOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api } from '../../api'
import InkSealMark from '../BrandMark'
import { useModelReadiness } from '../modelReadiness'
import { formatArchiveDateHeading } from '../newsArchiveHelpers'
import { deduplicateReasonAgainstSummary, isSameProse, readableMethod } from '../paperDecisionDisplay'
import { safeHttpUrl } from '../safeUrl'
import { StoryBody, type Story } from '../SubscriptionNews'
import type { PortalRecommendation } from '../../types'
import { EvidenceCrop, Pager, PaperDetails, ReceiptNote } from './feedParts'
import { collectionOptions, dayLabel, formatIsoDayLabel, formatShortTime, mastheadDate, zoteroActionText, type FeedChrome, type FeedTab } from './feedModel'
import { NEWS_VIEWS, useNewsFeed, type NewsFeed } from './useNewsFeed'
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
    <h4>你的画像 · 本周<Link to="/profile">由反馈更新</Link></h4>
    <ul className="fe-weights">{rows.map(([name, row], index) => <li key={name} data-hot={index < 2 || undefined}>
      <span>{name}{index < 2 && ' ↑'}{row.temporary && <small> 临时</small>}</span>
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
    <h4>简讯<button type="button" onClick={onOpen}>{[...new Set(items.map(item => item.source))].slice(0, 2).join(' · ')}</button></h4>
    <ul className="fe-brief">{items.map(story => {
      const url = safeHttpUrl(story.url)
      return <li key={story.id}>
        {url ? <a href={url} target="_blank" rel="noopener noreferrer">{story.title}</a> : story.title}
        <small>{story.source} · {formatShortTime(story.published_at)}</small>
      </li>
    })}</ul>
  </section>
}

/** A drop cap reads well on a Chinese character or a capital letter, not on a lowercase or symbol opening. */
const DROP_CAP = /^[\p{Script=Han}A-Z]/u

/** First sentence becomes the standfirst; the rest opens the article body. */
function splitSummary(text: string): [string, string] {
  const clean = text.trim()
  const match = /^(.{12,}?[。！？!?])(?=\S)/.exec(clean)
  return match ? [match[1], clean.slice(match[1].length).trim()] : [clean, '']
}

function flashNote(index: number) {
  const note = document.getElementById(`fe-note-${index}`)
  if (!note) return
  note.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  note.dataset.flash = 'true'
  window.setTimeout(() => { delete note.dataset.flash }, 900)
}

function Mark({ n, total }: { n: number; total: number }) {
  if (n > total) return null
  return <sup><button type="button" className="fe-sup" onClick={() => flashNote(n)} aria-label={`页边注 ${n}`}>{n}</button></sup>
}

function Lede({ item, feed, chrome, kicker, onDismiss }: {
  item: PortalRecommendation; feed: RecommendationFeed; chrome: FeedChrome; kicker: string; onDismiss?: () => void
}) {
  const evidence = evidenceOf(item)
  const { decision, snapshot, visual, reading } = evidence
  const links = feed.links(item)
  const receipt = feed.receiptFor(item)
  const readReason = decision?.must_read_reason?.trim()
  const liked = item.feedback_actions.includes('interested')
  const dismissed = item.feedback_actions.includes('not_relevant')
  const fullSummary = summaryOf(item)
  const [stand, opening] = splitSummary(fullSummary)
  const dedupReason = deduplicateReasonAgainstSummary(item.reason, fullSummary)
  const distinctReadReason = readReason && !isSameProse(readReason, item.reason) && !isSameProse(readReason, fullSummary) ? readReason : ''
  const reasonText = [dedupReason.paperPart, dedupReason.matchPart].filter(Boolean).join(' ')
  const notes = evidence.trail.length
  // Narrative order matches the newspaper mockup: core paper prose first (with drop cap), then key results and why it fits.
  const paragraphs = [
    opening && { key: 'opening', label: '', text: opening },
    readableMethod(decision?.core_method) && { key: 'method', label: '', text: readableMethod(decision?.core_method) },
    ...(decision?.key_results.slice(0, 2).map((text, index) => ({ key: `result-${index}`, label: '', text })) ?? []),
    reasonText && { key: 'reason', label: '推荐理由', text: reasonText },
    distinctReadReason && { key: 'read', label: '', text: distinctReadReason },
  ].filter((part): part is { key: string; label: string; text: string } => Boolean(part))
  const figure = visual && <figure className="fe-figure">
    <EvidenceCrop className="fe-figure-crop" url={evidence.cropUrl} onClick={() => feed.openAudit(item)}
      alt={`${visual.locator} 第 ${visual.page} 页裁剪图`} />
    <figcaption>
      <b>图 1</b>{'\u3000'}原文 {visual.locator}，第 {visual.page} 页。
      {reading ? <>红框为本机视觉模型读数 <strong>{reading.value}</strong>（{reading.row} · {reading.metric}）。</> : visual.observed}
      {evidence.corroborated
        ? <span className="feed-ok"> <CheckCircleOutlined aria-hidden /> 与摘要一致</span>
        : <span className="feed-warn"> <WarningOutlined aria-hidden /> 待复核</span>}
    </figcaption>
  </figure>
  // Margin note markers follow the reading order: judgement, page choice, verification, delivery.
  const tail = paragraphs.slice(1)
  return <article className="fe-lede" key={item.id}>
    <div className="fe-kicker"><span>{kicker} · {tierLabel(item)}</span><span>{venueOf(item.paper)}</span>
      <span>推荐于 {formatShortTime(item.recommended_at)}</span></div>
    <h3 className="fe-headline" data-length={item.paper.title.length > 90 ? 'long' : item.paper.title.length > 55 ? 'medium' : undefined}>{links.paper
      ? <a href={links.paper} target="_blank" rel="noopener noreferrer" onClick={() => feed.markRead(item)}>{item.paper.title}</a>
      : item.paper.title}</h3>
    <p className="fe-stand">{stand}</p>
    <div className="fe-byline">
      <span>{authorsOf(item.paper, 8)}</span>
      <span className="fe-byline-links">
        {links.paper && <a href={links.paper} target="_blank" rel="noopener noreferrer" onClick={() => feed.markRead(item)}>原文</a>}
        {links.localPdf && <button type="button" onClick={() => feed.openReading(item, 'pdf', visual?.page)}>本地 PDF</button>}
        {links.pdf && <a href={links.pdf} target="_blank" rel="noopener noreferrer" onClick={() => feed.markRead(item)}>PDF</a>}
        <button type="button" onClick={() => feed.openAbstract(item)}>中英摘要</button>
      </span>
    </div>
    {(paragraphs.length > 0 || figure || evidence.downgraded) && <div className="fe-body" data-columns={paragraphs.length + (figure ? 2 : 0) > 2 || undefined}>
      {paragraphs.slice(0, 1).map(part => <p key={part.key} className={DROP_CAP.test(part.text) ? 'fe-drop' : undefined}>{part.text}<Mark n={1} total={notes} /></p>)}
      {figure}
      {tail.map((part, index) => <p key={part.key}>{part.label && <b>{part.label}{'\u3000'}</b>}{part.text}
        {index === 0 && <Mark n={Math.min(3, notes)} total={notes} />}
        {index > 0 && index === tail.length - 1 && <Mark n={notes} total={notes} />}</p>)}
      {evidence.downgraded && <aside className="fe-editor-note"><b>编者按</b>本条触发防幻觉降级，只作速览：{snapshot?.downgrade_reason}</aside>}
    </div>}
    <div className="fe-actions">
      <button type="button" aria-pressed={liked} data-active={liked || undefined} disabled={feed.feedback.isPending} onClick={() => feed.sendFeedback(item, 'interested')}>
        {liked ? '♥ 已收藏' : '♡ 收藏'}</button>
      <button type="button" aria-pressed={dismissed} data-active={dismissed || undefined} disabled={feed.feedback.isPending} onClick={() => {
        if (feed.feedback.isPending) return
        feed.sendFeedback(item, 'not_relevant')
        if (!dismissed) onDismiss?.()
      }}>
        {dismissed ? '已记下：不必再荐' : '不必再荐'}</button>
      {evidence.mustRead && <button type="button" onClick={() => feed.openReading(item, 'note')}>阅读笔记</button>}
      {chrome.managed && 'read_at' in item && <button type="button" onClick={() => feed.toggleRead(item)}>{item.read_at ? '标为未读' : '标为已读'}</button>}
      <button type="button" className="fe-zotero"
        data-done={(receipt?.tone === 'ok' && receipt.actionLabel === '存入 Zotero') || undefined} disabled={receipt?.busy}
        onClick={() => feed.openZotero(item)}>
        {zoteroActionText(receipt, 'edition')}</button>
    </div>
    {receipt && <ReceiptNote view={receipt} />}
    <PaperDetails item={item} feed={feed} className="fe-more" showTopicFit />
  </article>
}

function Margin({ item, feed, chrome }: { item: PortalRecommendation; feed: RecommendationFeed; chrome: FeedChrome }) {
  const evidence = evidenceOf(item)
  return <aside className="fe-margin" aria-label="页边">
    <div className="fe-score"><b>{Math.round(item.score)}</b><span>匹配分<br />按你确认的画像</span></div>
    {evidence.trail.length > 0 && <section>
      <h4>页边 · 取证记录{item.decision && <button type="button" onClick={() => feed.openAudit(item)}>完整核验</button>}</h4>
      <ol className="fe-notes">{evidence.trail.map((step, index) => <li key={step.key} id={`fe-note-${index + 1}`} data-tone={step.tone}>
        <span><b>{step.label}</b>{'\u3000'}{step.detail}</span>
      </li>)}</ol>
    </section>}
    {chrome.managed && <ProfileWeights />}
    {chrome.managed && <NewsBrief onOpen={() => chrome.setTab('news')} />}
  </aside>
}

function Front({ mode, feed, chrome, onPromote, leadId }: {
  mode: 'today' | 'history'; feed: RecommendationFeed; chrome: FeedChrome; onPromote: (id: number) => void; leadId: number | null
}) {
  const [searchDraft, setSearchDraft] = useState<{ base: string; value: string }>(() => ({ base: feed.query, value: feed.query }))
  const search = searchDraft.base === feed.query ? searchDraft.value : feed.query
  const setSearch = (value: string) => setSearchDraft({ base: feed.query, value })
  const items = feed.items
  const lead = items.find(item => item.id === leadId) ?? items[0] ?? null
  const rest = items.filter(item => item !== lead)
  const collections = collectionOptions(feed)
  const unreadEmpty = chrome.managed && feed.readState === 'unread' && !feed.hasScopedFilter
  const showMarkAll = chrome.managed && !feed.focused && items.some(item => !item.read_at && 'read_at' in item)
  const clear = () => { feed.setCollection('all'); feed.setQuery(''); setSearch(''); feed.setDirection(); feed.setRange(null) }
  const dismissLead = () => {
    if (!lead) return
    const next = items.find(item => item.id !== lead.id && !item.feedback_actions.includes('not_relevant'))
    if (next) onPromote(next.id)
  }
  const dateFilter = mode === 'history' && <Popover trigger="click" placement="bottomRight" title="按推送日期筛选" content={
    <div className="fc-more-filters">
      <DatePicker.RangePicker size="small" aria-label="推送日期"
        value={feed.range ? [dayjs(feed.range[0]), dayjs(feed.range[1])] : null}
        onChange={value => feed.setRange(value?.[0] && value[1] ? [value[0].format('YYYY-MM-DD'), value[1].format('YYYY-MM-DD')] : null)} />
    </div>
  }>
    <button type="button" aria-pressed={Boolean(feed.range)}>
      {feed.range ? `${feed.range[0].slice(5)}–${feed.range[1].slice(5)}` : '日期'}
    </button>
  </Popover>
  const filters = <div className="fe-filters">
    {collections.length > 0 && <div className="fe-seg" role="group" aria-label="按分类筛选">
      {collections.map(option => <button key={option.value} type="button"
        aria-pressed={feed.collection === option.value} onClick={() => feed.setCollection(option.value)}>
        {option.label}{option.count != null ? ` ${option.count}` : ''}</button>)}
    </div>}
    {(chrome.managed || mode === 'history') && <div className="fe-seg" role="group" aria-label="阅读状态筛选">
      {chrome.managed && <button type="button" aria-pressed={feed.readState === 'unread'}
        onClick={() => feed.setReadState(feed.readState === 'unread' ? 'all' : 'unread')}>仅未读</button>}
      {dateFilter}
    </div>}
    {mode === 'history' && chrome.directions.length > 0 && <Select allowClear size="small" variant="borderless" placeholder="全部研究方向"
      className="fe-direction" value={feed.direction} options={chrome.directions.map(item => ({ label: item.name, value: item.direction_id }))}
      onChange={value => feed.setDirection(value)} aria-label="按研究方向筛选" />}
    <Input variant="underlined" allowClear aria-label={mode === 'today' ? '在本期中搜索' : '在往期中搜索'}
      placeholder={mode === 'today' ? '在本期中搜索…' : '在往期中搜索…'} value={search} className="fe-search"
      onChange={event => { setSearch(event.target.value); if (!event.target.value) feed.setQuery('') }}
      onPressEnter={() => feed.setQuery(search)} />
  </div>

  if (feed.list.isPending) return <div className="fe-state"><Spin /></div>
  if (feed.list.isError) return <Alert type="error" showIcon title="加载论文列表失败" description={feed.list.error.message} />
  if (!lead) return <div className="fe-state">
    {!feed.focused && filters}
    <Empty description={feed.focused
      ? '没有找到这条推荐记录。'
      : feed.page > 1 && feed.total > 0 ? '当前页没有更多论文了。'
      : unreadEmpty
      ? '没有未读论文了。关闭「仅未读」可回看本期全部推荐。'
      : feed.collection === 'interested'
      ? '暂无标记为「感兴趣」的论文。'
      : feed.collection === 'archived'
      ? '暂无已归档到 Zotero 的论文。'
      : feed.hasScopedFilter ? '当前筛选条件下没有推荐记录'
      : mode === 'history' ? '往期暂时没有记录。'
      : chrome.emptyHint ?? '本期还没有论文。在版末写下研究目标即可开始扫描。'}>
      {feed.focused && chrome.clearRecommendation && <Button size="small" onClick={chrome.clearRecommendation}>查看全部推荐</Button>}
      {feed.page > 1 && feed.total > 0 && <Button size="small" onClick={() => feed.goToPage(1)}>回到第一页</Button>}
      {unreadEmpty && <Button size="small" onClick={() => feed.setReadState('all')}>查看全部</Button>}
      {feed.hasScopedFilter && <Button size="small" onClick={clear}>清除筛选</Button>}
    </Empty>
  </div>
  const fallbackDay = formatIsoDayLabel(feed.fallbackDate)
  const stale = feed.list.isPlaceholderData
  return <>
    {feed.focused && chrome.clearRecommendation && <p className="fe-dateline">正在查看指定推荐 ·{' '}
      <button type="button" className="fe-inline-btn" onClick={chrome.clearRecommendation}>查看全部推荐</button></p>}
    {feed.fallback && <p className="fe-dateline">今天暂无新推送，本期自动展示最近一次推送{fallbackDay ? `（${fallbackDay}）` : ''}。</p>}
    <section className="fe-front" data-loading={stale || undefined} aria-busy={stale || undefined}>
      <Lede item={lead} feed={feed} chrome={chrome} kicker={mode === 'today' ? '头版' : `往期 · ${dayLabel(lead.pushed_at ?? lead.recommended_at, chrome.timezone)}`} onDismiss={dismissLead} />
      <Margin item={lead} feed={feed} chrome={chrome} />
    </section>
    <section className="fe-rest" aria-label={mode === 'today' ? '本期其余' : '往期目录'} data-loading={stale || undefined} aria-busy={stale || undefined}>
      <header><h4>{mode === 'today' ? '本期其余' : '往期目录'} <span className="feed-muted">{rest.length ? '点击任一篇，替换为头版' : '只有这一篇'}</span></h4>{!feed.focused && filters}</header>
      {rest.length > 0 && <div className="fe-cards">{rest.map((item, index) => {
        const evidence = evidenceOf(item)
        return <button key={item.id} type="button" className="fe-card" data-read={(chrome.managed && Boolean(item.read_at)) || undefined}
          data-dismissed={item.feedback_actions.includes('not_relevant') || undefined} onClick={() => onPromote(item.id)}>
          <span className="fe-card-no">{index + 2 < 10 ? '〇一二三四五六七八九'[index + 2] : index + 2}</span>
          <span className="fe-card-kicker">{tierLabel(item)} · <b>{Math.round(item.score)}</b>
            {mode === 'history' && <> · {dayLabel(item.pushed_at ?? item.recommended_at, chrome.timezone)}</>}
            {evidence.visual && evidence.corroborated && <span className="feed-ok"> · 已核验</span>}
            {chrome.managed && !item.read_at && 'read_at' in item && <span> · 未读</span>}</span>
          <span className="fe-card-title">{item.paper.title}</span>
          <span className="fe-card-summary">{summaryOf(item)}</span>
        </button>
      })}</div>}
      <footer className="fe-rest-foot">
        <span className="feed-muted">共 {feed.total} 篇</span>
        {feed.query && <button type="button" className="fc-chip" onClick={() => { feed.setQuery(''); setSearch('') }}>
          搜索：{feed.query} <CloseOutlined /></button>}
        {feed.range && <button type="button" className="fc-chip" onClick={() => feed.setRange(null)}>
          日期：{feed.range[0]} 至 {feed.range[1]} <CloseOutlined /></button>}
        {feed.hasMore && <Button size="small" type="text" loading={feed.list.isFetching} onClick={feed.loadMore}>加载更多</Button>}
        <Pager feed={feed} />
        {mode === 'today' && feed.reachedLimit && !feed.paged && chrome.onOpenHistory && <Button size="small" type="link" onClick={chrome.onOpenHistory}>更早的在往期</Button>}
        {showMarkAll && <Button size="small" type="text" loading={feed.markAllRead.isPending} onClick={() => feed.markAllRead.mutate()}>
          {feed.hasScopedFilter ? '筛选结果标为已读' : '全部标为已读'}</Button>}
      </footer>
    </section>
  </>
}

function NewsDesk({ news, chrome }: { news: NewsFeed; chrome: FeedChrome }) {
  const [readingRef, setReadingRef] = useState<{ id: number; fallback: Story } | null>(null)
  const [rulesOpen, setRulesOpen] = useState(false)
  const [searchDraft, setSearchDraft] = useState<{ base: string; value: string }>(() => ({ base: news.query, value: news.query }))
  const search = searchDraft.base === news.query ? searchDraft.value : news.query
  const setSearch = (value: string) => setSearchDraft({ base: news.query, value })
  const items = news.items
  const timezone = news.timezone ?? chrome.timezone
  const readingItem = readingRef ? (items.find(item => item.id === readingRef.id) ?? readingRef.fallback) : null
  const active = news.linkedItem ?? readingItem
  const open = (story: Story) => { news.clearLink(); setReadingRef({ id: story.id, fallback: story }); news.markRead(story) }
  const [lead, ...rest] = items
  const formattedDate = news.selectedDate ? formatArchiveDateHeading(news.selectedDate, timezone) : null
  const story = (item: Story, size: 'lead' | 'col') => {
    const url = safeHttpUrl(item.url)
    return <article key={item.id} className="fe-story" data-size={size} data-read={Boolean(item.read_at) || undefined}
      data-hidden={item.feedback === 'hidden' || undefined}>
      <div className="fe-card-kicker">{item.source} · {formatShortTime(item.published_at)}
        {!item.read_at && <span> · 未读</span>}{item.feedback === 'interested' && <b> · ★</b>}</div>
      <h3><button type="button" onClick={() => open(item)}>{item.title}</button></h3>
      {item.summary && <p>{item.summary}</p>}
      <div className="fe-story-actions">
        <button type="button" aria-pressed={item.feedback === 'interested'} onClick={() => news.toggleFeedback(item, 'interested')}>
          {item.feedback === 'interested' ? '★ 已感兴趣' : '☆ 感兴趣'}</button>
        <button type="button" aria-pressed={item.feedback === 'hidden'} onClick={() => news.toggleFeedback(item, 'hidden')}>
          {item.feedback === 'hidden' ? '恢复显示' : '不感兴趣'}</button>
        <button type="button" onClick={() => open(item)}>{item.ai_summary ? 'AI 速览' : '阅读'}</button>
        <button type="button" onClick={() => news.toggleRead(item)}>{item.read_at ? '标为未读' : '标为已读'}</button>
        {url && <a href={url} target="_blank" rel="noopener noreferrer" onClick={() => news.markRead(item)}>原文 →</a>}
      </div>
    </article>
  }
  return <section className="fe-news" aria-label="资讯版">
    <header className="fe-news-head">
      <h4>资讯版 <span className="feed-muted">AIHOT · AI 日报 · 自定义 RSS</span></h4>
      <div className="fe-filters">
        <div className="fe-seg" role="group" aria-label="资讯视图">
          {NEWS_VIEWS.map(option => <button key={option.value} type="button" aria-pressed={news.view === option.value}
            onClick={() => { news.clearLink(); news.setView(option.value) }}>{option.label}</button>)}
        </div>
        <Input variant="underlined" allowClear aria-label="搜索资讯" placeholder="搜索资讯…" value={search} className="fe-search"
          onChange={event => { setSearch(event.target.value); if (!event.target.value) news.setQuery('') }}
          onPressEnter={() => news.setQuery(search)} />
        <div className="fe-seg">
          <button type="button" onClick={() => news.refresh.mutate()} disabled={Boolean(news.refreshWait) || news.refresh.isPending}>立即检查</button>
          {news.hasUnread && <button type="button" onClick={() => news.markAllRead.mutate()}>
            {news.view === 'archive' && news.selectedDate ? '当日标为已读' : (news.query || news.view === 'interested' ? '当前结果标为已读' : '全部标为已读')}
          </button>}
          <button type="button" onClick={() => setRulesOpen(true)}>主题规则{news.rules.length > 0 ? ` (${news.rules.length})` : ''}</button>
        </div>
      </div>
    </header>
    {news.view === 'archive' && news.selectedDate && formattedDate && (
      <div className="news-archive-bar" style={{ marginBottom: 14 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <Button size="small" icon={<ArrowLeftOutlined />} onClick={() => news.setSelectedDate(null)}>返回日期归档</Button>
          <strong className="news-archive-bar-title"><CalendarOutlined /> {formattedDate.heading}</strong>
          {formattedDate.weekday && <Tag>{formattedDate.weekday}</Tag>}
          {formattedDate.relative && <Tag color="blue">{formattedDate.relative}</Tag>}
        </div>
        <div style={{ display: 'flex', gap: 6 }}>
          <Button size="small" icon={<LeftOutlined />} disabled={!news.newerDate}
            onClick={() => news.newerDate && news.setSelectedDate(news.newerDate)}>较新一天</Button>
          <Button size="small" icon={<RightOutlined />} iconPlacement="end" disabled={!news.olderDate}
            onClick={() => news.olderDate && news.setSelectedDate(news.olderDate)}>较早一天</Button>
        </div>
      </div>
    )}
    {news.linkedFailed && <Alert type="warning" title="无法打开这条资讯" closable onClose={news.clearLink} />}
    {news.showingDateIndex ? (
      news.historyDates.isPending ? <div className="fe-state"><Spin /></div>
        : news.historyDates.isError ? <Alert type="error" showIcon title="无法读取日期归档" action={<Button onClick={() => void news.historyDates.refetch()}>重试</Button>} />
        : news.archiveDates.length === 0 ? <div className="fe-state"><Empty description={news.query ? `没有找到包含「${news.query}」的历史资讯` : '暂无历史归档资讯'} /></div>
        : <>
          <div className="news-archive-grid">
            {news.archiveDates.map(bucket => {
              const formatted = formatArchiveDateHeading(bucket.date, timezone)
              return <button key={bucket.date} type="button" className="fe-card" onClick={() => news.setSelectedDate(bucket.date)}>
                <span className="fe-card-kicker">{formatted.heading}{formatted.weekday ? ` · ${formatted.weekday}` : ''}{formatted.relative ? ` · ${formatted.relative}` : ''}</span>
                <span className="fe-card-title">{bucket.total} 条归档{bucket.unread > 0 ? ` · ${bucket.unread} 未读` : ''}{bucket.interested > 0 ? ` · ★ ${bucket.interested}` : ''}</span>
                {bucket.preview_titles[0] && <span className="fe-card-summary">{bucket.preview_titles[0]}</span>}
              </button>
            })}
          </div>
          {(news.datesPage > 1 || news.historyDates.data?.has_more) && <footer className="fe-rest-foot">
            <Button size="small" type="text" disabled={news.datesPage === 1} onClick={() => news.setDatesPage(news.datesPage - 1)}>上一页</Button>
            <span className="feed-muted">第 {news.datesPage} 页</span>
            <Button size="small" type="text" disabled={!news.historyDates.data?.has_more} onClick={() => news.setDatesPage(news.datesPage + 1)}>下一页</Button>
          </footer>}
        </>
    ) : news.list.isPending ? <div className="fe-state"><Spin /></div>
      : news.list.isError ? <Alert type="error" showIcon title="无法读取订阅资讯" action={<Button onClick={() => void news.list.refetch()}>重试</Button>} />
      : !lead ? <div className="fe-state"><Empty description={news.view === 'unread' ? '当前未读资讯已全部看完'
        : news.view === 'interested' ? '暂无感兴趣的内容' : news.view === 'archive' ? '这一天没有符合条件的归档资讯' : '近 30 天暂无资讯'}>
        {news.view === 'archive' && news.selectedDate
          ? <Button size="small" onClick={() => news.setSelectedDate(null)}>返回日期归档</Button>
          : <>
            {news.view !== 'latest' && <Button size="small" onClick={() => news.setView('latest')}>查看全部最新</Button>}
            <Button size="small" onClick={() => news.setView('archive')}>按日期查看归档</Button>
          </>}</Empty></div>
      : <div className="fe-news-grid" data-loading={news.list.isPlaceholderData || undefined} aria-busy={news.list.isPlaceholderData || undefined}>{story(lead, 'lead')}<div className="fe-news-cols">{rest.map(item => story(item, 'col'))}</div></div>}
    {!news.showingDateIndex && news.list.hasNextPage && <footer className="fe-rest-foot"><Button size="small" type="text" loading={news.list.isFetchingNextPage}
      onClick={() => void news.list.fetchNextPage()}>加载更多</Button></footer>}
    <Drawer title={active?.title} open={Boolean(active)} size="min(720px, 100vw)" push={false} destroyOnHidden
      onClose={() => { setReadingRef(null); news.clearLink() }}>
      {active && <StoryBody key={active.id} item={active} />}
    </Drawer>
    <Drawer title="资讯主题规则" open={rulesOpen} onClose={() => setRulesOpen(false)} size="min(420px, 100vw)" push={false} destroyOnHidden>
      <List dataSource={news.rules} locale={{ emptyText: '还没有关注或屏蔽的主题' }}
        renderItem={rule => <List.Item actions={[<Button key="clear" size="small" onClick={() => news.topic.mutate({ label: rule.label, preference: 'clear' })}>取消</Button>]}>
          <Tag color={rule.preference === 'blocked' ? 'default' : 'cyan'}>{rule.preference === 'blocked' ? '已屏蔽' : '已关注'}</Tag>
          <span>{rule.label}</span>
        </List.Item>} />
    </Drawer>
  </section>
}

function Colophon({ chrome }: { chrome: FeedChrome }) {
  const { readiness, settings } = useModelReadiness()
  const text = settings.data?.minicpm_text_model
  const vision = settings.data?.minicpm_vision_model
  return <section className="fe-colophon" aria-label="设定下期目标">
    <div className="fe-next">
      <label htmlFor="fe-goal">下一期，请替我留意</label>
      <input id="fe-goal" value={chrome.goal} maxLength={500} placeholder="例如：事件相机光流"
        onChange={event => chrome.setGoal(event.target.value)}
        onKeyDown={event => {
          if (event.key === 'Enter' && !event.nativeEvent.isComposing && !chrome.blockedReason && !chrome.scanning) chrome.runScan()
        }} />
      <span>。</span>
      <Button className="fe-scan-btn" loading={chrome.scanning} disabled={Boolean(chrome.blockedReason)} title={chrome.blockedReason || undefined}
        onClick={chrome.runScan}>立即扫描</Button>
      <div className="fe-next-hint">
        {chrome.blockedReason ? <span className="feed-warn">{chrome.blockedReason}</span> : <span>留空则沿用当前画像 · 试试</span>}
        {!chrome.goal.trim() && chrome.presets.map(preset => <button key={preset.label} type="button"
          onClick={() => chrome.setGoal(preset.goal)}>{preset.label}</button>)}
      </div>
    </div>
    <div className="fe-imprint">
      {readiness.state !== 'not_managed' && <p><span className="feed-dot" data-tone={readiness.canRunModel ? 'ok' : 'warn'} />
        <b>{readiness.canRunModel ? (readiness.usesCustomService ? '由你配置的模型服务编辑。' : '本机编辑，未上传任何文献或画像。') : readiness.title}</b></p>}
      {(text || vision) && <p>{text && <>文本 {text}</>}{text && vision && ' · '}{vision && <>视觉 {vision}</>}</p>}
      {chrome.schedule}
    </div>
  </section>
}

/** Layout B: a front page edited for one reader, with margin notes for the evidence trail. */
export default function EditionFeed({ chrome, feedOptions }: { chrome: FeedChrome; feedOptions: FeedOptions }) {
  const navigate = useNavigate()
  const today = useRecommendationFeed({ ...feedOptions, todayOnly: chrome.managed, enabled: chrome.tab === 'papers', timezone: chrome.timezone })
  const history = useRecommendationFeed({
    defaultReadState: 'all', enabled: chrome.managed && chrome.tab === 'history', timezone: chrome.timezone,
  })
  const news = useNewsFeed({ enabled: chrome.managed && chrome.tab === 'news' })
  const feed = chrome.tab === 'history' ? history : today
  const [leadIds, setLeadIds] = useState<Record<string, number | null>>({})
  const items = feed.items
  const verified = items.filter(item => { const evidence = evidenceOf(item); return evidence.visual && evidence.corroborated }).length
  const editor = items.find(item => item.decision)?.decision?.text_model
  const line = chrome.scanLine
  const tabs: { key: FeedTab; label: string }[] = [
    { key: 'papers', label: '今日' },
    ...(chrome.managed ? [{ key: 'history' as const, label: '往期' }] : []),
    { key: 'news', label: '资讯' },
  ]
  const promote = (id: number) => {
    setLeadIds(previous => ({ ...previous, [chrome.tab]: id }))
    document.querySelector('.feed-edition')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
  let body: ReactNode
  if (chrome.tab === 'news') body = chrome.managed ? <NewsDesk news={news} chrome={chrome} /> : <div className="fe-tab-body">{chrome.newsManager}</div>
  else body = <Front key={chrome.tab} mode={chrome.tab === 'history' ? 'history' : 'today'} feed={feed} chrome={chrome}
    leadId={leadIds[chrome.tab] ?? null} onPromote={promote} />
  return <div className="feed-edition">
    {feed.overlays}
    <div className="fe-top">
      <span>{mastheadDate(new Date())}</span>
      <nav aria-label="版面">
        {tabs.map(tab => <button key={tab.key} type="button" aria-pressed={chrome.tab === tab.key} onClick={() => chrome.setTab(tab.key)}>{tab.label}</button>)}
        <button type="button" onClick={() => navigate('/profile')}>画像</button>
        <button type="button" onClick={() => navigate('/search')}>检索</button>
        <button type="button" onClick={() => navigate('/settings')}>设置</button>
      </nav>
    </div>
    <header className="fe-mast">
      <div className="fe-mast-side">
        <button type="button" className="fe-mast-scan" onClick={chrome.openScan} disabled={!line} aria-label="查看最近一次扫描过程">
          {line ? <>
            <span><span className="feed-dot" data-tone={line.tone} />{line.at ? `${line.at} ` : ''}<b>{line.label}</b></span>
            {line.summary && <span>{line.summary}</span>}
          </> : <span>尚未扫描</span>}
        </button>
      </div>
      <div className="fe-nameplate">
        <div><InkSealMark className="fe-seal" /><h2>研究晨报</h2></div>
        <p>PersonaRadar — edited overnight, on this machine, for one reader.</p>
      </div>
      <div className="fe-mast-side fe-mast-right">
        {editor && <span>本期主编 <b>{editor.split('/').pop()}</b></span>}
        {chrome.tab !== 'news' && <span>核验 <b>{verified}</b> 处原文图表</span>}
        <div className="fe-top-actions">{chrome.topActions}</div>
      </div>
    </header>
    <div className="fe-rule" aria-hidden="true" />
    {chrome.notices}
    {chrome.scanBar}
    {body}
    {chrome.tab !== 'news' && <Colophon chrome={chrome} />}
  </div>
}
