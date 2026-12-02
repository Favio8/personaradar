import { useState } from 'react'
import { Button, Drawer, Input, Modal, Space, Tag, Typography } from 'antd'
import { DeleteOutlined, ReloadOutlined } from '@ant-design/icons'

const statusMap: Record<string, { color: string; text: string }> = {
  healthy: { color: 'success', text: '正常' },
  offline: { color: 'error', text: '离线' },
  enabled: { color: 'success', text: '启用' },
  disabled: { color: 'default', text: '停用' },
  pending: { color: 'warning', text: '等待中' },
  running: { color: 'processing', text: '运行中' },
  cancel_requested: { color: 'warning', text: '取消中' },
  cancelled: { color: 'default', text: '已取消' },
  completed: { color: 'success', text: '已完成' },
  success: { color: 'success', text: '成功' },
  failed: { color: 'error', text: '失败' },
  skipped: { color: 'default', text: '已跳过' },
  received: { color: 'processing', text: '已接收' },
  selected: { color: 'processing', text: '待推送' },
  pushed: { color: 'success', text: '已推送' },
  ready: { color: 'processing', text: '已选出' },
  no_match: { color: 'default', text: '暂无匹配' },
  rate_limited: { color: 'orange', text: '频控延迟' },
  night_queued: { color: 'purple', text: '夜间排队' },
}

export function StatusTag({ status }: { status: string }) {
  const item = statusMap[status] ?? { color: 'default', text: status || '未知' }
  return <Tag color={item.color}>{item.text}</Tag>
}

export const sentimentTags: Record<string, { color: string; label: string }> = {
  positive: { color: 'green', label: '看好' },
  negative: { color: 'red', label: '不看好' },
  neutral: { color: 'default', label: '中性' },
}

export function PageTitle({
  title,
  description,
  extra,
}: {
  title: string
  description?: string
  extra?: React.ReactNode
}) {
  return (
    <div className="page-title">
      <div>
        <Typography.Title level={2}>{title}</Typography.Title>
        {description && <Typography.Text type="secondary">{description}</Typography.Text>}
      </div>
      {extra && <Space>{extra}</Space>}
    </div>
  )
}

export function RefreshButton({ onClick, loading }: { onClick: () => void; loading?: boolean }) {
  return (
    <Button icon={<ReloadOutlined />} onClick={onClick} loading={loading} title="刷新数据">
      刷新
    </Button>
  )
}

export function DangerConfirm({
  open,
  title,
  description,
  expected,
  loading,
  onCancel,
  onConfirm,
}: {
  open: boolean
  title: string
  description: string
  expected: string
  loading?: boolean
  onCancel: () => void
  onConfirm: () => void
}) {
  const [value, setValue] = useState('')
  return (
    <Modal
      open={open}
      title={title}
      onCancel={() => {
        setValue('')
        onCancel()
      }}
      footer={[
        <Button key="cancel" onClick={onCancel}>取消</Button>,
        <Button
          key="delete"
          danger
          type="primary"
          icon={<DeleteOutlined />}
          disabled={value !== expected}
          loading={loading}
          onClick={onConfirm}
        >
          永久删除
        </Button>,
      ]}
    >
      <Typography.Paragraph type="secondary">{description}</Typography.Paragraph>
      <Typography.Paragraph>
        请输入 <Typography.Text code>{expected}</Typography.Text> 确认：
      </Typography.Paragraph>
      <Input value={value} onChange={(event) => setValue(event.target.value)} autoFocus />
    </Modal>
  )
}

export function JsonDrawer({
  title,
  value,
  open,
  onClose,
}: {
  title: string
  value: unknown
  open: boolean
  onClose: () => void
}) {
  return (
    <Drawer title={title} open={open} onClose={onClose} width={640}>
      <pre className="json-view">{JSON.stringify(value, null, 2)}</pre>
    </Drawer>
  )
}
