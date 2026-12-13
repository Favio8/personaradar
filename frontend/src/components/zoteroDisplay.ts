import { api } from '../api'
import type { ZoteroCollection, ZoteroCollectionsResponse, ZoteroExportReceipt, ZoteroExportStatus, ZoteroMode, ZoteroWebPdfStrategy } from '../types'

export function zoteroModeLabel(mode: ZoteroMode): string {
  return { disabled: '已关闭', local: '本地桌面端', web: 'Zotero Web API' }[mode]
}

export function zoteroWebPdfStrategyLabel(strategy: ZoteroWebPdfStrategy): string {
  return {
    zotero_storage: 'Zotero 官方云存储（默认）',
    webdav: 'WebDAV 直传（与 Zotero WebDAV 同步互通）',
    linked_url: '仅保存公开 PDF 链接（不占云空间）',
    skip: '仅保存条目与笔记（跳过 PDF）',
  }[strategy]
}

const reasons: Record<string, string> = {
  zotero_disabled: 'Zotero 入库已关闭。',
  desktop_offline: '无法连接本地 Zotero，请打开桌面端后重试。',
  local_api_disabled: 'Zotero 已启动。请在 Zotero → 设置 → 高级中开启「允许本机上的其他应用程序与 Zotero 通信」，然后重新检测。',
  unauthorized: '尚未取得 Zotero 授权，请检查连接设置。',
  no_write_permission: '当前 Zotero 库或文件夹没有写入权限。',
  collection_not_found: '目标文件夹不存在，请重新选择。',
  unsupported_local_write: '当前版本支持本地读取。写入指定文件夹需要 Zotero 10+ 授权，或在设置中启用 Web API。',
  version_conflict: 'Zotero 条目版本已变化，请刷新后重试。',
  readback_mismatch: '写入后的回读结果不一致，请检查 Zotero 条目和笔记。',
  queue_unavailable: '导出队列不可用，请稍后重试。',
  upstream_error: 'Zotero 服务请求失败，请稍后重试。',
  webdav_unconfigured: '请先在 Zotero 设置中完善 WebDAV 地址、用户名和密码。',
  webdav_invalid_url: 'WebDAV 地址无效，请使用公网 HTTPS 地址。',
  webdav_unauthorized: 'WebDAV 认证失败，请核对用户名与应用密码。',
  webdav_forbidden: 'WebDAV 拒绝访问，请检查目录写权限。',
  webdav_not_found: 'WebDAV 目录路径不存在，请核对地址。',
  webdav_quota: 'WebDAV 存储空间不足或文件超出大小限制。',
  webdav_error: 'WebDAV 上传失败，请稍后重试。',
}

export function zoteroReasonText(reasonCode: string | null | undefined, fallback?: string | null): string | null {
  return (reasonCode && reasons[reasonCode]) || fallback || reasonCode || null
}

const EXPORT_STATUS_META: Record<ZoteroExportStatus, { label: string; color: string; active: boolean }> = {
  queued: { label: '排队中', color: 'processing', active: true },
  running: { label: '写入中', color: 'processing', active: true },
  succeeded: { label: '已入库', color: 'success', active: false },
  partial: { label: '部分成功（待补笔记）', color: 'warning', active: false },
  failed: { label: '入库失败', color: 'error', active: false },
}

export function zoteroExportStatusMeta(status: ZoteroExportStatus | string) {
  return EXPORT_STATUS_META[status as ZoteroExportStatus] ?? {
    label: status ? `状态未知（${status}）` : '状态未知',
    color: 'default',
    active: false,
  }
}

export const ZOTERO_EXPORT_STALE_MS = 10 * 60 * 1000

export function isZoteroExportStale(
  receipt: Pick<ZoteroExportReceipt, 'status' | 'created_at'>,
  now: number = Date.now(),
): boolean {
  if (!zoteroExportStatusMeta(receipt.status).active) return false
  const created = Date.parse(receipt.created_at)
  return Number.isFinite(created) && now - created > ZOTERO_EXPORT_STALE_MS
}

export function isZoteroExportActive(
  receipt: Pick<ZoteroExportReceipt, 'status' | 'created_at'>,
  now: number = Date.now(),
): boolean {
  return zoteroExportStatusMeta(receipt.status).active && !isZoteroExportStale(receipt, now)
}

export function buildZoteroExportInit(collectionKey: string | undefined, idempotencyKey: string, recommendationId?: number): RequestInit {
  const init: RequestInit = { method: 'POST', headers: { 'Idempotency-Key': idempotencyKey } }
  const target = collectionKey?.trim()
  if (target || recommendationId !== undefined) init.body = JSON.stringify({
    collection_key: target || undefined, recommendation_id: recommendationId,
  })
  return init
}

export function latestExportByPaper(items: ZoteroExportReceipt[]): Record<number, ZoteroExportReceipt> {
  const latest: Record<number, ZoteroExportReceipt> = {}
  for (const item of items) {
    if (!latest[item.paper_id] || Date.parse(item.created_at) > Date.parse(latest[item.paper_id].created_at)) {
      latest[item.paper_id] = item
    }
  }
  return latest
}

export async function loadZoteroCollections(): Promise<ZoteroCollectionsResponse> {
  return fetchZoteroCollections(false)
}

export async function refreshZoteroCollections(): Promise<ZoteroCollectionsResponse> {
  return fetchZoteroCollections(true)
}

async function fetchZoteroCollections(forceRefresh: boolean): Promise<ZoteroCollectionsResponse> {
  const url = '/api/member/zotero/collections'
  const first = await api<ZoteroCollectionsResponse>(forceRefresh ? `${url}?refresh=true` : url)
  if (!first.can_read || first.page_size <= 0) return first
  const items = [...first.items]
  for (let page = 2; page <= Math.ceil(first.total / first.page_size); page++) {
    const next = await api<ZoteroCollectionsResponse>(`${url}?page=${page}`)
    if (next.reason_code && !next.can_read) return next
    items.push(...next.items)
  }
  return { ...first, items }
}

export function collectionOptions(items: ZoteroCollection[]) {
  return items.map(item => ({
    value: item.key, label: item.can_write ? item.path : `${item.path}（只读）`, disabled: !item.can_write,
  }))
}

interface CollectionNode {
  value: string
  title: string
  path: string
  disabled: boolean
  children: CollectionNode[]
}

export function zoteroCollectionTree(items: ZoteroCollection[]): CollectionNode[] {
  const nodes = new Map<string, CollectionNode>(items.map(item => [item.key, {
    value: item.key,
    title: item.name,
    path: item.path,
    disabled: !item.can_write,
    children: [],
  }]))
  const roots: CollectionNode[] = []
  for (const item of items) {
    const node = nodes.get(item.key)!
    const parent = item.parent_key && nodes.get(item.parent_key)
    if (parent && parent.value !== node.value) {
      parent.children.push(node)
    } else {
      roots.push(node)
    }
  }
  return roots
}
