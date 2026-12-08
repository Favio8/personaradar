import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { Alert, Button, Empty, Input, Modal, Spin } from 'antd'
import {
  CheckCircleOutlined,
  CloseOutlined,
  EyeOutlined,
  FilePdfOutlined,
  FolderAddOutlined,
  HeartFilled,
  HeartOutlined,
  LinkOutlined,
  RadarChartOutlined,
  ReadOutlined,
  SearchOutlined,
  TranslationOutlined,
  WarningOutlined,
} from '@ant-design/icons'
import type { PortalRecommendation } from '../../types'
import { EvidenceCrop, PaperDetails, ReceiptNote } from './feedParts'
import { formatShortTime, isTypingTarget, READ_STATES, tierOptions, type FeedChrome, type FeedTab } from './feedModel'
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

function scoreTone(item: PortalRecommendation): string {
  if (item.decision?.downgrade_reason) return 'warn'
  if (item.decision?.decision.tier === 'must_read') return 'seal'
  return item.score >= 80 ? 'seal' : item.score >= 65 ? 'gold' : 'muted'
}

function Row({ item, selected, receipt, onSelect, onMove }: {
  item: PortalRecommendation; selected: boolean; receipt: ReturnType<RecommendationFeed['receiptFor']>
  onSelect: () => void; onMove: (step: number) => void
}) {
  const evidence = evidenceOf(item)
  const score = Math.round(item.score)
  return <li role="option" aria-selected={selected} tabIndex={selected ? 0 : -1} data-rec={item.id}
    className="fc-row" data-read={Boolean(item.read_at) || undefined}
    onClick={onSelect} onKeyDown={event => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect() }
      else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') { event.preventDefault(); onMove(event.key === 'ArrowDown' ? 1 : -1) }
    }}>
    <span className="fc-ring" data-tone={scoreTone(item)} style={{ '--v': score } as CSSProperties}
      aria-label={`匹配分 ${score}`}><i>{score}</i></span>
    <div className="fc-row-main">
      <div className="fc-row-title">{item.paper.title}</div>
      <div className="fc-row-summary">{summaryOf(item)}</div>
      <div className="fc-row-meta">
        <span className="feed-pill" data-tier={evidence.downgraded ? 'warn' : evidence.mustRead ? 'seal' : undefined}>{tierLabel(item)}</span>
        {evidence.visual && evidence.corroborated && <span className="feed-ok"><CheckCircleOutlined aria-hidden /> 原文已核验</span>}
        <span className="fc-row-venue">{venueOf(item.paper)}</span>
        {receipt?.tone === 'ok' && <span className="feed-ok">已归档</span>}
        {!item.read_at && 'read_at' in item && <span className="fc-unread" aria-label="未读" />}
      </div>
    </div>
  </li>
}

/** Article body of the reading pane. */
function Article({ item, feed }: { item: PortalRecommendation; feed: RecommendationFeed }) {
  const evidence = evidenceOf(item)
  const { decision, snapshot, visual, reading } = evidence
  const links = feed.links(item)
  const receipt = feed.receiptFor(item)
  const readReason = decision?.must_read_reason?.trim()
  const distinctReadReason = readReason && readReason !== item.reason?.trim() ? readReason : ''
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
    <p className="fc-lede">{summaryOf(item)}</p>
    {(item.reason || distinctReadReason || decision?.topic_fit.length) && <div className="fc-why">
      <strong>为什么推荐</strong>
      <div>
        {item.reason && <p>{item.reason}</p>}
        {distinctReadReason && <p>{distinctReadReason}</p>}
        {!!decision?.topic_fit.length && <div className="feed-tags">{decision.topic_fit.map((topic, index) => <span key={index}>{topic}</span>)}</div>}
      </div>
    </div>}
    {snapshot && (visual || evidence.downgraded || snapshot.vision_model) && <>
      <h4 className="fc-section">证据</h4>
      <div className="fc-evidence" data-has-crop={Boolean(evidence.cropUrl) || undefined}>
        <EvidenceCrop className="fc-crop" url={evidence.cropUrl} onClick={() => feed.openAudit(item)}
          alt={`${visual?.locator ?? '图表'} 第 ${visual?.page ?? ''} 页裁剪图`}
          caption={visual && `${visual.locator} · 第 ${visual.page} 页 · PDF 裁剪`} />
        <div className="fc-reading">
          {visual && <button type="button" className="feed-locator"
            onClick={() => links.localPdf ? feed.openReading(item, 'pdf', visual.page) : feed.openAudit(item)}>
            {visual.locator} · 第 {visual.page} 页</button>}
          {reading ? <>
            <span className="fc-reading-key">{reading.row} · {reading.metric}</span>
            <div className="fc-reading-value"><strong>{reading.value}</strong>
              <small>{evidence.corroborated ? '摘要声称值与原表一致' : '读数待复核'}</small></div>
          </> : visual && <p className="fc-reading-text">{visual.observed}</p>}
          {visual && (evidence.corroborated
            ? <span className="feed-verdict"><CheckCircleOutlined aria-hidden /> 原文核验通过</span>
            : <span className="feed-verdict" data-tone="warn"><WarningOutlined aria-hidden /> 待复核</span>)}
          {evidence.downgraded && <p className="feed-warn">防幻觉降级：{snapshot.downgrade_reason}</p>}
          <ol className="fc-trail" aria-label="模型决策链路">
            {evidence.trail.map(step => <li key={step.key} data-tone={step.tone} title={step.detail}>{step.shortLabel}</li>)}
          </ol>
          <button type="button" className="fc-link" onClick={() => feed.openAudit(item)}><EyeOutlined /> 多模态取证核验</button>
        </div>
      </div>
    </>}
    {!snapshot && <>
      <h4 className="fc-section">证据</h4>
      <div className="fc-noev">这条推荐没有模型取证记录，可打开原文或中英摘要查看。</div>
    </>}
    {tags.length > 0 && <><h4 className="fc-section">主题</h4>
      <div className="feed-tags">{tags.map(tag => <span key={tag}>{tag}</span>)}</div></>}
    <PaperDetails item={item} feed={feed} className="fc-more" />
    {receipt && <ReceiptNote view={receipt} />}
  </article>
}

function Dock({ item, feed }: { item: PortalRecommendation; feed: RecommendationFeed }) {
  const receipt = feed.receiptFor(item)
  const liked = item.feedback_actions.includes('interested')
  const dismissed = item.feedback_actions.includes('not_relevant')
  const pending = (action: string) => feed.feedback.isPending && feed.feedback.variables?.paper_id === item.paper.id
    && feed.feedback.variables?.action === action
  return <div className="fc-dock">
    <Button icon={liked ? <HeartFilled /> : <HeartOutlined />} aria-pressed={liked} data-active={liked || undefined}
      loading={pending('interested')} onClick={() => feed.sendFeedback(item, 'interested')}>
      {liked ? '已喜欢' : '喜欢'}<kbd>L</kbd></Button>
    <Button icon={<CloseOutlined />} aria-pressed={dismissed} data-active={dismissed || undefined}
      loading={pending('not_relevant')} onClick={() => feed.sendFeedback(item, 'not_relevant')}>
      不感兴趣<kbd>X</kbd></Button>
    <span className="fc-spacer" />
    {evidenceOf(item).mustRead && <Button icon={<ReadOutlined />} onClick={() => feed.openReading(item, 'note')}>阅读笔记<kbd>N</kbd></Button>}
    <Button type="primary" className="fc-primary" data-done={receipt?.tone === 'ok' || undefined} icon={<FolderAddOutlined />}
      disabled={receipt?.busy} onClick={() => feed.openZotero(item)}>
      {receipt?.tone === 'ok' ? '已存入 · 再存一份' : receipt?.actionLabel ?? '存入 Zotero'}<kbd>Z</kbd></Button>
  </div>
}

function CommandPalette({ open, onClose, chrome, feed }: { open: boolean; onClose: () => void; chrome: FeedChrome; feed: RecommendationFeed }) {
  const text = chrome.goal.trim()
  const scan = () => { if (chrome.blockedReason || chrome.scanning) return; chrome.runScan(); onClose() }
  const search = () => { feed.setQuery(text); chrome.setGoal(''); chrome.setTab('papers'); onClose() }
  const go = (tab: FeedTab) => { chrome.setTab(tab); onClose() }
  return <Modal open={open} onCancel={onClose} footer={null} closable={false} width={600} className="fc-palette"
    title={null} destroyOnHidden styles={{ body: { padding: 0 } }}>
    <Input autoFocus variant="borderless" size="large" aria-label="本次研究目标或检索词"
      placeholder="输入检索词，或描述本次研究目标…" value={chrome.goal} maxLength={500}
      onChange={event => chrome.setGoal(event.target.value)}
      onPressEnter={event => { event.preventDefault(); if (event.shiftKey && text) search(); else scan() }} />
    <div className="fc-palette-group">本次研究目标 · 留空则沿用当前画像</div>
    <button type="button" className="fc-palette-option" data-primary onClick={scan}
      disabled={Boolean(chrome.blockedReason) || chrome.scanning}>
      <RadarChartOutlined />
      <span>{text ? `以此为目标扫描：${text}` : '按当前画像扫描最新文献'}</span>
      <em>{chrome.blockedReason || 'Enter'}</em>
    </button>
    {text && <button type="button" className="fc-palette-option" onClick={search}>
      <SearchOutlined /><span>在推荐中搜索「{text}」</span><em>Shift Enter</em></button>}
    {!text && chrome.presets.map(preset => <button key={preset.label} type="button" className="fc-palette-option"
      onClick={() => chrome.setGoal(preset.goal)}>
      <span className="fc-palette-dot" /><span>示例目标：{preset.label}</span><em>填入</em></button>)}
    <div className="fc-palette-group">跳转</div>
    {chrome.scanLine && <button type="button" className="fc-palette-option" onClick={() => { chrome.openScan(); onClose() }}>
      <span className="fc-palette-dot" /><span>查看最近一次扫描过程</span></button>}
    {chrome.managed && <button type="button" className="fc-palette-option" onClick={() => go('history')}>
      <span className="fc-palette-dot" /><span>推送历史</span></button>}
    <button type="button" className="fc-palette-option" onClick={() => go('news')}>
      <span className="fc-palette-dot" /><span>研究资讯</span></button>
    {chrome.managed && <Link className="fc-palette-option" to="/settings?tab=delivery" onClick={onClose}>
      <span className="fc-palette-dot" /><span>推送与资讯源设置</span></Link>}
  </Modal>
}

function EmptyList({ feed, chrome }: { feed: RecommendationFeed; chrome: FeedChrome }) {
  const unreadEmpty = feed.readState === 'unread' && !feed.hasScopedFilter
  return <div className="fc-state"><Empty description={unreadEmpty
    ? '近期推荐论文已全部阅读完毕，可切换到「已读」回看，更早的论文在「推送历史」。'
    : feed.hasScopedFilter ? '当前筛选条件下没有推荐记录'
    : chrome.emptyHint ?? '还没有论文推荐。填写研究目标即可开始扫描。'}>
    {unreadEmpty && <Button size="small" onClick={() => feed.setReadState('read')}>查看已读</Button>}
    {unreadEmpty && chrome.onOpenHistory && <Button size="small" type="primary" onClick={chrome.onOpenHistory}>查看推送历史</Button>}
    {feed.hasScopedFilter && <Button size="small" onClick={() => { feed.setTier('all'); feed.setQuery('') }}>清除筛选</Button>}
    {!unreadEmpty && !feed.hasScopedFilter && chrome.emptyHint && <Link to="/search">前往主题检索</Link>}
  </Empty></div>
}

/** List pane on the left, reading pane on the right; both scroll on their own. */
function PaperApp({ feed, chrome, paused, openPalette }: {
  feed: RecommendationFeed; chrome: FeedChrome; paused: boolean; openPalette: () => void
}) {
  const [selection, setSelection] = useState<{ id: number; index: number } | null>(null)
  const items = feed.items
  const found = selection ? items.findIndex(item => item.id === selection.id) : 0
  // A paper that leaves the list (read, dismissed, filtered) hands the reader to its neighbour, not the first item.
  const index = found >= 0 ? found : Math.min(selection?.index ?? 0, Math.max(0, items.length - 1))
  const selected = items[index] ?? null
  const tiers = tierOptions(feed)
  const select = (item: PortalRecommendation | undefined, revealReader = false) => {
    if (!item) return
    setSelection({ id: item.id, index: items.indexOf(item) })
    requestAnimationFrame(() => {
      const row = document.querySelector<HTMLElement>(`[data-rec="${item.id}"]`)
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
  // Re-bound on every render so the shortcuts always act on the current selection.
  useEffect(() => {
    const listener = (event: KeyboardEvent) => {
      if (!selected || feed.overlayOpen || event.metaKey || event.ctrlKey || event.altKey
        || paused || isTypingTarget(event.target)) return
      const key = event.key.toLowerCase()
      if (key === 'j') move(1)
      else if (key === 'k') move(-1)
      else if (key === 'l') feed.sendFeedback(selected, 'interested')
      else if (key === 'x') { feed.sendFeedback(selected, 'not_relevant'); select(items[index + 1] ?? items[index - 1]) }
      else if (key === 'z') feed.openZotero(selected)
      else if (key === 'n' && evidenceOf(selected).mustRead) feed.openReading(selected, 'note')
      else return
      event.preventDefault()
    }
    window.addEventListener('keydown', listener)
    return () => window.removeEventListener('keydown', listener)
  })

  const line = chrome.scanLine
  const today = new Date().toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', weekday: 'short' })
  const showMarkAll = !feed.focused && items.some(item => !item.read_at && 'read_at' in item)
  const links = selected ? feed.links(selected) : null
  return <div className="fc-app">
    <section className="fc-list" aria-label="推荐列表">
      <header className="fc-lh">
        <div className="fc-lh-top"><h2>论文推送</h2><span>{today}</span></div>
        <div className="fc-lh-scan">
          {line ? <button type="button" className="fc-scanline" onClick={chrome.openScan} aria-label="查看最近一次扫描过程">
            <span className="feed-dot" data-tone={line.tone} />
            <span>{line.at && `${line.at} `}<b>{line.label}</b>{line.summary && ` · ${line.summary}`}</span>
          </button> : <span className="feed-muted">尚未扫描</span>}
          <button type="button" className="fc-textbtn" onClick={chrome.runScan}
            disabled={Boolean(chrome.blockedReason) || chrome.scanning} title={chrome.blockedReason || undefined}>
            {chrome.scanning ? '正在提交…' : '立即扫描'}</button>
        </div>
        <button type="button" className="fc-command" onClick={openPalette}>
          <SearchOutlined /><span>{chrome.goal.trim() || '检索论文，或告诉雷达本次研究目标…'}</span><kbd>{commandKey}</kbd>
        </button>
      </header>
      <div className="fc-filters">
        <div className="fc-seg" role="group" aria-label="阅读状态筛选">
          {READ_STATES.map(option => <button key={option.value} type="button" aria-pressed={feed.readState === option.value}
            onClick={() => feed.setReadState(option.value)}>{option.label}</button>)}
        </div>
        {tiers.length > 0 && <div className="fc-seg" role="group" aria-label="按核验分级筛选">
          {tiers.map(option => <button key={option.value} type="button" data-tone={option.tone}
            aria-pressed={feed.tier === option.value} onClick={() => feed.setTier(option.value)}>{option.label}</button>)}
        </div>}
        {feed.query && <button type="button" className="fc-chip" onClick={() => feed.setQuery('')}
          aria-label={`清除搜索 ${feed.query}`}>搜索：{feed.query} <CloseOutlined /></button>}
      </div>
      <div className="fc-items">
        {feed.list.isPending ? <div className="fc-state"><Spin /></div>
          : feed.list.isError ? <Alert type="error" showIcon title="加载论文列表失败" description={feed.list.error.message} />
          : items.length === 0 ? <EmptyList feed={feed} chrome={chrome} />
          : <ul className="fc-rows" role="listbox" aria-label="推荐论文">
            {items.map(item => <Row key={item.id} item={item} selected={item.id === selected?.id}
              receipt={feed.receiptFor(item)} onSelect={() => select(item, true)} onMove={move} />)}
          </ul>}
        {items.length > 0 && <div className="fc-list-foot">
          <span className="feed-muted">共 {feed.total} 篇</span>
          {feed.hasMore && <Button size="small" type="text" loading={feed.list.isFetching} onClick={feed.loadMore}>加载更多</Button>}
          {feed.reachedLimit && chrome.onOpenHistory && <Button size="small" type="link" onClick={chrome.onOpenHistory}>更早的在推送历史</Button>}
          {showMarkAll && <Button size="small" type="text" loading={feed.markAllRead.isPending} onClick={() => feed.markAllRead.mutate()}
            title={feed.hasScopedFilter ? '只标记符合当前筛选条件的论文' : undefined}>
            {feed.hasScopedFilter ? '筛选结果标为已读' : '全部标为已读'}</Button>}
        </div>}
      </div>
      <footer className="fc-lf">{chrome.schedule}<div className="fc-lf-actions">{chrome.topActions}</div></footer>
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
          {'read_at' in selected && <button type="button" className="fc-tool" onClick={() => feed.toggleRead(selected)}>
            {selected.read_at ? '标为未读' : '标为已读'}</button>}
        </>}
      </div>
      <div className="fc-rbody" key={selected?.id ?? 'empty'}>
        <div className="fc-wrap">
          {chrome.notices}
          {chrome.scanBar}
          {selected ? <Article item={selected} feed={feed} />
            : !feed.list.isPending && <div className="fc-reader-empty" aria-hidden="true"><RadarChartOutlined /></div>}
        </div>
      </div>
      {selected && <Dock item={selected} feed={feed} />}
    </main>
  </div>
}

function TabPage({ chrome, openPalette, children }: { chrome: FeedChrome; openPalette: () => void; children: ReactNode }) {
  const tabs: { key: FeedTab; label: string }[] = [
    { key: 'papers', label: '论文推荐' },
    ...(chrome.managed ? [{ key: 'history' as const, label: '推送历史' }] : []),
    { key: 'news', label: '研究资讯' },
  ]
  return <div className="feed-clarity">
    <header className="fc-head">
      <div className="fc-head-title"><h2>{chrome.tab === 'history' ? '推送历史' : '研究资讯'}</h2></div>
      <div className="fc-head-actions">{chrome.topActions}</div>
    </header>
    <div className="fc-toolbar">
      <div className="fc-tabs" role="group" aria-label="推送内容">
        {tabs.map(tab => <button key={tab.key} type="button" aria-pressed={chrome.tab === tab.key}
          onClick={() => chrome.setTab(tab.key)}>{tab.label}</button>)}
      </div>
      <button type="button" className="fc-command" onClick={openPalette}>
        <SearchOutlined /><span>{chrome.goal.trim() || '研究目标或检索词…'}</span><kbd>{commandKey}</kbd>
      </button>
    </div>
    {chrome.notices}
    {chrome.scanBar}
    <div className="fc-tab-body">{children}</div>
  </div>
}

/** Layout A: compact list and a reading pane. The research goal lives in a command palette. */
export default function ClarityFeed({ chrome, feedOptions }: { chrome: FeedChrome; feedOptions: FeedOptions }) {
  const feed = useRecommendationFeed({ ...feedOptions, enabled: chrome.tab === 'papers' })
  const [paletteOpen, setPaletteOpen] = useState(false)
  const overlayOpen = useRef(feed.overlayOpen)
  useEffect(() => { overlayOpen.current = feed.overlayOpen }, [feed.overlayOpen])
  useEffect(() => {
    const listener = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k' && !overlayOpen.current && !target?.closest?.('[role="dialog"]')) {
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
    {chrome.tab === 'papers'
      ? <PaperApp feed={feed} chrome={chrome} paused={paletteOpen} openPalette={openPalette} />
      : <TabPage chrome={chrome} openPalette={openPalette}>{chrome.tab === 'history' ? chrome.historyTab : chrome.newsTab}</TabPage>}
    <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} chrome={chrome} feed={feed} />
  </>
}
