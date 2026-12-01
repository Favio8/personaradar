import { useQuery } from '@tanstack/react-query'
import { Button, Col, Progress, Row, Skeleton, Space, Table, Typography } from 'antd'
import {
  BookOutlined,
  ClusterOutlined,
  ExperimentOutlined,
  SendOutlined,
  TeamOutlined,
} from '@ant-design/icons'
import ReactEChartsCore from 'echarts-for-react/lib/core'
import * as echarts from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import dayjs from 'dayjs'
import { useNavigate } from 'react-router-dom'
import { api } from '../api'
import { PageTitle, RefreshButton, StatusTag } from '../components/Common'
import type { ChatFleetSummary, DashboardData, DigestMetricPoint, Job } from '../types'

echarts.use([LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

const metrics = [
  ['chats', '飞书群', ClusterOutlined, '/chats'],
  ['members', '成员画像', TeamOutlined, '/members'],
  ['papers', '论文收录', BookOutlined, '/papers'],
  ['matches', '有效匹配', ExperimentOutlined, '/matches'],
] as const

export default function DashboardPage() {
  const navigate = useNavigate()
  const query = useQuery({ queryKey: ['dashboard'], queryFn: () => api<DashboardData>('/api/admin/dashboard') })
  const metricsQuery = useQuery({
    queryKey: ['digest-metrics'],
    queryFn: () => api<{ series: DigestMetricPoint[] }>('/api/admin/metrics?days=30'),
    staleTime: 60000,
  })
  const fleetQuery = useQuery({
    queryKey: ['fleet-summary'],
    queryFn: () =>
      api<{ items: ChatFleetSummary[]; total: number }>('/api/admin/supervisor/fleet-summary'),
    staleTime: 30000,
  })
  const data = query.data
  const metricPoints = metricsQuery.data?.series ?? []
  const fleet = fleetQuery.data?.items ?? []
  const totalPush = Object.values(data?.push_statuses ?? {}).reduce((sum, value) => sum + value, 0)
  const successfulPush = data?.push_statuses.success ?? 0
  const successRate = totalPush ? Math.round((successfulPush / totalPush) * 100) : 0

  const chartOption = {
    animationDuration: 700,
    grid: { top: 18, right: 12, bottom: 24, left: 34 },
    tooltip: { trigger: 'axis' },
    xAxis: { type: 'category', data: data?.job_trend.map((item) => dayjs(item.date).format('MM/DD')) ?? [], axisLine: { lineStyle: { color: '#cad2cc' } }, axisTick: { show: false } },
    yAxis: { type: 'value', minInterval: 1, splitLine: { lineStyle: { color: '#e8ece8', type: 'dashed' } } },
    series: [{ type: 'line', smooth: true, symbolSize: 7, data: data?.job_trend.map((item) => item.count) ?? [], lineStyle: { width: 3, color: '#0f766e' }, itemStyle: { color: '#0f766e', borderColor: '#fff', borderWidth: 2 }, areaStyle: { color: 'rgba(15,118,110,.08)' } }],
  }

  const metricsChartOption = metricPoints.length > 0
    ? {
        animationDuration: 700,
        grid: { top: 36, right: 12, bottom: 24, left: 44 },
        tooltip: { trigger: 'axis' },
        legend: { bottom: 0, left: 'center', icon: 'circle', itemWidth: 8, itemHeight: 8 },
        xAxis: { type: 'category', data: metricPoints.map((m) => dayjs(m.digest_date).format('MM/DD')).reverse(), axisLine: { lineStyle: { color: '#cad2cc' } }, axisTick: { show: false } },
        yAxis: { type: 'value', min: 0, max: 100, splitLine: { lineStyle: { color: '#e8ece8', type: 'dashed' } }, axisLabel: { formatter: '{value}%' } },
        series: [
          { name: '成员覆盖率', type: 'line', smooth: true, symbolSize: 6, data: metricPoints.map((m) => m.coverage_rate).reverse(), lineStyle: { width: 2, color: '#0f766e' }, itemStyle: { color: '#0f766e' } },
          { name: '探索互动率', type: 'line', smooth: true, symbolSize: 6, data: metricPoints.map((m) => m.explore_interaction_rate).reverse(), lineStyle: { width: 2, color: '#3b82f6' }, itemStyle: { color: '#3b82f6' } },
          { name: 'LLM 失败率', type: 'line', smooth: true, symbolSize: 6, data: metricPoints.map((m) => m.llm_failure_rate).reverse(), lineStyle: { width: 2, color: '#ef4444' }, itemStyle: { color: '#ef4444' } },
        ],
      }
    : null

  if (query.isPending) return <Skeleton active paragraph={{ rows: 10 }} />

  return (
    <>
      <PageTitle
        title="运行总览"
        description="观察科研推荐链路、数据规模和最近活动"
        extra={<RefreshButton onClick={() => query.refetch()} loading={query.isFetching} />}
      />
      <Row gutter={[16, 16]}>
        {metrics.map(([key, label, Icon, path]) => (
          <Col xs={24} sm={12} xl={6} key={key}>
            <button className="metric-tile" onClick={() => navigate(path)}>
              <span className="metric-icon"><Icon /></span>
              <span className="metric-copy"><b>{data?.counts[key] ?? 0}</b><small>{label}</small></span>
              <span className="metric-index">0{metrics.findIndex((item) => item[0] === key) + 1}</span>
            </button>
          </Col>
        ))}
      </Row>

      <div className="dashboard-grid">
        <section className="panel trend-panel">
          <div className="panel-heading"><div><b>任务脉冲</b><span>近 7 天执行量</span></div><ExperimentOutlined /></div>
          <ReactEChartsCore echarts={echarts} option={chartOption} style={{ height: 260 }} />
        </section>
        <section className="panel push-panel">
          <div className="panel-heading"><div><b>推送质量</b><span>累计投递成功率</span></div><SendOutlined /></div>
          <div className="push-gauge">
            <Progress type="dashboard" percent={successRate} strokeColor="#0f766e" trailColor="#e5e9e5" size={164} />
            <div className="push-breakdown">
              <span><i className="dot success" />成功 <b>{successfulPush}</b></span>
              <span><i className="dot danger" />失败 <b>{data?.push_statuses.failed ?? 0}</b></span>
              <span><i className="dot warning" />待处理 <b>{data?.push_statuses.pending ?? 0}</b></span>
            </div>
          </div>
        </section>
      </div>

      <section className="coverage-band">
        <div>
          <span>今日成员覆盖</span>
          <b>{data?.member_coverage.covered ?? 0}/{data?.member_coverage.eligible ?? 0}</b>
        </div>
        <Progress
          percent={data?.member_coverage.rate ?? 0}
          strokeColor="#0f766e"
          trailColor="#dfe5e0"
        />
        <Space size={24} wrap>
          <span>暂无匹配 <b>{data?.member_coverage.no_match ?? 0}</b></span>
          <span>失败 <b>{data?.member_coverage.failed ?? 0}</b></span>
          <Button type="link" onClick={() => navigate('/recommendations')}>查看成员推荐</Button>
        </Space>
      </section>

      {metricsChartOption && (
        <section className="panel" style={{ marginTop: 16 }}>
          <div className="panel-heading"><div><b>效果趋势</b><span>近 30 日成员覆盖率 / 探索互动率 / LLM 失败率</span></div></div>
          <ReactEChartsCore echarts={echarts} option={metricsChartOption} style={{ height: 280 }} />
        </section>
      )}

      <section className="panel" style={{ marginTop: 16 }}>
        <div className="panel-heading">
          <div>
            <b>方向群健康</b>
            <span>各方向群最近 digest 与覆盖率</span>
          </div>
          <Button type="link" onClick={() => navigate('/supervisor')}>
            导师看板
          </Button>
        </div>
        <Table<ChatFleetSummary>
          rowKey="chat_id"
          size="middle"
          loading={fleetQuery.isPending}
          pagination={false}
          scroll={{ x: 900 }}
          dataSource={fleet}
          locale={{ emptyText: '暂无启用中的方向群' }}
          columns={[
            {
              title: '方向群',
              key: 'name',
              render: (_, row) => (
                <div className="primary-cell">
                  <b>{row.chat_name || '未命名'}</b>
                  <span>{row.chat_id}</span>
                </div>
              ),
            },
            {
              title: '模板',
              dataIndex: 'template_id',
              width: 140,
              render: (v) => v || '—',
            },
            { title: '成员', dataIndex: 'member_count', width: 80 },
            {
              title: '推送时刻',
              dataIndex: 'push_time',
              width: 100,
              render: (v: string) => (v ? v.slice(0, 5) : '—'),
            },
            {
              title: '最近 digest',
              dataIndex: 'last_digest_date',
              width: 120,
              render: (v) => v || '—',
            },
            {
              title: '覆盖率',
              key: 'coverage',
              width: 160,
              render: (_, row) =>
                row.last_coverage_rate == null ? (
                  '—'
                ) : (
                  <span>
                    {row.last_covered_members}/{row.last_eligible_members}（{row.last_coverage_rate}%）
                  </span>
                ),
            },
          ]}
        />
      </section>

      <section className="panel recent-panel">
        <div className="panel-heading">
          <div><b>最近任务</b><span>今日新增 {data?.today.jobs ?? 0} 项</span></div>
          <Button type="link" onClick={() => navigate('/jobs')}>查看全部</Button>
        </div>
        <Table<Job>
          rowKey="id"
          size="middle"
          pagination={false}
          scroll={{ x: 900 }}
          dataSource={data?.recent_jobs ?? []}
          columns={[
            { title: '任务类型', dataIndex: 'kind', render: (value) => <Typography.Text code>{value}</Typography.Text> },
            { title: '群组', dataIndex: 'chat_id', ellipsis: true, render: (value) => value || '全部群组' },
            { title: '状态', dataIndex: 'status', width: 110, render: (value) => <StatusTag status={value} /> },
            { title: '进度', dataIndex: 'progress', width: 150, render: (value) => <Progress percent={value} size="small" /> },
            { title: '创建时间', dataIndex: 'created_at', width: 180, render: (value) => dayjs(value).format('MM-DD HH:mm:ss') },
          ]}
        />
      </section>
      <div className="activity-strip">
        <Space size={24} wrap>
          <span><b>{data?.today.commands ?? 0}</b> 条新命令</span>
          <span><b>{data?.today.pushes ?? 0}</b> 次新推送</span>
          <span><b>{data?.job_statuses.failed ?? 0}</b> 个失败任务</span>
        </Space>
      </div>
    </>
  )
}
