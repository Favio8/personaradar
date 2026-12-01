import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Alert, App, Form, Input, Modal, Select } from 'antd'
import dayjs from 'dayjs'
import { api } from '../api'
import type { SupportMeta, SupportTicket, SupportToken } from '../supportTypes'
import { supportRequestKey, supportStatusLabels } from '../supportTypes'

export type SupportAction =
  | 'transition'
  | 'visibility'
  | 'edit'
  | 'assignment'
  | 'worklog'
interface Values {
  status?: string
  reason?: string
  visibility?: string
  title?: string
  description?: string
  issue_type?: string
  module?: string
  priority?: string
  agent_token_id?: string
  summary?: string
  root_cause?: string
  changes?: string
  code_refs?: string
  verification?: string
  public_summary?: string
  verification_steps?: string
  release_status?: string
  next_status?: string
  duplicate_ticket_key?: string
}

const releaseOptions = [
  { value: 'local_verified', label: '本地验证完成' },
  { value: 'deployed', label: '已上线' },
  { value: 'config_applied', label: '配置已应用' },
  { value: 'answered', label: '已答复' },
]

export default function SupportActionModal({
  action,
  ticket,
  meta,
  base,
  onClose,
  onUpdated,
}: {
  action: SupportAction
  ticket: SupportTicket
  meta: SupportMeta
  base: string
  onClose: () => void
  onUpdated: (ticket: SupportTicket) => void
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm<Values>()
  const [key] = useState(supportRequestKey)
  const chosenStatus = Form.useWatch(
    action === 'worklog' ? 'next_status' : 'status',
    form,
  )
  const agents = useQuery({
    queryKey: ['support-agent-tokens'],
    queryFn: () => api<SupportToken[]>('/api/admin/support/agent-tokens'),
    enabled: action === 'assignment',
  })
  const title = {
    transition: '更新处理状态',
    visibility: '调整可见范围',
    edit: '编辑反馈',
    assignment: '指派处理者',
    worklog: '记录处理结果',
  }[action]
  const update = useMutation({
    mutationFn: (values: Values) => {
      const version = {
        expected_revision: ticket.revision,
        idempotency_key: key,
      }
      let suffix = ''
      let method = 'POST'
      let payload: Record<string, unknown> = version
      if (action === 'transition') {
        suffix = '/transitions'
        payload = {
          ...version,
          status: values.status,
          reason: values.reason || '',
          public_summary: values.public_summary || '',
          verification_steps: values.verification_steps || '',
          release_status: values.release_status || null,
          duplicate_ticket_key: values.duplicate_ticket_key || null,
        }
      } else if (action === 'visibility') {
        suffix = '/visibility'
        payload = {
          ...version,
          visibility: values.visibility,
          reason: values.reason || '',
        }
      } else if (action === 'edit') {
        method = 'PATCH'
        payload = {
          ...version,
          title: values.title,
          description: values.description,
          issue_type: values.issue_type,
          module: values.module,
          priority: ticket.permissions.assign ? values.priority : undefined,
        }
      } else if (action === 'assignment') {
        suffix = '/assignment'
        payload = {
          ...version,
          agent_token_id:
            values.agent_token_id === 'admin' ? null : values.agent_token_id,
          reason: values.reason || '',
        }
      } else {
        suffix = '/worklogs'
        payload = {
          ...version,
          run_id: key,
          summary: values.summary,
          root_cause: values.root_cause || '',
          changes: values.changes || '',
          code_refs: (values.code_refs || '')
            .split('\n')
            .map((value) => value.trim())
            .filter(Boolean),
          verification: values.verification || '',
          release_status: values.release_status || 'local_verified',
          public_summary: values.public_summary || '',
          public_verification: values.verification_steps || '',
          next_status: values.next_status || null,
        }
      }
      return api<SupportTicket>(
        `${base}/tickets/${ticket.ticket_no}${suffix}`,
        {
          method,
          body: JSON.stringify(payload),
        },
      )
    },
    onSuccess: (updated) => {
      message.success('处理记录已保存')
      onUpdated(updated)
    },
    onError: (error: Error) => message.error(error.message),
  })

  return (
    <Modal
      title={title}
      open
      width={760}
      onCancel={onClose}
      confirmLoading={update.isPending}
      onOk={() => form.submit()}
      okText="保存处理结果"
    >
      <Alert
        type="info"
        showIcon
        title={`${ticket.ticket_no} · 当前版本 ${ticket.revision}`}
        description="保存时会核对版本，处理说明和验收方法将按工单可见范围展示。"
        style={{ marginBottom: 18 }}
      />
      <Form
        form={form}
        layout="vertical"
        onFinish={(values) => update.mutate(values)}
        initialValues={{
          title: ticket.title,
          description: ticket.description,
          issue_type: ticket.issue_type,
          module: ticket.module,
          priority: ticket.priority,
          visibility: ticket.visibility,
          agent_token_id: 'admin',
          release_status: ticket.resolution.release_status || 'local_verified',
        }}
      >
        {action === 'transition' && (
          <>
            <Form.Item
              name="status"
              label="目标状态"
              rules={[{ required: true }]}
            >
              <Select
                placeholder="请选择目标状态"
                options={ticket.permissions.transitions.map((value) => ({
                  value,
                  label: supportStatusLabels[value],
                }))}
              />
            </Form.Item>
            <Form.Item
              name="reason"
              label="原因或需要补充的信息"
              rules={[
                {
                  required: [
                    'closed',
                    'pending',
                    'needs_info',
                    'processing',
                  ].includes(chosenStatus || ''),
                  message: '请填写本次操作原因',
                },
              ]}
            >
              <Input.TextArea rows={3} maxLength={4000} />
            </Form.Item>
            {chosenStatus === 'closed' && (
              <Form.Item
                name="duplicate_ticket_key"
                label="重复反馈编号（适用时填写）"
              >
                <Input placeholder="FB-000001" />
              </Form.Item>
            )}
          </>
        )}
        {action === 'visibility' && (
          <>
            <Form.Item
              name="visibility"
              label="可见范围"
              rules={[{ required: true }]}
            >
              <Select
                options={[
                  { value: 'private', label: '私密' },
                  {
                    value: 'public',
                    label: '公开',
                    disabled:
                      !ticket.permissions.publish &&
                      ticket.visibility === 'private',
                  },
                ]}
              />
            </Form.Item>
            <Form.Item
              name="reason"
              label="调整原因"
              rules={[{ required: base.includes('/admin/') }]}
            >
              <Input.TextArea rows={3} maxLength={4000} />
            </Form.Item>
          </>
        )}
        {action === 'edit' && (
          <>
            <Form.Item
              name="title"
              label="标题"
              rules={[{ required: true }, { max: 120 }]}
            >
              <Input maxLength={120} />
            </Form.Item>
            <Form.Item
              name="description"
              label="内容描述"
              rules={[{ required: true }]}
            >
              <Input.TextArea rows={5} maxLength={10000} />
            </Form.Item>
            <div className="support-form-grid">
              <Form.Item name="issue_type" label="类型">
                <Select
                  options={Object.entries(meta.types).map(([value, label]) => ({
                    value,
                    label,
                  }))}
                />
              </Form.Item>
              <Form.Item name="module" label="模块">
                <Select
                  options={Object.entries(meta.modules).map(
                    ([value, label]) => ({ value, label }),
                  )}
                />
              </Form.Item>
            </div>
            {ticket.permissions.assign && (
              <Form.Item name="priority" label="优先级">
                <Select
                  options={['P0', 'P1', 'P2', 'P3'].map((value) => ({
                    value,
                    label: value,
                  }))}
                />
              </Form.Item>
            )}
          </>
        )}
        {action === 'assignment' && (
          <>
            <Form.Item
              name="agent_token_id"
              label="处理者"
              rules={[{ required: true }]}
            >
              <Select
                options={[
                  { value: 'admin', label: '当前管理员' },
                  ...(agents.data || [])
                    .filter(
                      (row) =>
                        row.permission === 'work' &&
                        !row.revoked_at &&
                        dayjs(row.expires_at).isAfter(dayjs()),
                    )
                    .map((row) => ({
                      value: row.id,
                      label: `${row.name} · Agent`,
                    })),
                ]}
              />
            </Form.Item>
            <Form.Item
              name="reason"
              label="指派或交接原因"
              rules={[{ required: true }]}
            >
              <Input.TextArea rows={3} maxLength={4000} />
            </Form.Item>
          </>
        )}
        {action === 'worklog' && (
          <>
            <Form.Item
              name="summary"
              label="内部处理摘要"
              rules={[{ required: true }]}
            >
              <Input.TextArea rows={3} maxLength={10000} />
            </Form.Item>
            <Form.Item name="root_cause" label="根因或当前证据">
              <Input.TextArea rows={3} maxLength={10000} />
            </Form.Item>
            <Form.Item name="changes" label="修改内容与影响">
              <Input.TextArea rows={3} maxLength={10000} />
            </Form.Item>
            <Form.Item name="code_refs" label="代码、PR 或发布引用">
              <Input.TextArea
                rows={2}
                placeholder="每行一项，可填写 commit、PR 或发布记录"
              />
            </Form.Item>
            <Form.Item
              name="verification"
              label="实际验证结果"
              rules={[{ required: chosenStatus === 'pending_verification' }]}
            >
              <Input.TextArea rows={3} maxLength={10000} />
            </Form.Item>
            <Form.Item name="next_status" label="同时更新状态">
              <Select
                allowClear
                placeholder="仅保存内部记录"
                options={ticket.permissions.transitions
                  .filter((value) =>
                    [
                      'processing',
                      'needs_info',
                      'pending_verification',
                    ].includes(value),
                  )
                  .map((value) => ({
                    value,
                    label: supportStatusLabels[value],
                  }))}
              />
            </Form.Item>
          </>
        )}
        {(chosenStatus === 'pending_verification' || action === 'worklog') && (
          <>
            <Form.Item
              name="public_summary"
              label="公开处理说明"
              rules={[
                {
                  required: ['pending_verification', 'needs_info'].includes(
                    chosenStatus || '',
                  ),
                },
              ]}
            >
              <Input.TextArea rows={3} maxLength={4000} />
            </Form.Item>
            <Form.Item
              name="verification_steps"
              label="成员验收方法"
              rules={[{ required: chosenStatus === 'pending_verification' }]}
            >
              <Input.TextArea rows={3} maxLength={4000} />
            </Form.Item>
            <Form.Item
              name="release_status"
              label="发布或答复状态"
              rules={[{ required: chosenStatus === 'pending_verification' }]}
            >
              <Select options={releaseOptions} />
            </Form.Item>
          </>
        )}
      </Form>
    </Modal>
  )
}
