/**
 * One registry for every unsaved form on the profile page. React Router honours a single
 * blocker, so editors register here and one guard prompts, saves or discards them together.
 */
export interface DirtySource {
  label: string
  /** Also guard in-page switches (choosing another direction, opening the create dialog). */
  inPage: boolean
  save: () => Promise<unknown>
  discard: () => void
}

const sources = new Map<string, DirtySource>()

export function setDirtySource(key: string, source: DirtySource | null): void {
  if (source) sources.set(key, source)
  else sources.delete(key)
}

export function dirtySources(inPageOnly = false): DirtySource[] {
  return [...sources.values()].filter(source => !inPageOnly || source.inPage)
}

export async function saveDirty(list: DirtySource[]): Promise<void> {
  for (const source of list) await source.save()
}

export function discardDirty(list: DirtySource[]): void {
  for (const source of list) source.discard()
}

export function dirtyLabels(list: DirtySource[]): string {
  return [...new Set(list.map(source => source.label))].join('、')
}
