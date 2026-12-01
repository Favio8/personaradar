import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  App,
  Button,
  Collapse,
  Descriptions,
  Drawer,
  Form,
  Input,
  InputNumber,
  Modal,
  Radio,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Typography,
} from 'antd'
import dayjs from 'dayjs'
import { api, queryString } from '../api'
import type { PageResult } from '../types'
import type { SupportDelivery, SupportToken } from '../supportTypes'
import { supportDeliveryLabels } from '../supportTypes'

interface NotificationConfig {
  enabled: boolean
  recipient_open_id?: string | null
  recipient_name?: string | null
  revision: number
  last_test: {
    status?: string
    tested_at?: string
    message_id?: string
    recipient_open_id?: string
  }
}

interface TokenValues {
  name: string
  permission: 'read' | 'work'
  access_scope: 'selected' | 'all'
  ticket_keys?: string
  expires_days: number
}

export default function SupportSettings({
  open,
  onClose,
  ticketKey,
  initialTab = 'notification',
}: {
  open: boolean
  onClose: () => void
  ticketKey?: string
  initialTab?: string
}) {
  const base = '/api/admin/support'
  const { message } = App.useApp()
  const client = useQueryClient()
  const [tab, setTab] = useState(initialTab)
  const [form] = Form.useForm<{
    enabled: boolean
    recipient_open_id?: string
  }>()
  const [tokenForm] = Form.useForm<TokenValues>()
  const initialized = useRef<number | undefined>(undefined)
  const [testId, setTestId] = useState<string>()
  const [secret, setSecret] = useState<SupportToken | null>(null)
  const [deliveryPage, setDeliveryPage] = useState(1)
  const [selectedDelivery, setSelectedDelivery] =
    useState<SupportDelivery | null>(null)
  const tokenScope = Form.useWatch('access_scope', tokenForm) || 'selected'
  const recipientValue = Form.useWatch('recipient_open_id', form)
  const config = useQuery({
    queryKey: ['support-notification-config'],
    queryFn: () => api<NotificationConfig>(`${base}/settings`),
    enabled: open,
    refetchOnWindowFocus: false,
  })
  const recipients = useQuery({
    queryKey: ['support-recipients'],
    queryFn: () =>
      api<{ open_id: string; name: string }[]>(`${base}/recipients`),
    enabled: open,
  })
  const tokens = useQuery({
    queryKey: ['support-agent-tokens'],
    queryFn: () => api<SupportToken[]>(`${base}/agent-tokens`),
    enabled: open,
  })
  const deliveries = useQuery({
    queryKey: ['support-deliveries', ticketKey, deliveryPage],
    queryFn: () =>
      api<PageResult<SupportDelivery>>(
        `${base}/deliveries${queryString({ ticket_key: ticketKey, page: deliveryPage, page_size: 20 })}`,
      ),
    enabled: open && tab === 'deliveries',
  })
  const test = useQuery({
    queryKey: ['support-notification-test', testId],
    queryFn: () => api<SupportDelivery>(`${base}/deliveries/${testId}`),
    enabled: !!testId,
    refetchInterval: (query) =>
      ['pending', 'sending', 'retry_wait'].includes(
        query.state.data?.status || 'pending',
      )
        ? 1500
        : false,
  })

  useEffect(() => {
    if (config.data && initialized.current !== config.data.revision) {
      form.setFieldsValue({
        enabled: config.data.enabled,
        recipient_open_id: config.data.recipient_open_id || undefined,
      })
      initialized.current = config.data.revision
    }
  }, [config.data, form])

  const save = useMutation({
    mutationFn: (values: { enabled: boolean; recipient_open_id?: string }) =>
      api(`${base}/settings`, {
        method: 'PUT',
        body: JSON.stringify({
          ...values,
          expected_revision: config.data?.revision ?? 0,
        }),
      }),
    onSuccess: () => {
      message.success('通知设置已生效')
      void client.invalidateQueries({
        queryKey: ['support-notification-config'],
      })
    },
    onError: (error: Error) => message.error(error.message),
  })
  const sendTest = useMutation({
    mutationFn: () => {
      const target = form.getFieldValue('recipient_open_id')
      if (!target) throw new Error('请先选择或输入测试接收人')
      return api<SupportDelivery>(`${base}/settings/test-message`, {
        method: 'POST',
        body: JSON.stringify({ recipient_open_id: target }),
      })
    },
    onSuccess: (row) => {
      setTestId(row.id)
      message.info('测试消息已加入投递队列')
    },
    onError: (error: Error) => message.error(error.message),
  })
  const createToken = useMutation({
    mutationFn: (values: TokenValues) =>
      api<SupportToken>(`${base}/agent-tokens`, {
        method: 'POST',
        body: JSON.stringify({
          ...values,
          ticket_keys:
            values.access_scope === 'selected'
              ? (values.ticket_keys || '').split(/[\s,，]+/).filter(Boolean)
              : [],
        }),
      }),
    onSuccess: (row) => {
      setSecret(row)
      void tokens.refetch()
      tokenForm.resetFields()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const revoke = useMutation({
    mutationFn: (id: string) =>
      api(`${base}/agent-tokens/${id}/revoke`, { method: 'POST' }),
    onSuccess: () => {
      message.success('令牌已撤销')
      void tokens.refetch()
    },
    onError: (error: Error) => message.error(error.message),
  })
  const retry = useMutation({
    mutationFn: (id: string) =>
      api(`${base}/deliveries/${id}/retry`, { method: 'POST' }),
    onSuccess: () => {
      message.success('已请求重试')
      void deliveries.refetch()
    },
    onError: (error: Error) => message.error(error.message),
  })

  const notificationPanel = (
    <>
      <Alert
        type="info"
        showIcon
        title="现有科研雷达机器人向指定接收人私信反馈通知"
        description="接收账号与后台查看权限分别管理，私密反馈通过鉴权详情页读取。"
        style={{ marginBottom: 20 }}
      />
      {config.isError && (
        <Alert type="error" title={(config.error as Error).message} />
      )}
      <Form
        form={form}
        layout="vertical"
        onFinish={(values) => save.mutate(values)}
      >
        <Form.Item name="enabled" label="启用反馈通知" valuePropName="checked">
          <Switch />
        </Form.Item>
        <Form.Item
          name="recipient_open_id"
          label="飞书通知接收人"
          extra="可以选择已知成员，或在下方输入完整 open_id。保存后待发通知使用新配置。"
        >
          <Select
            showSearch
            allowClear
            optionFilterProp="label"
            placeholder="选择接收人"
            options={recipients.data?.map((row) => ({
              value: row.open_id,
              label: `${row.name} · ${row.open_id}`,
            }))}
          />
        </Form.Item>
        <Form.Item label="手动填写 open_id" htmlFor="support_manual_open_id">
          <Input
            id="support_manual_open_id"
            value={recipientValue}
            onChange={(event) =>
              form.setFieldValue('recipient_open_id', event.target.value)
            }
            placeholder="ou_..."
          />
        </Form.Item>
        <Space wrap>
          <Button
            type="primary"
            htmlType="submit"
            loading={save.isPending}
            disabled={!config.data}
          >
            保存通知设置
          </Button>
          <Button
            onClick={() => sendTest.mutate()}
            loading={sendTest.isPending}
          >
            发送测试消息
          </Button>
        </Space>
      </Form>
      {test.data && (
        <Alert
          style={{ marginTop: 20 }}
          showIcon
          type={
            test.data.status === 'sent'
              ? 'success'
              : ['failed', 'unknown'].includes(test.data.status)
                ? 'warning'
                : 'info'
          }
          title={`测试结果 ${supportDeliveryLabels[test.data.status] || test.data.status}`}
          description={
            <Space orientation="vertical">
              <Typography.Text>
                测试接收人 {test.data.recipient_open_id}
              </Typography.Text>
              <span>
                {test.data.error_message ||
                  (test.data.message_id
                    ? '飞书已返回成功回执'
                    : '等待任务处理')}
              </span>
              {test.data.message_id && (
                <Typography.Text copyable>
                  {test.data.message_id}
                </Typography.Text>
              )}
            </Space>
          }
        />
      )}
      {config.data?.last_test?.tested_at && (
        <Typography.Paragraph type="secondary" style={{ marginTop: 18 }}>
          最近测试{' '}
          {dayjs(config.data.last_test.tested_at).format('YYYY-MM-DD HH:mm')} ·{' '}
          {supportDeliveryLabels[config.data.last_test.status || '']}
          {' · '}
          {config.data.last_test.recipient_open_id}
        </Typography.Paragraph>
      )}
    </>
  )

  const tokenPanel = (
    <>
      <Alert
        showIcon
        type="info"
        title="为每个 Agent 单独配置访问范围"
        description="用户按工单编号发起处理，Agent 通过接口读取材料并回写结果，提交人或管理员确认解决。"
        style={{ marginBottom: 16 }}
      />
      <Collapse
        items={[
          {
            key: 'create',
            label: '创建 Agent 访问令牌',
            children: (
              <Form
                form={tokenForm}
                layout="vertical"
                onFinish={(values) => createToken.mutate(values)}
                initialValues={{
                  permission: 'work',
                  access_scope: 'selected',
                  expires_days: 90,
                  ticket_keys: ticketKey || '',
                }}
              >
                <Form.Item
                  name="name"
                  label="Agent 名称"
                  rules={[{ required: true }, { max: 120 }]}
                >
                  <Input placeholder="例如 Codex / 维护 Agent" />
                </Form.Item>
                <Form.Item name="permission" label="权限">
                  <Radio.Group
                    options={[
                      { value: 'read', label: '只读' },
                      { value: 'work', label: '读取与处理回写' },
                    ]}
                  />
                </Form.Item>
                <Form.Item name="access_scope" label="工单范围">
                  <Radio.Group
                    options={[
                      { value: 'selected', label: '指定工单' },
                      { value: 'all', label: '整个反馈域' },
                    ]}
                  />
                </Form.Item>
                {tokenScope === 'selected' ? (
                  <Form.Item
                    name="ticket_keys"
                    label="授权工单编号"
                    rules={[{ required: true }]}
                  >
                    <Input.TextArea
                      rows={2}
                      placeholder="FB-000001，多个编号用逗号或空格分隔"
                    />
                  </Form.Item>
                ) : (
                  <Alert
                    type="warning"
                    title="整个反馈域包含私密工单、附件与内部处理记录"
                    style={{ marginBottom: 16 }}
                  />
                )}
                <Form.Item name="expires_days" label="有效天数">
                  <InputNumber min={1} max={365} />
                </Form.Item>
                <Button
                  type="primary"
                  htmlType="submit"
                  loading={createToken.isPending}
                >
                  生成令牌
                </Button>
              </Form>
            ),
          },
        ]}
      />
      <Table<SupportToken>
        rowKey="id"
        size="small"
        dataSource={tokens.data}
        loading={tokens.isPending}
        pagination={{ pageSize: 8 }}
        scroll={{ x: 720 }}
        style={{ marginTop: 20 }}
        columns={[
          { title: '名称', dataIndex: 'name' },
          {
            title: '权限',
            dataIndex: 'permission',
            render: (value) => (value === 'work' ? '读取与回写' : '只读'),
          },
          {
            title: '范围',
            key: 'scope',
            render: (_, row) =>
              row.access_scope === 'all'
                ? '全部反馈'
                : `${row.ticket_ids.length} 条工单`,
          },
          {
            title: '有效期',
            dataIndex: 'expires_at',
            render: (value) => dayjs(value).format('YYYY-MM-DD'),
          },
          {
            title: '状态',
            key: 'state',
            render: (_, row) =>
              row.revoked_at ? (
                <Tag>已撤销</Tag>
              ) : dayjs(row.expires_at).isBefore(dayjs()) ? (
                <Tag>已过期</Tag>
              ) : (
                <Tag color="green">有效</Tag>
              ),
          },
          {
            title: '操作',
            key: 'action',
            render: (_, row) => (
              <Button
                size="small"
                danger
                disabled={!!row.revoked_at}
                onClick={() => revoke.mutate(row.id)}
              >
                撤销
              </Button>
            ),
          },
        ]}
      />
      <Typography.Paragraph type="secondary">读取入口</Typography.Paragraph>
      <Typography.Paragraph
        className="support-copy"
        copyable
      >{`${window.location.origin}/api/agent/support/tickets/${ticketKey || 'FB-000001'}/context`}</Typography.Paragraph>
      <Typography.Paragraph type="secondary">
        请求使用 Authorization Bearer 令牌。上下文、Markdown / JSON / ZIP
        导出与处理回写示例见使用说明。
      </Typography.Paragraph>
    </>
  )

  const receiptPanel = (
    <>
      <Space style={{ marginBottom: 16 }} wrap>
        <Button onClick={() => void deliveries.refetch()}>刷新投递记录</Button>
        {ticketKey && <Tag>{ticketKey}</Tag>}
        <Typography.Text type="secondary">
          相同消息 ID 对应同一次实际发送回执
        </Typography.Text>
      </Space>
      <Table<SupportDelivery>
        rowKey="id"
        size="small"
        dataSource={deliveries.data?.items}
        loading={deliveries.isPending}
        scroll={{ x: 950 }}
        pagination={{
          current: deliveryPage,
          pageSize: 20,
          total: deliveries.data?.total,
          onChange: setDeliveryPage,
        }}
        columns={[
          {
            title: '时间',
            dataIndex: 'created_at',
            width: 140,
            render: (value) => dayjs(value).format('MM-DD HH:mm:ss'),
          },
          {
            title: '接收角色',
            dataIndex: 'recipient_role',
            width: 110,
            render: (value) =>
              ({ ops: '指定接收人', reporter: '提交人', test: '测试' })[
                value as string
              ] || value,
          },
          {
            title: '状态',
            dataIndex: 'status',
            width: 130,
            render: (value) => (
              <Tag
                color={
                  value === 'sent'
                    ? 'green'
                    : ['unknown', 'failed'].includes(value)
                      ? 'orange'
                      : 'default'
                }
              >
                {supportDeliveryLabels[value] || value}
              </Tag>
            ),
          },
          {
            title: '目标与回执',
            key: 'receipt',
            width: 300,
            render: (_, row) => (
              <Space orientation="vertical" size={0}>
                <Typography.Text copyable>
                  {row.recipient_open_id || '等待解析配置'}
                </Typography.Text>
                {row.message_id && (
                  <Typography.Text copyable>{row.message_id}</Typography.Text>
                )}
                {row.error_message && (
                  <Typography.Text type="danger">
                    {row.error_message}
                  </Typography.Text>
                )}
              </Space>
            ),
          },
          { title: '尝试', dataIndex: 'automatic_attempts', width: 70 },
          {
            title: '操作',
            key: 'action',
            width: 180,
            render: (_, row) => (
              <Space>
                <Button size="small" onClick={() => setSelectedDelivery(row)}>
                  详情
                </Button>
                {['failed', 'unknown', 'blocked', 'retry_wait'].includes(
                  row.status,
                ) && (
                  <Button
                    size="small"
                    onClick={() => retry.mutate(row.id)}
                    loading={retry.isPending}
                  >
                    重试
                  </Button>
                )}
              </Space>
            ),
          },
        ]}
      />
    </>
  )

  return (
    <>
      <Drawer
        title="反馈通知与 Agent 访问"
        open={open}
        onClose={onClose}
        width={Math.min(1080, window.innerWidth)}
        className="support-settings"
      >
        <Tabs
          activeKey={tab}
          onChange={setTab}
          items={[
            {
              key: 'notification',
              label: '飞书通知',
              children: notificationPanel,
            },
            { key: 'agent', label: 'Agent 访问', children: tokenPanel },
            { key: 'deliveries', label: '投递回执', children: receiptPanel },
          ]}
        />
      </Drawer>
      <Modal
        title="保存 Agent 访问令牌"
        open={!!secret}
        onCancel={() => setSecret(null)}
        onOk={() => setSecret(null)}
        okText="已保存"
        cancelButtonProps={{ style: { display: 'none' } }}
      >
        <Alert
          type="warning"
          showIcon
          title="令牌明文在创建时显示一次，请保存到受控环境变量"
          style={{ marginBottom: 16 }}
        />
        <Typography.Paragraph className="support-copy" copyable>
          {secret?.token}
        </Typography.Paragraph>
        <Typography.Text type="secondary">
          {secret?.name} ·{' '}
          {secret?.permission === 'work' ? '读取与回写' : '只读'} · 有效至{' '}
          {dayjs(secret?.expires_at).format('YYYY-MM-DD')}
        </Typography.Text>
      </Modal>
      <Modal
        title="投递记录"
        open={!!selectedDelivery}
        onCancel={() => setSelectedDelivery(null)}
        footer={null}
        width={760}
      >
        {selectedDelivery && (
          <>
            <Descriptions
              size="small"
              column={1}
              items={[
                { key: 'id', label: '记录 ID', children: selectedDelivery.id },
                {
                  key: 'status',
                  label: '状态',
                  children: supportDeliveryLabels[selectedDelivery.status],
                },
                {
                  key: 'error',
                  label: '诊断',
                  children: selectedDelivery.error_message || '已记录实际结果',
                },
              ]}
            />
            <Typography.Paragraph
              className="support-copy"
              style={{ marginTop: 16 }}
            >
              {JSON.stringify(selectedDelivery.attempts, null, 2)}
            </Typography.Paragraph>
          </>
        )}
      </Modal>
    </>
  )
}
