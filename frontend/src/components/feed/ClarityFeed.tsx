import { Fragment, useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { Alert, Button, DatePicker, Drawer, Dropdown, Empty, Input, List, Modal, Popover, Select, Spin, Tag } from 'antd'
import {
  ArrowLeftOutlined,
  CalendarOutlined,
  CheckCircleOutlined,
  CloseOutlined,
  DownOutlined,
  EyeOutlined,
  FilePdfOutlined,
  FilterOutlined,
  FolderAddOutlined,
  HeartFilled,
  HeartOutlined,
  LeftOutlined,
  LinkOutlined,
  RadarChartOutlined,
  ReadOutlined,
  RightOutlined,
  SearchOutlined,
  StarFilled,
  StarOutlined,
  TranslationOutlined,
  WarningOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import type { PortalRecommendation } from '../../types'
import { formatArchiveDateHeading } from '../newsArchiveHelpers'
import { deduplicateReasonAgainstSummary, isSameProse, visualAuditEmptyReason } from '../paperDecisionDisplay'
import { safeHttpUrl } from '../safeUrl'
import { StoryBody, type Story } from '../SubscriptionNews'
import { EvidenceCrop, Pager, PaperDetails, ReceiptNote } from './feedParts'
import { collectionOptions, dayLabel, formatIsoDayLabel, formatShortTime, hasOpenOverlay, isTypingTarget, zoteroActionText, type FeedChrome, type FeedTab } from './feedModel'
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

const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform)
const commandKey = isMac ? '⌘K' : 'Ctrl K'
const today = (timezone?: string) => {
  try {
    return new Date().toLocaleDateString('zh-CN', { timeZone: timezone || undefined, month: 'long', day: 'numeric', weekday: 'short' })
  } catch {
    return new Date().toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', weekday: 'short' })
  }
}

function scoreTone(item: PortalRecommendation): string {
  if (item.decision?.downgrade_reason) return 'warn'
  if (item.decision?.decision.tier === 'must_read') return 'seal'
  return item.score >= 85 ? 'seal' : item.score >= 78 ? 'gold' : 'muted'
}

/** Keeps the highlighted row when the list changes; a row that leaves hands over to its neighbour. */
function useSelection<T extends { id: number }>(items: T[], onPick?: (item: T) => void) {
  const [selection, setSelection] = useState<{ id: number; index: number } | null>(null)
  const found = selection ? items.findIndex(item => item.id === selection.id) : 0
  const index = found >= 0 ? found : Math.min(selection?.index ?? 0, Math.max(0, items.length - 1))
  const selected = items[index] ?? null
  const select = (item: T | undefined, revealReader = false) => {
    if (!item) return
    setSelection({ id: item.id, index: items.indexOf(item) })
    onPick?.(item)
    requestAnimationFrame(() => {
      const row = document.querySelector<HTMLElement>(`[data-row="${item.id}"]`)
      row?.scrollIntoView({ block: 'nearest' })
      // Keep keyboard focus on the highlighted row so Enter and arrows continue from it.
      if (row && (document.activeElement === document.body || document.activeElement?.closest('.fc-rows'))) row.focus({ preventScroll: true })
      // Narrow windows stack the panes, so bring the article into view after a click.
      if (revealReader && window.matchMedia('(max-width: 999px)').matches) {
        document.querySelector('.fc-reader')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      }
    })
  }
  const move = (step: number) => select(items[Math.min(items.length - 1, Math.max(0, index + step))])
  return { selected, index, select, move }
}

/** Window shortcuts for the active pane, re-bound every render so they act on the current selection. */
function useShortcuts(active: boolean, handlers: Record<string, (() => void) | undefined>) {
  const latest = useRef(handlers)
  useEffect(() => { latest.current = handlers })
  useEffect(() => {
    if (!active) return
    const listener = (event: KeyboardEvent) => {
      if (event.metaKey || event.ctrlKey || event.altKey || event.isComposing || isTypingTarget(event.target) || hasOpenOverlay()) return
      const handler = latest.current[event.key.toLowerCase()]
      if (!handler) return
      event.preventDefault()
      handler()
    }
    window.addEventListener('keydown', listener)
    return () => window.removeEventListener('keydown', listener)
  }, [active])
}

function RowShell({ id, selected, read, dismissed, onSelect, onMove, children }: {
  id: number; selected: boolean; read: boolean; dismissed?: boolean; onSelect: () => void; onMove: (step: number) => void; children: ReactNode
}) {
  return <li role="option" aria-selected={selected} tabIndex={selected ? 0 : -1} data-row={id}
    className="fc-row" data-read={read || undefined} data-dismissed={dismissed || undefined}
    onClick={onSelect} onKeyDown={event => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect() }
      else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') { event.preventDefault(); onMove(event.key === 'ArrowDown' ? 1 : -1) }
    }}>{children}</li>
}

/** Groups consecutive rows under 今天 / 昨天 / date headings. */
function DayGroups<T extends { id: number }>({ items, dateOf, timezone, render }: { items: T[]; dateOf: (item: T) => string; timezone?: string; render: (item: T) => ReactNode }) {
  const labels = items.map(item => dayLabel(dateOf(item), timezone))
  return <>{items.map((item, index) => {
    const label = labels[index]
    const head = index === 0 || label !== labels[index - 1]
    return <Fragment key={item.id}>
      {head && <li className="fc-day" role="presentation">{label}</li>}
      {render(item)}
    </Fragment>
  })}</>
}

function PaperRow({ item, selected, managed, feed, onSelect, onMove }: {
  item: PortalRecommendation; selected: boolean; managed: boolean; feed: RecommendationFeed; onSelect: () => void; onMove: (step: number) => void
}) {
  const evidence = evidenceOf(item)
  const receipt = feed.receiptFor(item)
  const score = Math.round(item.score)
  return <RowShell id={item.id} selected={selected} read={managed && Boolean(item.read_at)}
    dismissed={item.feedback_actions.includes('not_relevant')} onSelect={onSelect} onMove={onMove}>
    <span className="fc-ring" data-tone={scoreTone(item)} style={{ '--v': score } as CSSProperties}
      aria-label={`匹配分 ${score}`}><i>{score}</i></span>
    <div className="fc-row-main">
      <div className="fc-row-title" title={item.paper.title}>{item.paper.title}</div>
      <div className="fc-row-summary">{summaryOf(item)}</div>
      <div className="fc-row-meta">
        <span className="feed-pill" data-tier={evidence.downgraded ? 'warn' : evidence.mustRead ? 'seal' : undefined}>{tierLabel(item)}</span>
        {evidence.visual && evidence.corroborated && <span className="feed-ok">✓ 原文已核验</span>}
        <span className="fc-row-venue">{venueOf(item.paper)}</span>
        {receipt?.tone === 'ok' && <span className="feed-ok">已归档</span>}
        {managed && !item.read_at && 'read_at' in item && <span className="fc-unread" aria-label="未读" />}
      </div>
    </div>
  </RowShell>
}

function Article({ item, feed }: { item: PortalRecommendation; feed: RecommendationFeed }) {
  const evidence = evidenceOf(item)
  const { decision, snapshot, visual, reading } = evidence
  const links = feed.links(item)
  const receipt = feed.receiptFor(item)
  const readReason = decision?.must_read_reason?.trim()
  const lede = summaryOf(item)
  const dedupReason = deduplicateReasonAgainstSummary(item.reason, lede)
  const distinctReadReason = readReason && !isSameProse(readReason, item.reason) && !isSameProse(readReason, lede) ? readReason : ''
  const showPaperReason = Boolean(dedupReason.paperPart)
  const showMatchReason = Boolean(dedupReason.matchPart)
  const tags = [...new Set([...(item.paper.keywords ?? []), ...item.paper.categories])].slice(0, 6)
  return <article className="fc-article" aria-label="论文详情" key={item.id}>
    <div className="fc-kicker">
      <span className="feed-pill" data-tier={evidence.downgraded ? 'warn' : evidence.mustRead ? 'seal' : undefined}>{tierLabel(item)}</span>
      <span>{venueOf(item.paper)}</span>
      <span>·</span>
      <span>推荐于 {formatShortTime(item.recommended_at)}</span>
      {item.content_lane === 'classic' && <span>· 经典回顾</span>}
      <span className="fc-kicker-score">匹配 {Math.round(item.score)}</span>
    </div>
    <h3 className="fc-title">{item.paper.title}</h3>
    <div className="fc-authors">{authorsOf(item.paper)}</div>
    <p className="fc-lede">{lede}</p>
    {(showPaperReason || showMatchReason || distinctReadReason || decision?.topic_fit.length) && <div className="fc-why">
      <strong>为什么推荐</strong>
      <div>
        {showPaperReason && <p>{dedupReason.paperPart}</p>}
        {showMatchReason && <p>
          {dedupReason.direction && !dedupReason.matchPart.includes(dedupReason.direction) && <span>方向「{dedupReason.direction}」：</span>}
          {dedupReason.matchPart}
        </p>}
        {distinctReadReason && <p>{distinctReadReason}</p>}
        {!!decision?.topic_fit.length && <div className="feed-tags">{decision.topic_fit.map((topic, index) => <span key={index}>{topic}</span>)}</div>}
      </div>
    </div>}
    <h4 className="fc-section">证据</h4>
    {snapshot ? <div className="fc-evidence" data-has-crop={Boolean(evidence.cropUrl) || undefined}>
      <EvidenceCrop className="fc-crop" url={evidence.cropUrl} onClick={() => feed.openAudit(item)}
        alt={`${visual?.locator ?? '图表'} 第 ${visual?.page ?? ''} 页裁剪图`}
        caption={visual && `${visual.locator} · 第 ${visual.page} 页 · PDF 裁剪`} />
      <div className="fc-reading">
        {(reading || visual) && <div className="fc-reading-head">
          {reading && <span className="fc-reading-key">{reading.row} · {reading.metric}</span>}
          {visual && <button type="button" className="feed-locator"
            onClick={() => links.localPdf ? feed.openReading(item, 'pdf', visual.page) : feed.openAudit(item)}>
            {visual.locator} · 第 {visual.page} 页</button>}
        </div>}
        {reading ? <div className="fc-reading-value"><strong>{reading.value}</strong>
            <small>{evidence.corroborated ? '摘要声称值与原表一致' : '读数待复核'}</small></div>
          : visual ? <p className="fc-reading-text">{visual.observed}</p>
          : !evidence.downgraded && <p className="fc-reading-text">{decision?.evidence[0]?.observed ?? visualAuditEmptyReason(snapshot, Boolean(links.localPdf), false)}</p>}
        <div className="fc-verdict-row">
          {visual && (evidence.corroborated
            ? <span className="feed-verdict"><CheckCircleOutlined aria-hidden /> 原文核验通过</span>
            : <span className="feed-verdict" data-tone="warn"><WarningOutlined aria-hidden /> 待复核</span>)}
          <button type="button" className="fc-link" onClick={() => feed.openAudit(item)}><EyeOutlined /> 多模态取证核验</button>
        </div>
        {evidence.downgraded && <div className="fc-downgrade"><WarningOutlined aria-hidden />
          <div><strong>防幻觉降级</strong><p>{snapshot.downgrade_reason}</p></div></div>}
        <ol className="fc-trail" aria-label="模型决策链路">
          {evidence.trail.map(step => <li key={step.key} data-tone={step.tone} title={step.detail}>{step.shortLabel}</li>)}
        </ol>
      </div>
    </div> : <div className="fc-noev">这条推荐没有模型取证记录，可打开原文或中英摘要查看。</div>}
    {tags.length > 0 && <><h4 className="fc-section">主题</h4>
      <div className="feed-tags">{tags.map(tag => <span key={tag}>{tag}</span>)}</div></>}
    <PaperDetails item={item} feed={feed} className="fc-more" />
    {receipt && <ReceiptNote view={receipt} />}
  </article>
}

function PaperDock({ item, feed }: { item: PortalRecommendation; feed: RecommendationFeed }) {
  const receipt = feed.receiptFor(item)
  const liked = item.feedback_actions.includes('interested')
  const dismissed = item.feedback_actions.includes('not_relevant')
  const pending = (action: string) => feed.feedback.isPending && feed.feedback.variables?.paper_id === item.paper.id
    && feed.feedback.variables?.action === action
  return <div className="fc-dock">
    <Button icon={liked ? <HeartFilled /> : <HeartOutlined />} aria-pressed={liked} data-active={liked || undefined}
      loading={pending('interested')} disabled={feed.feedback.isPending && !pending('interested')} onClick={() => feed.sendFeedback(item, 'interested')}>
      {liked ? '已喜欢' : '喜欢'}<kbd>L</kbd></Button>
    <Button icon={<CloseOutlined />} aria-pressed={dismissed} data-active={dismissed || undefined}
      loading={pending('not_relevant')} disabled={feed.feedback.isPending && !pending('not_relevant')} onClick={() => feed.sendFeedback(item, 'not_relevant')}>
      不感兴趣<kbd>X</kbd></Button>
    <span className="fc-spacer" />
    {evidenceOf(item).mustRead && <Button icon={<ReadOutlined />} onClick={() => feed.openReading(item, 'note')}>阅读笔记<kbd>N</kbd></Button>}
    <Button type="primary" className="fc-primary"
      data-done={(receipt?.tone === 'ok' && receipt.actionLabel === '存入 Zotero') || undefined} icon={<FolderAddOutlined />}
      disabled={receipt?.busy} onClick={() => feed.openZotero(item)}>
      {zoteroActionText(receipt, 'clarity')}<kbd>Z</kbd></Button>
  </div>
}

function ScanLineRow({ chrome }: { chrome: FeedChrome }) {
  const line = chrome.scanLine
  return <div className="fc-lh-scan">
    {line ? <button type="button" className="fc-scanline" onClick={chrome.openScan} aria-label="查看最近一次扫描过程">
      <span className="feed-dot" data-tone={line.tone} />
      <span>{line.at && `${line.at} `}<b>{line.label}</b>{line.summary && ` · ${line.summary}`}</span>
    </button> : <span className="feed-muted">尚未扫描</span>}
    <button type="button" className="fc-textbtn" onClick={chrome.runScan}
      disabled={Boolean(chrome.blockedReason) || chrome.scanning} title={chrome.blockedReason || undefined}>
      {chrome.scanning ? '正在提交…' : '重新扫描'}</button>
  </div>
}

function CommandButton({ chrome, onOpen, placeholder }: { chrome: FeedChrome; onOpen: () => void; placeholder: string }) {
  return <button type="button" className="fc-command" onClick={onOpen}>
    <SearchOutlined /><span>{chrome.goal.trim() || placeholder}</span><kbd>{commandKey}</kbd>
  </button>
}

function HistoryFilters({ feed, chrome }: { feed: RecommendationFeed; chrome: FeedChrome }) {
  const active = Number(Boolean(feed.direction)) + Number(Boolean(feed.range))
  const content = <div className="fc-more-filters">
    {chrome.directions.length > 0 && <label><span>研究方向</span>
      <Select allowClear size="small" placeholder="全部研究方向" value={feed.direction} style={{ width: '100%' }}
        options={chrome.directions.map(item => ({ label: item.name, value: item.direction_id }))}
        onChange={value => feed.setDirection(value)} /></label>}
    <label><span>推送日期</span>
      <DatePicker.RangePicker size="small" aria-label="推送日期"
        value={feed.range ? [dayjs(feed.range[0]), dayjs(feed.range[1])] : null}
        onChange={value => feed.setRange(value?.[0] && value[1] ? [value[0].format('YYYY-MM-DD'), value[1].format('YYYY-MM-DD')] : null)} /></label>
  </div>
  return <Popover trigger="click" placement="bottomRight" content={content} title="筛选推送历史">
    <button type="button" className="fc-chip" data-active={active > 0 || undefined}><FilterOutlined /> 筛选{active ? ` ${active}` : ''}</button>
  </Popover>
}

function PaperApp({ mode, feed, chrome, paused, openPalette }: {
  mode: 'today' | 'history'; feed: RecommendationFeed; chrome: FeedChrome; paused: boolean; openPalette: () => void
}) {
  const items = feed.items
  const stale = feed.list.isPlaceholderData
  // A paper is marked read when the reader picks it (click, Enter, J/K), matching NewsApp.
  const { selected, index, select, move } = useSelection(items, item => feed.markRead(item))
  useShortcuts(!paused && !feed.overlayOpen && Boolean(selected), {
    j: () => move(1), k: () => move(-1),
    l: !stale ? () => selected && feed.sendFeedback(selected, 'interested') : undefined,
    x: !stale ? () => { if (selected && !feed.feedback.isPending) { feed.sendFeedback(selected, 'not_relevant'); move(1) } } : undefined,
    z: !stale ? () => selected && feed.openZotero(selected) : undefined,
    n: !stale && selected && evidenceOf(selected).mustRead ? () => feed.openReading(selected, 'note') : undefined,
  })
  const collections = collectionOptions(feed)
  const unreadEmpty = chrome.managed && feed.readState === 'unread' && !feed.hasScopedFilter
  const showMarkAll = chrome.managed && !feed.focused && items.some(item => !item.read_at && 'read_at' in item)
  const links = selected ? feed.links(selected) : null
  const fallbackDay = formatIsoDayLabel(feed.fallbackDate)
  const activeDirectionName = feed.direction
    ? chrome.directions.find(item => item.direction_id === feed.direction)?.name ?? `方向 #${feed.direction}`
    : null
  const showNotes = Boolean(feed.focused || feed.query || feed.fallback || activeDirectionName || feed.range)
  return <div className="fc-app">
    <section className="fc-list" aria-label="推荐列表">
      <header className="fc-lh">
        <div className="fc-lh-top"><h2>{mode === 'today' ? '今日推送' : '推送历史'}</h2>
          {mode === 'today' ? <span>{today(chrome.timezone)}</span> : <HistoryFilters feed={feed} chrome={chrome} />}</div>
        {mode === 'today' && <ScanLineRow chrome={chrome} />}
        {mode === 'today' && chrome.scanLine?.running && <div className="fc-progress" role="progressbar" aria-label="扫描进度"
          aria-valuenow={chrome.scanLine.progress} data-indeterminate={chrome.scanLine.progress === undefined || undefined}
          style={{ '--p': `${chrome.scanLine.progress ?? 0}%` } as CSSProperties}><i /></div>}
        <CommandButton chrome={chrome} onOpen={openPalette} placeholder="检索论文，或告诉雷达本次研究目标…" />
      </header>
      <div className="fc-filters">
        {collections.length > 0 && <div className="fc-seg" role="group" aria-label="按分类筛选">
          {collections.map(option => <button key={option.value} type="button"
            aria-pressed={feed.collection === option.value}
            title={option.count != null ? `${option.count} 篇` : undefined}
            onClick={() => feed.setCollection(option.value)}>
            {option.label}</button>)}
        </div>}
        <span className="fc-spacer" />
        {chrome.managed && <div className="fc-seg"><button type="button" aria-pressed={feed.readState === 'unread'}
          onClick={() => feed.setReadState(feed.readState === 'unread' ? 'all' : 'unread')}>未读</button></div>}
      </div>
      {showNotes && <div className="fc-notes">
        {feed.focused && chrome.clearRecommendation && <button type="button" className="fc-chip" data-active
          onClick={chrome.clearRecommendation}>正在查看指定推荐 · 查看全部推荐</button>}
        {feed.fallback && <span className="fc-fallback-note">
          今天暂无新推送，已自动展示最近一次推送{fallbackDay ? `（${fallbackDay}）` : ''}。
          {chrome.onOpenHistory && <button type="button" className="fc-textbtn" onClick={chrome.onOpenHistory}>查看推送历史</button>}
        </span>}
        {feed.query && <button type="button" className="fc-chip" onClick={() => feed.setQuery('')}
          aria-label={`清除搜索 ${feed.query}`}>搜索：{feed.query} <CloseOutlined /></button>}
        {activeDirectionName && <button type="button" className="fc-chip" data-active onClick={() => feed.setDirection(undefined)}
          aria-label={`清除研究方向筛选 ${activeDirectionName}`}>方向：{activeDirectionName} <CloseOutlined /></button>}
        {feed.range && <button type="button" className="fc-chip" data-active onClick={() => feed.setRange(null)}
          aria-label={`清除日期筛选 ${feed.range[0]} 至 ${feed.range[1]}`}>日期：{feed.range[0]} ~ {feed.range[1]} <CloseOutlined /></button>}
      </div>}
      <div className="fc-items">
        {feed.list.isPending ? <div className="fc-state"><Spin /></div>
          : feed.list.isError ? <Alert type="error" showIcon title="加载论文列表失败" description={feed.list.error.message} />
          : items.length === 0 ? <div className="fc-state"><Empty description={feed.focused
            ? '没有找到这条推荐记录。'
            : feed.page > 1 && feed.total > 0 ? '当前页没有更多论文了。'
            : unreadEmpty
            ? '没有未读论文了。关闭「未读」可回看全部推送。'
            : feed.collection === 'interested'
            ? '暂无标记为「感兴趣」的论文。在论文底部点「喜欢」即可收入此处。'
            : feed.collection === 'archived'
            ? '暂无已归档到 Zotero 的论文。点击「存入 Zotero」即可归档。'
            : feed.hasScopedFilter ? '当前筛选条件下没有推荐记录'
            : mode === 'history' ? '暂时没有推送历史记录。'
            : chrome.emptyHint ?? '还没有论文推荐。填写研究目标即可开始扫描。'}>
            {feed.focused && chrome.clearRecommendation && <Button size="small" onClick={chrome.clearRecommendation}>查看全部推荐</Button>}
            {feed.page > 1 && feed.total > 0 && <Button size="small" onClick={() => feed.goToPage(1)}>回到第一页</Button>}
            {unreadEmpty && <Button size="small" onClick={() => feed.setReadState('all')}>查看全部</Button>}
            {feed.hasScopedFilter && <Button size="small" onClick={() => { feed.setCollection('all'); feed.setQuery(''); feed.setDirection(); feed.setRange(null) }}>清除筛选</Button>}
            {mode === 'today' && !feed.focused && !unreadEmpty && !feed.hasScopedFilter && <Link to="/search">前往主题检索</Link>}
          </Empty></div>
          : <ul className="fc-rows" role="listbox" aria-label="推荐论文" data-loading={stale || undefined} aria-busy={stale || undefined}>
            <DayGroups items={items} dateOf={item => item.pushed_at ?? item.recommended_at} timezone={chrome.timezone} render={item =>
              <PaperRow item={item} selected={item.id === selected?.id} managed={chrome.managed} feed={feed}
                onSelect={() => select(item, true)} onMove={move} />} />
          </ul>}
        {(items.length > 0 || feed.paged) && <div className="fc-list-foot">
          <span className="feed-muted">共 {feed.total} 篇</span>
          {feed.hasMore && <Button size="small" type="text" loading={feed.list.isFetching} onClick={feed.loadMore}>加载更多</Button>}
          <Pager feed={feed} />
          {mode === 'today' && feed.reachedLimit && !feed.paged && chrome.onOpenHistory && <Button size="small" type="link" onClick={chrome.onOpenHistory}>更早的在推送历史</Button>}
          {showMarkAll && <Button size="small" type="text" loading={feed.markAllRead.isPending} onClick={() => feed.markAllRead.mutate()}
            title={feed.hasScopedFilter ? '只标记符合当前筛选条件的论文' : undefined}>
            {feed.hasScopedFilter ? '筛选结果标为已读' : '全部标为已读'}</Button>}
        </div>}
      </div>
    </section>
    <main className="fc-reader">
      <div className="fc-rbar">
        {selected ? <>
          <span>{index + 1} / {items.length}</span>
          <span className="fc-keys" aria-hidden="true"><kbd>J</kbd><kbd>K</kbd> 切换</span>
        </> : <span />}
        <span className="fc-spacer" />
        {selected && links && <>
          {links.paper && <a className="fc-tool" href={links.paper} target="_blank" rel="noopener noreferrer"
            onClick={() => feed.markRead(selected)}><LinkOutlined /> 原文</a>}
          {links.localPdf && <button type="button" className="fc-tool" onClick={() => feed.openReading(selected, 'pdf')}><FilePdfOutlined /> 本地 PDF</button>}
          {links.pdf && <a className="fc-tool" href={links.pdf} target="_blank" rel="noopener noreferrer"
            onClick={() => feed.markRead(selected)}><LinkOutlined /> PDF</a>}
          <button type="button" className="fc-tool" onClick={() => feed.openAbstract(selected)}><TranslationOutlined /> 双语摘要</button>
          {chrome.managed && 'read_at' in selected && <button type="button" className="fc-tool" onClick={() => feed.toggleRead(selected)}>
            {selected.read_at ? '标为未读' : '标为已读'}</button>}
        </>}
        {chrome.inbox}
      </div>
      <div className="fc-rbody" key={selected?.id ?? 'empty'} data-loading={stale || undefined} aria-busy={stale || undefined}>
        <div className="fc-wrap">
          {chrome.notices}
          {mode === 'today' && chrome.scanBar}
          {selected ? <Article item={selected} feed={feed} />
            : !feed.list.isPending && <div className="fc-reader-empty" aria-hidden="true"><RadarChartOutlined /></div>}
        </div>
      </div>
      {selected && <PaperDock item={selected} feed={feed} />}
    </main>
  </div>
}

function NewsRow({ item, selected, onSelect, onMove }: { item: Story; selected: boolean; onSelect: () => void; onMove: (step: number) => void }) {
  return <RowShell id={item.id} selected={selected} read={Boolean(item.read_at)} dismissed={item.feedback === 'hidden'} onSelect={onSelect} onMove={onMove}>
    <span className="fc-news-mark" data-feedback={item.feedback ?? undefined} aria-hidden="true">
      {item.feedback === 'interested' ? <StarFilled /> : new Date(item.published_at).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })}
    </span>
    <div className="fc-row-main">
      <div className="fc-row-title">{item.title}</div>
      {item.summary && <div className="fc-row-summary">{item.summary}</div>}
      <div className="fc-row-meta">
        <span className="feed-pill">{item.source}</span>
        {item.ai_summary && item.ai_summary_scope === 'full_article' && <span className="feed-ok">AI 全文速览</span>}
        {item.feedback === 'hidden' && <span>已隐藏</span>}
        {item.topics.slice(0, 2).map(topic => <span key={topic} className="fc-row-venue">{topic}</span>)}
        {!item.read_at && <span className="fc-unread" aria-label="未读" />}
      </div>
    </div>
  </RowShell>
}

/** Follow or block one of the story's topics; both live in one menu to keep the dock on a single row. */
function TopicMenu({ item, news }: { item: Story; news: NewsFeed }) {
  if (!item.topics.length) return null
  const entry = (label: string, kind: 'followed' | 'blocked') => {
    const verb = kind === 'followed' ? '关注' : '屏蔽'
    return { key: `${kind}:${label}`, label: news.topicState(label) === kind ? `取消${verb} · ${label}` : `${verb}主题 · ${label}` }
  }
  return <Dropdown trigger={['click']} menu={{
    items: [
      { type: 'group', label: '关注主题', children: item.topics.map(label => entry(label, 'followed')) },
      { type: 'group', label: '屏蔽主题', children: item.topics.map(label => entry(label, 'blocked')) },
    ],
    onClick: ({ key }) => {
      const [kind, ...rest] = key.split(':') as ['followed' | 'blocked', ...string[]]
      const label = rest.join(':')
      news.topic.mutate(news.topicState(label) === kind ? { label, preference: 'clear' } : { item_id: item.id, label, preference: kind })
    },
  }}><Button>主题 <DownOutlined /></Button></Dropdown>
}
function NewsApp({ news, chrome, paused }: { news: NewsFeed; chrome: FeedChrome; paused: boolean }) {
  const items = news.items
  const stale = news.list.isPlaceholderData
  const showingDateIndex = news.showingDateIndex
  // A story is marked read when the reader picks it (click, Enter, J/K), never just by being first in the list.
  const { selected: listed, index, select, move } = useSelection(items, story => { news.clearLink(); news.markRead(story) })
  // An inbox link (?news=) shows its story until the reader picks another one.
  const selected = news.linkedItem ?? (showingDateIndex ? undefined : listed)
  const linkedIndex = news.linkedItem ? items.findIndex(item => item.id === selected?.id) : index
  const moveNews = (step: number) => {
    if (items.length === 0) {
      if (news.linkedItem) news.clearLink()
      return
    }
    if (news.linkedItem) {
      const nextIndex = linkedIndex >= 0
        ? Math.min(items.length - 1, Math.max(0, linkedIndex + step))
        : (step > 0 ? 0 : items.length - 1)
      select(items[nextIndex])
      return
    }
    move(step)
  }
  const [searchDraft, setSearchDraft] = useState<{ base: string; value: string }>(() => ({ base: news.query, value: news.query }))
  const search = searchDraft.base === news.query ? searchDraft.value : news.query
  const setSearch = (value: string) => setSearchDraft({ base: news.query, value })
  const [rulesOpen, setRulesOpen] = useState(false)
  const rulesVisible = rulesOpen && !paused
  const url = selected ? safeHttpUrl(selected.url) : undefined
  const timezone = news.timezone ?? chrome.timezone
  const formattedSelectedDate = news.selectedDate ? formatArchiveDateHeading(news.selectedDate, timezone) : null
  useShortcuts(!paused && !rulesVisible && Boolean(selected), {
    j: () => moveNews(1), k: () => moveNews(-1),
    l: !stale ? () => selected && news.toggleFeedback(selected, 'interested') : undefined,
    x: !stale ? () => { if (selected) { news.toggleFeedback(selected, 'hidden'); moveNews(1) } } : undefined,
    o: selected && url ? () => { news.markRead(selected); window.open(url, '_blank', 'noopener') } : undefined,
  })
  return <div className="fc-app">
    <section className="fc-list" aria-label="资讯列表">
      <header className="fc-lh">
        <div className="fc-lh-top"><h2>研究资讯</h2><span>{today(chrome.timezone)}</span></div>
        <div className="fc-lh-scan">
          <span className="feed-muted">AIHOT · AI 日报 · 自定义 RSS</span>
          <button type="button" className="fc-textbtn" onClick={() => news.refresh.mutate()}
            disabled={Boolean(news.refreshWait) || news.refresh.isPending} title={news.refreshWait}>立即检查</button>
        </div>
        <Input className="fc-search" allowClear prefix={<SearchOutlined />} placeholder="搜索资讯标题与摘要…" aria-label="搜索资讯"
          value={search} onChange={event => { setSearch(event.target.value); if (!event.target.value) news.setQuery('') }}
          onPressEnter={() => news.setQuery(search)} />
      </header>
      <div className="fc-filters">
        <div className="fc-seg" role="group" aria-label="资讯视图">
          {NEWS_VIEWS.map(option => <button key={option.value} type="button" aria-pressed={news.view === option.value}
            onClick={() => { news.clearLink(); news.setView(option.value) }}>{option.label}</button>)}
        </div>
        <span className="fc-spacer" />
        <button type="button" className="fc-chip" aria-label="主题规则" title="管理关注与屏蔽的主题规则" onClick={() => setRulesOpen(true)}>
          规则{news.rules.length > 0 ? ` (${news.rules.length})` : ''}
        </button>
      </div>
      {news.view === 'archive' && news.selectedDate && formattedSelectedDate && (
        <div className="fc-archive-bar">
          <button type="button" className="fc-archive-back" onClick={() => news.setSelectedDate(null)}>
            <ArrowLeftOutlined /> 全部日期
          </button>
          <span className="fc-archive-current" title={formattedSelectedDate.heading}>
            {formattedSelectedDate.heading}
            {formattedSelectedDate.relative ? ` · ${formattedSelectedDate.relative}` : ''}
          </span>
          <div className="fc-archive-nav">
            <button type="button" aria-label="较新一天" title="较新一天" disabled={!news.newerDate}
              onClick={() => news.newerDate && news.setSelectedDate(news.newerDate)}><LeftOutlined /></button>
            <button type="button" aria-label="较早一天" title="较早一天" disabled={!news.olderDate}
              onClick={() => news.olderDate && news.setSelectedDate(news.olderDate)}><RightOutlined /></button>
          </div>
        </div>
      )}
      <div className="fc-items">
        {showingDateIndex ? (
          news.historyDates.isPending ? <div className="fc-state"><Spin /></div>
            : news.historyDates.isError ? <Alert type="error" showIcon title="无法读取日期归档" action={<Button onClick={() => void news.historyDates.refetch()}>重试</Button>} />
            : news.archiveDates.length === 0 ? <div className="fc-state"><Empty description={news.query ? `没有找到包含「${news.query}」的历史资讯` : '暂无历史归档资讯'}>
              {news.query && <Button size="small" onClick={() => { setSearch(''); news.setQuery('') }}>清除搜索</Button>}
            </Empty></div>
            : <>
              <div className="fc-archive-summary">
                <span>
                  {news.query
                    ? `命中 ${news.historyDates.data?.total_days ?? 0} 天 · ${news.historyDates.data?.total_items ?? 0} 条`
                    : `共 ${news.historyDates.data?.total_days ?? 0} 天 · ${news.historyDates.data?.total_items ?? 0} 条归档资讯`}
                </span>
              </div>
              <ul className="fc-rows fc-archive-list" aria-label="资讯日期归档">
                {news.archiveDates.map(bucket => {
                  const formatted = formatArchiveDateHeading(bucket.date, timezone)
                  return <li key={bucket.date}>
                    <button type="button" className="fc-archive-day" onClick={() => { news.clearLink(); news.setSelectedDate(bucket.date) }}>
                      <div className="fc-archive-day-head">
                        <span className="fc-archive-day-title">
                          <CalendarOutlined /> {formatted.heading}
                        </span>
                        <span className="fc-archive-day-count">{bucket.total} 条</span>
                      </div>
                      <div className="fc-archive-day-meta">
                        {formatted.weekday && <span>{formatted.weekday}</span>}
                        {formatted.relative && <span className="fc-archive-rel">{formatted.relative}</span>}
                        {bucket.unread > 0 && <span className="fc-archive-unread">{bucket.unread} 未读</span>}
                        {bucket.interested > 0 && <span className="fc-archive-star">★ {bucket.interested}</span>}
                        {bucket.hidden > 0 && <span>{bucket.hidden} 已隐藏</span>}
                      </div>
                      {bucket.preview_titles[0] && (
                        <div className="fc-archive-day-preview">{bucket.preview_titles[0]}</div>
                      )}
                    </button>
                  </li>
                })}
              </ul>
              {(news.datesPage > 1 || news.historyDates.data?.has_more) && <div className="fc-list-foot">
                <Button size="small" type="text" disabled={news.datesPage === 1} onClick={() => news.setDatesPage(news.datesPage - 1)}>上一页</Button>
                <span className="feed-muted">第 {news.datesPage} 页</span>
                <Button size="small" type="text" disabled={!news.historyDates.data?.has_more} onClick={() => news.setDatesPage(news.datesPage + 1)}>下一页</Button>
              </div>}
            </>
        ) : news.list.isPending ? <div className="fc-state"><Spin /></div>
          : news.list.isError ? <Alert type="error" showIcon title="无法读取订阅资讯" action={<Button onClick={() => void news.list.refetch()}>重试</Button>} />
          : items.length === 0 ? <div className="fc-state"><Empty description={news.view === 'unread' ? '当前未读资讯已全部看完'
            : news.view === 'interested' ? '暂无感兴趣的内容。点「感兴趣」收藏单条，或关注主题。'
            : news.view === 'archive' ? '这一天没有符合条件的归档资讯'
            : news.query ? `没有找到包含「${news.query}」的资讯` : '近 30 天暂无资讯'}>
            {news.view === 'archive' && news.selectedDate
              ? <Button size="small" onClick={() => news.setSelectedDate(null)}>返回全部日期</Button>
              : <>
                {news.view !== 'latest' && <Button size="small" onClick={() => news.setView('latest')}>查看全部最新</Button>}
                <Button size="small" onClick={() => { news.clearLink(); news.setView('archive') }}>按日期查看归档</Button>
              </>}
          </Empty></div>
          : <ul className="fc-rows" role="listbox" aria-label="资讯" data-loading={stale || undefined} aria-busy={stale || undefined}>
            <DayGroups items={items} dateOf={item => item.published_at} timezone={timezone} render={item =>
              <NewsRow item={item} selected={item.id === selected?.id} onSelect={() => select(item, true)} onMove={moveNews} />} />
          </ul>}
        {!showingDateIndex && items.length > 0 && <div className="fc-list-foot">
          <span className="feed-muted">共 {items.length}{news.list.hasNextPage ? '+' : ''} 条</span>
          {news.list.hasNextPage && <Button size="small" type="text" loading={news.list.isFetchingNextPage}
            onClick={() => void news.list.fetchNextPage()}>加载更多</Button>}
          {news.hasUnread && <Button size="small" type="text" loading={news.markAllRead.isPending} onClick={() => news.markAllRead.mutate()}>
            {news.view === 'archive' && news.selectedDate ? (news.query ? '当前结果标为已读' : '当日标为已读')
              : (news.query || news.view === 'interested' ? '当前结果标为已读' : '全部标为已读')}</Button>}
        </div>}
      </div>
    </section>
    <main className="fc-reader">
      <div className="fc-rbar">
        {selected && linkedIndex >= 0 ? <><span>{linkedIndex + 1} / {items.length}</span>
          <span className="fc-keys" aria-hidden="true"><kbd>J</kbd><kbd>K</kbd> 切换</span></> : <span />}
        <span className="fc-spacer" />
        {selected && <button type="button" className="fc-tool" onClick={() => news.toggleRead(selected)}>{selected.read_at ? '标为未读' : '标为已读'}</button>}
        <Link className="fc-tool" to="/settings?tab=delivery">订阅源</Link>
        {chrome.inbox}
      </div>
      <div className="fc-rbody" key={selected?.id ?? (showingDateIndex ? 'archive-index' : 'empty')} data-loading={stale || undefined} aria-busy={stale || undefined}>
        <div className="fc-wrap">
          {chrome.notices}
          {news.linkedFailed && <Alert type="warning" title="无法打开这条资讯" closable onClose={news.clearLink} />}
          {selected ? <article className="fc-article" aria-label="资讯详情">
            <div className="fc-kicker"><span className="feed-pill">{selected.source}</span>
              <span>{new Date(selected.published_at).toLocaleString('zh-CN')}</span>
              {selected.feedback === 'interested' && <span className="fc-kicker-score">已感兴趣</span>}</div>
            <h3 className="fc-title">{url ? <a href={url} target="_blank" rel="noopener noreferrer" onClick={() => news.markRead(selected)}>{selected.title}</a> : selected.title}</h3>
            {selected.topics.length > 0 && <div className="feed-tags fc-topics">{selected.topics.map(label => <span key={label}
              data-rule={news.topicState(label) ?? undefined}>{label}</span>)}</div>}
            <div className="fc-story"><StoryBody key={selected.id} item={selected} showMeta={false} /></div>
          </article> : showingDateIndex ? (
            <div className="fc-archive-empty">
              <CalendarOutlined className="fc-archive-empty-icon" aria-hidden="true" />
              <h3>按日期浏览历史资讯</h3>
              <p>从左侧选择任意一天即可在此阅读当日全部资讯（包括已读与已隐藏条目），无需叠加弹窗。</p>
            </div>
          ) : !news.list.isPending && <div className="fc-reader-empty" aria-hidden="true"><RadarChartOutlined /></div>}
        </div>
      </div>
      {selected && <div className="fc-dock">
        <Button icon={selected.feedback === 'interested' ? <StarFilled /> : <StarOutlined />} aria-pressed={selected.feedback === 'interested'}
          data-active={selected.feedback === 'interested' || undefined} onClick={() => news.toggleFeedback(selected, 'interested')}>
          {selected.feedback === 'interested' ? '已感兴趣' : '感兴趣'}<kbd>L</kbd></Button>
        <Button icon={<CloseOutlined />} aria-pressed={selected.feedback === 'hidden'} data-active={selected.feedback === 'hidden' || undefined}
          onClick={() => news.toggleFeedback(selected, 'hidden')}>{selected.feedback === 'hidden' ? '恢复显示' : '不感兴趣'}<kbd>X</kbd></Button>
        <TopicMenu item={selected} news={news} />
        <span className="fc-spacer" />
        {url && <Button type="primary" className="fc-primary" icon={<LinkOutlined />} href={url} target="_blank" rel="noopener noreferrer"
          onClick={() => news.markRead(selected)}>
          打开原文<kbd>O</kbd></Button>}
      </div>}
    </main>
    <Drawer title="资讯主题规则" open={rulesVisible} onClose={() => setRulesOpen(false)} size="min(420px, 100vw)" push={false} destroyOnHidden>
      <List dataSource={news.rules} locale={{ emptyText: '还没有关注或屏蔽的主题。可在任意资讯底部点击「主题」设置。' }}
        renderItem={rule => <List.Item actions={[<Button key="clear" size="small" onClick={() => news.topic.mutate({ label: rule.label, preference: 'clear' })}>取消</Button>]}>
          <Tag color={rule.preference === 'blocked' ? 'default' : 'cyan'}>{rule.preference === 'blocked' ? '已屏蔽' : '已关注'}</Tag>
          <span>{rule.label}</span>
        </List.Item>} />
    </Drawer>
  </div>
}

function CommandPalette({ open, onClose, chrome, feed, news }: {
  open: boolean; onClose: () => void; chrome: FeedChrome; feed: RecommendationFeed; news: NewsFeed
}) {
  const text = chrome.goal.trim()
  const scan = () => { if (chrome.blockedReason || chrome.scanning) return; chrome.runScan(); onClose() }
  const searchHere = () => {
    if (chrome.tab === 'news') news.setQuery(text)
    else feed.setQuery(text)
    chrome.setGoal('')
    onClose()
  }
  const go = (tab: FeedTab) => { chrome.setTab(tab); onClose() }
  const where = chrome.tab === 'news' ? '资讯' : chrome.tab === 'history' ? '推送历史' : '今日推送'
  return <Modal open={open} onCancel={onClose} footer={null} closable={false} width={600} className="fc-palette"
    title={null} destroyOnHidden styles={{ body: { padding: 0 } }}>
    <Input autoFocus variant="borderless" size="large" aria-label="本次研究目标或检索词"
      placeholder="输入检索词，或描述本次研究目标…" value={chrome.goal} maxLength={500}
      onChange={event => chrome.setGoal(event.target.value)}
      onPressEnter={event => { event.preventDefault(); if (event.shiftKey && text) searchHere(); else scan() }} />
    <div className="fc-palette-group">本次研究目标 · 留空则沿用当前画像</div>
    <button type="button" className="fc-palette-option" data-primary onClick={scan}
      disabled={Boolean(chrome.blockedReason) || chrome.scanning}>
      <RadarChartOutlined />
      <span>{text ? `以此为目标扫描：${text}` : '按当前画像扫描最新文献'}</span>
      <em>{chrome.blockedReason || 'Enter'}</em>
    </button>
    {text && <button type="button" className="fc-palette-option" onClick={searchHere}>
      <SearchOutlined /><span>在{where}中搜索「{text}」</span><em>Shift Enter</em></button>}
    {!text && chrome.presets.map(preset => <button key={preset.label} type="button" className="fc-palette-option"
      onClick={() => chrome.setGoal(preset.goal)}>
      <span className="fc-palette-dot" /><span>示例目标：{preset.label}</span><em>填入</em></button>)}
    <div className="fc-palette-group">跳转</div>
    {chrome.scanLine && <button type="button" className="fc-palette-option" onClick={() => { chrome.openScan(); onClose() }}>
      <span className="fc-palette-dot" /><span>查看最近一次扫描过程</span></button>}
    <button type="button" className="fc-palette-option" onClick={() => { chrome.openScanHistory(); onClose() }}>
      <span className="fc-palette-dot" /><span>全部扫描记录</span></button>
    {chrome.tab !== 'papers' && <button type="button" className="fc-palette-option" onClick={() => go('papers')}>
      <span className="fc-palette-dot" /><span>今日推送</span></button>}
    {chrome.managed && chrome.tab !== 'history' && <button type="button" className="fc-palette-option" onClick={() => go('history')}>
      <span className="fc-palette-dot" /><span>推送历史</span></button>}
    {chrome.tab !== 'news' && <button type="button" className="fc-palette-option" onClick={() => go('news')}>
      <span className="fc-palette-dot" /><span>研究资讯</span></button>}
    {chrome.managed && <Link className="fc-palette-option" to="/settings?tab=delivery" onClick={onClose}>
      <span className="fc-palette-dot" /><span>推送与资讯源设置</span></Link>}
    {chrome.managed && <div className="fc-palette-schedule">{chrome.schedule}</div>}
  </Modal>
}

/** Layout A: compact list and a reading pane for today's papers, the delivery history and the news. */
export default function ClarityFeed({ chrome, feedOptions }: { chrome: FeedChrome; feedOptions: FeedOptions }) {
  const today = useRecommendationFeed({ ...feedOptions, todayOnly: chrome.managed, enabled: chrome.tab === 'papers', timezone: chrome.timezone })
  const history = useRecommendationFeed({
    defaultReadState: 'all', enabled: chrome.managed && chrome.tab === 'history', timezone: chrome.timezone,
  })
  const news = useNewsFeed({ enabled: chrome.managed && chrome.tab === 'news' })
  const feed = chrome.tab === 'history' ? history : today
  const [paletteOpen, setPaletteOpen] = useState(false)
  const overlayOpen = useRef(false)
  useEffect(() => { overlayOpen.current = feed.overlayOpen }, [feed.overlayOpen])
  useEffect(() => {
    const listener = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k'
        && !event.isComposing && !overlayOpen.current && !target?.closest?.('[role="dialog"]') && !hasOpenOverlay()) {
        event.preventDefault()
        setPaletteOpen(true)
      }
    }
    window.addEventListener('keydown', listener)
    return () => window.removeEventListener('keydown', listener)
  }, [])
  const openPalette = () => setPaletteOpen(true)
  return <>
    {feed.overlays}
    {chrome.tab === 'news' && !chrome.managed ? <div className="fc-plain"><h2>研究资讯</h2>{chrome.newsManager}</div>
      : chrome.tab === 'news'
      ? <NewsApp news={news} chrome={chrome} paused={paletteOpen} />
      : <PaperApp key={chrome.tab} mode={chrome.tab === 'history' ? 'history' : 'today'} feed={feed} chrome={chrome}
        paused={paletteOpen} openPalette={openPalette} />}
    <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} chrome={chrome} feed={feed} news={news} />
  </>
}
