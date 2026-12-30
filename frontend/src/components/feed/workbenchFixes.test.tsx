import React, { act } from 'react'
import type { Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider, type InfiniteData } from '@tanstack/react-query'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import type { PortalRecommendation, ZoteroExportReceipt } from '../../types'
import { deliveryKey, type DeliveryStatus } from '../deliveryHelpers'
import type { Story } from '../SubscriptionNews'

// ---- Minimal DOM shim so react-dom/client runs in Vitest's Node environment ----

interface ListenerEntry {
  fn: (event: FakeEvent) => void
  capture: boolean
}

class FakeEvent {
  type: string
  bubbles: boolean
  cancelable: boolean
  defaultPrevented = false
  propagationStopped = false
  target: FakeNode | null = null
  currentTarget: FakeNode | null = null

  constructor(type: string, init: { bubbles?: boolean; cancelable?: boolean } = {}) {
    this.type = type
    this.bubbles = Boolean(init.bubbles)
    this.cancelable = Boolean(init.cancelable)
  }

  preventDefault() {
    if (this.cancelable) this.defaultPrevented = true
  }

  stopPropagation() {
    this.propagationStopped = true
  }
}

class FakeNode {
  nodeType: number
  nodeName: string
  parentNode: FakeNode | null = null
  childNodes: FakeNode[] = []
  ownerDocument: FakeDocument | null = null
  protected _listeners = new Map<string, ListenerEntry[]>()

  constructor(nodeType: number, nodeName: string, ownerDocument: FakeDocument | null) {
    this.nodeType = nodeType
    this.nodeName = nodeName
    this.ownerDocument = ownerDocument
  }

  get firstChild(): FakeNode | null {
    return this.childNodes[0] ?? null
  }

  get lastChild(): FakeNode | null {
    return this.childNodes[this.childNodes.length - 1] ?? null
  }

  get nextSibling(): FakeNode | null {
    if (!this.parentNode) return null
    const idx = this.parentNode.childNodes.indexOf(this)
    return idx >= 0 ? (this.parentNode.childNodes[idx + 1] ?? null) : null
  }

  get previousSibling(): FakeNode | null {
    if (!this.parentNode) return null
    const idx = this.parentNode.childNodes.indexOf(this)
    return idx > 0 ? (this.parentNode.childNodes[idx - 1] ?? null) : null
  }

  get textContent(): string {
    return this.childNodes.map(c => c.textContent).join('')
  }

  set textContent(value: string) {
    for (const child of this.childNodes) child.parentNode = null
    this.childNodes = []
    if (value) this.appendChild(new FakeText(value, this.ownerDocument))
  }

  appendChild<T extends FakeNode>(child: T): T {
    if (child.nodeType === 11) {
      for (const item of [...child.childNodes]) this.appendChild(item)
      return child
    }
    if (child.parentNode) child.parentNode.removeChild(child)
    child.parentNode = this
    this.childNodes.push(child)
    return child
  }

  insertBefore<T extends FakeNode>(child: T, ref: FakeNode | null): T {
    if (!ref) return this.appendChild(child)
    if (child.nodeType === 11) {
      for (const item of [...child.childNodes]) this.insertBefore(item, ref)
      return child
    }
    if (child.parentNode) child.parentNode.removeChild(child)
    const idx = this.childNodes.indexOf(ref)
    if (idx < 0) return this.appendChild(child)
    child.parentNode = this
    this.childNodes.splice(idx, 0, child)
    return child
  }

  removeChild<T extends FakeNode>(child: T): T {
    const idx = this.childNodes.indexOf(child)
    if (idx >= 0) {
      this.childNodes.splice(idx, 1)
      child.parentNode = null
    }
    return child
  }

  contains(other: FakeNode | null): boolean {
    let cur = other
    while (cur) {
      if (cur === this) return true
      cur = cur.parentNode
    }
    return false
  }

  addEventListener(type: string, fn: (event: FakeEvent) => void, options?: boolean | { capture?: boolean }) {
    const capture = typeof options === 'boolean' ? options : Boolean(options?.capture)
    const list = this._listeners.get(type) ?? []
    if (!list.some(item => item.fn === fn && item.capture === capture)) {
      list.push({ fn, capture })
      this._listeners.set(type, list)
    }
  }

  removeEventListener(type: string, fn: (event: FakeEvent) => void, options?: boolean | { capture?: boolean }) {
    const capture = typeof options === 'boolean' ? options : Boolean(options?.capture)
    const list = this._listeners.get(type)
    if (!list) return
    this._listeners.set(
      type,
      list.filter(item => !(item.fn === fn && item.capture === capture)),
    )
  }

  get children(): FakeElement[] {
    return this.childNodes.filter((c): c is FakeElement => c instanceof FakeElement)
  }

  getRootNode(): FakeNode {
    return this.ownerDocument ?? this
  }

  querySelectorAll(): FakeElement[] {
    return []
  }

  querySelector(): FakeElement | null {
    return null
  }

  dispatchEvent(event: FakeEvent): boolean {
    event.target = this
    const chain: FakeNode[] = [this]
    let cur: FakeNode | null = this.parentNode
    while (cur) {
      chain.push(cur)
      cur = cur.parentNode
    }
    for (let i = chain.length - 1; i >= 0; i -= 1) {
      if (event.propagationStopped) break
      const node = chain[i]
      event.currentTarget = node
      for (const entry of [...(node._listeners.get(event.type) ?? [])]) {
        if (entry.capture) entry.fn(event)
      }
    }
    for (let i = 0; i < chain.length; i += 1) {
      if (event.propagationStopped) break
      if (i > 0 && !event.bubbles) break
      const node = chain[i]
      event.currentTarget = node
      for (const entry of [...(node._listeners.get(event.type) ?? [])]) {
        if (!entry.capture) entry.fn(event)
      }
    }
    return !event.defaultPrevented
  }
}

class FakeText extends FakeNode {
  private _value: string
  constructor(value: string, ownerDocument: FakeDocument | null) {
    super(3, '#text', ownerDocument)
    this._value = value
  }
  get nodeValue(): string { return this._value }
  set nodeValue(v: string) { this._value = String(v) }
  get data(): string { return this._value }
  set data(v: string) { this._value = String(v) }
  override get textContent(): string { return this._value }
  override set textContent(v: string) { this._value = String(v) }
}

class FakeComment extends FakeNode {
  nodeValue: string
  constructor(value: string, ownerDocument: FakeDocument | null) {
    super(8, '#comment', ownerDocument)
    this.nodeValue = value
  }
  override get textContent(): string { return '' }
}

class FakeDocumentFragment extends FakeNode {
  constructor(ownerDocument: FakeDocument | null) {
    super(11, '#document-fragment', ownerDocument)
  }
}

class FakeElement extends FakeNode {
  tagName: string
  namespaceURI: string
  attributes = new Map<string, string>()
  style: Record<string, string> = {}
  private _value = ''
  private _checked = false
  disabled = false
  selected = false
  type = ''
  name = ''
  tabIndex = -1

  get options(): FakeElement[] {
    return this.queryAll(el => el.tagName === 'OPTION')
  }

  constructor(tagName: string, ownerDocument: FakeDocument | null, namespaceURI = 'http://www.w3.org/1999/xhtml') {
    const normalized = namespaceURI === 'http://www.w3.org/1999/xhtml' ? tagName.toUpperCase() : tagName
    super(1, normalized, ownerDocument)
    this.tagName = normalized
    this.namespaceURI = namespaceURI
  }

  get id(): string { return this.attributes.get('id') ?? '' }
  set id(v: string) { this.attributes.set('id', String(v)) }
  get className(): string { return this.attributes.get('class') ?? '' }
  set className(v: string) { this.attributes.set('class', String(v)) }
  get value(): string { return this._value }
  set value(v: string) { this._value = String(v ?? '') }
  get checked(): boolean { return this._checked }
  set checked(v: boolean) { this._checked = Boolean(v) }
  get defaultValue(): string { return this._value }
  set defaultValue(v: string) { this._value = String(v ?? '') }
  get defaultChecked(): boolean { return this._checked }
  set defaultChecked(v: boolean) { this._checked = Boolean(v) }

  setAttribute(name: string, value: string) {
    const str = String(value)
    this.attributes.set(name, str)
    if (name === 'value') this._value = str
    if (name === 'disabled') this.disabled = true
    if (name === 'type') this.type = str
    if (name === 'name') this.name = str
  }

  setAttributeNS(_ns: string | null, name: string, value: string) {
    this.setAttribute(name, value)
  }

  removeAttribute(name: string) {
    this.attributes.delete(name)
    if (name === 'disabled') this.disabled = false
  }

  getAttribute(name: string): string | null {
    return this.attributes.has(name) ? (this.attributes.get(name) ?? null) : null
  }

  hasAttribute(name: string): boolean {
    return this.attributes.has(name)
  }

  focus() {
    if (this.ownerDocument) this.ownerDocument.activeElement = this
  }

  scrollIntoView() {}

  click() {
    if (this.disabled) return
    if (this.tagName === 'INPUT' && this.type === 'checkbox') {
      const checkedSetter = Object.getOwnPropertyDescriptor(FakeElement.prototype, 'checked')?.set
      checkedSetter?.call(this, !this._checked)
    }
    this.dispatchEvent(new FakeEvent('click', { bubbles: true, cancelable: true }))
  }

  queryAll(predicate: (el: FakeElement) => boolean): FakeElement[] {
    const matches: FakeElement[] = []
    const walk = (node: FakeNode) => {
      for (const child of node.childNodes) {
        if (child instanceof FakeElement) {
          if (predicate(child)) matches.push(child)
          walk(child)
        }
      }
    }
    walk(this)
    return matches
  }
}

class FakeIFrameElement extends FakeElement {}

class FakeDocument extends FakeNode {
  documentElement: FakeElement
  head: FakeElement
  body: FakeElement
  activeElement: FakeElement | null = null
  defaultView: Record<string, unknown> | null = null
  visibilityState = 'visible'

  constructor() {
    super(9, '#document', null)
    this.ownerDocument = this
    this.documentElement = new FakeElement('html', this)
    this.head = new FakeElement('head', this)
    this.body = new FakeElement('body', this)
    this.documentElement.appendChild(this.head)
    this.documentElement.appendChild(this.body)
    this.appendChild(this.documentElement)
    this.activeElement = this.body
  }

  createElement(tag: string): FakeElement { return new FakeElement(tag, this) }
  createElementNS(ns: string, tag: string): FakeElement { return new FakeElement(tag, this, ns) }
  createTextNode(text: string): FakeText { return new FakeText(text, this) }
  createComment(text: string): FakeComment { return new FakeComment(text, this) }
  createDocumentFragment(): FakeDocumentFragment { return new FakeDocumentFragment(this) }
}

function installFakeDom(): { doc: FakeDocument; container: FakeElement } {
  const doc = new FakeDocument()
  const container = doc.createElement('div')
  doc.body.appendChild(container)
  const win: Record<string, unknown> = {
    document: doc,
    location: new URL('http://localhost:3000/'),
    navigator: { userAgent: 'vitest' },
    Node: FakeNode,
    Element: FakeElement,
    HTMLElement: FakeElement,
    SVGElement: FakeElement,
    HTMLInputElement: FakeElement,
    HTMLTextAreaElement: FakeElement,
    HTMLSelectElement: FakeElement,
    HTMLButtonElement: FakeElement,
    HTMLFormElement: FakeElement,
    HTMLIFrameElement: FakeIFrameElement,
    Text: FakeText,
    Comment: FakeComment,
    DocumentFragment: FakeDocumentFragment,
    Event: FakeEvent,
    CustomEvent: FakeEvent,
    MouseEvent: FakeEvent,
    setInterval: globalThis.setInterval,
    clearInterval: globalThis.clearInterval,
    addEventListener: () => {},
    removeEventListener: () => {},
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    matchMedia: () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }),
  }
  doc.defaultView = win
  vi.stubGlobal('window', win)
  vi.stubGlobal('document', doc)
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
    cb(0)
    return 0
  })
  vi.stubGlobal('getComputedStyle', () => ({ getPropertyValue: () => '' }))
  vi.stubGlobal('Node', FakeNode)
  vi.stubGlobal('Element', FakeElement)
  vi.stubGlobal('HTMLElement', FakeElement)
  vi.stubGlobal('SVGElement', FakeElement)
  vi.stubGlobal('HTMLInputElement', FakeElement)
  vi.stubGlobal('HTMLTextAreaElement', FakeElement)
  vi.stubGlobal('HTMLSelectElement', FakeElement)
  vi.stubGlobal('HTMLButtonElement', FakeElement)
  vi.stubGlobal('HTMLFormElement', FakeElement)
  vi.stubGlobal('HTMLIFrameElement', FakeIFrameElement)
  vi.stubGlobal('Text', FakeText)
  vi.stubGlobal('Event', FakeEvent)
  vi.stubGlobal('CustomEvent', FakeEvent)
  vi.stubGlobal('MouseEvent', FakeEvent)
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  return { doc, container }
}

// ---- Mocks ----

const apiMock = vi.fn()
const navigateMock = vi.fn()
const setSearchParamsMock = vi.fn()
let currentSearchParams = new URLSearchParams()

vi.mock('../../api', () => ({
  api: (...args: unknown[]) => apiMock(...args),
}))

vi.mock('../../desktopBridge', () => ({
  isManagedWorkspace: () => true,
  isTauriDesktop: () => false,
  desktopAutostart: () => Promise.resolve(false),
  resolveApiUrl: (path: string) => path,
  serviceWaitText: () => undefined,
}))

vi.mock('../../startupPreview', () => ({
  finishStartupPreview: () => {},
}))

vi.mock('../workspaceRuntime', () => ({
  useWorkspaceRuntime: () => undefined,
}))

vi.mock('../modelReadiness', () => ({
  useModelReadiness: () => ({
    readiness: { state: 'ready', canRunModel: true, usesCustomService: false, title: 'ready' },
    settings: { data: undefined },
    status: { data: undefined },
  }),
}))

vi.mock('../Markdown', () => ({
  default: ({ children }: { children?: React.ReactNode }) => React.createElement('div', { 'data-testid': 'markdown' }, children),
}))

vi.mock('../DailyScanSettings', () => ({
  default: () => React.createElement('div', { 'data-testid': 'daily-scan-settings' }),
}))

vi.mock('../PaperAbstractDrawer', () => ({
  default: ({ title }: { title: string }) => React.createElement('div', { 'data-testid': 'abstract-drawer' }, title),
}))

vi.mock('../EvidenceShowcase', () => ({
  EvidenceAuditDrawer: () => React.createElement('div', { 'data-testid': 'audit-drawer' }),
}))

vi.mock('./ZoteroSaveModal', () => ({
  default: () => React.createElement('div', { 'data-testid': 'zotero-modal' }),
}))

vi.mock('react-router-dom', () => ({
  Link: ({ to, children, ...rest }: { to: string; children?: React.ReactNode; [k: string]: unknown }) =>
    React.createElement('a', { href: to, ...rest }, children),
  useNavigate: () => navigateMock,
  useSearchParams: () => [
    currentSearchParams,
    (next: URLSearchParams | Record<string, string>) => {
      currentSearchParams = next instanceof URLSearchParams ? new URLSearchParams(next) : new URLSearchParams(next)
      setSearchParamsMock(currentSearchParams.toString())
    },
  ],
}))

vi.mock('antd', () => {
  const Button = ({
    children,
    onClick,
    disabled,
    loading,
    ...rest
  }: {
    children?: React.ReactNode
    onClick?: () => void
    disabled?: boolean
    loading?: boolean
    [key: string]: unknown
  }) =>
    React.createElement(
      'button',
      {
        type: 'button',
        disabled: Boolean(disabled || loading),
        'data-loading': loading ? 'true' : undefined,
        'aria-label': rest['aria-label'],
        onClick,
      },
      children,
    )

  const Card = ({ title, extra, children }: { title?: React.ReactNode; extra?: React.ReactNode; children?: React.ReactNode }) =>
    React.createElement('section', null, title ? React.createElement('h3', null, title) : null, extra, children)

  const Alert = ({ type, title, description }: { type?: string; title?: React.ReactNode; description?: React.ReactNode }) =>
    React.createElement('div', { role: 'alert', 'data-alert-type': type ?? 'info' }, title, description)

  const Tag = ({ children }: { children?: React.ReactNode }) => React.createElement('span', null, children)
  const Space = Object.assign(
    ({ children }: { children?: React.ReactNode }) => React.createElement('div', null, children),
    { Compact: ({ children }: { children?: React.ReactNode }) => React.createElement('div', null, children) },
  )
  const Spin = () => React.createElement('div', null, 'Loading')
  const Drawer = ({ open, title, children }: { open?: boolean; title?: React.ReactNode; children?: React.ReactNode }) =>
    open ? React.createElement('div', { 'data-testid': 'drawer' }, title, children) : null
  const Checkbox = ({
    checked,
    disabled,
    onChange,
    children,
  }: {
    checked?: boolean
    disabled?: boolean
    onChange?: (e: { target: { checked: boolean } }) => void
    children?: React.ReactNode
  }) =>
    React.createElement(
      'label',
      null,
      React.createElement('input', {
        type: 'checkbox',
        checked: Boolean(checked),
        disabled,
        onChange: (e: React.ChangeEvent<HTMLInputElement>) => onChange?.({ target: { checked: e.target.checked } }),
      }),
      children,
    )
  const Input = Object.assign(
    ({ value, onChange, ...rest }: { value?: string; onChange?: (e: { target: { value: string } }) => void; [k: string]: unknown }) =>
      React.createElement('input', {
        ...rest,
        value: value ?? '',
        onChange: (e: React.ChangeEvent<HTMLInputElement>) => onChange?.({ target: { value: e.target.value } }),
      }),
    {
      Search: ({ value, onChange }: { value?: string; onChange?: (e: { target: { value: string } }) => void }) =>
        React.createElement('input', { value: value ?? '', onChange }),
    },
  )
  const Select = ({ options = [], value, onChange, 'aria-label': ariaLabel }: {
    options?: Array<{ value: unknown; label: React.ReactNode; disabled?: boolean }>
    value?: unknown
    onChange?: (v: unknown) => void
    'aria-label'?: string
  }) =>
    React.createElement(
      'select',
      { 'aria-label': ariaLabel, value: value == null ? '' : String(value), onChange: () => onChange?.(value) },
      options.map((opt, idx) => React.createElement('option', { key: idx, value: String(opt.value) }, opt.label)),
    )
  const Switch = ({ checked, onChange }: { checked?: boolean; onChange?: (next: boolean) => void }) =>
    React.createElement('input', { type: 'checkbox', checked: Boolean(checked), onChange: () => onChange?.(!checked) })
  const Typography = {
    Text: ({ children }: { children?: React.ReactNode }) => React.createElement('span', null, children),
    Paragraph: ({ children }: { children?: React.ReactNode }) => React.createElement('p', null, children),
  }
  const App = {
    useApp: () => ({
      message: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
    }),
  }
  return {
    Alert,
    App,
    Button,
    Card,
    Checkbox,
    Drawer,
    Dropdown: ({ children }: { children?: React.ReactNode }) => React.createElement('div', null, children),
    Empty: ({ description }: { description?: React.ReactNode }) => React.createElement('div', null, description),
    Input,
    List: Object.assign(() => null, { Item: () => null }),
    Segmented: () => null,
    Select,
    Space,
    Spin,
    Switch,
    Tag,
    Typography,
  }
})

let createRootFn: (container: Element) => Root
let StoryBody: typeof import('../SubscriptionNews').StoryBody
let DeliverySettings: typeof import('../DeliverySettings').default
let useNewsFeed: typeof import('./useNewsFeed').useNewsFeed
let useRecommendationFeed: typeof import('./useRecommendationFeed').useRecommendationFeed
let useSelection: typeof import('./useSelection').useSelection

beforeAll(async () => {
  installFakeDom()
  const reactDomClient = await import('react-dom/client')
  createRootFn = reactDomClient.createRoot
  ;({ StoryBody } = await import('../SubscriptionNews'))
  ;({ default: DeliverySettings } = await import('../DeliverySettings'))
  ;({ useNewsFeed } = await import('./useNewsFeed'))
  ;({ useRecommendationFeed } = await import('./useRecommendationFeed'))
  ;({ useSelection } = await import('./useSelection'))
})

async function flush(ms = 20) {
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, ms))
  })
}

function findButton(container: FakeElement, text: string): FakeElement {
  const btn = container.queryAll(el => el.tagName === 'BUTTON' && el.textContent.includes(text))[0]
  if (!btn) throw new Error(`Button not found: ${text}`)
  return btn
}

function findCheckboxByLabel(container: FakeElement, text: string): FakeElement {
  const label = container.queryAll(el => el.tagName === 'LABEL' && el.textContent.includes(text))[0]
  const input = label?.queryAll(el => el.tagName === 'INPUT' && el.type === 'checkbox')[0]
  if (!input) throw new Error(`Checkbox not found: ${text}`)
  return input
}

const makeStory = (patch: Partial<Story> = {}): Story => ({
  id: 42,
  title: 'Story 42',
  source: 'AIHOT',
  url: 'https://example.com/42',
  published_at: '2026-12-10T08:00:00Z',
  summary: 'RSS excerpt',
  ai_summary: '旧版速览内容',
  ai_summary_scope: 'rss_excerpt',
  ai_summary_stale: false,
  can_summarize: true,
  read_at: null,
  feedback: null,
  topics: ['LLM'],
  ...patch,
})

const makeRecommendation = (id: number, paperId: number, patch: Partial<PortalRecommendation> = {}): PortalRecommendation => ({
  id,
  chat_id: 'local',
  chat_name: null,
  channel: 'digest',
  status: 'pushed',
  score: 90,
  reason: '命中研究方向',
  rank: 1,
  recommended_at: '2026-12-10T08:00:00Z',
  pushed_at: '2026-12-10T08:05:00Z',
  read_at: null,
  feedback_actions: [],
  comment_count: 0,
  decision: null,
  paper: {
    id: paperId,
    source: 'arxiv',
    title: `Paper ${paperId}`,
    abstract: 'Abstract text',
    summary_zh: '中文摘要',
    authors: ['Alice'],
    url: `https://arxiv.org/abs/2612.000${paperId}`,
    pdf_url: null,
    categories: ['cs.AI'],
    published_at: '2026-12-10',
    venue: '',
  },
  ...patch,
})

const makeReceipt = (patch: Partial<ZoteroExportReceipt> = {}): ZoteroExportReceipt => ({
  export_id: 'exp-1',
  paper_id: 101,
  status: 'partial',
  mode: 'local',
  library_id: 'lib-1',
  collection_key: 'COL1',
  collection_path: 'Papers',
  trigger: 'manual',
  item_key: 'ITEM1',
  note_key: null,
  retryable: true,
  error_code: null,
  error_message: null,
  created_at: new Date().toISOString(),
  finished_at: null,
  ...patch,
})

describe('Workbench React fixes', () => {
  let root: Root | null = null
  let container: FakeElement
  let queryClient: QueryClient

  beforeEach(() => {
    apiMock.mockReset()
    navigateMock.mockReset()
    setSearchParamsMock.mockReset()
    currentSearchParams = new URLSearchParams()
    const dom = installFakeDom()
    container = dom.container
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    })
  })

  afterEach(async () => {
    if (root) {
      await act(async () => {
        root?.unmount()
      })
      root = null
    }
    queryClient.clear()
  })

  describe('useSelection resetKey (P2-17)', () => {
    it('resets index to 0 whenever resetKey changes, including round-tripping back to a previous key', async () => {
      const itemsA = [{ id: 1 }, { id: 2 }, { id: 3 }]
      const itemsB = [{ id: 10 }, { id: 20 }]
      let apiRef!: ReturnType<typeof useSelection<{ id: number }>>

      function Harness({ items, resetKey }: { items: { id: number }[]; resetKey: string }) {
        const sel = useSelection(items, resetKey)
        apiRef = sel
        return React.createElement('div', null, `${sel.index}:${sel.selected?.id ?? 'none'}`)
      }

      root = createRootFn(container as unknown as Element)
      await act(async () => {
        root?.render(React.createElement(Harness, { items: itemsA, resetKey: 'all|all||||1' }))
      })
      expect(apiRef.index).toBe(0)
      expect(apiRef.selected?.id).toBe(1)

      // Move to item #3 (index 2)
      await act(async () => {
        apiRef.select(itemsA[2])
      })
      expect(apiRef.index).toBe(2)
      expect(apiRef.selected?.id).toBe(3)

      // Switch page -> resetKey changes -> resets to index 0
      await act(async () => {
        root?.render(React.createElement(Harness, { items: itemsB, resetKey: 'all|all||||2' }))
      })
      expect(apiRef.index).toBe(0)
      expect(apiRef.selected?.id).toBe(10)

      // Return to page 1 -> still resets to index 0 (not stale index 2)
      await act(async () => {
        root?.render(React.createElement(Harness, { items: itemsA, resetKey: 'all|all||||1' }))
      })
      expect(apiRef.index).toBe(0)
      expect(apiRef.selected?.id).toBe(1)
    })
  })

  describe('StoryBody remount, failed regeneration, and cancel/start races (P1-5)', () => {
    it('resumes polling with AbortSignal after remounting with cached pending status and settles on completion', async () => {
      const story = makeStory({ id: 42, ai_summary: '旧速览' })
      queryClient.setQueryData(['subscription-summary', 42], { status: 'pending', stage: 'generating' })

      let seenSignal: AbortSignal | undefined
      apiMock.mockImplementation((path: string, init?: RequestInit) => {
        if (path === '/api/member/radar/delivery/news/42/summary' && (!init?.method || init.method === 'GET')) {
          seenSignal = init?.signal ?? undefined
          return Promise.resolve({ status: 'completed', summary: '全新 AI 全文速览', scope: 'full_article' })
        }
        return Promise.resolve({})
      })

      root = createRootFn(container as unknown as Element)
      await act(async () => {
        root?.render(
          React.createElement(
            QueryClientProvider,
            { client: queryClient },
            React.createElement(StoryBody, { key: story.id, item: story }),
          ),
        )
      })
      await flush(30)

      expect(seenSignal).toBeDefined()
      expect(container.textContent).toContain('全新 AI 全文速览')
      expect(container.textContent).not.toContain('取消')
    })

    it('surfaces failed regeneration alert cleanly while keeping fallback summary', async () => {
      const story = makeStory({ id: 43, ai_summary: '旧速览' })
      queryClient.setQueryData(['subscription-summary', 43], { status: 'pending', stage: 'generating' })

      apiMock.mockImplementation((path: string) => {
        if (path === '/api/member/radar/delivery/news/43/summary') {
          return Promise.resolve({
            status: 'failed',
            summary: '旧速览',
            error: '模型当前正忙，本次重新生成失败',
          })
        }
        return Promise.resolve({})
      })

      root = createRootFn(container as unknown as Element)
      await act(async () => {
        root?.render(
          React.createElement(
            QueryClientProvider,
            { client: queryClient },
            React.createElement(StoryBody, { key: story.id, item: story }),
          ),
        )
      })
      await flush(30)

      expect(container.textContent).toContain('旧速览')
      expect(container.textContent).toContain('模型当前正忙，本次重新生成失败')
      expect(container.textContent).toContain('重新生成全文速览')
    })

    it('disables 取消 while POST /summary is in flight and aborts in-flight GET when cancelling', async () => {
      const story = makeStory({ id: 44, ai_summary: '旧速览' })
      let resolvePost!: (v: unknown) => void
      let activeGetSignal: AbortSignal | undefined
      const deleteCalls: string[] = []

      apiMock.mockImplementation((path: string, init?: RequestInit) => {
        if (path === '/api/member/radar/delivery/news/44/summary?force=true' && init?.method === 'POST') {
          return new Promise(resolve => { resolvePost = resolve })
        }
        if (path === '/api/member/radar/delivery/news/44/summary' && (!init?.method || init.method === 'GET')) {
          activeGetSignal = init?.signal ?? undefined
          return new Promise(() => {}) // stays in flight until aborted
        }
        if (path === '/api/member/radar/delivery/news/44/summary' && init?.method === 'DELETE') {
          deleteCalls.push(path)
          return Promise.resolve({ status: 'idle' })
        }
        return Promise.resolve({})
      })

      root = createRootFn(container as unknown as Element)
      await act(async () => {
        root?.render(
          React.createElement(
            QueryClientProvider,
            { client: queryClient },
            React.createElement(StoryBody, { key: story.id, item: story }),
          ),
        )
      })
      await flush(20)

      // Click regenerate -> POST in flight
      await act(async () => {
        findButton(container, '重新生成全文速览').click()
      })
      await flush(15)

      // 取消 button MUST be disabled while POST is in flight
      const cancelWhileStarting = findButton(container, '取消')
      expect(cancelWhileStarting.disabled).toBe(true)

      // Resolve POST -> status pending -> GET starts and 取消 becomes enabled
      await act(async () => {
        resolvePost({ status: 'pending', stage: 'queued' })
      })
      await flush(25)

      const cancelWhilePending = findButton(container, '取消')
      expect(cancelWhilePending.disabled).toBe(false)
      expect(activeGetSignal).toBeDefined()
      expect(activeGetSignal?.aborted).toBe(false)

      // Click 取消 -> aborts in-flight GET and restores fallback summary
      await act(async () => {
        cancelWhilePending.click()
      })
      await flush(25)

      expect(activeGetSignal?.aborted).toBe(true)
      expect(deleteCalls).toEqual(['/api/member/radar/delivery/news/44/summary'])
      expect(container.textContent).toContain('旧速览')
    })
  })

  describe('DeliverySettings shared zotero-collections key and signal forwarding (P1-12c, P2-18)', () => {
    it('uses ["zotero-collections"] query key and forwards AbortSignal on delivery settings', async () => {
      const payload: DeliveryStatus = {
        preferences: {
          news_enabled: true,
          news_time: '08:30',
          realtime: false,
          audience: 'subscriptions',
          paper_desktop: true,
          news_desktop: true,
          paper_feishu: false,
          manual_scan_feishu: false,
          news_feishu: false,
          realtime_feishu: false,
          reminder_style: 'overlay',
          paper_directions: [],
          paper_history_days: 7,
          archive_rule: null,
        },
        sources: [],
        directions: [{ direction_id: 1, name: 'Agents' }],
        timezone: 'Asia/Shanghai',
        news_schedule: { next_run_at: null, status: 'idle' },
        paper_enabled: true,
        feishu_connected: false,
        feishu_mode: 'off',
        feishu_worker_online: false,
      }
      let settingsSignal: AbortSignal | undefined
      let deliveryCalls = 0
      apiMock.mockImplementation((path: string, init?: RequestInit) => {
        if (path === '/api/member/radar/delivery' && (!init?.method || init.method === 'GET')) {
          deliveryCalls += 1
          settingsSignal = init?.signal ?? undefined
          if (deliveryCalls === 2) return new Promise(() => {}) // in-flight poll when save starts
          return Promise.resolve(payload)
        }
        if (path === '/api/member/radar/delivery' && init?.method === 'PUT') {
          return Promise.resolve(payload)
        }
        if (path === '/api/member/zotero/collections') {
          return Promise.resolve({
            mode: 'local',
            library_id: 'lib-1',
            can_read: true,
            can_write: true,
            total: 1,
            page: 1,
            page_size: 50,
            default_collection_key: 'C1',
            items: [{ key: 'C1', name: 'Papers', path: 'Papers', parent_key: null, can_write: true }],
          })
        }
        return Promise.resolve({})
      })

      root = createRootFn(container as unknown as Element)
      await act(async () => {
        root?.render(
          React.createElement(
            QueryClientProvider,
            { client: queryClient },
            React.createElement(DeliverySettings),
          ),
        )
      })
      await flush(30)

      expect(settingsSignal).toBeDefined()
      await act(async () => {
        findCheckboxByLabel(container, '启用一个方向的 Zotero 自动归档').click()
      })
      await flush(30)

      expect(queryClient.getQueryData(['zotero-collections'])).toBeDefined()
      expect(queryClient.getQueryData(['delivery-zotero-collections'])).toBeUndefined()

      // Start an in-flight GET poll, toggle a checkbox, and save -> in-flight GET must be aborted
      void queryClient.refetchQueries({ queryKey: deliveryKey })
      await flush(15)
      const inFlightSignal = settingsSignal
      expect(inFlightSignal?.aborted).toBe(false)

      await act(async () => {
        findCheckboxByLabel(container, '启用一个方向的 Zotero 自动归档').click()
        findCheckboxByLabel(container, '发现新资讯即提醒').click()
      })
      await act(async () => {
        findButton(container, '保存推送设置').click()
      })
      await flush(30)
      expect(inFlightSignal?.aborted).toBe(true)
    })
  })

  describe('useNewsFeed dedup, unread hide stability, and clearLink (P1-12a, P1-12b, P3-1)', () => {
    it('deduplicates pages, hides only the dismissed item in unread mode without refetching unread, and clears ?news= on query/date changes', async () => {
      currentSearchParams = new URLSearchParams('news=99')
      const storyA = makeStory({ id: 1, title: 'Story A', read_at: null })
      const storyB = makeStory({ id: 2, title: 'Story B', read_at: null })
      let unreadGetCount = 0
      let badgeInvalidations = 0

      apiMock.mockImplementation((path: string, init?: RequestInit) => {
        if (path.startsWith('/api/member/radar/delivery/news?view=unread')) {
          unreadGetCount += 1
          return Promise.resolve({ items: [storyA, storyB], has_more: false, topics: [] })
        }
        if (path.startsWith('/api/member/radar/delivery/news?view=latest')) {
          return Promise.resolve({ items: [storyA, storyB], has_more: false, topics: [] })
        }
        if (path === '/api/member/radar/delivery/news?item_id=99') {
          return Promise.resolve({ items: [makeStory({ id: 99 })], has_more: false, topics: [] })
        }
        if (path.endsWith('/reading') && init?.method === 'PUT') {
          return Promise.resolve({ ok: true })
        }
        return Promise.resolve({ items: [], has_more: false, topics: [], dates: [] })
      })

      const origInvalidate = queryClient.invalidateQueries.bind(queryClient)
      vi.spyOn(queryClient, 'invalidateQueries').mockImplementation((filters, options) => {
        if (Array.isArray(filters?.queryKey) && filters.queryKey[0] === 'subscription-news' && filters.queryKey[1] === 'badge') {
          badgeInvalidations += 1
        }
        return origInvalidate(filters, options)
      })

      let feedRef!: ReturnType<typeof useNewsFeed>
      function Harness() {
        const feed = useNewsFeed({ enabled: true })
        feedRef = feed
        return React.createElement('div', null, feed.items.map(i => i.id).join(','))
      }

      root = createRootFn(container as unknown as Element)
      await act(async () => {
        root?.render(
          React.createElement(QueryClientProvider, { client: queryClient }, React.createElement(Harness)),
        )
      })
      await flush(30)

      // Test clearLink on setQuery and setSelectedDate
      await act(async () => {
        feedRef.setQuery('diffusion')
      })
      expect(currentSearchParams.has('news')).toBe(false)

      // Re-pin ?news=99 and re-render so useSearchParams sees the updated URL
      currentSearchParams = new URLSearchParams('news=99')
      await act(async () => {
        root?.render(
          React.createElement(QueryClientProvider, { client: queryClient }, React.createElement(Harness)),
        )
      })
      await flush(20)
      await act(async () => {
        feedRef.setSelectedDate('2026-12-10')
      })
      expect(currentSearchParams.has('news')).toBe(false)

      // Reset query and switch to unread view
      await act(async () => {
        feedRef.setQuery('')
        feedRef.setView('unread')
      })
      await flush(30)
      expect(unreadGetCount).toBe(1)

      // Inject duplicate items across offset pages -> items must be deduplicated
      await act(async () => {
        queryClient.setQueryData<InfiniteData<{ items: Story[]; has_more: boolean; topics: [] }>>(
          ['subscription-news', 'compact', 'unread', '', ''],
          {
            pageParams: [1, 2],
            pages: [
              { items: [storyA, storyB], has_more: true, topics: [] },
              { items: [storyB, makeStory({ id: 3, title: 'Story C' })], has_more: false, topics: [] },
            ],
          },
        )
      })
      await flush(20)
      expect(feedRef.items.map(item => item.id)).toEqual([1, 2, 3])

      // Simulate pressing X on A then markRead on B in unread view
      await act(async () => {
        feedRef.toggleFeedback(storyA, 'hidden')
        feedRef.markRead(storyB)
      })
      await flush(35)

      // Only A is removed; B (marked read) and C remain; unread list was NOT actively refetched!
      expect(feedRef.items.map(item => item.id)).toEqual([2, 3])
      expect(feedRef.items[0].read_at).toBeTruthy()
      expect(unreadGetCount).toBe(1)
      expect(badgeInvalidations).toBeGreaterThanOrEqual(1)
    })
  })

  describe('useRecommendationFeed partial receipt, unread feedback, and overlay reset (P1-12a, P2-16, P3-1)', () => {
    it('does not storm invalidations on partial Zotero receipts, preserves unread items on X/L, and clears overlays when disabled', async () => {
      const rec1 = makeRecommendation(1, 101)
      const rec2 = makeRecommendation(2, 102)
      let recFetches = 0
      let exportItems: ZoteroExportReceipt[] = [makeReceipt({ export_id: 'e-partial', paper_id: 101, status: 'partial', item_key: 'I1' })]

      apiMock.mockImplementation((path: string, init?: RequestInit) => {
        if (path.startsWith('/api/member/recommendations?')) {
          recFetches += 1
          return Promise.resolve({ items: [rec1, rec2], total: 2, page: 1, page_size: 20 })
        }
        if (path === '/api/member/zotero/exports') {
          return Promise.resolve({ items: exportItems })
        }
        if (path === '/api/member/feedback' && init?.method === 'POST') {
          return Promise.resolve({ ok: true })
        }
        if (path.endsWith('/reading') && init?.method === 'PUT') {
          return Promise.resolve({ ok: true })
        }
        return Promise.resolve({})
      })

      const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries')
      let feedRef!: ReturnType<typeof useRecommendationFeed>

      function Harness({ enabled }: { enabled: boolean }) {
        const feed = useRecommendationFeed({ defaultReadState: 'unread', enabled })
        feedRef = feed
        return React.createElement('div', null, feed.overlays, feed.items.map(i => i.id).join(','))
      }

      root = createRootFn(container as unknown as Element)
      await act(async () => {
        root?.render(
          React.createElement(QueryClientProvider, { client: queryClient }, React.createElement(Harness, { enabled: true })),
        )
      })
      await flush(40)

      expect(recFetches).toBe(1)

      // Refetch zotero-exports repeatedly with the same partial receipt -> MUST NOT invalidate portal-recommendations
      invalidateSpy.mockClear()
      exportItems = [makeReceipt({ export_id: 'e-partial', paper_id: 101, status: 'partial', item_key: 'I1' })]
      await act(async () => {
        await queryClient.refetchQueries({ queryKey: ['zotero-exports'] })
      })
      await flush(30)
      const stormCalls = invalidateSpy.mock.calls.filter(
        ([filters]) => Array.isArray(filters?.queryKey) && filters.queryKey[0] === 'portal-recommendations',
      )
      expect(stormCalls).toHaveLength(0)

      // Active running -> partial transition MUST invalidate once and then stop
      exportItems = [makeReceipt({ export_id: 'e-run', paper_id: 102, status: 'running', item_key: null })]
      await act(async () => {
        await queryClient.refetchQueries({ queryKey: ['zotero-exports'] })
      })
      await flush(25)
      invalidateSpy.mockClear()

      exportItems = [makeReceipt({ export_id: 'e-run', paper_id: 102, status: 'partial', item_key: 'I2' })]
      await act(async () => {
        await queryClient.refetchQueries({ queryKey: ['zotero-exports'] })
      })
      await flush(30)
      const transitionInvalidations = invalidateSpy.mock.calls.filter(
        ([filters]) => Array.isArray(filters?.queryKey) && filters.queryKey[0] === 'portal-recommendations',
      )
      expect(transitionInvalidations).toHaveLength(1)

      // Subsequent refetch with same partial receipt MUST NOT invalidate again
      invalidateSpy.mockClear()
      await act(async () => {
        await queryClient.refetchQueries({ queryKey: ['zotero-exports'] })
      })
      await flush(30)
      expect(
        invalidateSpy.mock.calls.filter(
          ([filters]) => Array.isArray(filters?.queryKey) && filters.queryKey[0] === 'portal-recommendations',
        ),
      ).toHaveLength(0)

      // Feedback X in unread mode patches feedback_actions in place and uses refetchType: 'none'
      const fetchesBeforeFeedback = recFetches
      invalidateSpy.mockClear()
      await act(async () => {
        feedRef.sendFeedback(rec1, 'not_relevant')
        feedRef.markRead(rec2)
      })
      await flush(40)

      expect(recFetches).toBe(fetchesBeforeFeedback)
      expect(feedRef.items.find(i => i.id === 1)?.feedback_actions).toEqual(['not_relevant'])
      expect(feedRef.items.find(i => i.id === 2)?.read_at).toBeTruthy()
      expect(
        invalidateSpy.mock.calls.some(
          ([filters]) => Array.isArray(filters?.queryKey) && filters.queryKey[0] === 'portal-overview',
        ),
      ).toBe(true)

      // Open overlay, switch enabled false -> true -> overlay must NOT resurrect
      await act(async () => {
        feedRef.openAbstract(rec1)
      })
      expect(feedRef.overlayOpen).toBe(true)

      await act(async () => {
        root?.render(
          React.createElement(QueryClientProvider, { client: queryClient }, React.createElement(Harness, { enabled: false })),
        )
      })
      expect(feedRef.overlayOpen).toBe(false)

      await act(async () => {
        root?.render(
          React.createElement(QueryClientProvider, { client: queryClient }, React.createElement(Harness, { enabled: true })),
        )
      })
      expect(feedRef.overlayOpen).toBe(false)
    })
  })
})
