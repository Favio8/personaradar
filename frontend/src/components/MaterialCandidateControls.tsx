import { useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { App, Button, Space, Tag, Tooltip, Typography } from 'antd'
import { api } from '../api'
import { newRequestKey } from '../requestKey'
import type { LabMaterialItem } from '../types'

interface Candidate {
  status: string
  generation: number
  error?: string | null
  paper_id?: number | null
}
const labels: Record<string, string> = {
  not_submitted: '尚未加入推荐',
  pending: '等待处理',
  processing: '处理中',
  ready: '已进入候选',
  needs_info: '待补充资料',
  scope_paused: '方向已归档，推荐暂停',
  failed: '处理失败',
  stale: '资料已更新，待重提',
  withdrawn: '已撤回候选',
}

export default function MaterialCandidateControls({
  material,
  member,
  writable,
}: {
  material: LabMaterialItem
  member: boolean
  writable: boolean
}) {
  const { message } = App.useApp()
  const queryClient = useQueryClient()
  const prefix = `/api/${member ? 'member' : 'admin'}`
  const base = `${prefix}/lab-directions/${material.direction_id}/materials/${material.id}/candidate`
  const pendingRequest = useRef<{ signature: string; key: string } | null>(null)
  const meta = useQuery({
    queryKey: ['research-updates-meta', member],
    queryFn: () => api<{ candidates_enabled: boolean }>(`${prefix}/research-updates/meta`),
  })
  const enabled =
    Boolean(meta.data?.candidates_enabled) && ['paper', 'blog', 'news'].includes(material.kind)
  const state = useQuery({
    queryKey: ['material-candidate', member, material.id, material.updated_at],
    queryFn: () => api<Candidate>(base),
    enabled,
    refetchInterval: (query) =>
      ['pending', 'processing'].includes(query.state.data?.status ?? '') ? 3000 : false,
  })
  const command = useMutation({
    mutationFn: (withdraw: boolean) => {
      const signature = `${withdraw}:${state.data?.generation ?? 0}:${material.updated_at}`
      if (pendingRequest.current?.signature !== signature)
        pendingRequest.current = { signature, key: newRequestKey() }
      return api<Candidate>(base, {
        method: withdraw ? 'DELETE' : 'POST',
        body: JSON.stringify({
          request_key: pendingRequest.current!.key,
          expected_revision: state.data?.generation ?? 0,
          expected_material_updated_at: material.updated_at,
        }),
      })
    },
    onSuccess: (_data, withdraw) => {
      pendingRequest.current = null
      message.success(withdraw ? '已撤回推荐候选' : '已提交，完成相关性和质量检查后参与推荐')
      queryClient.invalidateQueries({ queryKey: ['material-candidate'] })
    },
    onError: (error: Error) => {
      message.error(error.message)
      state.refetch()
    },
  })
  if (!enabled) return null
  const busy = ['pending', 'processing'].includes(state.data?.status ?? '')
  return (
    <Space orientation="vertical" size={4}>
      {state.isError ? (
        <Typography.Text type="danger">候选状态读取失败</Typography.Text>
      ) : (
        <Tag color={state.data?.status === 'ready' ? 'green' : 'default'}>
          {labels[state.data?.status ?? 'not_submitted'] ?? state.data?.status}
        </Tag>
      )}
      {state.data?.error && <Typography.Text type="warning">{state.data.error}</Typography.Text>}
      {material.can_edit && writable && (
        <Space wrap>
          <Tooltip title="仅向本方向负责人和有效加入成员推荐，并执行相关性与原资料权限检查">
            <Button
              size="small"
              disabled={busy || state.isPending || state.isError || state.data?.status === 'ready'}
              loading={command.isPending && !command.variables}
              onClick={() => command.mutate(false)}
            >
              {['failed', 'needs_info', 'stale'].includes(state.data?.status ?? '')
                ? '补齐后重试候选'
                : '加入推荐候选'}
            </Button>
          </Tooltip>
          {state.data && !['not_submitted', 'withdrawn'].includes(state.data.status) && (
            <Button
              size="small"
              loading={command.isPending && command.variables}
              onClick={() => command.mutate(true)}
            >
              撤回候选
            </Button>
          )}
        </Space>
      )}
    </Space>
  )
}
