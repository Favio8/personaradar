import { useQuery } from '@tanstack/react-query'
import { Alert, Card, List, Space, Tag, Typography } from 'antd'
import { Link, useParams } from 'react-router-dom'
import { api } from '../api'
import HotTrendChart from '../components/HotTrendChart'
import { safeHttpUrl } from '../components/safeUrl'

interface Report { news_item_id: number; title: string; url: string; original_url?: string | null; source_name: string; source_at: string; provider?: string }
interface HotEventDetail {
  event_id: string; title: string; summary: string; currently_ranked: boolean
  first_report_at: string; latest_at: string; heat_index: string
  coverage: { note: string; feeds: number; lagging: number }
  facts: Array<{ fact_id: string; summary: string; reports: Report[] }>
  hourly_points: Array<{ hour_at: string; heat_index: number | null; complete: boolean }>
  contributions: Array<{ publisher_key: string; source_at: string; contribution: string }>
}
const time = (value: string) => new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' })

export default function HotEventPage({ member = false }: { member?: boolean }) {
  const { eventId = '' } = useParams()
  const query = useQuery({
    queryKey: ['hot-event', member, eventId],
    queryFn: () => api<HotEventDetail>('/api/' + (member ? 'member' : 'admin') + '/hot/events/' + encodeURIComponent(eventId)),
    enabled: Boolean(eventId), retry: false,
  })
  if (query.isError) return <Alert type="error" showIcon message={query.error.message} />
  const data = query.data
  if (!data) return <Typography.Paragraph>正在读取可见报道。</Typography.Paragraph>
  const points = data.hourly_points.map(point => point.complete ? point.heat_index : null)
  return <>
    <Typography.Title level={3}>{data.title}</Typography.Title>
    {!data.currently_ranked && <Tag>当前未入榜</Tag>}
    <Typography.Paragraph>{data.summary}</Typography.Paragraph>
    <Typography.Paragraph type="secondary">{data.coverage.note} · {data.coverage.feeds} 个源，{data.coverage.lagging} 个采集落后</Typography.Paragraph>
    <Typography.Paragraph>首报 {time(data.first_report_at)} · 最新进展 {time(data.latest_at)} · 当前热度 {data.heat_index}</Typography.Paragraph>
    <Link to={(member ? '/portal/topics' : '/topics') + '?from_hot_event=' + encodeURIComponent(data.event_id) + '&title=' + encodeURIComponent(data.title)}>围绕此事件调研</Link>
    <Card title="最近 24 小时热度" style={{ marginTop: 16 }}><HotTrendChart points={points} times={data.hourly_points.map(p => p.hour_at)} />
      <Typography.Text type="secondary">每小时一个点；历史覆盖不足的时段显示断点。北京时间，48 小时窗口、24 小时半衰期。</Typography.Text>
    </Card>
    <Typography.Title level={4}>可见事实与新进展</Typography.Title>
    {(data.facts ?? []).map(fact => <Card key={fact.fact_id} style={{ marginBottom: 12 }}>
      <Typography.Paragraph>{fact.summary}</Typography.Paragraph>
      <List dataSource={fact.reports} renderItem={report => {
        const reportUrl = safeHttpUrl(report.url)
        const origUrl = safeHttpUrl(report.original_url)
        return <List.Item>
          <Space orientation="vertical">
            <Typography.Text strong>{report.title}</Typography.Text>
            <span>{report.source_name} · {time(report.source_at)}</span>
            {(reportUrl || origUrl) && <span>
              {reportUrl && <a href={reportUrl} target="_blank" rel="noopener noreferrer">{report.provider === 'aihot' ? 'AIHOT 阅读页' : '阅读报道'}</a>}
              {reportUrl && origUrl && ' · '}
              {origUrl && <a href={origUrl} target="_blank" rel="noopener noreferrer">原文</a>}
            </span>}
          </Space>
        </List.Item>
      }} />
    </Card>)}
    <Card title="逐来源热度贡献">
      {data.contributions.map(row => <p key={row.publisher_key}>{row.publisher_key} · 最近报道 {time(row.source_at)} · 指数贡献 {row.contribution}</p>)}
      <Typography.Text type="secondary">同机构只取最近一次有效报道；不同出版来源不等于事实已独立验证。未知出版来源不参与计分。</Typography.Text>
    </Card>
  </>
}
