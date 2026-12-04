import { createContext, useContext } from 'react'
import type { RuntimeStatus } from '../desktopBridge'

export const WorkspaceRuntime = createContext<RuntimeStatus | undefined>(undefined)

export function useWorkspaceRuntime() {
  return useContext(WorkspaceRuntime)
}
