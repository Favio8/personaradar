export function normalizeReleaseNotes(raw?: string | null): string {
  if (!raw) return ''
  const lines = raw.replace(/\r\n?/g, '\n').split('\n')
  while (lines.length && !lines[0].trim()) lines.shift()
  while (lines.length && !lines[lines.length - 1].trim()) lines.pop()
  if (!lines.length) return ''

  let minIndent = Infinity
  for (const line of lines) {
    if (!line.trim()) continue
    const match = line.match(/^[ \t]+/)
    const indent = match ? match[0].length : 0
    if (indent < minIndent) minIndent = indent
  }
  if (!Number.isFinite(minIndent) || minIndent === 0) {
    return lines.join('\n')
  }
  return lines.map(line => (line.trim() ? line.slice(minIndent) : '')).join('\n')
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let value = bytes
  let idx = 0
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024
    idx += 1
  }
  const decimals = idx === 0 ? 0 : idx >= 3 ? 2 : 1
  return `${value.toFixed(decimals)} ${units[idx]}`
}

export function formatSpeed(speedBps?: number | null): string {
  if (!speedBps || !Number.isFinite(speedBps) || speedBps <= 0) return ''
  return `${formatBytes(speedBps)}/s`
}
