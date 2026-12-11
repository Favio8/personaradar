export type PaperSourceKeyKind = 'semantic_scholar' | 'openalex' | 'pubmed'
export type PaperSourceTestKind = PaperSourceKeyKind | 'crossref'

export interface PaperSourceStatus {
  semantic_scholar_key_set?: boolean
  openalex_key_set?: boolean
  pubmed_key_set?: boolean
  crossref_mailto?: string
}

export interface PaperSourceDraft {
  semantic_scholar_api_key: string
  openalex_api_key: string
  pubmed_api_key: string
  crossref_mailto: string
}

export interface PaperSourceClears {
  semantic_scholar: boolean
  openalex: boolean
  pubmed: boolean
}

export interface PaperSourcesPayload {
  semantic_scholar_api_key?: string
  clear_semantic_scholar_api_key: boolean
  openalex_api_key?: string
  clear_openalex_api_key: boolean
  pubmed_api_key?: string
  clear_pubmed_api_key: boolean
  crossref_mailto: string
}

export function emptyPaperSourceDraft(status?: PaperSourceStatus): PaperSourceDraft {
  return {
    semantic_scholar_api_key: '',
    openalex_api_key: '',
    pubmed_api_key: '',
    crossref_mailto: (status?.crossref_mailto ?? '').trim(),
  }
}

export function emptyPaperSourceClears(): PaperSourceClears {
  return { semantic_scholar: false, openalex: false, pubmed: false }
}

export function buildPaperSourcesPayload(
  draft: PaperSourceDraft,
  clears: PaperSourceClears,
): PaperSourcesPayload {
  const s2 = draft.semantic_scholar_api_key.trim()
  const oa = draft.openalex_api_key.trim()
  const pm = draft.pubmed_api_key.trim()
  return {
    ...(s2 ? { semantic_scholar_api_key: s2 } : {}),
    clear_semantic_scholar_api_key: !s2 && clears.semantic_scholar,
    ...(oa ? { openalex_api_key: oa } : {}),
    clear_openalex_api_key: !oa && clears.openalex,
    ...(pm ? { pubmed_api_key: pm } : {}),
    clear_pubmed_api_key: !pm && clears.pubmed,
    crossref_mailto: draft.crossref_mailto.trim(),
  }
}

export function hasPaperSourceChanges(
  status: PaperSourceStatus,
  draft: PaperSourceDraft,
  clears: PaperSourceClears,
): boolean {
  const s2 = draft.semantic_scholar_api_key.trim()
  const oa = draft.openalex_api_key.trim()
  const pm = draft.pubmed_api_key.trim()
  return Boolean(
    s2 ||
    oa ||
    pm ||
    (clears.semantic_scholar && status.semantic_scholar_key_set) ||
    (clears.openalex && status.openalex_key_set) ||
    (clears.pubmed && status.pubmed_key_set) ||
    draft.crossref_mailto.trim() !== (status.crossref_mailto ?? '').trim(),
  )
}

export function shouldSuggestSourceKey(
  failedSources?: string[],
  details?: Record<string, { code?: string; message?: string }>,
): boolean {
  if (!failedSources?.length) return false
  return failedSources.some(source => {
    if (!['semantic_scholar', 'pubmed', 'openalex', 'crossref'].includes(source)) return false
    const info = details?.[source]
    if (!info) return source === 'semantic_scholar'
    return (
      info.code === 'rate_limited' ||
      info.code === 'auth_required' ||
      Boolean(info.message && /API Key|密钥/.test(info.message))
    )
  })
}
