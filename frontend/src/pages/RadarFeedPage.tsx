import { type ReactNode, useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeftOutlined, CheckOutlined, DownOutlined, RadarChartOutlined, UpOutlined } from '@ant-design/icons'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import DeliveryInbox from '../components/DeliveryInbox'
import { deliveryKey, deliveryTime, type DeliveryStatus } from '../components/deliveryHelpers'
import { Alert, Button, Drawer, Input, List, Space, Tabs, Tag } from 'antd'
import { api } from '../api'
import { PageTitle } from '../components/Common'
import { DisclosureChevron } from '../components/DisclosureChevron'
import { buildRunScanInit, SOURCE_DISPLAY_NAMES } from '../components/paperDecisionDisplay'
import { shouldSuggestSourceKey } from '../components/paperSourceSettings'
import { safeHttpUrl } from '../components/safeUrl'
import type { RadarScanPlan } from '../types'
import type { PortalProfileBundle } from '../types'
import { isManagedWorkspace, serviceWaitText } from '../desktopBridge'
import PortalNewsPage from './PortalNewsPage'
import SubscriptionNews from '../components/SubscriptionNews'
import { ModelReadinessBody } from '../components/LocalModelSetup'
import { useModelReadiness } from '../components/modelReadiness'
import { useWorkspaceRuntime } from '../components/workspaceRuntime'
import PortalPapersPage from './PortalPapersPage'
import { useAppearance } from '../components/appearance'
import ClarityFeed from '../components/feed/ClarityFeed'
import EditionFeed from '../components/feed/EditionFeed'
import { formatShortTime, type FeedChrome } from '../components/feed/feedModel'

interface ScanPhase {
  status: string; progress?: number; retrieval_note?: string; candidates?: number; published?: number; source_failures?: number; error?: string
  stage?: 'discovering' | 'matching' | 'reviewing' | 'publishing'; matched?: number; reviewed?: number; eligible?: number
  analysis_failures?: number
  paper_errors?: { id?: string; stage?: string }[]
  failed_sources?: string[]
  source_failure_details?: Record<string, { code?: string; message?: string }>
  first_candidate_seconds?: number | null
  previews?: { id: number; title: string; abstract: string; url: string }[]
  performance?: { discovery_seconds: number; match_seconds: number; review_seconds: number; analysis_cache_hits: number; previously_pushed: number }
}
interface Scan {
  id: string
  goal?: string
  input_version?: string | null
  plan?: RadarScanPlan | null
  status: string
  created_at?: string
  retryable?: boolean
  cancellable?: boolean
  scheduled_for?: string | null
  phases: { papers: ScanPhase; news: ScanPhase }
  error?: string | null
}

const GOAL_PRESETS = [
  { label: '临床 PET · PubMed', goal: 'Search in PubMed for clinical PET imaging.' },
  { label: '事件相机 · arXiv', goal: 'Start with arXiv. Find recent research on event camera reconstruction.' },
  { label: 'Table 2 视觉核查', goal: 'Start with a recent Crossref search. Inspect arXiv:1706.03762 Attention Is All You Need. Table 2, Transformer (base model), EN-DE BLEU.' },
] as const

const inFlight = (state?: string) => ['queued', 'waiting_for_worker', 'running', 'cancel_requested'].includes(state ?? '')
const active = (state?: string) => inFlight(state) || state === 'prepared'
const labels: Record<string, string> = {
  queued: '已排队', waiting_for_worker: '等待 Worker 接手', running: '扫描中',
  prepared: '已准备，待推送', cancel_requested: '正在停止', completed: '已完成', partial: '部分完成', failed: '失败', expired: '已超时', skipped: '本次未选择', cancelled: '已取消',
}

type StepState = 'pending' | 'active' | 'done' | 'seal' | 'warn' | 'error'
type ChipTone = 'ok' | 'warn' | 'error' | 'active' | undefined

const terminalFailure = (state?: string) => state === 'failed' || state === 'expired'

function statusTone(state?: string): ChipTone {
  if (active(state)) return 'active'
  if (state === 'completed') return 'ok'
  if (state === 'partial') return 'warn'
  if (terminalFailure(state)) return 'error'
  return undefined
}

function phaseStep(phases: Scan['phases'], running: boolean): StepState {
  const states = [phases.papers.status, phases.news.status].filter(state => state !== 'skipped')
  if (states.some(active) || running) return 'active'
  if (states.every(state => state === 'completed')) return 'done'
  if (states.every(terminalFailure)) return 'error'
  if (states.some(state => state === 'partial' || terminalFailure(state))) return 'warn'
  return 'pending'
}

function phaseSummary(scan: Scan): string {
  return (['papers', 'news'] as const).filter(key => scan.phases[key].status !== 'skipped').map(key => {
    const phase = scan.phases[key]
    const name = key === 'papers' ? '论文' : '资讯'
    const failures = phase.source_failures ? `，${phase.source_failures} 个来源未更新` : ''
    const candidates = key === 'papers' && phase.candidates !== undefined ? `，候选 ${phase.candidates} 篇` : ''
    return phase.published !== undefined ? `${name}新增 ${phase.published} 条${candidates}${failures}` : `${name}${labels[phase.status] ?? phase.status}`
  }).join(' · ')
}

function ScanTaskBar({ scan, history, actions }: { scan: Scan; history?: boolean; actions?: ReactNode }) {
  const plan = scan.plan
  const running = inFlight(scan.status)
  const failed = terminalFailure(scan.status)
  const papers = scan.phases.papers
  const performance = papers.performance
  const [open, setOpen] = useState<boolean | null>(null)
  const expanded = running || scan.status === 'prepared' || failed || (open ?? (Boolean(history) || scan.phases.papers.published === 0))
  const planStep: StepState = plan ? 'done' : running ? 'active' : failed ? 'error' : 'pending'
  const tagGroup = (label: string, values: string[]) => <div className="ink-step-field">
    <span className="ink-step-muted">{label}</span>
    {values.length ? <div className="ink-step-tags">
      {values.map(value => <Tag key={value}>{value}</Tag>)}
    </div> : <span className="ink-step-muted">无</span>}
  </div>
  const sourceNames = (sources: string[]) => sources.map(source => SOURCE_DISPLAY_NAMES[source] ?? source)
  const steps: { key: string; title: string; state: StepState; body: ReactNode }[] = [
    {
      key: 'goal', title: '研究目标', state: 'seal',
      body: scan.goal
        ? <span className="ink-step-goal">{scan.goal}</span>
        : <span className="ink-step-muted">未填写，沿用当前科研画像</span>,
    },
    {
      key: 'plan', title: '工具计划', state: planStep,
      body: plan ? <>
        {tagGroup('选用来源', sourceNames(plan.sources))}
        {plan.executed_sources && tagGroup('实际执行来源', sourceNames(plan.executed_sources))}
        {!!plan.search_steps?.length && <ol className="ink-agent-steps" aria-label="模型检索行动轨迹">
          {plan.search_steps.map((step, index) => {
            const stepLabel = step.stage === 'initial' ? '首轮检索'
              : step.action === 'lookup_reference' ? '按编号补查'
              : step.strategy === 'planned_query' ? '备用短语补查'
              : step.action === 'stop' ? '结束补查' : '模型补查'
            const tone = step.failed ? 'error' : step.outcome === 'rejected' ? 'warn' : (step.admitted ?? 0) > 0 ? 'ok' : 'active'
            return <li key={`${step.stage}-${index}`} className="ink-agent-step" data-tone={tone}>
              <div className="ink-agent-step-head">
                <span className="ink-chip" data-tone={tone}>{stepLabel}</span>
                {step.source && <Tag>{sourceNames([step.source])[0]}</Tag>}
                {step.admitted != null && <span className="ink-step-muted">{step.admitted} 篇符合范围</span>}
                {step.failed ? <span className="ink-chip" data-tone="error">来源请求失败</span>
                  : step.outcome === 'rejected' && <span className="ink-chip" data-tone="warn">补查未执行</span>}
              </div>
              {step.query && <code className="ink-agent-query">{step.query}</code>}
              {step.reason && <p className="ink-agent-reason">{step.reason}</p>}
            </li>
          })}
        </ol>}
        {tagGroup('检索短语', plan.queries)}
        {plan.rationale && <details className="ink-scan-rationale">
          <summary><DisclosureChevron /><span>计划理由</span></summary>
          <p>{plan.rationale}</p>
        </details>}
      </> : <span className="ink-step-muted">{running ? '正在生成检索计划…' : '本次扫描未记录检索计划'}</span>,
    },
    {
      key: 'progress', title: '论文 / 资讯进度', state: phaseStep(scan.phases, running && Boolean(plan)),
      body: (['papers', 'news'] as const).map(key => {
        const phase = scan.phases[key]
        return <div key={key} className="ink-step-field">
          <div className="ink-step-tags">
            <strong>{key === 'papers' ? '论文' : '资讯'}</strong>
            <span className="ink-chip" data-tone={statusTone(phase.status)}>{labels[phase.status] ?? phase.status}{phase.status === 'running' && phase.progress !== undefined ? ' · ' + phase.progress + '%' : ''}</span>
          </div>
          {(phase.candidates !== undefined || phase.published !== undefined || Boolean(phase.source_failures)) && <div className="ink-step-tags">
            {key === 'papers' && phase.candidates !== undefined && <span>候选 <span className="ink-step-num">{phase.candidates}</span> 篇</span>}
            {phase.published !== undefined && <span>新增 <span className="ink-step-num">{phase.published}</span> 条</span>}
            {Boolean(phase.source_failures) && <span><span className="ink-step-num">{phase.source_failures}</span> 个来源未更新</span>}
          </div>}
          {phase.retrieval_note && <span className="ink-step-muted">{phase.retrieval_note}</span>}
        </div>
      }),
    },
    {
      key: 'model', title: '模型与回溯窗', state: plan ? 'done' : planStep === 'active' ? 'pending' : planStep,
      body: plan ? <>
        <div><span className="ink-step-muted">规划模型 </span><code className="ink-model-tag">{plan.model}</code></div>
        <div><span className="ink-step-muted">回溯窗口 </span>近 <span className="ink-step-num">{plan.lookback_days}</span> 天</div>
      </> : <span className="ink-step-muted">待检索计划确定</span>,
    },
  ]
  const notes = [
    scan.status === 'waiting_for_worker' && { tone: undefined, text: '任务已经入队，正在等待可用的任务 Worker。' },
    scan.error && { tone: 'error', text: scan.error },
    scan.phases.papers.error && { tone: 'error', text: scan.phases.papers.error },
    scan.phases.news.error && { tone: 'error', text: scan.phases.news.error },
  ].filter((note): note is { tone: string | undefined; text: string } => Boolean(note))

  return <section className="ink-scan" aria-label="扫描任务" data-active={running} data-collapsed={!expanded}>
    <div className="ink-scan-rail" aria-hidden="true">{running && <span className="ink-scan-sweep" />}</div>
    <header className="ink-scan-head">
      <strong>{history ? '扫描详情' : '最近一次扫描'}</strong>
      {scan.scheduled_for && <Tag>定时</Tag>}
      <span className="ink-chip" role="status" data-tone={statusTone(scan.status)}>{labels[scan.status] ?? scan.status}</span>
      {!expanded && <span className="ink-scan-summary">{phaseSummary(scan)}</span>}
      {actions}
      {!running && !failed && <Button type="text" size="small" className="ink-scan-toggle" aria-expanded={expanded}
        icon={expanded ? <UpOutlined /> : <DownOutlined />} iconPlacement="end" onClick={() => setOpen(!expanded)}>
        {expanded ? '收起过程' : '查看过程'}</Button>}
    </header>
    {expanded && <ol className="ink-scan-steps">
      {steps.map(step => <li key={step.key} data-state={step.state}>
        <span className="ink-node" aria-hidden="true" />
        <span className="ink-step-title">{step.title}</span>
        <div className="ink-step-body">{step.body}</div>
      </li>)}
    </ol>}
    {expanded && notes.length > 0 && <div className="ink-scan-notes">
      {notes.map((note, index) => <div key={index} data-tone={note.tone}>{note.text}</div>)}
    </div>}
    {expanded && Boolean(papers.analysis_failures) && !papers.retrieval_note?.includes('未能完成分析') && (
      <div className="ink-scan-notes">
        <span>{papers.analysis_failures} 篇候选在分析或评估阶段未能完成</span>
      </div>
    )}
    {expanded && !!papers.failed_sources?.length && <div className="ink-scan-notes">
      <span>可重试来源</span>
      {papers.failed_sources.map(source => {
        const label = SOURCE_DISPLAY_NAMES[source] ?? source
        const detail = papers.source_failure_details?.[source]?.message
        return <Tag key={source} title={detail}>{detail ? `${label}：${detail}` : label}</Tag>
      })}
      {shouldSuggestSourceKey(papers.failed_sources, papers.source_failure_details) && (
        <Link to="/settings?tab=connections#paper-sources">配置来源密钥</Link>
      )}
    </div>}
    {running && papers.stage && <div className="ink-scan-notes">
      <span>{scan.status === 'cancel_requested' ? '正在结束当前步骤'
        : papers.stage === 'publishing' ? '正在保存并发布推荐'
        : papers.stage === 'discovering' ? '正在检索各文献来源'
        : papers.stage === 'matching' ? `已发现 ${papers.candidates ?? 0} 篇候选，已匹配 ${papers.matched ?? 0} 篇`
          : `已完成相关性匹配，正在核查 · 已核查 ${papers.reviewed ?? 0} 篇 · ${papers.eligible ?? 0} 篇通过核查`}</span>
      {!!papers.previews?.length && <details className="ink-scan-rationale">
        <summary><DisclosureChevron /><span>查看已发现候选</span></summary>
        <ul className="radar-detail-list">{papers.previews.map(paper => {
          const paperUrl = safeHttpUrl(paper.url)
          return <li key={paper.id}>
          {paperUrl ? <a href={paperUrl} target="_blank" rel="noopener noreferrer">{paper.title}</a> : paper.title}
          {paper.abstract && <p>{paper.abstract}</p>}
        </li>
        })}</ul>
      </details>}
    </div>}
    {expanded && performance && <div className="ink-scan-notes">
      <span>检索 {performance.discovery_seconds} 秒 · 匹配 {performance.match_seconds} 秒 · 核查 {performance.review_seconds} 秒</span>
      {papers.first_candidate_seconds != null && <span>首批候选 {papers.first_candidate_seconds} 秒</span>}
      {(performance.analysis_cache_hits > 0 || performance.previously_pushed > 0) &&
        <span>复用 {performance.analysis_cache_hits} 篇分析 · 跳过 {performance.previously_pushed} 篇已推送论文</span>}
    </div>}
  </section>
}

/** Executable first-run checklist: model first, then the research profile, then the first scan. */
function FirstRunGuide({ setup, profileReady }: { setup: ReturnType<typeof useModelReadiness>; profileReady: boolean }) {
  const modelReady = setup.readiness.canRunModel
  const navigate = useNavigate()
  return <section className="ink-guide" aria-label="开始使用">
    <header><strong>开始使用 PersonaRadar</strong><span className="ink-step-muted">完成两步后即可扫描最新文献</span></header>
    <ol>
      <li data-done={modelReady}>
        <span className="ink-guide-index" aria-hidden="true">{modelReady ? <CheckOutlined /> : 1}</span>
        <div><b>准备模型</b>{modelReady
          ? <p className="ink-model-detail">{setup.readiness.usesCustomService ? '已连接你配置的模型服务。' : '本地模型已就绪。'}</p>
          : <ModelReadinessBody setup={setup} />}</div>
      </li>
      <li data-done={profileReady}>
        <span className="ink-guide-index" aria-hidden="true">{profileReady ? <CheckOutlined /> : 2}</span>
        <div><b>写下研究方向</b>{profileReady
          ? <p className="ink-model-detail">已有科研画像，推荐会按它排序。</p>
          : <><p className="ink-model-detail">用一个方向名称和一段描述告诉系统你想读什么，代表论文可稍后补充。</p>
            <Button onClick={() => navigate('/profile')}>去填写科研画像</Button></>}</div>
      </li>
    </ol>
  </section>
}

type SeenScan = { id: string; paperStatus?: string; newsStatus?: string }

export default function RadarFeedPage() {
  const lastSeenScanRef = useRef<SeenScan | null>(null)
  const runtime = useWorkspaceRuntime()
  const { feedLayout: layout } = useAppearance()
  const client = useQueryClient()
  const managed = isManagedWorkspace()
  const [params, setParams] = useSearchParams()
  const view = params.get('tab')
  const tab = view === 'news' || (managed && view === 'history') ? view : 'papers'
  const prefs = useQuery({ queryKey: deliveryKey, enabled: managed,
    queryFn: () => api<DeliveryStatus>('/api/member/radar/delivery'), retry: false, refetchInterval: 30_000 })
  const paperSchedule = useQuery({ queryKey: ['daily-scan-settings'], enabled: managed,
    queryFn: () => api<{ next_run_at: string | null; timezone: string }>('/api/member/radar/scan-schedule'),
    retry: false, refetchInterval: 30_000 })
  const [goal, setGoal] = useState('')
  const [historyOpen, setHistoryOpen] = useState(false)
  const [historyPage, setHistoryPage] = useState(1)
  const [selectedScan, setSelectedScan] = useState<string>()
  const setup = useModelReadiness()
  const profile = useQuery({ queryKey: ['portal-profile-bundle'], enabled: managed,
    queryFn: () => api<PortalProfileBundle>('/api/member/profile') })
  const personal = profile.data?.profile
  const needsProfile = managed && !!personal && !personal.has_confirmed_directions
    && !(personal.research_direction ?? '').trim() && !personal.keywords.length
  const scan = useQuery({
    queryKey: ['radar-scan'],
    queryFn: () => api<Scan | null>('/api/member/radar/scans/latest'),
    refetchInterval: query => inFlight(query.state.data?.status) ? 2000 : managed ? 30_000 : false,
  })
  const start = useMutation({
    mutationFn: () => api<Scan>('/api/member/radar/run-now', buildRunScanInit(goal, managed ? false : undefined)),
    // A polling response that was already in flight must not overwrite the scan this mutation returns.
    onMutate: () => client.cancelQueries({ queryKey: ['radar-scan'] }),
    onSuccess: data => {
      client.setQueryData(['radar-scan'], data)
      void client.invalidateQueries({ queryKey: ['radar-scan-history'] })
    },
    onError: () => client.invalidateQueries({ queryKey: ['radar-scan'] }),
  })
  const history = useQuery({
    queryKey: ['radar-scan-history', historyPage],
    queryFn: () => api<{ items: Scan[]; has_more: boolean }>(`/api/member/radar/scans?page=${historyPage}`),
    enabled: historyOpen,
    refetchInterval: historyOpen && inFlight(scan.data?.status) ? 3000 : false,
  })
  const scanAction = useMutation({
    mutationFn: ({ id, action }: { id: string; action: 'cancel' | 'retry' }) =>
      api<Scan>(`/api/member/radar/scans/${id}/${action}`, { method: 'POST' }),
    onMutate: () => client.cancelQueries({ queryKey: ['radar-scan'] }),
    onSuccess: (data, { action }) => {
      client.setQueryData<Scan | null>(['radar-scan'], current =>
        action === 'retry' || current?.id === data.id ? data : current)
      if (action === 'retry') setHistoryOpen(false)
    },
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ['radar-scan'] })
      void client.invalidateQueries({ queryKey: ['radar-scan-history'] })
    },
  })
  const scanId = scan.data?.id
  const paperStatus = scan.data?.phases.papers.status
  const newsStatus = scan.data?.phases.news.status
  useEffect(() => {
    if (!scanId) return
    const prev = lastSeenScanRef.current
    lastSeenScanRef.current = { id: scanId, paperStatus, newsStatus }
    if (!prev) return
    const isDone = (state?: string) => state === 'completed' || state === 'partial'
    const newScan = prev.id !== scanId
    const paperCompleted = isDone(paperStatus) && (newScan || prev.paperStatus !== paperStatus)
    const newsCompleted = isDone(newsStatus) && (newScan || prev.newsStatus !== newsStatus)
    if (paperCompleted) {
      void client.invalidateQueries({ queryKey: ['portal-recommendations'] })
      void client.invalidateQueries({ queryKey: ['zotero-exports'] })
      void client.invalidateQueries({ queryKey: ['desktop-notices'] })
      void client.invalidateQueries({ queryKey: ['radar-profile-events'] })
    }
    if (newsCompleted) {
      void client.invalidateQueries({ queryKey: ['portal-news'] })
      void client.invalidateQueries({ queryKey: ['subscription-news'] })
      if (!paperCompleted) void client.invalidateQueries({ queryKey: ['desktop-notices'] })
    }
  }, [client, scanId, paperStatus, newsStatus])

  const modelState = setup.readiness.state
  const showGuide = managed && modelState !== 'checking' && (!setup.readiness.canRunModel || needsProfile)
  const workerWait = serviceWaitText(runtime, 'worker')
  const blockedReason = inFlight(scan.data?.status) ? '扫描进行中'
    : workerWait ? workerWait
    : !setup.readiness.canRunModel ? (modelState === 'checking' ? '正在检测模型' : '模型尚未就绪')
      : needsProfile ? '请先填写科研画像' : ''
  const displayedScan = selectedScan && (
    scan.data?.id === selectedScan ? scan.data : history.data?.items.find(item => item.id === selectedScan)
  )
  const actionsFor = (item: Scan) => <Space wrap>
    {item.cancellable && <Button size="small" loading={scanAction.isPending}
      onClick={() => scanAction.mutate({ id: item.id, action: 'cancel' })}>停止扫描</Button>}
    {item.retryable && <Button size="small" loading={scanAction.isPending}
      disabled={inFlight(scan.data?.status) || Boolean(workerWait)}
      onClick={() => scanAction.mutate({ id: item.id, action: 'retry' })}>
      {item.phases.papers.failed_sources?.length ? '重试失败来源' : '重试未完成阶段'}</Button>}
  </Space>

  const historyDrawer = (
    <Drawer
      title={displayedScan ? (
        <Space size={8}>
          <Button size="small" type="text" icon={<ArrowLeftOutlined />} onClick={() => setSelectedScan(undefined)}>
            返回列表
          </Button>
          <span>扫描详情</span>
        </Space>
      ) : '扫描记录'}
      size="min(760px, 100vw)"
      push={false}
      open={historyOpen}
      onClose={() => { setSelectedScan(undefined); setHistoryOpen(false) }}
    >
      {history.error && <Alert type="error" title="无法读取扫描记录"
        action={<Button onClick={() => void history.refetch()}>重试</Button>} />}
      {scanAction.error && <Alert type="error" title={scanAction.error.message} />}
      {displayedScan ? (
        <ScanTaskBar key={displayedScan.id} scan={displayedScan} history actions={actionsFor(displayedScan)} />
      ) : (
        <>
          <List itemLayout="horizontal" loading={history.isPending} dataSource={history.data?.items ?? []}
            locale={{ emptyText: '暂无扫描记录' }} renderItem={item => <List.Item
              actions={[<Button key="details" type="link" onClick={() => setSelectedScan(item.id)}>查看详情</Button>]}>
              <List.Item.Meta title={item.goal || '按科研画像扫描'}
                description={<>
                  {item.created_at && <span>{new Date(item.created_at).toLocaleString()}</span>}
                  {item.phases.papers.retrieval_note && <span style={{ display: 'block', marginTop: 2 }}>{item.phases.papers.retrieval_note}</span>}
                </>} />
              <Tag color={item.status === 'completed' ? 'green' : item.status === 'partial' ? 'gold' : terminalFailure(item.status) ? 'red' : undefined}>
                {labels[item.status] ?? item.status}
              </Tag>
            </List.Item>} />
          <Space wrap style={{ marginTop: 12 }}>
            {historyPage > 1 && <Button onClick={() => { setSelectedScan(undefined); setHistoryPage(page => page - 1) }}>上一页</Button>}
            {history.data?.has_more && <Button onClick={() => { setSelectedScan(undefined); setHistoryPage(page => page + 1) }}>下一页</Button>}
          </Space>
        </>
      )}
    </Drawer>
  )

  if (layout !== 'classic') {
    const latest = scan.data
    const attention = Boolean(latest && (active(latest.status) || terminalFailure(latest.status)))
    const paperPhase = latest?.phases.papers
    const chrome: FeedChrome = {
      managed, tab,
      setTab: key => setParams(key === 'papers' ? {} : { tab: key }),
      topActions: <Space wrap>
        <Button onClick={() => { setHistoryPage(1); setSelectedScan(undefined); setHistoryOpen(true) }}>扫描记录</Button>
        {managed && <DeliveryInbox />}
      </Space>,
      notices: <>
        {runtime?.background_status === 'starting' && <span role="status">资料已可阅读，后台服务正在启动。</span>}
        {runtime?.background_status === 'degraded' && <Alert type="warning" showIcon title="部分后台服务暂不可用，已保存的资料仍可阅读。" />}
        {start.isError && <Alert type="error" showIcon title={start.error.message} />}
        {showGuide && <FirstRunGuide setup={setup} profileReady={!needsProfile} />}
        {scan.isError && <Alert type="error" title="无法读取扫描状态" action={<Button onClick={() => void scan.refetch()}>重试</Button>} />}
        {!historyOpen && scanAction.error && <Alert type="error" title={scanAction.error.message} />}
      </>,
      scanBar: latest && attention ? <ScanTaskBar key={latest.id} scan={latest} actions={actionsFor(latest)} /> : null,
      scanLine: latest ? {
        label: labels[latest.status] ?? latest.status,
        tone: statusTone(latest.status),
        summary: inFlight(latest.status) && paperPhase?.progress !== undefined ? `论文 ${paperPhase.progress}%` : phaseSummary(latest),
        at: formatShortTime(latest.created_at),
        running: inFlight(latest.status),
        progress: paperPhase?.progress,
        goal: latest.goal,
      } : null,
      openScan: () => { setHistoryPage(1); setSelectedScan(latest?.id); setHistoryOpen(true) },
      openScanHistory: () => { setHistoryPage(1); setSelectedScan(undefined); setHistoryOpen(true) },
      inbox: managed ? <DeliveryInbox compact /> : null,
      schedule: <div className="delivery-schedule-summary">
        {managed && paperSchedule.data?.next_run_at && <span>论文 · {deliveryTime(paperSchedule.data.next_run_at, paperSchedule.data.timezone)}</span>}
        {managed && prefs.data?.news_schedule?.next_run_at && <span>资讯 · {deliveryTime(prefs.data.news_schedule.next_run_at, prefs.data.timezone)}</span>}
        {managed && prefs.data?.preferences?.realtime && <span>资讯即时提醒已启用</span>}
        {managed && <Link to="/settings?tab=delivery">推送与资讯源设置</Link>}
        {params.has('recommendation') && <Button type="link" onClick={() => setParams({})}>查看全部推荐</Button>}
      </div>,
      directions: prefs.data?.directions ?? [],
      timezone: prefs.data?.timezone ?? paperSchedule.data?.timezone,
      newsManager: managed ? <SubscriptionNews /> : <PortalNewsPage embedded />,
      goal, setGoal, presets: GOAL_PRESETS,
      runScan: () => { if (!blockedReason && !start.isPending) start.mutate() },
      scanning: start.isPending,
      blockedReason,
      emptyHint: latest?.phases.papers.published === 0 ? (
        latest.phases.papers.candidates
          ? `本轮检查了 ${latest.phases.papers.candidates} 篇候选，暂无新的合格推荐。可调整目标或按关键词检索。`
          : '本轮没有取得候选论文。可扩大检索范围，或稍后重试来源。'
      ) : managed ? '今天暂无新的论文推送，可查看推送历史。' : undefined,
      onOpenHistory: managed ? () => setParams({ tab: 'history' }) : undefined,
      clearRecommendation: () => setParams({}),
    }
    const feedOptions = {
      todayOnly: managed,
      initialFeed: managed && tab === 'papers',
      defaultReadState: 'all' as const,
    }
    const Layout = layout === 'edition' ? EditionFeed : ClarityFeed
    return <div className="radar-feed radar-feed-modern" data-layout={layout} data-tab={tab}>
      {historyDrawer}
      <Layout chrome={chrome} feedOptions={feedOptions} />
    </div>
  }

  return (
    <div className="radar-panel radar-feed">
      <PageTitle title="论文推送" description="按科研画像推荐。查看精读依据、阅读笔记与归档位置。"
        extra={<Space wrap>
          <Button onClick={() => { setHistoryPage(1); setSelectedScan(undefined); setHistoryOpen(true) }}>扫描记录</Button>
          {managed && <DeliveryInbox />}
        </Space>} />
      {historyDrawer}
      {runtime?.background_status === 'starting' && <span role="status">资料已可阅读，后台服务正在启动。</span>}
      {runtime?.background_status === 'degraded' && <Alert type="warning" showIcon title="部分后台服务暂不可用，已保存的资料仍可阅读。" />}
      {managed && <div className="delivery-schedule-summary">
        {paperSchedule.data?.next_run_at && <span>论文 · {deliveryTime(paperSchedule.data.next_run_at, paperSchedule.data.timezone)}</span>}
        {prefs.data?.news_schedule?.next_run_at && <span>资讯 · {deliveryTime(prefs.data.news_schedule.next_run_at, prefs.data.timezone)}</span>}
        {prefs.data?.preferences?.realtime && <span>资讯即时提醒已启用</span>}
        <Link to="/settings?tab=delivery">推送与资讯源设置</Link>
        {params.has('recommendation') && <Button type="link" onClick={() => setParams({})}>查看全部推荐</Button>}
      </div>}
      {tab === 'papers' && <><section className="ink-scan-controls" aria-label="扫描设置">
        <Input aria-label="本次研究目标" placeholder="可选：本次研究目标，留空则沿用当前画像"
          value={goal} maxLength={500} allowClear onChange={event => setGoal(event.target.value)}
          onPressEnter={() => { if (!blockedReason && !start.isPending) start.mutate() }} />
        <Button type="primary" icon={<RadarChartOutlined />} loading={start.isPending}
          disabled={Boolean(blockedReason)} title={blockedReason || undefined} onClick={() => start.mutate()}>立即扫描最新文献</Button>
      </section>
      {!goal.trim() && !inFlight(scan.data?.status) && <div className="ink-goal-presets" aria-label="示例研究目标">
        <span className="ink-step-muted">示例目标</span>
        {GOAL_PRESETS.map(preset => (
          <button key={preset.label} type="button" className="ink-preset-pill" onClick={() => setGoal(preset.goal)}>
            {preset.label}
          </button>
        ))}
      </div>}
      {start.isError && <Alert type="error" showIcon title={start.error.message} />}
      {showGuide && <FirstRunGuide setup={setup} profileReady={!needsProfile} />}
      {scan.isError && <Alert type="error" title="无法读取扫描状态" action={<Button onClick={() => void scan.refetch()}>重试</Button>} />}
      {!historyOpen && scanAction.error && <Alert type="error" title={scanAction.error.message} />}
      {scan.data && <ScanTaskBar key={scan.data.id} scan={scan.data} actions={actionsFor(scan.data)} />}</>}
      <Tabs activeKey={tab} onChange={key => setParams(key === 'papers' ? {} : { tab: key })} items={[
        { key: 'papers', label: '今日推送', children: <PortalPapersPage embedded
          initialFeed={managed && tab === 'papers'}
          defaultReadState="all"
          onOpenHistory={managed ? () => setParams({ tab: 'history' }) : undefined}
          todayOnly={managed} emptyHint={
          scan.data?.phases.papers.published === 0 ? (
            scan.data.phases.papers.candidates
              ? `本轮检查了 ${scan.data.phases.papers.candidates} 篇候选，暂无新的合格推荐。可调整目标或按关键词检索。`
              : '本轮没有取得候选论文。可扩大检索范围，或稍后重试来源。'
          ) : managed ? '今天暂无新的论文推送，可查看推送历史。' : undefined
        } /> },
        ...(managed ? [{ key: 'history', label: '推送历史', children: <PortalPapersPage embedded defaultReadState="all" directions={prefs.data?.directions ?? []} /> }] : []),
        { key: 'news', label: '研究资讯', children: managed ? <SubscriptionNews /> : <PortalNewsPage embedded /> },
      ]} />
    </div>
  )
}
