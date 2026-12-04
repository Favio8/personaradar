import { isTauriDesktop } from './desktopBridge'

interface PreviewEntry {
  title: string
  excerpt: string
  source: string
  date: string | null
}

interface Snapshot {
  saved_at: string
  papers: PreviewEntry[]
  news: PreviewEntry[]
}

let finished = false

export function finishStartupPreview() {
  finished = true
  document.getElementById('startup-preview')?.remove()
}

function element<K extends keyof HTMLElementTagNameMap>(tag: K, text?: string) {
  const node = document.createElement(tag)
  if (text) node.textContent = text
  return node
}

function addSection(heading: string, entries: PreviewEntry[], target: HTMLElement) {
  if (!entries.length) return
  const section = element('section')
  const list = element('ul')
  for (const entry of entries) {
    const row = element('li')
    row.dataset.startupPreviewEntry = ''
    const metadata = [entry.source, entry.date && new Date(entry.date).toLocaleDateString('zh-CN')]
      .filter(Boolean).join(' · ')
    row.append(element('h3', entry.title), element('small', metadata))
    if (entry.excerpt) row.append(element('p', entry.excerpt))
    list.append(row)
  }
  section.append(element('h2', heading), list)
  target.append(section)
}

export async function showStartupPreview() {
  if (!isTauriDesktop() || location.pathname !== '/' || location.search) return
  const container = document.getElementById('startup-preview')
  if (!container) return
  try {
    const data = await window.__TAURI_INTERNALS__?.invoke<Snapshot | null>('desktop_startup_preview')
    if (finished || !data || (!data.papers.length && !data.news.length)) return
    const age = Date.now() - Date.parse(data.saved_at)
    if (!Number.isFinite(age) || age < 0 || age > 48 * 60 * 60 * 1000) return
    const grid = element('div')
    grid.className = 'startup-preview-grid'
    addSection('近期论文推送', data.papers, grid)
    addSection('近期研究资讯', data.news, grid)
    const timestamp = new Date(data.saved_at).toLocaleString('zh-CN')
    const status = element('p', `上次保存于 ${timestamp} · 正在连接本地资料库`)
    status.setAttribute('role', 'status')
    container.append(element('h1', 'PersonaRadar'), status, grid)
    container.hidden = false
  } catch {
    // A missing or unreadable preview must never block the live workspace.
  }
}
