import { useEffect, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import {
  Alert,
  App,
  Button,
  Collapse,
  DatePicker,
  Form,
  Input,
  Modal,
  Radio,
  Select,
  Space,
  Tag,
  Typography,
} from 'antd'
import type { Dayjs } from 'dayjs'
import { api } from '../api'
import type {
  SupportContext,
  SupportMeta,
  SupportTicket,
} from '../supportTypes'
import { supportModule } from '../supportTypes'
import SupportUpload from './SupportUpload'
import { useSupportUpload } from '../hooks/useSupportUpload'

interface TicketValues {
  title: string
  description: string
  issue_type: string
  module: string
  visibility: string
  reproduction?: string
  expected_result?: string
  actual_result?: string
  ref_kind?: string
  ref_id?: string
  occurred_at?: Dayjs
}

export default function SupportCreateModal({
  base,
  meta,
  context,
  onClose,
  onCreated,
}: {
  base: string
  meta: SupportMeta
  context: SupportContext
  onClose: () => void
  onCreated: (ticket: SupportTicket) => void
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm<TicketValues>()
  const visibility = Form.useWatch('visibility', form) ?? 'public'
  const [sessionId, setSessionId] = useState<string>()
  const [sessionError, setSessionError] = useState('')
  const [generation, setGeneration] = useState(0)
  const [preview, setPreview] = useState<SupportContext | null>(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const files = useSupportUpload(base, sessionId, meta)

  useEffect(() => {
    let active = true
    api<{ id: string }>(`${base}/upload-sessions`, {
      method: 'POST',
      body: '{}',
    })
      .then((value) => {
        if (active) setSessionId(value.id)
      })
      .catch((error: Error) => {
        if (active) setSessionError(error.message)
      })
    return () => {
      active = false
    }
  }, [base, generation])

  function makeContext(values: TicketValues): SupportContext {
    return {
      ...context,
      occurred_at: values.occurred_at?.toISOString(),
      resource_refs: values.ref_id
        ? [{ kind: values.ref_kind || 'paper', id: values.ref_id.trim() }]
        : [],
    }
  }

  async function showPreview() {
    setPreviewLoading(true)
    try {
      const value = await api<SupportContext>(`${base}/context-preview`, {
        method: 'POST',
        body: JSON.stringify(makeContext(form.getFieldsValue())),
      })
      setPreview(value)
      return value
    } finally {
      setPreviewLoading(false)
    }
  }

  const create = useMutation({
    mutationFn: async (values: TicketValues) => {
      if (!sessionId) throw new Error('上传会话正在准备，请稍后提交')
      if (files.blocking)
        throw new Error('请等待附件上传，或重试、移除失败的文件')
      const validatedContext = await showPreview()
      return api<SupportTicket>(`${base}/tickets`, {
        method: 'POST',
        body: JSON.stringify({
          upload_session_id: sessionId,
          title: values.title,
          description: values.description,
          issue_type: values.issue_type,
          module: values.module,
          visibility: values.visibility,
          reproduction: values.reproduction || '',
          expected_result: values.expected_result || '',
          actual_result: values.actual_result || '',
          attachment_ids: files.ids,
          context: {
            ...makeContext(values),
            page_path: validatedContext.page_path,
          },
        }),
      })
    },
    onSuccess: (ticket) => {
      message.success(`已提交 ${ticket.ticket_no}`)
      onCreated(ticket)
    },
    onError: (error: Error) => message.error(error.message),
  })

  return (
    <Modal
      title="提交问题或建议"
      open
      width={800}
      onCancel={onClose}
      footer={
        <Space>
          <Button onClick={onClose}>取消</Button>
          <Button
            type="primary"
            loading={create.isPending}
            disabled={!sessionId || files.blocking}
            onClick={() => form.submit()}
          >
            提交反馈
          </Button>
        </Space>
      }
    >
      <div onPaste={files.paste}>
        <Alert
          showIcon
          type={visibility === 'public' ? 'info' : 'warning'}
          title={
            visibility === 'public'
              ? '公开反馈面向本部署所有已登录、启用的成员'
              : '私密反馈由本人、管理员和获授权 Agent 查看'
          }
          description="请在提交前确认正文、截图和关联信息的可见范围。"
          style={{ marginBottom: 18 }}
        />
        {!!sessionError && (
          <Alert
            type="error"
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
          onFinish={(values) => create.mutate(values)}
          initialValues={{
            issue_type: 'bug',
            module: supportModule(context.page_path),
            visibility: 'public',
            ref_kind: context.resource_refs?.[0]?.kind || 'paper',
            ref_id: context.resource_refs?.[0]?.id,
          }}
        >
          <div className="support-form-grid">
            <Form.Item name="issue_type" label="反馈类型">
              <Select
                options={Object.entries(meta.types).map(([value, label]) => ({
                  value,
                  label,
                }))}
              />
            </Form.Item>
            <Form.Item name="module" label="所属模块">
              <Select
                options={Object.entries(meta.modules).map(([value, label]) => ({
                  value,
                  label,
                }))}
              />
            </Form.Item>
          </div>
          <Form.Item
            name="title"
            label="标题"
            rules={[
              {
                required: true,
                whitespace: true,
                message: '请简要描述问题或建议',
              },
              { max: 120 },
            ]}
          >
            <Input
              maxLength={120}
              showCount
              placeholder="例如 推荐论文与研究方向关联较低"
            />
          </Form.Item>
          <Form.Item
            name="description"
            label="内容描述"
            rules={[
              {
                required: true,
                whitespace: true,
                message: '请说明发生了什么或希望怎样改进',
              },
            ]}
          >
            <Input.TextArea
              rows={5}
              maxLength={10000}
              showCount
              placeholder="描述问题、发生时间、影响，或说明你的建议"
            />
          </Form.Item>
          <Collapse
            ghost
            items={[
              {
                key: 'details',
                label: '补充复现步骤与关联信息',
                children: (
                  <>
                    <Form.Item name="occurred_at" label="问题发生时间（可选）">
                      <DatePicker showTime style={{ width: '100%' }} />
                    </Form.Item>
                    <Form.Item name="reproduction" label="复现步骤">
                      <Input.TextArea rows={3} maxLength={10000} />
                    </Form.Item>
                    <div className="support-form-grid">
                      <Form.Item name="expected_result" label="预期结果">
                        <Input.TextArea rows={2} maxLength={10000} />
                      </Form.Item>
                      <Form.Item name="actual_result" label="实际结果">
                        <Input.TextArea rows={2} maxLength={10000} />
                      </Form.Item>
                    </div>
                    <div className="support-form-grid">
                      <Form.Item name="ref_kind" label="关联类型">
                        <Select
                          options={[
                            { value: 'paper', label: '论文' },
                            { value: 'recommendation', label: '推荐记录' },
                            { value: 'topic', label: '主题报告' },
                            { value: 'direction', label: '课题组方向' },
                          ]}
                        />
                      </Form.Item>
                      <Form.Item name="ref_id" label="关联编号">
                        <Input placeholder="可选，填写编号后预览" />
                      </Form.Item>
                    </div>
                    <Button
                      loading={previewLoading}
                      onClick={() => {
                        void showPreview().catch((error) =>
                          message.error((error as Error).message),
                        )
                      }}
                    >
                      预览关联信息
                    </Button>
                    {!!preview && (
                      <div style={{ marginTop: 10 }}>
                        <Tag>{preview.page_path || '当前门户'}</Tag>
                        {preview.resource_refs?.map((ref) => (
                          <Tag key={`${ref.kind}-${ref.id}`}>
                            {ref.label || ref.id}
                          </Tag>
                        ))}
                        <Typography.Paragraph type="secondary">
                          浏览器 {context.browser || '未记录'}，视口{' '}
                          {context.viewport_width} × {context.viewport_height}。
                          后端版本 {meta.release}，前端版本{' '}
                          {context.frontend_release || '未记录'}。
                        </Typography.Paragraph>
                      </div>
                    )}
                  </>
                ),
              },
            ]}
          />
          <Form.Item label="截图与附件">
            <SupportUpload control={files} sessionId={sessionId} meta={meta} />
          </Form.Item>
          <Form.Item name="visibility" label="可见范围">
            <Radio.Group
              options={[
                { value: 'public', label: '公开' },
                { value: 'private', label: '私密' },
              ]}
            />
          </Form.Item>
          <Typography.Text type="secondary">
            来源页面 {context.page_path || '门户'}
            。提交成功后可在详情查看处理进度与通知状态。
          </Typography.Text>
        </Form>
      </div>
    </Modal>
  )
}
