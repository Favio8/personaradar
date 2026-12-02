import { type ReactNode, useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { CheckOutlined, DownOutlined, RadarChartOutlined, UpOutlined } from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import { Alert, Button, Checkbox, Input, Tabs, Tag } from 'antd'
import { api } from '../api'
import { PageTitle } from '../components/Common'
import { buildRunScanInit, SOURCE_DISPLAY_NAMES } from '../components/paperDecisionDisplay'
import type { RadarScanPlan } from '../types'
import type { PortalProfileBundle } from '../types'
import { isManagedWorkspace } from '../desktopBridge'
import PortalNewsPage from './PortalNewsPage'
import { ModelReadinessBody } from '../components/LocalModelSetup'
import { useModelReadiness } from '../components/modelReadiness'
import PortalPapersPage from './PortalPapersPage'

interface ScanPhase { status: string; progress?: number; retrieval_note?: string; candidates?: number; published?: number; source_failures?: number; error?: string }
interface Scan {
  id: string
  goal?: string
  input_version?: string | null
  plan?: RadarScanPlan | null
  status: string
  scheduled_for?: string | null
  phases: { papers: ScanPhase; news: ScanPhase }
  error?: string | null
}

const active = (state?: string) => ['queued', 'waiting_for_worker', 'running'].includes(state ?? '')
const labels: Record<string, string> = {
  queued: '已排队', waiting_for_worker: '等待 Worker 接手', running: '扫描中',
  completed: '已完成', partial: '部分完成', failed: '失败', expired: '已超时', skipped: '本次未选择',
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

function ScanTaskBar({ scan }: { scan: Scan }) {
  const plan = scan.plan
  const running = active(scan.status)
  const failed = terminalFailure(scan.status)
  const [open, setOpen] = useState<boolean | null>(null)
  const expanded = running || failed || (open ?? scan.phases.papers.published === 0)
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
        {tagGroup('检索短语', plan.queries)}
        {plan.rationale && <details className="ink-scan-rationale">
          <summary>计划理由</summary>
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

  return <section className="ink-scan" role="status" aria-label="扫描任务" data-active={running} data-collapsed={!expanded}>
    <div className="ink-scan-rail" aria-hidden="true">{running && <span className="ink-scan-sweep" />}</div>
    <header className="ink-scan-head">
      <strong>最近一次扫描</strong>
      {scan.scheduled_for && <Tag>定时</Tag>}
      <span className="ink-chip" data-tone={statusTone(scan.status)}>{labels[scan.status] ?? scan.status}</span>
      {!expanded && <span className="ink-scan-summary">{phaseSummary(scan)}</span>}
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

export default function RadarFeedPage() {
  const client = useQueryClient()
  const managed = isManagedWorkspace()
  const [goal, setGoal] = useState('')
  const [includeNews, setIncludeNews] = useState(false)
  const setup = useModelReadiness()
  const profile = useQuery({ queryKey: ['portal-profile-bundle'], enabled: managed,
    queryFn: () => api<PortalProfileBundle>('/api/member/profile') })
  const personal = profile.data?.profile
  const needsProfile = managed && !!personal && !personal.has_confirmed_directions
    && !personal.research_direction.trim() && !personal.keywords.length
  const scan = useQuery({
    queryKey: ['radar-scan'],
    queryFn: () => api<Scan | null>('/api/member/radar/scans/latest'),
    refetchInterval: query => active(query.state.data?.status) ? 2000 : managed ? 30_000 : false,
  })
  const start = useMutation({
    mutationFn: () => api<Scan>('/api/member/radar/run-now', buildRunScanInit(goal, managed ? includeNews : undefined)),
    onSuccess: data => client.setQueryData(['radar-scan'], data),
    onError: () => client.invalidateQueries({ queryKey: ['radar-scan'] }),
  })
  const paperStatus = scan.data?.phases.papers.status
  const newsStatus = scan.data?.phases.news.status
  useEffect(() => {
    if (paperStatus === 'completed' || paperStatus === 'partial') {
      void client.invalidateQueries({ queryKey: ['portal-recommendations'] })
    }
    if (newsStatus === 'completed' || newsStatus === 'partial') {
      void client.invalidateQueries({ queryKey: ['portal-news'] })
    }
  }, [client, scan.data?.id, paperStatus, newsStatus])

  const modelState = setup.readiness.state
  const showGuide = managed && modelState !== 'checking' && (!setup.readiness.canRunModel || needsProfile)
  const blockedReason = active(scan.data?.status) ? '扫描进行中'
    : !setup.readiness.canRunModel ? (modelState === 'checking' ? '正在检测模型' : '模型尚未就绪')
      : needsProfile ? '请先填写科研画像' : ''

  return (
    <div className="radar-panel radar-feed">
      <PageTitle title="论文推送" description="按科研画像推荐。查看精读依据、阅读笔记与归档位置。" />
      <section className="ink-scan-controls" aria-label="扫描设置">
        <Input aria-label="本次研究目标" placeholder="可选：本次研究目标，留空则沿用当前画像"
          value={goal} maxLength={500} allowClear onChange={event => setGoal(event.target.value)}
          onPressEnter={() => { if (!blockedReason && !start.isPending) start.mutate() }} />
        {managed && <Checkbox checked={includeNews} onChange={e => setIncludeNews(e.target.checked)}>同时扫描资讯</Checkbox>}
        <Button type="primary" icon={<RadarChartOutlined />} loading={start.isPending}
          disabled={Boolean(blockedReason)} title={blockedReason || undefined} onClick={() => start.mutate()}>立即扫描最新文献</Button>
      </section>
      {start.isError && <Alert type="error" showIcon title={start.error.message} />}
      {showGuide && <FirstRunGuide setup={setup} profileReady={!needsProfile} />}
      {scan.isError && <Alert type="error" title="无法读取扫描状态" action={<Button onClick={() => void scan.refetch()}>重试</Button>} />}
      {scan.data && <ScanTaskBar key={scan.data.id} scan={scan.data} />}
      <Tabs items={[
        { key: 'papers', label: '论文推荐', children: <PortalPapersPage embedded emptyHint={
          scan.data?.phases.papers.published === 0 ? (
            scan.data.phases.papers.candidates
              ? `本轮检查了 ${scan.data.phases.papers.candidates} 篇候选，暂无新的合格推荐。可调整目标或按关键词检索。`
              : '本轮没有取得候选论文。可扩大检索范围，或稍后重试来源。'
          ) : undefined
        } /> },
        { key: 'news', label: '研究资讯', children: <PortalNewsPage embedded /> },
      ]} />
    </div>
  )
}
