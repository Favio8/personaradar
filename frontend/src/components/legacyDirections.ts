/** Helpers for carrying a free-text (pre-structured) research direction into direction drafts. */
const visualLength = (text: string) => [...text].reduce((sum, char) => sum + (/[\u3000-\u9fff\uff00-\uffef]/.test(char) ? 2 : 1), 0)

export function splitLegacyDirections(text: string | null | undefined): string[] {
  const seen = new Set<string>()
  // Comma lists ("A, B, C") become separate directions; commas inside a sentence stay put.
  const pieces = (text ?? '').split(/[\n;；]+/).flatMap(piece => {
    const parts = piece.split(/[,，、]+/).map(part => part.trim()).filter(Boolean)
    return parts.length > 1 && parts.every(part => visualLength(part) <= 32) ? parts : [piece]
  })
  return pieces.map(item => item.trim()).filter(item => {
    const key = item.toLocaleLowerCase()
    if (!item || seen.has(key)) return false
    seen.add(key)
    return true
  })
}

/**
 * One draft per legacy item. Long items keep a short name and carry the full text as the
 * description, so nothing written earlier is lost.
 */
export function legacyDirectionDrafts(items: string[], available: number, nameMax = 100): { name: string; description: string }[] {
  const shortName = Math.min(nameMax, 40)
  return items.map(item => item.trim()).filter(Boolean).slice(0, Math.max(0, available)).map(item => item.length <= shortName
    ? { name: item, description: '' }
    : { name: item.slice(0, shortName - 1).trimEnd() + '…', description: item })
}
