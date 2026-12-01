import { useQuery } from '@tanstack/react-query'
import { Alert, Col, Row, Skeleton, Typography } from 'antd'
import { ApiOutlined, DatabaseOutlined, RadarChartOutlined, ThunderboltOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { api } from '../api'
import { PageTitle, RefreshButton, StatusTag } from '../components/Common'
import type { SystemStatus } from '../types'

const icons: Record<string, React.ReactNode> = { api: <ApiOutlined />, postgres: <DatabaseOutlined />, redis: <DatabaseOutlined />, celery: <ThunderboltOutlined />, feishu: <RadarChartOutlined /> }
const budgetReasons: Record<string, string> = {
  missing_key: '未配置搜索密钥', budget_zero: '搜索调用已关闭', daily_budget: '今日调用达到保护上限',
  provider_limit: '来源账户额度或服务受限', usage_exceeded_reservation: '实际消耗超过预占额度，已暂停新增调用',
}

interface PaidBudget {
  provider?: string
  unit?: string
  date: string
  timezone: string
  limit: number
  unlimited?: boolean
  reserved: number
  settled: number
  unknown: number
  remaining: number | null
  blocked_reason: string | null
}

export default function SystemPage() {
  const query = useQuery({ queryKey: ['system-status'], queryFn: () => api<SystemStatus>('/api/admin/system/status'), refetchInterval: 30_000 })
  const budget = useQuery({
    queryKey: ['paid-search-budget'],
    queryFn: () => api<PaidBudget>('/api/admin/paid-search-budget'),
    retry: false,
  })
  const offline = query.data?.services.filter((service) => service.status !== 'healthy') ?? []
  return <>
    <PageTitle title="系统状态" description="基于依赖探测和进程心跳的运行视图" extra={<RefreshButton onClick={() => query.refetch()} loading={query.isFetching} />} />
    {query.isPending ? <Skeleton active /> : <>
      {offline.length > 0 && <Alert className="system-alert" type="warning" showIcon message={`${offline.length} 个服务需要关注`} description="离线状态表示超过 180 秒未收到心跳，请检查对应容器日志。" />}
      <Row gutter={[16, 16]}>{query.data?.services.map((service) => <Col xs={24} md={12} xl={6} key={service.key}><section className={`service-tile ${service.status}`}><div className="service-icon">{icons[service.key] ?? <ApiOutlined />}</div><div className="service-name"><Typography.Text type="secondary">SERVICE / {service.key.toUpperCase()}</Typography.Text><h3>{service.name}</h3></div><StatusTag status={service.status} /><p>{service.detail}</p><time>{service.last_seen ? `最后心跳 ${dayjs(service.last_seen).format('HH:mm:ss')}` : service.key === 'api' || service.key === 'redis' ? '实时探测' : '暂无心跳'}</time></section></Col>)}</Row>
      <section className="panel system-notes"><div className="panel-heading"><div><b>判定说明</b><span>监控边界</span></div></div><div className="note-grid"><p><b>依赖探测</b><span>API 和 Redis 在每次打开本页时即时检测。</span></p><p><b>任务心跳</b><span>Celery Beat 每分钟派发检查任务，由 Worker 写入心跳。</span></p><p><b>飞书心跳</b><span>长连接进程每 30 秒写入心跳；不代表飞书平台一定能投递事件。</span></p></div></section>
      <section className="panel system-notes">
        <div className="panel-heading"><div><b>{budget.data?.provider === 'tencent' ? '腾讯搜索调用统计' : '主题搜索今日预算'}</b><span>{budget.data ? `${budget.data.timezone} ${budget.data.date}` : '用量'}</span></div></div>
        {budget.isError ? <Alert type="warning" showIcon message="用量暂不可用" /> : budget.data ? (
          <div className="note-grid">
            <p><b>限额</b><span>{budget.data.unlimited ? '不设上限' : `${budget.data.limit} ${budget.data.unit === 'calls' ? '次' : 'credits'}`}</span></p>
            <p><b>已预占</b><span>{budget.data.reserved}</span></p>
            <p><b>已记录成功调用</b><span>{budget.data.settled}</span></p>
            <p><b>响应未知</b><span>{budget.data.unknown}</span></p>
            <p><b>今日剩余可用次数</b><span>{budget.data.unlimited ? '不设上限' : budget.data.remaining}</span></p>
            <p><b>调用状态</b><span>{budget.data.blocked_reason ? budgetReasons[budget.data.blocked_reason] || '已暂停新增调用，请检查配置' : '可用'}</span></p>
          </div>
        ) : <Skeleton active paragraph={{ rows: 1 }} />}
        {budget.data?.provider === 'tencent' && <Typography.Text type="secondary">本页记录系统实际调用。资源包余额与实际账单可在腾讯云控制台查看。</Typography.Text>}
      </section>
      <Typography.Text type="secondary" className="checked-at">最近检查：{dayjs(query.data?.checked_at).format('YYYY-MM-DD HH:mm:ss')}</Typography.Text>
    </>}
  </>
}
