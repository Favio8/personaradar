import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Collapse,
  Descriptions,
  Form,
  Image,
  Input,
  Radio,
  Space,
  Spin,
  Tag,
  Typography,
} from 'antd'
import {
  ArrowLeftOutlined,
  CopyOutlined,
  DownloadOutlined,
  LockOutlined,
  ReloadOutlined,
} from '@ant-design/icons'
import { Link, useParams } from 'react-router-dom'
import dayjs from 'dayjs'
import { api } from '../api'
import { PageTitle } from '../components/Common'
import Markdown from '../components/Markdown'
import SupportUpload from '../components/SupportUpload'
import { useSupportUpload } from '../hooks/useSupportUpload'
import SupportSettings from '../components/SupportSettings'
import SupportActionModal from '../components/SupportActionModal'
import type { SupportAction } from '../components/SupportActionModal'
import type { SupportFile, SupportMeta, SupportTicket } from '../supportTypes'
import {
  supportDeliveryLabels,
  supportRequestKey,
  supportStatusColors,
  supportStatusLabels,
} from '../supportTypes'
import '../support.css'

function Attachments({ files, base }: { files: SupportFile[]; base: string }) {
  if (!files.length) return null
  return (
    <div className="support-file-grid">
      <Image.PreviewGroup>
        {files.map((file) => (
          <div className="support-file-item" key={file.id}>
            {file.has_preview && (
              <Image
                src={`${base}/files/${file.id}?mode=preview`}
                alt={file.name}
              />
            )}
            <Typography.Text strong>{file.name}</Typography.Text>
            <div>
              <Typography.Text type="secondary">
                {Math.ceil(file.size_bytes / 1024)} KiB
              </Typography.Text>
            </div>
            <a
              href={`${base}/files/${file.id}?mode=download`}
              target="_blank"
              rel="noopener noreferrer"
            >
              <DownloadOutlined /> 下载原文件
            </a>
          </div>
        ))}
      </Image.PreviewGroup>
    </div>
  )
}

function ReplyComposer({
  ticket,
  base,
  meta,
  onUpdated,
}: {
  ticket: SupportTicket
  base: string
  meta: SupportMeta
  onUpdated: (ticket: SupportTicket) => void
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm<{
    body: string
    visibility: string
    resume: boolean
  }>()
  const [sessionId, setSessionId] = useState<string>()
  const [sessionError, setSessionError] = useState('')
  const [generation, setGeneration] = useState(0)
  const [requestKey, setRequestKey] = useState(supportRequestKey)
  const files = useSupportUpload(base, sessionId, meta)
  useEffect(() => {
    let active = true
    api<{ id: string }>(`${base}/upload-sessions`, {
      method: 'POST',
      body: JSON.stringify({ purpose: 'entry', ticket_key: ticket.ticket_no }),
    })
      .then((result) => {
        if (active) setSessionId(result.id)
      })
      .catch((error: Error) => {
        if (active) setSessionError(error.message)
      })
    return () => {
      active = false
    }
  }, [base, ticket.ticket_no, generation])
  const reply = useMutation({
    mutationFn: (values: {
      body: string
      visibility: string
      resume: boolean
    }) =>
      api<SupportTicket>(`${base}/tickets/${ticket.ticket_no}/entries`, {
        method: 'POST',
        body: JSON.stringify({
          expected_revision: ticket.revision,
          idempotency_key: requestKey,
          body: values.body,
          visibility: values.visibility || 'public',
          upload_session_id: sessionId,
          attachment_ids: files.ids,
          resume_processing: !!values.resume && ticket.status === 'needs_info',
        }),
      }),
    onSuccess: (result) => {
      message.success('补充记录已保存')
      form.resetFields()
      files.reset()
      setSessionId(undefined)
      setRequestKey(supportRequestKey())
      setGeneration((value) => value + 1)
      onUpdated(result)
    },
    onError: (error: Error) => message.error(error.message),
  })

  return (
    <Card title="补充与回复">
      <div onPaste={files.paste}>
        <Typography.Paragraph type="secondary">
          本条补充沿用工单可见范围，内部处理记录由处理人员查看。
        </Typography.Paragraph>
        {sessionError && (
          <Alert
            type="warning"
            showIcon
            title={sessionError}
            action={
              <Button
                size="small"
                onClick={() => {
                  files.reset()
                  setSessionId(undefined)
                  setSessionError('')
                  setGeneration((value) => value + 1)
                }}
              >
                重建上传会话
              </Button>
            }
          />
        )}
        <Form
          form={form}
          layout="vertical"
          initialValues={{ visibility: 'public', resume: false }}
          onFinish={(values) => reply.mutate(values)}
        >
          {ticket.permissions.internal && (
            <Form.Item name="visibility" label="记录范围">
              <Radio.Group
                options={[
                  { value: 'public', label: '对成员回复' },
                  { value: 'internal', label: '内部记录' },
                ]}
              />
            </Form.Item>
          )}
          <Form.Item
            name="body"
            rules={[
              { required: true, whitespace: true, message: '请填写补充内容' },
            ]}
          >
            <Input.TextArea
              rows={4}
              maxLength={10000}
              showCount
              placeholder="补充复现材料、回答问题或说明处理进展"
            />
          </Form.Item>
          <Form.Item>
            <SupportUpload control={files} sessionId={sessionId} meta={meta} />
          </Form.Item>
          {ticket.status === 'needs_info' &&
            !ticket.permissions.internal &&
            ticket.permissions.transitions.includes('pending') && (
              <Form.Item name="resume" valuePropName="checked">
                <Checkbox>资料已补充，继续处理</Checkbox>
              </Form.Item>
            )}
          <Button
            type="primary"
            htmlType="submit"
            loading={reply.isPending}
            disabled={!sessionId || files.blocking}
          >
            提交补充
          </Button>
        </Form>
      </div>
    </Card>
  )
}

export default function SupportDetailPage({
  member = false,
}: {
  member?: boolean
}) {
  const { ticketNo = '' } = useParams()
  const { message } = App.useApp()
  const base = `/api/${member ? 'member' : 'admin'}/support`
  const route = member ? '/portal/support' : '/support'
  const client = useQueryClient()
  const [action, setAction] = useState<{
    kind: SupportAction
    ticket: SupportTicket
  } | null>(null)
  const [settings, setSettings] = useState<string>()
  const meta = useQuery({
    queryKey: ['support-meta', member],
    queryFn: () => api<SupportMeta>(`${base}/meta`),
  })
  const query = useQuery({
    queryKey: ['support-ticket', member, ticketNo],
    queryFn: () => api<SupportTicket>(`${base}/tickets/${ticketNo}`),
    enabled: !!meta.data?.enabled,
    refetchOnWindowFocus: false,
  })
  function updated(ticket: SupportTicket) {
    client.setQueryData(['support-ticket', member, ticketNo], ticket)
    void client.invalidateQueries({ queryKey: ['support-list'] })
    void client.invalidateQueries({ queryKey: ['support-stats'] })
    setAction(null)
  }
  const claim = useMutation({
    mutationFn: (ticket: SupportTicket) =>
      api<SupportTicket>(`${base}/tickets/${ticket.ticket_no}/claim`, {
        method: 'POST',
        body: JSON.stringify({
          expected_revision: ticket.revision,
          idempotency_key: supportRequestKey(),
        }),
      }),
    onSuccess: updated,
    onError: (error: Error) => message.error(error.message),
  })
  const forward = useMutation({
    mutationFn: (ticket: SupportTicket) =>
      api<SupportTicket>(`${base}/tickets/${ticket.ticket_no}/forward`, {
        method: 'POST',
        body: JSON.stringify({
          expected_revision: ticket.revision,
          idempotency_key: supportRequestKey(),
        }),
      }),
    onSuccess: (ticket) => {
      message.success('已加入当前接收人的通知队列')
      updated(ticket)
    },
    onError: (error: Error) => message.error(error.message),
  })
  const ticket = query.data
  const created = ticket?.entries.find((entry) => entry.kind === 'created')
  return (
    <div className="support-page">
      <Space style={{ marginBottom: 16 }}>
        <Link to={route}>
          <ArrowLeftOutlined /> 返回反馈列表
        </Link>
        <Button
          size="small"
          icon={<ReloadOutlined />}
          onClick={() => void query.refetch()}
        >
          刷新
        </Button>
      </Space>
      {meta.data && !meta.data.enabled && (
        <Alert type="info" title="反馈工单功能尚未启用" />
      )}
      {query.isError && (
        <Alert showIcon type="error" title={(query.error as Error).message} />
      )}
      {(meta.isPending || (meta.data?.enabled && query.isPending)) && <Spin />}
      {ticket && meta.data && (
        <>
          <PageTitle
            title={ticket.title}
            description={`${ticket.ticket_no} · 提交于 ${dayjs(ticket.created_at).format('YYYY-MM-DD HH:mm')}`}
            extra={
              <>
                <Typography.Text copyable={{ text: window.location.href }}>
                  <CopyOutlined /> 复制链接
                </Typography.Text>
                {ticket.permissions.edit && (
                  <Button onClick={() => setAction({ kind: 'edit', ticket })}>
                    编辑反馈
                  </Button>
                )}
              </>
            }
          />
          <div className="support-detail-grid">
            <div className="support-detail-stack">
              <Card
                title="反馈内容"
                extra={
                  <Space wrap>
                    <Tag color={supportStatusColors[ticket.status]}>
                      {supportStatusLabels[ticket.status]}
                    </Tag>
                    <Tag
                      icon={
                        ticket.visibility === 'private' ? (
                          <LockOutlined />
                        ) : undefined
                      }
                    >
                      {ticket.visibility === 'private' ? '私密' : '公开'}
                    </Tag>
                  </Space>
                }
              >
                <Markdown>{ticket.description}</Markdown>
                {!!ticket.reproduction && (
                  <>
                    <Typography.Title level={5}>复现步骤</Typography.Title>
                    <div className="support-description">
                      {ticket.reproduction}
                    </div>
                  </>
                )}
                {(ticket.expected_result || ticket.actual_result) && (
                  <div className="support-form-grid">
                    <div>
                      <Typography.Title level={5}>预期结果</Typography.Title>
                      <div className="support-description">
                        {ticket.expected_result || '未填写'}
                      </div>
                    </div>
                    <div>
                      <Typography.Title level={5}>实际结果</Typography.Title>
                      <div className="support-description">
                        {ticket.actual_result || '未填写'}
                      </div>
                    </div>
                  </div>
                )}
                <Attachments
                  base={base}
                  files={ticket.attachments.filter(
                    (file) => file.entry_id === created?.id,
                  )}
                />
              </Card>
              {!!ticket.resolution.public_summary && (
                <Card title="处理结果与验收方法">
                  <Markdown>{ticket.resolution.public_summary}</Markdown>
                  <Typography.Title level={5}>验收方法</Typography.Title>
                  <div className="support-description">
                    {ticket.resolution.verification_steps ||
                      '请查看公开处理说明'}
                  </div>
                  <Tag style={{ marginTop: 12 }}>
                    {(
                      {
                        local_verified: '本地已验证',
                        deployed: '已上线',
                        config_applied: '配置已应用',
                        answered: '已答复',
                      } as Record<string, string>
                    )[ticket.resolution.release_status || ''] ||
                      '已记录处理结果'}
                  </Tag>
                </Card>
              )}
              <Card title={`讨论与处理历史 · ${ticket.entry_count} 条可见记录`}>
                {ticket.entries.map((entry) => (
                  <div
                    className={`support-entry ${entry.visibility === 'internal' ? 'internal' : ''}`}
                    key={entry.id}
                  >
                    <div className="support-entry-header">
                      <Typography.Text strong>
                        {entry.actor_name}
                      </Typography.Text>
                      {entry.actor_kind === 'agent' && (
                        <Tag color="blue">Agent</Tag>
                      )}
                      {entry.visibility === 'internal' && <Tag>内部记录</Tag>}
                      <Typography.Text type="secondary">
                        {dayjs(entry.created_at).format('MM-DD HH:mm')}
                      </Typography.Text>
                    </div>
                    <Markdown>{entry.body}</Markdown>
                    {typeof entry.data.to === 'string' &&
                      entry.kind === 'transition' && (
                        <Tag>
                          {supportStatusLabels[entry.data.to] || entry.data.to}
                        </Tag>
                      )}
                    {entry.kind === 'worklog' && (
                      <Collapse
                        ghost
                        items={[
                          {
                            key: entry.id,
                            label: '查看根因、修改与验证依据',
                            children: (
                              <pre className="support-copy">
                                {JSON.stringify(entry.data, null, 2)}
                              </pre>
                            ),
                          },
                        ]}
                      />
                    )}
                    {entry.kind === 'edit' && ticket.permissions.internal && (
                      <Collapse
                        ghost
                        items={[
                          {
                            key: entry.id,
                            label: '查看修改历史',
                            children: (
                              <pre className="support-copy">
                                {JSON.stringify(entry.data, null, 2)}
                              </pre>
                            ),
                          },
                        ]}
                      />
                    )}
                    <Attachments
                      base={base}
                      files={
                        entry.kind === 'created'
                          ? []
                          : ticket.attachments.filter(
                              (file) => file.entry_id === entry.id,
                            )
                      }
                    />
                  </div>
                ))}
              </Card>
              {ticket.permissions.reply && (
                <ReplyComposer
                  key={ticket.id}
                  ticket={ticket}
                  base={base}
                  meta={meta.data}
                  onUpdated={updated}
                />
              )}
            </div>
            <div className="support-detail-stack">
              <Card title="工单信息">
                <Descriptions
                  column={1}
                  size="small"
                  items={[
                    {
                      key: 'type',
                      label: '类型',
                      children: meta.data.types[ticket.issue_type],
                    },
                    {
                      key: 'module',
                      label: '模块',
                      children: meta.data.modules[ticket.module],
                    },
                    {
                      key: 'reporter',
                      label: '提交人',
                      children: ticket.reporter_name,
                    },
                    {
                      key: 'handler',
                      label: '处理者',
                      children: ticket.handler_name || '待分配',
                    },
                    {
                      key: 'priority',
                      label: '优先级',
                      children: ticket.priority,
                    },
                    {
                      key: 'revision',
                      label: '版本',
                      children: ticket.revision,
                    },
                    {
                      key: 'updated',
                      label: '更新于',
                      children: dayjs(ticket.updated_at).format('MM-DD HH:mm'),
                    },
                  ]}
                />
              </Card>
              <Card title="处理操作">
                <Space orientation="vertical" style={{ width: '100%' }}>
                  {ticket.permissions.claim && (
                    <Button
                      block
                      type="primary"
                      loading={claim.isPending}
                      onClick={() => claim.mutate(ticket)}
                    >
                      领取并开始处理
                    </Button>
                  )}
                  {!!ticket.permissions.transitions.length && (
                    <Button
                      block
                      onClick={() => setAction({ kind: 'transition', ticket })}
                    >
                      更新状态／确认结果
                    </Button>
                  )}
                  {ticket.permissions.worklog && (
                    <Button
                      block
                      onClick={() => setAction({ kind: 'worklog', ticket })}
                    >
                      记录修复与验证
                    </Button>
                  )}
                  {ticket.permissions.assign && (
                    <Button
                      block
                      onClick={() => setAction({ kind: 'assignment', ticket })}
                    >
                      指派或转交
                    </Button>
                  )}
                  {ticket.permissions.visibility && (
                    <Button
                      block
                      onClick={() => setAction({ kind: 'visibility', ticket })}
                    >
                      调整可见范围
                    </Button>
                  )}
                  {!member && (
                    <>
                      <Button block onClick={() => setSettings('agent')}>
                        授权 Agent 读取与处理
                      </Button>
                      <Button block onClick={() => setSettings('deliveries')}>
                        查看通知回执
                      </Button>
                      <Button
                        block
                        loading={forward.isPending}
                        onClick={() => forward.mutate(ticket)}
                      >
                        转发给当前接收人
                      </Button>
                    </>
                  )}
                </Space>
              </Card>
              {!!ticket.notification_statuses && (
                <Card title="通知状态">
                  <Space wrap>
                    {Object.entries(ticket.notification_statuses).map(
                      ([state, count]) => (
                        <Tag
                          key={state}
                          color={
                            state === 'sent'
                              ? 'green'
                              : ['failed', 'unknown', 'blocked'].includes(state)
                                ? 'orange'
                                : 'default'
                          }
                        >
                          {supportDeliveryLabels[state] || state} {count}
                        </Tag>
                      ),
                    )}
                  </Space>
                </Card>
              )}
              <Card title="提交时上下文">
                <Descriptions
                  size="small"
                  column={1}
                  items={[
                    {
                      key: 'occurred',
                      label: '发生时间',
                      children: ticket.context.occurred_at
                        ? dayjs(ticket.context.occurred_at).format(
                            'YYYY-MM-DD HH:mm',
                          )
                        : '未填写',
                    },
                    {
                      key: 'page',
                      label: '页面',
                      children: (
                        <Typography.Text className="support-copy">
                          {ticket.context.page_path || '未记录'}
                        </Typography.Text>
                      ),
                    },
                    {
                      key: 'release',
                      label: '后端版本',
                      children: ticket.context.backend_release || '未记录',
                    },
                    {
                      key: 'front',
                      label: '前端版本',
                      children: ticket.context.frontend_release || '未记录',
                    },
                  ]}
                />
                {ticket.context.resource_refs?.map((ref) => (
                  <Tag
                    key={`${ref.kind}-${ref.id}`}
                    style={{ marginTop: 8, whiteSpace: 'normal' }}
                  >
                    {ref.label || `${ref.kind} ${ref.id}`}
                  </Tag>
                ))}
              </Card>
              {ticket.duplicate && (
                <Card title="关联重复反馈">
                  <Link to={`${route}/${ticket.duplicate.ticket_no}`}>
                    {ticket.duplicate.ticket_no} {ticket.duplicate.title}
                  </Link>
                </Card>
              )}
              {ticket.permissions.export && (
                <Card title="Agent 材料包">
                  <Space wrap>
                    {['markdown', 'json', 'zip'].map((format) => (
                      <Button
                        key={format}
                        href={`${base}/tickets/${ticket.ticket_no}/export?format=${format}`}
                        target="_blank"
                        rel="noopener noreferrer"
                        icon={<DownloadOutlined />}
                      >
                        {format === 'zip' ? '附件 ZIP' : format.toUpperCase()}
                      </Button>
                    ))}
                  </Space>
                </Card>
              )}
            </div>
          </div>
          {action && (
            <SupportActionModal
              action={action.kind}
              ticket={action.ticket}
              meta={meta.data}
              base={base}
              onClose={() => setAction(null)}
              onUpdated={updated}
            />
          )}
          {!member && settings && (
            <SupportSettings
              open
              initialTab={settings}
              ticketKey={ticket.ticket_no}
              onClose={() => setSettings(undefined)}
            />
          )}
        </>
      )}
    </div>
  )
}
