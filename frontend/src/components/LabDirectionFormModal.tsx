import { useEffect } from 'react'
import { Form, Input, Modal, Select } from 'antd'
import type { LabDirectionItem, MemberAccount } from '../types'

interface DirectionFormValues {
  name: string
  description: string
  owner_account_id?: number
}

export default function LabDirectionFormModal({
  open,
  direction,
  mode,
  requireOwner = false,
  owners = [],
  loading,
  onCancel,
  onSubmit,
  titleOverride,
}: {
  open: boolean
  direction?: LabDirectionItem | null
  mode: 'admin' | 'member'
  requireOwner?: boolean
  owners?: MemberAccount[]
  loading?: boolean
  onCancel: () => void
  onSubmit: (values: DirectionFormValues) => void
  titleOverride?: string
}) {
  const [form] = Form.useForm<DirectionFormValues>()

  useEffect(() => {
    if (!open) return
    form.resetFields()
    if (direction) {
      form.setFieldsValue({
        name: direction.name,
        description: direction.description,
        owner_account_id: direction.owner_account_id ?? undefined,
      })
    }
  }, [direction, form, open])

  const title = titleOverride ?? (direction
    ? mode === 'admin'
      ? '编辑课题组方向'
      : '编辑方向'
    : mode === 'admin'
      ? '新建课题组方向'
      : '提交新方向')

  return (
    <Modal
      open={open}
      title={title}
      okText="保存"
      cancelText="取消"
      confirmLoading={loading}
      onCancel={onCancel}
      onOk={() => form.submit()}
      destroyOnClose
    >
      <Form form={form} layout="vertical" onFinish={onSubmit} requiredMark="optional">
        <Form.Item
          name="name"
          label="方向名称"
          rules={[
            { required: true, message: '请输入方向名称' },
            { min: 2, max: 160, message: '名称需为 2–160 个字符' },
          ]}
        >
          <Input showCount maxLength={160} placeholder="例如：具身智能、AI for Science" />
        </Form.Item>
        <Form.Item
          name="description"
          label="方向简介"
          rules={[
            { required: true, message: '请填写方向简介' },
            { min: 20, max: 2000, message: '简介需为 20–2000 个字符' },
          ]}
        >
          <Input.TextArea
            rows={6}
            showCount
            maxLength={2000}
            placeholder="说明该方向关注的问题、方法与代表性工作，便于组员判断资料归属"
          />
        </Form.Item>
        {mode === 'admin' && (
          <Form.Item
            name="owner_account_id"
            label="方向负责人"
            rules={requireOwner ? [{ required: true, message: '请指派方向负责人' }] : []}
            extra="每个方向应由一名博士负责维护资料"
          >
            <Select
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder="选择成员账号"
              options={owners
                .filter((owner) => owner.enabled)
                .map((owner) => ({
                  value: owner.id,
                  label: `${owner.display_name || owner.member_name || owner.username}（${owner.username}）`,
                }))}
            />
          </Form.Item>
        )}
      </Form>
    </Modal>
  )
}
