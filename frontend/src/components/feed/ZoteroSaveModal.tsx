import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { Alert, App, Button, Modal, Space, Spin, TreeSelect, Typography } from 'antd'
import { api } from '../../api'
import { serviceWaitText } from '../../desktopBridge'
import { newRequestKey } from '../../requestKey'
import type { ZoteroExportReceipt } from '../../types'
import { useWorkspaceRuntime } from '../workspaceRuntime'
import { buildZoteroExportInit, loadZoteroCollections, zoteroCollectionTree, zoteroReasonText } from '../zoteroDisplay'

export interface ZoteroTarget {
  paperId: number
  recommendationId: number
  title: string
  /** The latest receipt for this paper, so a retry goes back to the same collection. */
  receipt?: ZoteroExportReceipt
}

/** Collection picker for one paper. Mirrors the export flow of the classic paper cards. */
export default function ZoteroSaveModal({ target, onClose }: { target: ZoteroTarget; onClose: () => void }) {
  const { message } = App.useApp()
  const client = useQueryClient()
  const [collectionKey, setCollectionKey] = useState<string>()
  const collections = useQuery({ queryKey: ['zotero-collections'], queryFn: loadZoteroCollections, retry: false })
  const library = collections.data
  const folders = library?.items ?? []
  const receipt = target.receipt
  const retryKey = receipt?.retryable && receipt.mode === library?.mode && receipt.library_id === library?.library_id
    ? receipt.collection_key : undefined
  const destinationKey = collectionKey ?? retryKey ?? library?.default_collection_key
  const selectedFolder = folders.find(folder => folder.key === destinationKey && folder.can_write)
  const archiveWait = serviceWaitText(useWorkspaceRuntime(), 'interactive')
  const canSave = Boolean(!archiveWait && library?.can_write && selectedFolder && !collections.isFetching && !collections.isError)
  const connectionIssue = collections.error?.message
    ?? zoteroReasonText(library?.reason_code, library?.error_message)
    ?? '当前资料库没有可写权限。'
  const store = useMutation({
    mutationFn: (key: string) => api<ZoteroExportReceipt>(`/api/member/papers/${target.paperId}/zotero`,
      buildZoteroExportInit(key, newRequestKey(), target.recommendationId)),
    onSuccess: saved => {
      client.setQueryData<{ items: ZoteroExportReceipt[] }>(['zotero-exports'], old => ({
        items: [saved, ...(old?.items ?? []).filter(item => item.export_id !== saved.export_id)],
      }))
      onClose()
    },
    onError: error => void message.error(error.message),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ['zotero-exports'] })
      void client.invalidateQueries({ queryKey: ['portal-recommendations'] })
    },
  })

  return <Modal title="存入 Zotero" open okText="保存到所选分类" cancelText="取消"
    confirmLoading={store.isPending}
    okButtonProps={{ disabled: !canSave, title: archiveWait }}
    cancelButtonProps={{ disabled: store.isPending }}
    closable={!store.isPending}
    maskClosable={!store.isPending}
    onCancel={() => { if (!store.isPending) onClose() }}
    onOk={() => { if (canSave && selectedFolder) store.mutate(selectedFolder.key) }}>
    <p className="zotero-destination-title">{target.title}</p>
    <Typography.Paragraph type="secondary">有可核验全文时，同步保存 PDF 附件。</Typography.Paragraph>
    {collections.isPending ? <Spin /> : library?.can_write && !collections.isError ? <>
      <TreeSelect aria-label="Zotero 目标分类" placeholder="选择分类或子分类" style={{ width: '100%' }}
        treeData={zoteroCollectionTree(folders)} showSearch={{ treeNodeFilterProp: 'path' }} treeLine
        value={selectedFolder?.key} onChange={setCollectionKey} loading={collections.isFetching}
        notFoundContent="没有找到 Zotero 分类" />
      {selectedFolder && <p className="zotero-destination-path">{selectedFolder.path}</p>}
    </> : <Alert type="warning" showIcon title={connectionIssue} />}
    <Space wrap className="zotero-destination-actions">
      <Button size="small" onClick={() => void collections.refetch()} loading={collections.isFetching}>刷新分类</Button>
      <Link to="/settings?tab=connections" onClick={onClose}>Zotero 连接设置</Link>
    </Space>
  </Modal>
}
