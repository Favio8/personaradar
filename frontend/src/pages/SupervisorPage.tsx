import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  App,
  Button,
  Card,
  Col,
  Descriptions,
  Drawer,
  Empty,
  Row,
  Select,
  Space,
  Statistic,
  Table,
  Tag,
  Typography,
} from 'antd'
import { RadarChartOutlined } from '@ant-design/icons'
import ReactEChartsCore from 'echarts-for-react/lib/core'
import * as echarts from 'echarts/core'
import { HeatmapChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, VisualMapComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { api, queryString } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import { safeHttpUrl } from '../components/safeUrl'
import type {
  Chat,
  CoverageMatrix,
  DirectionGap,
  PageResult,
  SeminarPick,
  SupervisorOverview,
  WeeklyCommentGroup,
  WeeklyReportData,
  WeeklyReportListItem,
} from '../types'

echarts.use([HeatmapChart, GridComponent, TooltipComponent, VisualMapComponent, CanvasRenderer])

const ALL_VALUE = '__all__'

export default function SupervisorPage() {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const [userSelectedChatId, setUserSelectedChatId] = useState<string>()
  const [selectedReport, setSelectedReport] = useState<WeeklyReportListItem | null>(null)

  const chats = useQuery({
    queryKey: ['chats', 'supervisor'],
    queryFn: () => api<PageResult<Chat>>(`/api/admin/chats${queryString({ page: 1, page_size: 100 })}`),
  })

  // 默认选中「全部方向群」；用户可改单群
  const selection = userSelectedChatId ?? ALL_VALUE
  const scope = selection === ALL_VALUE ? 'all' : 'chat'
  const chatId = selection === ALL_VALUE ? undefined : selection
  const enabled =
    scope === 'all'
      ? (chats.data?.items?.some((c) => c.enabled) ?? false)
      : Boolean(chatId)

  const scopeQuery = scope === 'all' ? { scope: 'all' } : { scope: 'chat', chat_id: chatId }

  const overview = useQuery({
    queryKey: ['supervisor-overview', scope, chatId],
    enabled,
    queryFn: () =>
      api<SupervisorOverview>(`/api/admin/supervisor/overview${queryString(scopeQuery)}`),
  })
  const coverage = useQuery({
    queryKey: ['supervisor-coverage', scope, chatId],
    enabled,
    queryFn: () =>
      api<CoverageMatrix>(`/api/admin/supervisor/coverage-matrix${queryString(scopeQuery)}`),
  })
  const cross = useQuery({
    queryKey: ['supervisor-cross', scope, chatId],
    enabled,
    queryFn: () =>
      api<SeminarPick[]>(`/api/admin/supervisor/cross-topics${queryString(scopeQuery)}`),
  })
  const gaps = useQuery({
    queryKey: ['supervisor-gaps', scope, chatId],
    enabled,
    queryFn: () =>
      api<DirectionGap[]>(`/api/admin/supervisor/direction-gaps${queryString(scopeQuery)}`),
  })
  const seminar = useQuery({
    queryKey: ['supervisor-seminar', scope, chatId],
    enabled,
    queryFn: () =>
      api<SeminarPick[]>(`/api/admin/supervisor/seminar-picks${queryString(scopeQuery)}`),
  })
  const reports = useQuery({
    queryKey: ['supervisor-reports', scope, chatId],
    enabled,
    queryFn: () =>
      api<{ items: WeeklyReportListItem[]; total: number }>(
        `/api/admin/supervisor/reports${queryString({ ...scopeQuery, limit: 12 })}`,
      ),
  })

  const generate = useMutation({
    mutationFn: () =>
      api(`/api/admin/supervisor/generate-report${queryString(scopeQuery)}`, {
        method: 'POST',
      }),
    onSuccess: () => {
      message.success(scope === 'all' ? '已为各方向群生成周报' : '导师周报已生成并保存')
      queryClient.invalidateQueries({ queryKey: ['supervisor-reports'] })
    },
    onError: (error: Error) => message.error(error.message),
  })

  const refreshAll = () => {
    overview.refetch()
    coverage.refetch()
    cross.refetch()
    gaps.refetch()
    seminar.refetch()
    reports.refetch()
  }

  const heatmapOption = useMemo(() => {
    const members = coverage.data?.members ?? []
    const topics = coverage.data?.topics ?? []
    const matrix = coverage.data?.matrix ?? []
    const data: [number, number, number][] = []
    matrix.forEach((row, y) => {
      row.forEach((value, x) => {
        data.push([x, y, value])
      })
    })
    return {
      tooltip: {
        position: 'top',
        formatter: (params: { data?: [number, number, number] }) => {
          const item = params.data
          if (!item) return ''
          const [x, y, v] = item
          return `${members[y] || ''} · ${topics[x] || ''}<br/>均分 ${v}`
        },
      },
      grid: { top: 24, right: 80, bottom: 80, left: 100 },
      xAxis: {
        type: 'category',
        data: topics,
        splitArea: { show: true },
        axisLabel: { rotate: 40, interval: 0, fontSize: 11 },
      },
      yAxis: {
        type: 'category',
        data: members,
        splitArea: { show: true },
        axisLabel: { fontSize: 12 },
      },
      visualMap: {
        min: 0,
        max: 100,
        calculable: true,
        orient: 'vertical',
        right: 0,
        top: 'middle',
        inRange: { color: ['#f0f5ff', '#597ef7', '#1d39c4'] },
      },
      series: [
        {
          type: 'heatmap',
          data,
          label: { show: members.length * topics.length <= 120, fontSize: 10 },
          emphasis: { itemStyle: { shadowBlur: 8, shadowColor: 'rgba(0,0,0,.2)' } },
        },
      ],
    }
  }, [coverage.data])

  const loading =
    overview.isFetching ||
    coverage.isFetching ||
    cross.isFetching ||
    gaps.isFetching ||
    seminar.isFetching ||
    reports.isFetching

  return (
    <>
      <PageTitle
        title="导师看板"
        description="按方向群或全实例查看覆盖、交叉主题、空白预警与组会选题"
        extra={
          <Space>
            <Select
              showSearch
              placeholder="选择方向群"
              style={{ minWidth: 280 }}
              value={selection}
              onChange={setUserSelectedChatId}
              options={[
                { value: ALL_VALUE, label: '全部方向群' },
                ...(chats.data?.items || []).map((chat) => ({
                  value: chat.chat_id,
                  label: `${chat.chat_name || chat.chat_id}${chat.enabled ? '' : '（停用）'}`,
                })),
              ]}
              optionFilterProp="label"
            />
            <Button
              type="primary"
              onClick={() => generate.mutate()}
              loading={generate.isPending}
              disabled={!enabled}
            >
              生成周报
            </Button>
            <RefreshButton onClick={refreshAll} loading={loading} />
          </Space>
        }
      />

      {!enabled ? (
        <Empty description="暂无启用中的方向群，请先在「飞书群」中接入并启用" />
      ) : (
        <>
          <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
            <Col xs={12} md={6}>
              <Card>
                <Statistic
                  title="近 7 天新论文"
                  value={overview.data?.new_papers ?? 0}
                  prefix={<RadarChartOutlined />}
                />
              </Card>
            </Col>
            <Col xs={12} md={6}>
              <Card>
                <Statistic
                  title={scope === 'all' ? '已推推荐（全群）' : '本群已推推荐'}
                  value={overview.data?.recommended ?? 0}
                />
              </Card>
            </Col>
            <Col xs={12} md={6}>
              <Card>
                <Statistic
                  title={scope === 'all' ? '反馈互动（全群）' : '本群反馈互动'}
                  value={overview.data?.interactions ?? 0}
                />
              </Card>
            </Col>
            <Col xs={12} md={6}>
              <Card>
                <Statistic title="互动率 %" value={overview.data?.interaction_rate ?? 0} precision={1} />
              </Card>
            </Col>
          </Row>
          {scope === 'all' && (
            <Typography.Paragraph type="secondary">
              当前视图汇总 {overview.data?.chat_count ?? 0} 个启用方向群；热力图成员名带「群名 · 成员」前缀。
            </Typography.Paragraph>
          )}

          <section className="panel" style={{ marginBottom: 16 }}>
            <div className="panel-heading">
              <div>
                <b>方向覆盖热力</b>
                <span>近 30 天匹配关键词 × 成员（均分）</span>
              </div>
            </div>
            {(coverage.data?.members?.length ?? 0) === 0 ? (
              <Empty description="暂无覆盖数据，先跑一轮推荐匹配" />
            ) : (
              <ReactEChartsCore echarts={echarts} option={heatmapOption} style={{ height: Math.max(280, (coverage.data?.members.length || 1) * 36 + 100) }} />
            )}
          </section>

          <Row gutter={[16, 16]}>
            <Col xs={24} xl={12}>
              <section className="panel">
                <div className="panel-heading">
                  <div>
                    <b>交叉主题</b>
                    <span>近 7 天 ≥2 名成员高分相关</span>
                  </div>
                </div>
                <Table<SeminarPick>
                  rowKey="paper_id"
                  size="small"
                  pagination={false}
                  loading={cross.isPending}
                  dataSource={cross.data || []}
                  locale={{ emptyText: '暂无交叉论文' }}
                  columns={[
                    {
                      title: '论文',
                      dataIndex: 'title',
                      ellipsis: true,
                      render: (value, row) => {
                        const safeUrl = safeHttpUrl(row.url)
                        return safeUrl ? (
                          <Typography.Link href={safeUrl} target="_blank" rel="noopener noreferrer">
                            {value}
                          </Typography.Link>
                        ) : (
                          value
                        )
                      },
                    },
                    { title: '人数', dataIndex: 'member_count', width: 70 },
                    {
                      title: '成员',
                      dataIndex: 'members',
                      width: 200,
                      render: (values: string[]) => values.map((name) => <Tag key={name}>{name}</Tag>),
                    },
                  ]}
                />
              </section>
            </Col>
            <Col xs={24} xl={12}>
              <section className="panel">
                <div className="panel-heading">
                  <div>
                    <b>方向空白</b>
                    <span>本地热门分类但群内未覆盖</span>
                  </div>
                </div>
                <Table<DirectionGap>
                  rowKey="direction"
                  size="small"
                  pagination={false}
                  loading={gaps.isPending}
                  dataSource={gaps.data || []}
                  locale={{ emptyText: '暂无明显空白' }}
                  columns={[
                    { title: '方向/分类', dataIndex: 'direction' },
                    { title: '7 日论文数', dataIndex: 'paper_count_7d', width: 110 },
                    {
                      title: '严重度',
                      dataIndex: 'severity',
                      width: 100,
                      render: (value: string) => (
                        <Tag color={value === 'high' ? 'red' : 'orange'}>{value === 'high' ? '高' : '中'}</Tag>
                      ),
                    },
                  ]}
                />
              </section>
            </Col>
          </Row>

          <section className="panel" style={{ marginTop: 16 }}>
            <div className="panel-heading">
              <div>
                <b>组会选题建议</b>
                <span>来自交叉主题 Top 5</span>
              </div>
            </div>
            <Table<SeminarPick>
              rowKey="paper_id"
              size="middle"
              pagination={false}
              loading={seminar.isPending}
              dataSource={seminar.data || []}
              locale={{ emptyText: '暂无组会选题' }}
              columns={[
                {
                  title: '论文',
                  dataIndex: 'title',
                  render: (value, row) => {
                    const safeUrl = safeHttpUrl(row.url)
                    return safeUrl ? (
                      <Typography.Link href={safeUrl} target="_blank" rel="noopener noreferrer">
                        {value}
                      </Typography.Link>
                    ) : (
                      value
                    )
                  },
                },
                { title: '相关成员数', dataIndex: 'member_count', width: 120 },
                {
                  title: '成员',
                  dataIndex: 'members',
                  render: (values: string[]) => values.join('、'),
                },
              ]}
            />
          </section>

          <section className="panel" style={{ marginTop: 16 }}>
            <div className="panel-heading">
              <div>
                <b>历史周报</b>
                <span>
                  {scope === 'all' ? '各方向群周报存档（合并最近）' : '本群周报存档（最近 12 期）'}
                </span>
              </div>
            </div>
            <Table<WeeklyReportListItem>
              rowKey="id"
              size="small"
              pagination={false}
              loading={reports.isPending}
              dataSource={reports.data?.items || []}
              locale={{ emptyText: '暂无历史周报，点击右上角「生成周报」创建' }}
              columns={[
                ...(scope === 'all'
                  ? [
                      {
                        title: '方向群',
                        key: 'chat',
                        width: 160,
                        render: (_: unknown, row: WeeklyReportListItem) =>
                          row.chat_name || row.chat_id,
                      },
                    ]
                  : []),
                {
                  title: '周区间',
                  dataIndex: 'week_start',
                  render: (_v, row) => `${row.week_start} ~ ${row.week_end}`,
                },
                {
                  title: '生成时间',
                  dataIndex: 'created_at',
                  render: (v: string | null) => (v ? v.slice(0, 19).replace('T', ' ') : '-'),
                },
                {
                  title: '推送状态',
                  dataIndex: 'pushed_at',
                  width: 110,
                  render: (v: string | null) =>
                    v ? <Tag color="success">已推送</Tag> : <Tag color="default">未推送</Tag>,
                },
                {
                  title: '操作',
                  width: 100,
                  render: (_v, row) => (
                    <Button size="small" onClick={() => setSelectedReport(row)}>
                      查看详情
                    </Button>
                  ),
                },
              ]}
            />
          </section>
        </>
      )}

      <Drawer
        title={
          selectedReport
            ? `周报详情 ${selectedReport.week_start} ~ ${selectedReport.week_end}`
            : '周报详情'
        }
        open={Boolean(selectedReport)}
        onClose={() => setSelectedReport(null)}
        width={720}
      >
        {selectedReport && <ReportDetail data={selectedReport.report_data} />}
      </Drawer>
    </>
  )
}

function ReportDetail({ data }: { data: WeeklyReportData }) {
  const summary = data.summary
  const gaps = data.gaps ?? []
  const cross = data.cross_topics ?? []
  const seminar = data.seminar_picks ?? []
  const comments = data.comments ?? []
  return (
    <>
      <Descriptions title="上周概览" size="small" column={2} bordered>
        <Descriptions.Item label="新增论文">{summary.new_papers}</Descriptions.Item>
        <Descriptions.Item label="已推荐">{summary.recommended}</Descriptions.Item>
        <Descriptions.Item label="互动次数">{summary.interactions}</Descriptions.Item>
        <Descriptions.Item label="互动率">{summary.interaction_rate}%</Descriptions.Item>
        <Descriptions.Item label="成员点评">{summary.comment_count ?? comments.reduce((total, group) => total + group.comments.length, 0)}</Descriptions.Item>
      </Descriptions>

      <Typography.Title level={5} style={{ marginTop: 24 }}>
        方向盲区
      </Typography.Title>
      {gaps.length === 0 ? (
        <Empty description="暂无明显空白" />
      ) : (
        <Table<DirectionGap>
          rowKey="direction"
          size="small"
          pagination={false}
          dataSource={gaps}
          columns={[
            { title: '方向/分类', dataIndex: 'direction' },
            { title: '7 日论文数', dataIndex: 'paper_count_7d', width: 110 },
            {
              title: '严重度',
              dataIndex: 'severity',
              width: 90,
              render: (value: string) => (
                <Tag color={value === 'high' ? 'red' : 'orange'}>
                  {value === 'high' ? '高' : '中'}
                </Tag>
              ),
            },
          ]}
        />
      )}

      <Typography.Title level={5} style={{ marginTop: 24 }}>
        跨成员热点
      </Typography.Title>
      {cross.length === 0 ? (
        <Empty description="暂无交叉论文" />
      ) : (
        <Table<SeminarPick>
          rowKey="paper_id"
          size="small"
          pagination={false}
          dataSource={cross}
          columns={[
            {
              title: '论文',
              dataIndex: 'title',
              ellipsis: true,
              render: (value, row) => {
                const safeUrl = safeHttpUrl(row.url)
                return safeUrl ? (
                  <Typography.Link href={safeUrl} target="_blank" rel="noopener noreferrer">
                    {value}
                  </Typography.Link>
                ) : (
                  value
                )
              },
            },
            { title: '人数', dataIndex: 'member_count', width: 70 },
            {
              title: '成员',
              dataIndex: 'members',
              render: (values: string[]) => values.join('、'),
            },
          ]}
        />
      )}

      <Typography.Title level={5} style={{ marginTop: 24 }}>
        研讨推荐
      </Typography.Title>
      {seminar.length === 0 ? (
        <Empty description="暂无组会选题" />
      ) : (
        <Table<SeminarPick>
          rowKey="paper_id"
          size="small"
          pagination={false}
          dataSource={seminar}
          columns={[
            {
              title: '论文',
              dataIndex: 'title',
              ellipsis: true,
              render: (value, row) => {
                const safeUrl = safeHttpUrl(row.url)
                return safeUrl ? (
                  <Typography.Link href={safeUrl} target="_blank" rel="noopener noreferrer">
                    {value}
                  </Typography.Link>
                ) : (
                  value
                )
              },
            },
            { title: '人数', dataIndex: 'member_count', width: 70 },
            {
              title: '成员',
              dataIndex: 'members',
              render: (values: string[]) => values.join('、'),
            },
          ]}
        />
      )}

      <Typography.Title level={5} style={{ marginTop: 24 }}>
        成员点评
      </Typography.Title>
      {comments.length === 0 ? (
        <Empty description="上周暂无成员点评" />
      ) : (
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          {comments.map((group: WeeklyCommentGroup) => {
            const groupUrl = safeHttpUrl(group.url)
            return (
            <Card key={group.paper_id} size="small" title={
              groupUrl ? (
                <Typography.Link href={groupUrl} target="_blank" rel="noopener noreferrer">
                  {group.title}
                </Typography.Link>
              ) : (
                group.title
              )
            }>
              <Space direction="vertical" style={{ width: '100%' }} size={4}>
                {group.comments.map((comment, index) => (
                  <div key={index}>
                    <Typography.Text strong>{comment.member_name}</Typography.Text>
                    <Typography.Text>：{comment.content}</Typography.Text>
                  </div>
                ))}
              </Space>
            </Card>
            )
          })}
        </Space>
      )}
    </>
  )
}
