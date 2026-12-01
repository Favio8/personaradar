import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Button, Space, Table, Tag, App } from 'antd'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import { PageTitle, RefreshButton } from '../components/Common'
import type { AlertListResponse, AlertRecord } from '../types'

const severityColor: Record<AlertRecord['severity'], string> = {
  warning: 'orange',
  critical: 'red',
}

const kindLabel: Record<AlertRecord['kind'], string> = {
  coverage_drop: '覆盖率掉底',
  llm_failure_spike: 'LLM 失败率飙升',
}

export default function AlertsPage() {
  const { message } = App.useApp()
  const [kind, setKind] = useState<string | undefined>(undefined)
  const query = useQuery({
    queryKey: ['alerts', kind],
    queryFn: () =>
      api<AlertListResponse>(
        `/api/admin/alerts${queryString({ days: 14, kind })}`,
      ),
  })
  const testMutation = useMutation({
    mutationFn: () => api<{ sent: boolean }>('/api/admin/alerts/test', { method: 'POST' }),
    onSuccess: () => message.success('测试告警已发送到配置的飞书群'),
    onError: (err: Error) => message.error(err.message),
  })

  return (
    <>
      <PageTitle
        title="告警中心"
        description="覆盖率低于阈值或 LLM 失败率超过阈值时，系统每 10 分钟自动检查并推送飞书告警"
        extra={<RefreshButton onClick={() => query.refetch()} loading={query.isFetching} />}
      />
      <div className="table-toolbar">
        <Space wrap>
          <Button
            onClick={() => setKind(undefined)}
            type={kind === undefined ? 'primary' : 'default'}
          >
            全部
          </Button>
          <Button
            onClick={() => setKind('coverage_drop')}
            type={kind === 'coverage_drop' ? 'primary' : 'default'}
          >
            仅覆盖率
          </Button>
          <Button
            onClick={() => setKind('llm_failure_spike')}
            type={kind === 'llm_failure_spike' ? 'primary' : 'default'}
          >
            仅 LLM 失败率
          </Button>
          <Button
            onClick={() => testMutation.mutate()}
            loading={testMutation.isPending}
          >
            测试告警通道
          </Button>
        </Space>
      </div>
      <Table<AlertRecord>
        rowKey="id"
        loading={query.isPending}
        dataSource={query.data?.items}
        scroll={{ x: 1100 }}
        pagination={{
          pageSize: 20,
          showTotal: (total) => `共 ${total} 条告警`,
        }}
        columns={[
          {
            title: '严重度',
            dataIndex: 'severity',
            width: 100,
            render: (s: AlertRecord['severity']) => (
              <Tag color={severityColor[s]}>{s.toUpperCase()}</Tag>
            ),
          },
          {
            title: '类型',
            dataIndex: 'kind',
            width: 160,
            render: (k: AlertRecord['kind']) => kindLabel[k],
          },
          {
            title: '日期',
            dataIndex: 'digest_date',
            width: 120,
          },
          {
            title: '指标值 / 阈值',
            key: 'metric',
            width: 160,
            render: (_: unknown, r: AlertRecord) =>
              `${r.metric_value.toFixed(1)}% / ${r.threshold.toFixed(1)}%`,
          },
          {
            title: '群',
            dataIndex: 'chat_id',
            width: 200,
            render: (v: string | null) => v ?? '—',
          },
          {
            title: '已通知',
            dataIndex: 'notified',
            width: 100,
            render: (v: boolean) =>
              v ? <Tag color="green">已送达</Tag> : <Tag color="default">未送达</Tag>,
          },
          {
            title: '消息',
            dataIndex: 'message',
            render: (v: string) => (
              <span style={{ whiteSpace: 'pre-wrap' }}>{v}</span>
            ),
          },
          {
            title: '触发时间',
            dataIndex: 'created_at',
            width: 180,
            render: (v: string | null) =>
              v ? dayjs(v).format('YYYY-MM-DD HH:mm:ss') : '—',
          },
        ]}
      />
    </>
  )
}
