import { describe, expect, it } from 'vitest'
import { formatBytes, formatSpeed, normalizeReleaseNotes } from './desktopUpdateFormat'

describe('desktopUpdateFormat', () => {
  it('dedents indented markdown release notes and normalizes line endings', () => {
    const raw = '\r\n    ## 更新亮点\r\n\r\n    - **精读增强**\r\n      - 支持表格裁剪\r\n\r\n'
    expect(normalizeReleaseNotes(raw)).toBe('## 更新亮点\n\n- **精读增强**\n  - 支持表格裁剪')
  })

  it('returns empty string for empty or null release notes', () => {
    expect(normalizeReleaseNotes(null)).toBe('')
    expect(normalizeReleaseNotes('   \n\t  ')).toBe('')
  })

  it('formats bytes and transfer speeds cleanly', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(512)).toBe('512 B')
    expect(formatBytes(1536)).toBe('1.5 KB')
    expect(formatBytes(64 * 1024 * 1024)).toBe('64.0 MB')
    expect(formatBytes(1.5 * 1024 * 1024 * 1024)).toBe('1.50 GB')
    expect(formatSpeed(12 * 1024 * 1024)).toBe('12.0 MB/s')
    expect(formatSpeed(0)).toBe('')
    expect(formatSpeed(null)).toBe('')
  })
})
