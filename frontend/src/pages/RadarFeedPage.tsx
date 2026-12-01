import { useEffect } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { RadarChartOutlined } from '@ant-design/icons'
import { Alert, Button, Card, Space, Tabs, Tag, Typography } from 'antd'
import { api } from '../api'
import { PageTitle } from '../components/Common'
import PortalNewsPage from './PortalNewsPage'
import PortalPapersPage from './PortalPapersPage'

interface ScanPhase { status: string; published?: number; source_failures?: number; error?: string }
interface Scan {
  id: string
  status: string
  phases: { papers: ScanPhase; news: ScanPhase }
  error?: string | null
}

const active = (state?: string) => ['queued', 'waiting_for_worker', 'running'].includes(state ?? '')
const labels: Record<string, string> = {
  queued: '已排队', waiting_for_worker: '等待 Worker 接手', running: '扫描中',
  completed: '已完成', partial: '部分完成', failed: '失败', expired: '已超时',
}

export default function RadarFeedPage() {
  const client = useQueryClient()
  const scan = useQuery({
    queryKey: ['radar-scan'],
    queryFn: () => api<Scan | null>('/api/member/radar/scans/latest'),
    refetchInterval: query => active(query.state.data?.status) ? 2000 : false,
  })
  const start = useMutation({
    mutationFn: () => api<Scan>('/api/member/radar/run-now', { method: 'POST' }),
    onSuccess: data => client.setQueryData(['radar-scan'], data),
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

  return (
    <div className="radar-panel">
      <PageTitle
        title="每日情报流"
        description="按你的科研画像筛选论文和资讯，直接阅读摘要与推荐理由。"
        extra={<Button type="primary" size="large" icon={<RadarChartOutlined />} loading={start.isPending}
          disabled={active(scan.data?.status)} onClick={() => start.mutate()}>立即扫描最新文献</Button>}
      />
      {start.isError && <Alert type="error" showIcon title={start.error.message} />}
      {scan.isError && <Alert type="error" title="无法读取扫描状态" action={<Button onClick={() => void scan.refetch()}>重试</Button>} />}
      {scan.data && <Card size="small" role="status">
        <Space wrap>
          <Typography.Text strong>最近一次扫描</Typography.Text>
          <Tag color={active(scan.data.status) ? 'processing' : scan.data.status === 'completed' ? 'success' : 'warning'}>
            {labels[scan.data.status] ?? scan.data.status}
          </Tag>
          {(['papers', 'news'] as const).map(key => {
            const phase = scan.data!.phases[key]
            return <Typography.Text key={key}>{key === 'papers' ? '论文' : '资讯'} {labels[phase.status] ?? phase.status}
              {phase.published !== undefined && ` · 新增 ${phase.published} 条`}
              {Boolean(phase.source_failures) && ` · ${phase.source_failures} 个来源未更新`}
            </Typography.Text>
          })}
        </Space>
        {scan.data.status === 'waiting_for_worker' && <div>任务已经入队，正在等待可用的任务 Worker。</div>}
        {scan.data.error && <div>{scan.data.error}</div>}
        {scan.data.phases.papers.error && <div>{scan.data.phases.papers.error}</div>}
        {scan.data.phases.news.error && <div>{scan.data.phases.news.error}</div>}
      </Card>}
      <Tabs items={[
        { key: 'papers', label: '论文推荐', children: <PortalPapersPage embedded /> },
        { key: 'news', label: '研究资讯', children: <PortalNewsPage embedded /> },
      ]} />
    </div>
  )
}
