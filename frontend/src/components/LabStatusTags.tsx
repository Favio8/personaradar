import { Tag, Tooltip } from 'antd'
import type {
  LabDirectionStatus,
  LabMaterialAi,
  LabMaterialKind,
  LabMaterialProcessing,
} from '../types'

const labDirectionStatusMeta: Record<LabDirectionStatus, { color: string; label: string }> = {
  pending: { color: 'orange', label: '待审批' },
  active: { color: 'green', label: '进行中' },
  rejected: { color: 'red', label: '已驳回' },
  withdrawn: { color: 'default', label: '已撤回' },
  archived: { color: 'default', label: '已归档' },
}

const labMaterialKindMeta: Record<LabMaterialKind, { color: string; label: string }> = {
  paper: { color: 'blue', label: '论文' },
  blog: { color: 'purple', label: '博客' },
  news: { color: 'orange', label: '新闻' },
  report: { color: 'cyan', label: '报告' },
  other: { color: 'default', label: '其他' },
}

const processingMeta: Record<LabMaterialProcessing, { color: string; label: string }> = {
  uploaded: { color: 'blue', label: '排队解析' },
  extracting: { color: 'processing', label: '解析中' },
  ready: { color: 'green', label: '已就绪' },
  failed: { color: 'red', label: '解析失败' },
}

const aiMeta: Record<LabMaterialAi, { color: string; label: string }> = {
  pending: { color: 'default', label: '摘要排队' },
  running: { color: 'processing', label: '摘要生成中' },
  succeeded: { color: 'green', label: '已摘要' },
  failed: { color: 'red', label: '摘要失败' },
  skipped: { color: 'default', label: '无需摘要' },
}

export function LabDirectionStatusTag({ status }: { status: LabDirectionStatus }) {
  const item = labDirectionStatusMeta[status] ?? { color: 'default', label: status }
  return <Tag color={item.color}>{item.label}</Tag>
}

export function LabMaterialKindTag({ kind }: { kind: LabMaterialKind }) {
  const item = labMaterialKindMeta[kind] ?? { color: 'default', label: kind }
  return <Tag color={item.color}>{item.label}</Tag>
}

export function LabMaterialStatusTag({
  processing,
  ai,
  error,
}: {
  processing: LabMaterialProcessing
  ai: LabMaterialAi
  error?: string | null
}) {
  const item = processingMeta[processing] ?? { color: 'default', label: processing }
  return (
    <span>
      <Tooltip title={error || undefined}>
        <Tag color={item.color}>{item.label}</Tag>
      </Tooltip>
      {processing === 'ready' && ai !== 'succeeded' && ai !== 'skipped' && (
        <Tooltip title={error || aiMeta[ai]?.label}>
          <Tag color={aiMeta[ai]?.color ?? 'default'}>{aiMeta[ai]?.label ?? ai}</Tag>
        </Tooltip>
      )}
    </span>
  )
}
