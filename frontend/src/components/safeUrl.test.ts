import { describe, expect, it } from 'vitest'
import { safeHttpUrl } from './safeUrl'

describe('safeHttpUrl', () => {
  it('accepts valid http and https URLs', () => {
    expect(safeHttpUrl('https://arxiv.org/abs/2601.00001')).toBe('https://arxiv.org/abs/2601.00001')
    expect(safeHttpUrl('  http://example.com/a?b=1  ')).toBe('http://example.com/a?b=1')
  })

  it('rejects javascript, data, mailto, relative, and malformed URLs', () => {
    expect(safeHttpUrl('javascript:alert(1)')).toBeUndefined()
    expect(safeHttpUrl('data:text/html,<script>alert(1)</script>')).toBeUndefined()
    expect(safeHttpUrl('mailto:user@example.com')).toBeUndefined()
    expect(safeHttpUrl('/relative/path')).toBeUndefined()
    expect(safeHttpUrl('')).toBeUndefined()
    expect(safeHttpUrl(null)).toBeUndefined()
  })
})
