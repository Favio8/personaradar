import { useState } from 'react'

/** Keeps the highlighted row when the list changes; resets to top whenever resetKey changes. */
export function useSelection<T extends { id: number }>(items: T[], resetKey: string, onPick?: (item: T) => void) {
  const [prevResetKey, setPrevResetKey] = useState(resetKey)
  const [selection, setSelection] = useState<{ key: string; id: number; index: number } | null>(null)
  if (prevResetKey !== resetKey) {
    setPrevResetKey(resetKey)
    setSelection(null)
  }
  const activeSelection = selection && selection.key === resetKey ? selection : null
  const found = activeSelection ? items.findIndex(item => item.id === activeSelection.id) : 0
  const index = found >= 0 ? found : Math.min(activeSelection?.index ?? 0, Math.max(0, items.length - 1))
  const selected = items[index] ?? null
  const select = (item: T | undefined, revealReader = false) => {
    if (!item) return
    setSelection({ key: resetKey, id: item.id, index: items.indexOf(item) })
    onPick?.(item)
    requestAnimationFrame(() => {
      const row = document.querySelector<HTMLElement>(`[data-row="${item.id}"]`)
      row?.scrollIntoView({ block: 'nearest' })
      // Keep keyboard focus on the highlighted row so Enter and arrows continue from it.
      if (row && (document.activeElement === document.body || document.activeElement?.closest('.fc-rows'))) row.focus({ preventScroll: true })
      // Narrow windows stack the panes, so bring the article into view after a click.
      if (revealReader && window.matchMedia('(max-width: 999px)').matches) {
        document.querySelector('.fc-reader')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      }
    })
  }
  const move = (step: number) => select(items[Math.min(items.length - 1, Math.max(0, index + step))])
  return { selected, index, select, move }
}
