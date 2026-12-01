import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  Alert,
  Button,
  Card,
  Col,
  Empty,
  Grid,
  Input,
  List,
  Row,
  Select,
  Space,
  Statistic,
  Table,
  Tabs,
  Tag,
  Typography,
} from 'antd'
import { LockOutlined, PlusOutlined, SettingOutlined } from '@ant-design/icons'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import SupportCreateModal from '../components/SupportCreateModal'
import SupportSettings from '../components/SupportSettings'
import type { PageResult } from '../types'
import type {
  SupportContext,
  SupportMeta,
  SupportTicket,
} from '../supportTypes'
import { supportStatusColors, supportStatusLabels } from '../supportTypes'
import '../support.css'

export default function SupportPage({ member = false }: { member?: boolean }) {
  const base = `/api/${member ? 'member' : 'admin'}/support`
  const route = member ? '/portal/support' : '/support'
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const [view, setView] = useState(member ? 'public' : 'all')
  const [status, setStatus] = useState<string | undefined>('open')
  const [issueType, setIssueType] = useState<string>()
  const [module, setModule] = useState<string>()
  const [priority, setPriority] = useState<string>()
  const [handler, setHandler] = useState<string>()
  const [reporter, setReporter] = useState<string>()
  const [q, setQ] = useState('')
  const [page, setPage] = useState(1)
  const [creating, setCreating] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const screens = Grid.useBreakpoint()
  const meta = useQuery({
    queryKey: ['support-meta', member],
    queryFn: () => api<SupportMeta>(`${base}/meta`),
  })
  const query = useQuery({
    queryKey: [
      'support-list',
      member,
      view,
      status,
      issueType,
      module,
      priority,
      handler,
      reporter,
      q,
      page,
    ],
    queryFn: () =>
      api<PageResult<SupportTicket>>(
        `${base}/tickets${queryString({ view, status, issue_type: issueType, module, priority, handler_key: handler, reporter_id: reporter, q, page, page_size: 20 })}`,
      ),
    enabled: !!meta.data?.enabled,
  })
  const stats = useQuery({
    queryKey: ['support-stats'],
    queryFn: () => api<Record<string, number>>(`${base}/stats`),
    enabled: !member && !!meta.data?.enabled,
  })
  const reporters = useQuery({
    queryKey: ['support-recipients'],
    queryFn: () =>
      api<{ account_id?: number; open_id: string; name: string }[]>(
        `${base}/recipients`,
      ),
    enabled: !member && !!meta.data?.enabled,
  })

  function closeCreate() {
    setCreating(false)
    const next = new URLSearchParams(params)
    next.delete('new')
    setParams(next, { replace: true })
  }

  function openCreate() {
    setCreating(true)
  }
  function filtersChanged(action: () => void) {
    action()
    setPage(1)
  }
  const sourcePath =
    params.get('from') || (member ? '/portal/support' : '/support')
  const kind = params.get('ref_kind')
  const id = params.get('ref_id')
  const context: SupportContext = {
    page_path: sourcePath,
    browser: navigator.userAgent,
    viewport_width: window.innerWidth,
    viewport_height: window.innerHeight,
    frontend_release: import.meta.env.VITE_APP_RELEASE || 'unknown',
    resource_refs: kind && id ? [{ kind, id }] : [],
  }
  const options = (values?: Record<string, string>) =>
    Object.entries(values || {}).map(([value, label]) => ({ value, label }))
  const stateTag = (ticket: SupportTicket) => (
    <Tag color={supportStatusColors[ticket.status]}>
      {supportStatusLabels[ticket.status]}
    </Tag>
  )

  return (
    <div className="support-page">
      <PageTitle
        title={member ? '问题与建议' : '反馈工单'}
        description={
          member
            ? '浏览公开反馈，提交问题或建议，查看处理结果'
            : '受理成员反馈，维护处理进展、通知接收人和 Agent 访问'
        }
        extra={
          <>
            <RefreshButton
              onClick={() => {
                void query.refetch()
                if (!member) void stats.refetch()
              }}
              loading={query.isFetching}
            />
            {!member && meta.data?.enabled && (
              <Button
                icon={<SettingOutlined />}
                onClick={() => setSettingsOpen(true)}
              >
                通知与 Agent
              </Button>
            )}
            {meta.data?.enabled && (
              <Button
                type="primary"
                icon={<PlusOutlined />}
                onClick={openCreate}
              >
                提交反馈
              </Button>
            )}
          </>
        }
      />
      {meta.isError && (
        <Alert type="error" showIcon title={(meta.error as Error).message} />
      )}
      {meta.data && !meta.data.enabled && (
        <Alert type="info" showIcon title="反馈工单功能尚未启用" />
      )}
      {meta.data?.enabled && (
        <>
          {!member && (
            <Row gutter={[16, 16]} style={{ marginBottom: 20 }}>
              {[
                ['待处理', stats.data?.pending || 0],
                ['处理中', stats.data?.processing || 0],
                ['待验收', stats.data?.pending_verification || 0],
                ['通知异常', stats.data?.notification_errors || 0],
              ].map(([label, value]) => (
                <Col xs={12} md={6} key={label}>
                  <Card>
                    <Statistic title={label} value={value} />
                  </Card>
                </Col>
              ))}
            </Row>
          )}
          {member && (
            <Tabs
              activeKey={view}
              items={[
                { key: 'public', label: '大家的反馈' },
                { key: 'mine', label: '我的反馈' },
              ]}
              onChange={(value) =>
                filtersChanged(() => {
                  setView(value)
                  setStatus(value === 'mine' ? undefined : 'open')
                })
              }
            />
          )}
          <div className="support-filters">
            <Input.Search
              allowClear
              placeholder="搜索编号、标题或描述"
              onSearch={(value) => filtersChanged(() => setQ(value))}
              style={{ width: 270 }}
            />
            <Select
              allowClear
              value={status}
              placeholder="全部状态"
              style={{ width: 145 }}
              options={[
                { value: 'open', label: '未解决' },
                ...options(meta.data.statuses),
              ]}
              onChange={(value) => filtersChanged(() => setStatus(value))}
            />
            <Select
              allowClear
              value={issueType}
              placeholder="全部类型"
              style={{ width: 130 }}
              options={options(meta.data.types)}
              onChange={(value) => filtersChanged(() => setIssueType(value))}
            />
            <Select
              allowClear
              value={module}
              placeholder="全部模块"
              style={{ width: 150 }}
              options={options(meta.data.modules)}
              onChange={(value) => filtersChanged(() => setModule(value))}
            />
            {!member && (
              <>
                <Select
                  allowClear
                  value={priority}
                  placeholder="优先级"
                  style={{ width: 110 }}
                  options={['P0', 'P1', 'P2', 'P3'].map((value) => ({
                    value,
                    label: value,
                  }))}
                  onChange={(value) => filtersChanged(() => setPriority(value))}
                />
                <Select
                  allowClear
                  showSearch
                  optionFilterProp="label"
                  value={reporter}
                  placeholder="提交人"
                  style={{ width: 180 }}
                  options={reporters.data
                    ?.filter((row) => row.account_id)
                    .map((row) => ({
                      value: String(row.account_id),
                      label: row.name,
                    }))}
                  onChange={(value) => filtersChanged(() => setReporter(value))}
                />
                <Input.Search
                  allowClear
                  placeholder="处理者姓名或标识"
                  style={{ width: 180 }}
                  onSearch={(value) =>
                    filtersChanged(() => setHandler(value || undefined))
                  }
                />
              </>
            )}
          </div>
          {query.isError && (
            <Alert
              type="error"
              showIcon
              title={(query.error as Error).message}
              style={{ marginBottom: 16 }}
            />
          )}
          {screens.md ? (
            <Table<SupportTicket>
              rowKey="id"
              loading={query.isPending}
              dataSource={query.data?.items}
              scroll={{ x: 1050 }}
              pagination={{
                current: page,
                pageSize: 20,
                total: query.data?.total,
                onChange: setPage,
                showTotal: (total) => `共 ${total} 条反馈`,
              }}
              columns={[
                {
                  title: '反馈',
                  key: 'title',
                  width: 400,
                  render: (_, ticket) => (
                    <div className="support-title-cell">
                      <Typography.Text type="secondary">
                        {ticket.ticket_no}{' '}
                        {ticket.visibility === 'private' && <LockOutlined />}
                      </Typography.Text>
                      <Link to={`${route}/${ticket.ticket_no}`}>
                        {ticket.title}
                      </Link>
                      <Typography.Text type="secondary">
                        {meta.data.types[ticket.issue_type]} ·{' '}
                        {meta.data.modules[ticket.module]}
                      </Typography.Text>
                    </div>
                  ),
                },
                {
                  title: '状态',
                  key: 'status',
                  width: 120,
                  render: (_, ticket) => stateTag(ticket),
                },
                { title: '优先级', dataIndex: 'priority', width: 90 },
                { title: '提交人', dataIndex: 'reporter_name', width: 130 },
                {
                  title: '处理者',
                  dataIndex: 'handler_name',
                  width: 130,
                  render: (value) => value || '待分配',
                },
                { title: '回复', dataIndex: 'reply_count', width: 80 },
                {
                  title: '最近更新',
                  dataIndex: 'updated_at',
                  width: 160,
                  render: (value) => dayjs(value).format('MM-DD HH:mm'),
                },
              ]}
            />
          ) : (
            <List
              dataSource={query.data?.items}
              loading={query.isPending}
              locale={{
                emptyText: <Empty description="暂无反馈，可以提交问题或建议" />,
              }}
              pagination={{
                current: page,
                pageSize: 20,
                total: query.data?.total,
                onChange: setPage,
              }}
              renderItem={(ticket) => (
                <List.Item>
                  <Card className="support-mobile-ticket">
                    <Space wrap>
                      <Typography.Text type="secondary">
                        {ticket.ticket_no}
                      </Typography.Text>
                      {stateTag(ticket)}
                      {ticket.visibility === 'private' && (
                        <Tag icon={<LockOutlined />}>私密</Tag>
                      )}
                    </Space>
                    <Link
                      className="support-mobile-title"
                      to={`${route}/${ticket.ticket_no}`}
                    >
                      {ticket.title}
                    </Link>
                    <Space wrap size="small">
                      <Tag>{meta.data.types[ticket.issue_type]}</Tag>
                      <Tag>{meta.data.modules[ticket.module]}</Tag>
                    </Space>
                    <div className="support-mobile-meta">
                      {ticket.reporter_name} · {ticket.reply_count} 条回复 ·{' '}
                      {dayjs(ticket.updated_at).format('MM-DD HH:mm')}
                    </div>
                  </Card>
                </List.Item>
              )}
            />
          )}
        </>
      )}
      {(creating || params.get('new') === '1') && meta.data?.enabled && (
        <SupportCreateModal
          base={base}
          meta={meta.data}
          context={context}
          onClose={closeCreate}
          onCreated={(ticket) => {
            closeCreate()
            navigate(`${route}/${ticket.ticket_no}`)
          }}
        />
      )}
      {!member && settingsOpen && (
        <SupportSettings open onClose={() => setSettingsOpen(false)} />
      )}
    </div>
  )
}
