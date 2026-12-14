import type { Query, QueryClient } from '@tanstack/react-query'

const isSessionQuery = (query: Query): boolean => query.queryKey[0] !== 'workspace-mode'
let generation = 0

export function sessionGeneration(): number {
  return generation
}

/**
 * Cancel in-flight session queries and evict cached session data while preserving
 * `workspace-mode`. Used across login, logout, and 401 session expiry so switching
 * accounts never exposes stale data or lets late responses re-populate the cache.
 */
export function clearSessionCache(queryClient: QueryClient): Promise<void> {
  generation += 1
  const cancelling = queryClient.cancelQueries({ predicate: isSessionQuery })
  queryClient.removeQueries({ predicate: isSessionQuery })
  // Mutation variables can also contain the previous user's form entries.
  queryClient.getMutationCache().clear()
  return cancelling
}
