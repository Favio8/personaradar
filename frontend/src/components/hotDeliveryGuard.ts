export interface HotPreviewTarget {
  target_type: 'chat' | 'user'
  target_id: string
}

export interface HotPreviewRequestToken {
  generation: number
  signature: string
  signal: AbortSignal
}

export function resolveHotPreviewTargets(
  member: boolean,
  targetKeys: string[],
  memberUsers?: Array<{ id: string }>,
): HotPreviewTarget[] {
  if (member) {
    const id = memberUsers?.[0]?.id?.trim()
    return id ? [{ target_type: 'user', target_id: id }] : []
  }
  const seen = new Set<string>()
  const resolved: HotPreviewTarget[] = []
  for (const key of targetKeys) {
    const separator = key.indexOf(':')
    if (separator <= 0) continue
    const target_type = key.slice(0, separator)
    const target_id = key.slice(separator + 1).trim()
    if ((target_type !== 'chat' && target_type !== 'user') || !target_id) continue
    const canonical = `${target_type}:${target_id}`
    if (seen.has(canonical)) continue
    seen.add(canonical)
    resolved.push({ target_type, target_id })
  }
  return resolved
}

export function buildHotPreviewSignature(
  snapshotId: string | undefined,
  eventIds: string[],
  targets: HotPreviewTarget[],
): string {
  return JSON.stringify({
    snapshot_id: snapshotId ?? '',
    event_ids: eventIds,
    targets: targets.map((t) => `${t.target_type}:${t.target_id}`),
  })
}

export function isAbortError(error: unknown): boolean {
  return (
    (typeof DOMException !== 'undefined' && error instanceof DOMException && error.name === 'AbortError') ||
    (typeof error === 'object' && error !== null && (error as { name?: unknown }).name === 'AbortError')
  )
}

/**
 * Guards async preview requests so closing the modal, changing targets/events,
 * or starting a newer preview aborts the previous request and drops stale responses.
 */
export class HotPreviewTracker {
  private generation = 0
  private activeSignature = ''
  private controller: AbortController | null = null

  begin(signature: string): HotPreviewRequestToken {
    this.controller?.abort()
    this.generation += 1
    this.activeSignature = signature
    const controller = new AbortController()
    this.controller = controller
    return { generation: this.generation, signature, signal: controller.signal }
  }

  invalidate(): void {
    this.controller?.abort()
    this.controller = null
    this.generation += 1
    this.activeSignature = ''
  }

  isCurrent(generation: number, currentSignature?: string): boolean {
    if (generation !== this.generation) return false
    if (currentSignature !== undefined && currentSignature !== this.activeSignature) return false
    return true
  }
}
