import { useEffect, useState } from 'react'
import { App, Form, Input, InputNumber, Modal, Select, Space } from 'antd'
import { api } from '../api'
import type { LabMaterialItem, LabMaterialPatchPayload } from '../types'

const kindOptions = [
  { value: 'paper', label: '论文' },
  { value: 'blog', label: '博客' },
  { value: 'news', label: '新闻' },
  { value: 'report', label: '报告' },
  { value: 'other', label: '其他' },
]

interface Values {
  kind: LabMaterialPatchPayload['kind']
  title: string
  authors?: string[]
  year?: number
  venue?: string
  doi?: string
  url?: string
  abstract?: string
  excerpt?: string
  summary_zh?: string
  tags?: string[]
}

export default function MaterialEditModal({
  open,
  directionId,
  member,
  material,
  onClose,
  onSaved,
}: {
  open: boolean
  directionId: number
  member: boolean
  material: LabMaterialItem | null
  onClose: () => void
  onSaved: () => void
}) {
  const { message } = App.useApp()
  const [saving, setSaving] = useState(false)
  const [form] = Form.useForm<Values>()

  useEffect(() => {
    if (!open || !material) return
    form.setFieldsValue({
      kind: material.kind,
      title: material.title,
      authors: material.authors,
      year: material.year ?? undefined,
      venue: material.venue ?? undefined,
      doi: material.doi ?? undefined,
      url: material.url ?? undefined,
      abstract: material.abstract ?? undefined,
      excerpt: material.excerpt ?? undefined,
      summary_zh: material.summary_zh ?? undefined,
      tags: material.tags,
    })
  }, [form, material, open])

  const submit = async (values: Values) => {
    if (!material) return
    setSaving(true)
    try {
      await api(`/api/${member ? 'member' : 'admin'}/lab-directions/${directionId}/materials/${material.id}`, {
        method: 'PATCH',
        body: JSON.stringify(values),
      })
      message.success('资料已更新')
      onSaved()
      onClose()
    } catch (error) {
      message.error((error as Error).message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open={open}
      title="编辑资料"
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      onCancel={onClose}
      onOk={() => form.submit()}
      width={720}
      destroyOnClose
    >
      <Form form={form} layout="vertical" onFinish={submit} requiredMark="optional">
        <Form.Item name="title" label="标题" rules={[{ required: true, message: '请输入标题' }]}>
          <Input maxLength={1000} />
        </Form.Item>
        <Space style={{ width: '100%' }} size={12}>
          <Form.Item name="kind" label="类型" style={{ minWidth: 160 }}>
            <Select options={kindOptions} />
          </Form.Item>
          <Form.Item name="year" label="年份">
            <InputNumber min={1900} max={2100} style={{ width: 120 }} />
          </Form.Item>
          <Form.Item name="venue" label="期刊/会议/站点" style={{ flex: 1 }}>
            <Input />
          </Form.Item>
        </Space>
        <Form.Item name="authors" label="作者">
          <Select mode="tags" tokenSeparators={[',', '，', ';', '；']} />
        </Form.Item>
        <Space style={{ width: '100%' }} size={12}>
          <Form.Item name="doi" label="DOI" style={{ flex: 1 }}>
            <Input />
          </Form.Item>
          <Form.Item name="url" label="原文链接" style={{ flex: 1 }}>
            <Input />
          </Form.Item>
        </Space>
        <Form.Item name="abstract" label="摘要/说明">
          <Input.TextArea rows={5} maxLength={20000} showCount />
        </Form.Item>
        <Form.Item name="excerpt" label="正文摘录（用于 AI）">
          <Input.TextArea rows={3} maxLength={6000} showCount />
        </Form.Item>
        <Form.Item name="summary_zh" label="中文摘要">
          <Input.TextArea rows={2} maxLength={1000} showCount />
        </Form.Item>
        <Form.Item name="tags" label="标签">
          <Select mode="tags" tokenSeparators={[',', '，']} />
        </Form.Item>
      </Form>
    </Modal>
  )
}
