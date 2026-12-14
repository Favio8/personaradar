import React, { act } from 'react'
import type { Root } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import FeishuConnectionCard, { type FeishuConnectionSettings } from './FeishuConnectionCard'
import DeliverySettings from './DeliverySettings'
import { deliveryKey, type DeliveryStatus } from './deliveryHelpers'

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
    if (value) {
      this.appendChild(new FakeText(value, this.ownerDocument))
    }
  }

  appendChild<T extends FakeNode>(child: T): T {
    if (child.nodeType === 11) {
      const items = [...child.childNodes]
      for (const item of items) this.appendChild(item)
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
      const items = [...child.childNodes]
      for (const item of items) this.insertBefore(item, ref)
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
      const listeners = [...(node._listeners.get(event.type) ?? [])]
      for (const entry of listeners) {
        if (entry.capture) entry.fn(event)
      }
    }
    for (let i = 0; i < chain.length; i += 1) {
      if (event.propagationStopped) break
      if (i > 0 && !event.bubbles) break
      const node = chain[i]
      event.currentTarget = node
      const listeners = [...(node._listeners.get(event.type) ?? [])]
      for (const entry of listeners) {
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

  get nodeValue(): string {
    return this._value
  }

  set nodeValue(value: string) {
    this._value = String(value)
  }

  get data(): string {
    return this._value
  }

  set data(value: string) {
    this._value = String(value)
  }

  override get textContent(): string {
    return this._value
  }

  override set textContent(value: string) {
    this._value = String(value)
  }
}

class FakeComment extends FakeNode {
  nodeValue: string
  constructor(value: string, ownerDocument: FakeDocument | null) {
    super(8, '#comment', ownerDocument)
    this.nodeValue = value
  }
  override get textContent(): string {
    return ''
  }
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

  get id(): string {
    return this.attributes.get('id') ?? ''
  }

  set id(v: string) {
    this.attributes.set('id', String(v))
  }

  get className(): string {
    return this.attributes.get('class') ?? ''
  }

  set className(v: string) {
    this.attributes.set('class', String(v))
  }

  get value(): string {
    return this._value
  }

  set value(v: string) {
    this._value = String(v ?? '')
  }

  get checked(): boolean {
    return this._checked
  }

  set checked(v: boolean) {
    this._checked = Boolean(v)
  }

  get defaultValue(): string {
    return this._value
  }

  set defaultValue(v: string) {
    this._value = String(v ?? '')
  }

  get defaultChecked(): boolean {
    return this._checked
  }

  set defaultChecked(v: boolean) {
    this._checked = Boolean(v)
  }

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

  blur() {
    if (this.ownerDocument && this.ownerDocument.activeElement === this) {
      this.ownerDocument.activeElement = this.ownerDocument.body
    }
  }

  click() {
    if (this.disabled) return
    if (this.tagName === 'INPUT' && this.type === 'checkbox') {
      const checkedSetter = Object.getOwnPropertyDescriptor(FakeElement.prototype, 'checked')?.set
      checkedSetter?.call(this, !this._checked)
    }
    this.dispatchEvent(new FakeEvent('click', { bubbles: true, cancelable: true }))
    if (this.tagName === 'BUTTON' && this.type === 'submit') {
      let cur: FakeNode | null = this.parentNode
      while (cur) {
        if (cur instanceof FakeElement && cur.tagName === 'FORM') {
          cur.dispatchEvent(new FakeEvent('submit', { bubbles: true, cancelable: true }))
          break
        }
        cur = cur.parentNode
      }
    }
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
  oninput: unknown = null
  onchange: unknown = null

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

  createElement(tag: string): FakeElement {
    return new FakeElement(tag, this)
  }

  createElementNS(ns: string, tag: string): FakeElement {
    return new FakeElement(tag, this, ns)
  }

  createTextNode(text: string): FakeText {
    return new FakeText(text, this)
  }

  createComment(text: string): FakeComment {
    return new FakeComment(text, this)
  }

  createDocumentFragment(): FakeDocumentFragment {
    return new FakeDocumentFragment(this)
  }

  getElementById(id: string): FakeElement | null {
    return this.documentElement.queryAll(el => el.id === id)[0] ?? null
  }
}

function installFakeDom(): { doc: FakeDocument; container: FakeElement } {
  const doc = new FakeDocument()
  const container = doc.createElement('div')
  doc.body.appendChild(container)
  const win: Record<string, unknown> = {
    document: doc,
    location: new URL('http://localhost:3000/settings?tab=connections'),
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
    addEventListener: () => {},
    removeEventListener: () => {},
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    matchMedia: () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }),
  }
  doc.defaultView = win
  vi.stubGlobal('window', win)
  vi.stubGlobal('document', doc)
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

// ---- Controllable mocks for api, router, and Ant Design primitives ----

const apiMock = vi.fn()
const navigateMock = vi.fn()
const messageSuccessMock = vi.fn()
const messageErrorMock = vi.fn()
const confirmCalls: Array<{
  title?: React.ReactNode
  content?: React.ReactNode
  onOk?: () => unknown
  onCancel?: () => unknown
}> = []

vi.mock('../api', () => ({
  api: (...args: unknown[]) => apiMock(...args),
}))

vi.mock('react-router-dom', () => ({
  useNavigate: () => navigateMock,
}))

vi.mock('./DailyScanSettings', () => ({
  default: () => React.createElement('div', { 'data-testid': 'daily-scan-settings' }),
}))

vi.mock('antd', () => {
  type AnyRecord = Record<string, unknown>

  interface FormStore {
    values: AnyRecord
    initialValues: AnyRecord
    rules: Map<string, Array<{ required?: boolean; whitespace?: boolean; message?: string }>>
    errors: Map<string, string>
    listeners: Set<() => void>
    onValuesChange?: (changed: AnyRecord, all: AnyRecord) => void
    onFinish?: (values: AnyRecord) => void
  }

  function createFormInstance() {
    const store: FormStore = {
      values: {},
      initialValues: {},
      rules: new Map(),
      errors: new Map(),
      listeners: new Set(),
    }
    const notify = () => {
      for (const fn of store.listeners) fn()
    }
    const instance = {
      __store: store,
      getFieldValue(name: string) {
        return store.values[name]
      },
      getFieldsValue() {
        return { ...store.values }
      },
      setFieldValue(name: string, value: unknown) {
        store.values[name] = value
        store.errors.delete(name)
        notify()
      },
      setFieldsValue(next: AnyRecord) {
        Object.assign(store.values, next)
        for (const key of Object.keys(next)) store.errors.delete(key)
        notify()
      },
      async validateFields(names?: string[]) {
        const keys = names ?? [...store.rules.keys()]
        const result: AnyRecord = {}
        let failed = false
        for (const key of keys) {
          const val = store.values[key]
          const rules = store.rules.get(key) ?? []
          let errMsg = ''
          for (const rule of rules) {
            if (rule.required) {
              const empty =
                val === undefined ||
                val === null ||
                (typeof val === 'string' && (rule.whitespace ? !val.trim() : val.length === 0))
              if (empty) {
                errMsg = rule.message ?? '必填'
                break
              }
            }
          }
          if (errMsg) {
            store.errors.set(key, errMsg)
            failed = true
          } else {
            store.errors.delete(key)
            result[key] = val
          }
        }
        notify()
        if (failed) throw new Error('validation failed')
        for (const key of Object.keys(store.values)) {
          if (!names || names.includes(key)) {
            result[key] = store.values[key]
          }
        }
        return result
      },
    }
    return instance
  }

  const FormContext = React.createContext<ReturnType<typeof createFormInstance> | null>(null)

  const FormComponent = ({
    form,
    initialValues,
    onFinish,
    onValuesChange,
    children,
  }: {
    form?: ReturnType<typeof createFormInstance>
    initialValues?: AnyRecord
    onFinish?: (values: AnyRecord) => void
    onValuesChange?: (changed: AnyRecord, all: AnyRecord) => void
    children?: React.ReactNode
  }) => {
    const [fallbackForm] = React.useState(() => createFormInstance())
    const activeForm = form ?? fallbackForm
    const initializedRef = React.useRef(false)
    if (!initializedRef.current) {
      initializedRef.current = true
      activeForm.__store.initialValues = { ...(initialValues ?? {}) }
      activeForm.__store.values = { ...(initialValues ?? {}) }
    }
    activeForm.__store.onFinish = onFinish
    activeForm.__store.onValuesChange = onValuesChange
    return React.createElement(
      FormContext.Provider,
      { value: activeForm },
      React.createElement(
        'form',
        {
          onSubmit: (e: React.FormEvent) => {
            e.preventDefault()
            void activeForm.validateFields().then(
              values => onFinish?.(values),
              () => {},
            )
          },
        },
        children,
      ),
    )
  }

  const FormItem = ({
    name,
    label,
    rules,
    children,
  }: {
    name?: string
    label?: React.ReactNode
    rules?: Array<{ required?: boolean; whitespace?: boolean; message?: string }>
    children?: React.ReactNode
  }) => {
    const form = React.useContext(FormContext)
    const [, setTick] = React.useState(0)

    React.useEffect(() => {
      if (!form) return
      const listener = () => setTick(t => t + 1)
      form.__store.listeners.add(listener)
      return () => {
        form.__store.listeners.delete(listener)
      }
    }, [form])

    React.useEffect(() => {
      if (!form || !name) return
      form.__store.rules.set(name, rules ?? [])
      return () => {
        form.__store.rules.delete(name)
        delete form.__store.values[name]
      }
    }, [form, name, rules])

    let content = children
    if (form && name && React.isValidElement<AnyRecord>(children)) {
      const value = form.getFieldValue(name)
      const originalOnChange = children.props.onChange as ((arg: unknown) => void) | undefined
      content = React.cloneElement(children, {
        name,
        value: value ?? '',
        'aria-label': (children.props['aria-label'] as string | undefined) ?? (typeof label === 'string' ? label : name),
        onChange: (arg: unknown) => {
          const nextValue =
            arg && typeof arg === 'object' && 'target' in arg
              ? (arg as { target: { value: unknown } }).target.value
              : arg
          form.setFieldValue(name, nextValue)
          form.__store.onValuesChange?.({ [name]: nextValue }, form.getFieldsValue())
          originalOnChange?.(arg)
        },
      })
    }

    const err = form && name ? form.__store.errors.get(name) : undefined
    return React.createElement(
      'div',
      { 'data-form-item': name ?? '' },
      label ? React.createElement('label', null, label) : null,
      content,
      err ? React.createElement('div', { role: 'alert' }, err) : null,
    )
  }

  const Form = Object.assign(FormComponent, {
    Item: FormItem,
    useForm: () => {
      const [inst] = React.useState(() => createFormInstance())
      return [inst]
    },
  })

  const InputBase = ({
    value,
    onChange,
    placeholder,
    type = 'text',
    disabled,
    ...rest
  }: {
    value?: string
    onChange?: (e: { target: { value: string } }) => void
    placeholder?: string
    type?: string
    disabled?: boolean
    [key: string]: unknown
  }) =>
    React.createElement('input', {
      ...rest,
      type,
      value: value ?? '',
      placeholder,
      disabled,
      onChange: (e: React.ChangeEvent<HTMLInputElement>) => onChange?.({ target: { value: e.target.value } }),
    })

  const InputPassword = (props: React.ComponentProps<typeof InputBase>) =>
    React.createElement(InputBase, { ...props, type: 'password' })

  const Input = Object.assign(InputBase, { Password: InputPassword })

  const Button = ({
    children,
    onClick,
    htmlType = 'button',
    disabled,
    loading,
    ...rest
  }: {
    children?: React.ReactNode
    onClick?: () => void
    htmlType?: 'button' | 'submit' | 'reset'
    disabled?: boolean
    loading?: boolean
    [key: string]: unknown
  }) =>
    React.createElement(
      'button',
      {
        type: htmlType,
        disabled: Boolean(disabled || loading),
        'aria-label': rest['aria-label'],
        onClick,
      },
      children,
    )

  const Card = ({ id, title, extra, children }: { id?: string; title?: React.ReactNode; extra?: React.ReactNode; children?: React.ReactNode }) =>
    React.createElement(
      'section',
      { id },
      title ? React.createElement('h3', null, title) : null,
      extra,
      children,
    )

  const Alert = ({ type, title, description }: { type?: string; title?: React.ReactNode; description?: React.ReactNode }) =>
    React.createElement(
      'div',
      { role: 'alert', 'data-alert-type': type ?? 'info' },
      title ? React.createElement('div', null, title) : null,
      description ? React.createElement('div', null, description) : null,
    )

  const Tag = ({ color, children }: { color?: string; children?: React.ReactNode }) =>
    React.createElement('span', { 'data-tag-color': color ?? 'default' }, children)

  const Space = ({ children }: { children?: React.ReactNode }) => React.createElement('div', null, children)
  const Spin = () => React.createElement('div', { 'data-spin': 'true' }, 'Loading')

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
        disabled: Boolean(disabled),
        onChange: (e: React.ChangeEvent<HTMLInputElement>) =>
          onChange?.({ target: { checked: e.target.checked } }),
      }),
      children,
    )

  const Select = ({
    value,
    onChange,
    options = [],
    disabled,
    'aria-label': ariaLabel,
  }: {
    value?: string | number | Array<string | number>
    onChange?: (v: unknown) => void
    options?: Array<{ value: string | number; label: React.ReactNode }>
    disabled?: boolean
    'aria-label'?: string
  }) =>
    React.createElement(
      'select',
      {
        'aria-label': ariaLabel,
        value: Array.isArray(value) ? '' : String(value ?? ''),
        disabled: Boolean(disabled),
        onChange: (e: React.ChangeEvent<HTMLSelectElement>) => onChange?.(e.target.value),
      },
      options.map(opt =>
        React.createElement('option', { key: String(opt.value), value: String(opt.value) }, opt.label),
      ),
    )

  const Segmented = ({
    value,
    onChange,
    options = [],
    disabled,
    'aria-label': ariaLabel,
  }: {
    value?: string
    onChange?: (v: string) => void
    options?: Array<{ value: string; label: React.ReactNode }>
    disabled?: boolean
    'aria-label'?: string
  }) =>
    React.createElement(
      'div',
      { role: 'radiogroup', 'aria-label': ariaLabel },
      options.map(opt =>
        React.createElement(
          'button',
          {
            key: opt.value,
            type: 'button',
            disabled: Boolean(disabled),
            'aria-pressed': value === opt.value,
            onClick: () => onChange?.(opt.value),
          },
          opt.label,
        ),
      ),
    )

  const Collapse = ({
    items = [],
  }: {
    items?: Array<{ key: string; label: React.ReactNode; children: React.ReactNode }>
  }) => {
    const [openKeys, setOpenKeys] = React.useState<string[]>([])
    return React.createElement(
      'div',
      null,
      items.map(item => {
        const isOpen = openKeys.includes(item.key)
        return React.createElement(
          'div',
          { key: item.key },
          React.createElement(
            'button',
            {
              type: 'button',
              'aria-expanded': isOpen,
              onClick: () =>
                setOpenKeys(prev => (prev.includes(item.key) ? prev.filter(k => k !== item.key) : [...prev, item.key])),
            },
            item.label,
          ),
          isOpen ? React.createElement('div', null, item.children) : null,
        )
      }),
    )
  }

  const Descriptions = ({ items = [] }: { items?: Array<{ key: string; label: React.ReactNode; children: React.ReactNode }> }) =>
    React.createElement(
      'dl',
      null,
      items.map(item =>
        React.createElement(
          'div',
          { key: item.key },
          React.createElement('dt', null, item.label),
          React.createElement('dd', null, item.children),
        ),
      ),
    )

  const Modal = ({
    open,
    title,
    footer,
    onCancel,
    children,
  }: {
    open?: boolean
    title?: React.ReactNode
    footer?: React.ReactNode
    onCancel?: () => void
    children?: React.ReactNode
  }) => {
    if (!open) return null
    return React.createElement(
      'div',
      { role: 'dialog', 'aria-label': typeof title === 'string' ? title : 'modal' },
      React.createElement('h4', null, title),
      React.createElement('button', { type: 'button', 'aria-label': 'Close', onClick: onCancel }, '×'),
      React.createElement('div', null, children),
      React.createElement('div', { 'data-modal-footer': 'true' }, footer),
    )
  }

  const QRCode = ({
    type,
    value,
    size,
    status,
    onRefresh,
  }: {
    type?: 'svg' | 'canvas'
    value: string
    size?: number
    status?: string
    onRefresh?: () => void
  }) =>
    React.createElement(
      'div',
      { 'data-qrcode-type': type, 'data-qrcode-status': status, 'data-qrcode-value': value },
      type === 'svg'
        ? React.createElement(
            'svg',
            { width: size, height: size, 'data-testid': 'feishu-qr-svg' },
            React.createElement('path', { d: 'M0 0h10v10H0z' }),
          )
        : null,
      status === 'expired'
        ? React.createElement('button', { type: 'button', onClick: onRefresh }, '刷新二维码')
        : null,
    )

  const Switch = ({ checked, onChange, disabled, 'aria-label': ariaLabel }: {
    checked?: boolean
    onChange?: (next: boolean) => void
    disabled?: boolean
    'aria-label'?: string
  }) =>
    React.createElement('button', {
      type: 'button',
      role: 'switch',
      'aria-label': ariaLabel,
      'aria-checked': Boolean(checked),
      disabled: Boolean(disabled),
      onClick: () => onChange?.(!checked),
    })

  const Typography = {
    Text: ({ children }: { children?: React.ReactNode }) => React.createElement('span', null, children),
    Paragraph: ({ children }: { children?: React.ReactNode }) => React.createElement('p', null, children),
  }

  const App = Object.assign(
    ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
    {
      useApp: () => ({
        message: { success: messageSuccessMock, error: messageErrorMock },
        modal: {
          confirm: (config: {
            title?: React.ReactNode
            content?: React.ReactNode
            onOk?: () => unknown
            onCancel?: () => unknown
          }) => {
            confirmCalls.push(config)
          },
        },
      }),
    },
  )

  return {
    Alert,
    App,
    Button,
    Card,
    Checkbox,
    Collapse,
    Descriptions,
    Form,
    Input,
    Modal,
    QRCode,
    Segmented,
    Select,
    Space,
    Spin,
    Switch,
    Tag,
    Typography,
  }
})

// ---- Test helpers ----

function baseSettings(overrides: Partial<FeishuConnectionSettings> = {}): FeishuConnectionSettings {
  return {
    feishu_notification_mode: 'off',
    feishu_domain: 'feishu',
    feishu_app_id: '',
    feishu_app_secret_set: false,
    feishu_recipient_open_id: '',
    feishu_webhook_url: '',
    feishu_webhook_signing_secret_set: false,
    feishu_worker_online: false,
    feishu_meta: {
      auth_source: 'none',
      bot_name: '',
      connected_at: null,
      last_test_at: null,
      last_test_ok: null,
      last_test_detail: '',
      last_delivery_at: null,
      last_delivery_kind: '',
      last_delivery_status: '',
      last_delivery_error_code: '',
      last_delivery_message_id: '',
    },
    ...overrides,
  }
}

function findButton(root: FakeElement, label: string): FakeElement {
  const btn = root.queryAll(el => el.tagName === 'BUTTON' && el.textContent.trim().includes(label))[0]
  if (!btn) {
    throw new Error(`Button containing "${label}" not found. Existing buttons: ${root.queryAll(el => el.tagName === 'BUTTON').map(b => b.textContent).join(' | ')}`)
  }
  return btn
}

function findInput(root: FakeElement, name: string): FakeElement {
  const input = root.queryAll(el => el.tagName === 'INPUT' && el.name === name)[0]
  if (!input) {
    throw new Error(`Input name="${name}" not found`)
  }
  return input
}

function findCheckboxByLabel(root: FakeElement, labelText: string): FakeElement {
  const label = root.queryAll(el => el.tagName === 'LABEL' && el.textContent.includes(labelText))[0]
  if (!label) throw new Error(`Checkbox label "${labelText}" not found`)
  const input = label.queryAll(el => el.tagName === 'INPUT' && el.type === 'checkbox')[0]
  if (!input) throw new Error(`Checkbox input under "${labelText}" not found`)
  return input
}

async function flushMicrotasks(rounds = 6) {
  for (let i = 0; i < rounds; i += 1) {
    await act(async () => {
      await Promise.resolve()
    })
  }
}

async function setInputValue(input: FakeElement, value: string) {
  await act(async () => {
    const valueSetter = Object.getOwnPropertyDescriptor(FakeElement.prototype, 'value')?.set
    valueSetter?.call(input, value)
    input.dispatchEvent(new FakeEvent('input', { bubbles: true }))
    input.dispatchEvent(new FakeEvent('change', { bubbles: true }))
  })
}

async function clickEl(el: FakeElement) {
  await act(async () => {
    el.click()
  })
}

let createRootFn: typeof import('react-dom/client').createRoot

beforeAll(async () => {
  installFakeDom()
  const mod = await import('react-dom/client')
  createRootFn = mod.createRoot
})

afterAll(() => {
  vi.unstubAllGlobals()
})

describe('FeishuConnectionCard', () => {
  let root: Root | null = null
  let container: FakeElement
  let queryClient: QueryClient

  beforeEach(() => {
    vi.useFakeTimers()
    apiMock.mockReset()
    navigateMock.mockReset()
    messageSuccessMock.mockReset()
    messageErrorMock.mockReset()
    confirmCalls.length = 0
    const dom = installFakeDom()
    container = dom.container
    queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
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
    vi.useRealTimers()
  })

  async function mountCard(settings: FeishuConnectionSettings) {
    queryClient.setQueryData(['workspace-settings'], { llm_provider: 'ollama', ...settings })
    root = createRootFn(container as unknown as Element)
    await act(async () => {
      root?.render(
        React.createElement(
          QueryClientProvider,
          { client: queryClient },
          React.createElement(FeishuConnectionCard, { data: settings }),
        ),
      )
    })
    await flushMicrotasks()
  }

  it('renders Ant Design real QRCode component strictly as inline SVG with zero external img URLs', async () => {
    const realAntd = await vi.importActual<typeof import('antd')>('antd')
    const html = renderToStaticMarkup(
      React.createElement(realAntd.QRCode, {
        type: 'svg',
        value: 'https://open.feishu.cn/connect/qr?token=test123',
        size: 208,
      }),
    )
    expect(html).toContain('<svg')
    expect(html).toContain('<path')
    expect(html).not.toContain('<img')
  })

  it('completes QR scan flow: starts session, renders SVG QR, polls with slow_down & brand_switched, updates cache and shows welcome status', async () => {
    const updatedSettings = baseSettings({
      feishu_notification_mode: 'app',
      feishu_domain: 'lark',
      feishu_app_id: 'cli_bot_001',
      feishu_app_secret_set: true,
      feishu_recipient_open_id: 'ou_1234567890abcdef',
      feishu_worker_online: true,
      feishu_meta: {
        auth_source: 'qr',
        bot_name: 'PersonaRadar 论文助手',
        connected_at: '2026-12-14T06:00:00Z',
        last_test_at: null,
        last_test_ok: null,
        last_test_detail: '',
        last_delivery_at: null,
        last_delivery_kind: '',
        last_delivery_status: '',
        last_delivery_error_code: '',
        last_delivery_message_id: '',
      },
    })

    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries')

    let pollCount = 0
    apiMock.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/member/workspace-settings/feishu/qr/start') {
        expect(init?.method).toBe('POST')
        expect(init?.signal).toBeInstanceOf(AbortSignal)
        return Promise.resolve({
          session_id: 'sess-1',
          qr_url: 'https://open.feishu.cn/connect/qr?code=ABCD-1234',
          user_code: 'ABCD-1234',
          expires_in: 120,
          expires_at: new Date(Date.now() + 120_000).toISOString(),
          interval: 2,
          brand: 'feishu',
        })
      }
      if (path === '/api/member/workspace-settings/feishu/qr/sess-1') {
        expect(init?.method).toBe('GET')
        expect(init?.signal).toBeInstanceOf(AbortSignal)
        pollCount += 1
        if (pollCount === 1) {
          return Promise.resolve({
            session_id: 'sess-1',
            status: 'slow_down',
            interval: 4,
            brand: 'lark',
            brand_switched: true,
            detail: 'Switched to Lark',
          })
        }
        return Promise.resolve({
          session_id: 'sess-1',
          status: 'succeeded',
          interval: 4,
          brand: 'lark',
          brand_switched: true,
          detail: 'Connected',
          welcome_sent: true,
          welcome_detail: '已发送欢迎卡片到飞书私聊',
          settings: updatedSettings,
        })
      }
      return Promise.reject(new Error(`Unexpected call: ${path}`))
    })

    await mountCard(baseSettings())
    expect(container.textContent).toContain('未连接')

    await clickEl(findButton(container, '扫码连接飞书'))
    await flushMicrotasks()

    const qrSvgs = container.queryAll(
      el => el.tagName.toLowerCase() === 'svg' && el.getAttribute('data-testid') === 'feishu-qr-svg',
    )
    expect(qrSvgs).toHaveLength(1)
    expect(container.queryAll(el => el.tagName === 'IMG')).toHaveLength(0)
    expect(container.textContent).toContain('ABCD-1234')
    const externalLinks = container.queryAll(el => el.tagName === 'A')
    expect(externalLinks).toHaveLength(1)
    expect(externalLinks[0].getAttribute('href')).toBe('https://open.feishu.cn/connect/qr?code=ABCD-1234')
    expect(externalLinks[0].getAttribute('target')).toBe('_blank')
    expect(externalLinks[0].getAttribute('rel')).toBe('noopener noreferrer')

    // Poll #1 after 2s -> slow_down (4s, bumped to max(4, 2+5) = 7s) + brand_switched
    await act(async () => {
      vi.advanceTimersByTime(2000)
    })
    await flushMicrotasks()
    expect(pollCount).toBe(1)
    expect(container.textContent).toContain('已识别国际版 Lark 账号，正在自动切换域名完成绑定…')

    // After 4s it must still respect slow_down backoff (>= 7s)
    await act(async () => {
      vi.advanceTimersByTime(4000)
    })
    await flushMicrotasks()
    expect(pollCount).toBe(1)

    // After additional 3s (total 7s) -> Poll #2 returns succeeded
    await act(async () => {
      vi.advanceTimersByTime(3000)
    })
    await flushMicrotasks()
    expect(pollCount).toBe(2)

    expect(container.textContent).toContain('飞书已连接：PersonaRadar 论文助手')
    expect(container.textContent).toContain('已发送欢迎卡片到飞书私聊')

    const cached = queryClient.getQueryData<Record<string, unknown>>(['workspace-settings'])
    expect(cached?.llm_provider).toBe('ollama')
    expect(cached?.feishu_notification_mode).toBe('app')
    expect(cached?.feishu_domain).toBe('lark')
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: deliveryKey })
  })

  it('handles expired and denied QR states and supports one-click refresh', async () => {
    let startCount = 0
    apiMock.mockImplementation((path: string) => {
      if (path === '/api/member/workspace-settings/feishu/qr/start') {
        startCount += 1
        return Promise.resolve({
          session_id: `sess-${startCount}`,
          qr_url: `https://open.feishu.cn/connect/qr?code=CODE-${startCount}`,
          user_code: `CODE-${startCount}`,
          expires_in: 120,
          expires_at: new Date(Date.now() + 120_000).toISOString(),
          interval: 2,
          brand: 'feishu',
        })
      }
      if (path === '/api/member/workspace-settings/feishu/qr/sess-1') {
        return Promise.resolve({
          session_id: 'sess-1',
          status: 'expired',
          interval: 2,
          brand: 'feishu',
          brand_switched: false,
          detail: '二维码已超时过期',
        })
      }
      if (path === '/api/member/workspace-settings/feishu/qr/sess-2') {
        return Promise.resolve({
          session_id: 'sess-2',
          status: 'denied',
          interval: 2,
          brand: 'feishu',
          brand_switched: false,
          detail: '用户拒绝了飞书授权',
        })
      }
      return Promise.resolve({
        session_id: 'sess-3',
        status: 'pending',
        interval: 5,
        brand: 'feishu',
        brand_switched: false,
        detail: '',
      })
    })

    await mountCard(baseSettings())
    await clickEl(findButton(container, '扫码连接飞书'))
    await flushMicrotasks()

    await act(async () => {
      vi.advanceTimersByTime(2000)
    })
    await flushMicrotasks()
    expect(container.textContent).toContain('二维码已超时过期')

    // One-click refresh starts sess-2
    await clickEl(findButton(container, '重新生成二维码'))
    await flushMicrotasks()
    expect(startCount).toBe(2)
    expect(container.textContent).toContain('CODE-2')

    // sess-2 returns denied
    await act(async () => {
      vi.advanceTimersByTime(2000)
    })
    await flushMicrotasks()
    expect(container.textContent).toContain('用户拒绝了飞书授权')

    // One-click refresh starts sess-3
    await clickEl(findButton(container, '重新生成二维码'))
    await flushMicrotasks()
    expect(startCount).toBe(3)
    expect(container.textContent).toContain('CODE-3')
  })

  it('cancels session and aborts in-flight poll when QR modal is closed', async () => {
    let pollSignal: AbortSignal | undefined
    const cancelCalls: string[] = []

    apiMock.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/member/workspace-settings/feishu/qr/start') {
        return Promise.resolve({
          session_id: 'sess-abort',
          qr_url: 'https://open.larksuite.com/connect/qr?code=LARK-9',
          user_code: 'LARK-9',
          expires_in: 120,
          expires_at: new Date(Date.now() + 120_000).toISOString(),
          interval: 2,
          brand: 'lark',
        })
      }
      if (path === '/api/member/workspace-settings/feishu/qr/sess-abort') {
        pollSignal = init?.signal ?? undefined
        return new Promise((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => {
            const err = new Error('aborted')
            err.name = 'AbortError'
            reject(err)
          })
        })
      }
      if (path === '/api/member/workspace-settings/feishu/qr/sess-abort/cancel') {
        cancelCalls.push(path)
        return Promise.resolve({ cancelled: true })
      }
      return Promise.reject(new Error(`Unexpected call: ${path}`))
    })

    await mountCard(baseSettings())
    await clickEl(findButton(container, '扫码连接飞书'))
    await flushMicrotasks()

    // Trigger in-flight poll
    await act(async () => {
      vi.advanceTimersByTime(2000)
    })
    await flushMicrotasks()
    expect(pollSignal).toBeDefined()
    expect(pollSignal?.aborted).toBe(false)

    // Close modal while poll is in flight
    await clickEl(findButton(container, '取消扫码'))
    await flushMicrotasks()

    expect(pollSignal?.aborted).toBe(true)
    expect(cancelCalls).toEqual(['/api/member/workspace-settings/feishu/qr/sess-abort/cancel'])
  })

  it.each([
    'javascript:alert(1)',
    'https://evil.example/connect/qr?code=1',
    'http://open.feishu.cn/connect/qr?code=1',
    'https://open.feishu.cn.evil.example/connect/qr',
  ])('rejects unsafe or non-Feishu qr_url %s and never renders external link or QR SVG', async badUrl => {
    const cancelCalls: string[] = []
    apiMock.mockImplementation((path: string) => {
      if (path === '/api/member/workspace-settings/feishu/qr/start') {
        return Promise.resolve({
          session_id: 'sess-bad',
          qr_url: badUrl,
          user_code: 'BAD-1',
          expires_in: 120,
          expires_at: new Date(Date.now() + 120_000).toISOString(),
          interval: 2,
          brand: 'feishu',
        })
      }
      if (path === '/api/member/workspace-settings/feishu/qr/sess-bad/cancel') {
        cancelCalls.push(path)
        return Promise.resolve({ cancelled: true })
      }
      return Promise.reject(new Error(`Unexpected poll for untrusted url: ${path}`))
    })

    await mountCard(baseSettings())
    await clickEl(findButton(container, '扫码连接飞书'))
    await flushMicrotasks()

    expect(container.queryAll(el => el.tagName === 'A')).toHaveLength(0)
    expect(
      container.queryAll(
        el => el.tagName.toLowerCase() === 'svg' && el.getAttribute('data-testid') === 'feishu-qr-svg',
      ),
    ).toHaveLength(0)
    expect(container.textContent).toContain('不受信任')
    expect(cancelCalls).toEqual(['/api/member/workspace-settings/feishu/qr/sess-bad/cancel'])
  })

  it('masks sensitive IDs, confirms before re-scan/disconnect, and sends test message', async () => {
    const connected = baseSettings({
      feishu_notification_mode: 'app',
      feishu_domain: 'feishu',
      feishu_app_id: 'cli_saved_1',
      feishu_app_secret_set: true,
      feishu_recipient_open_id: 'ou_1234567890abcdef',
      feishu_worker_online: true,
      feishu_meta: {
        auth_source: 'qr',
        bot_name: '科研雷达机器人',
        connected_at: '2026-12-14T05:00:00Z',
        last_test_at: '2026-12-14T05:10:00Z',
        last_test_ok: true,
        last_test_detail: '已送达',
        last_delivery_at: '2026-12-14T05:30:00Z',
        last_delivery_kind: 'paper',
        last_delivery_status: 'sent',
        last_delivery_error_code: '',
        last_delivery_message_id: 'om_prev_001',
      },
    })

    const calls: Array<{ path: string; method?: string; body?: string }> = []
    apiMock.mockImplementation((path: string, init?: RequestInit) => {
      calls.push({ path, method: init?.method, body: typeof init?.body === 'string' ? init.body : undefined })
      if (path === '/api/member/workspace-settings/feishu/test') {
        return Promise.resolve({
          ok: true,
          detail: '测试卡片发送成功',
          message_id: 'om_test_999',
          mode: 'app',
        })
      }
      if (path === '/api/member/workspace-settings/feishu' && init?.method === 'PUT') {
        return Promise.resolve(baseSettings())
      }
      return Promise.resolve({})
    })

    await mountCard(connected)

    // Summary shows masked open_id and never exposes raw full open_id
    expect(container.textContent).toContain('已连接')
    expect(container.textContent).toContain('飞书私聊机器人')
    expect(container.textContent).toContain('国内飞书')
    expect(container.textContent).toContain('卡片反馈在线')
    expect(container.textContent).toContain('科研雷达机器人')
    expect(container.textContent).toContain('ou_1234…cdef')
    expect(container.textContent).not.toContain('ou_1234567890abcdef')

    // Re-scan requires confirmation first
    await clickEl(findButton(container, '重新扫码绑定'))
    expect(confirmCalls).toHaveLength(1)
    expect(String(confirmCalls[0].content)).toContain('覆盖当前已保存的飞书凭据')
    expect(calls).toHaveLength(0)

    // Test saved config button
    await clickEl(findButton(container, '发送测试消息'))
    await flushMicrotasks()
    expect(calls[0]).toEqual({ path: '/api/member/workspace-settings/feishu/test', method: 'POST', body: undefined })
    expect(container.textContent).toContain('测试卡片发送成功')
    expect(container.textContent).toContain('om_test_999')

    // Disconnect requires confirm and sends mode=off, disconnect=true
    await clickEl(findButton(container, '断开连接'))
    expect(confirmCalls).toHaveLength(2)
    await act(async () => {
      await confirmCalls[1].onOk?.()
    })
    await flushMicrotasks()

    const putCall = calls.find(c => c.path === '/api/member/workspace-settings/feishu' && c.method === 'PUT')
    expect(putCall).toBeDefined()
    expect(JSON.parse(putCall!.body!)).toEqual({ mode: 'off', disconnect: true })
    expect(queryClient.getQueryData<Record<string, unknown>>(['workspace-settings'])?.feishu_notification_mode).toBe('off')
  })

  it('supports collapsible manual App and Webhook save/test and clears secrets across save and mode switches', async () => {
    const requests: Array<{ path: string; method?: string; body: Record<string, unknown> }> = []
    apiMock.mockImplementation((path: string, init?: RequestInit) => {
      const parsed = typeof init?.body === 'string' ? (JSON.parse(init.body) as Record<string, unknown>) : {}
      requests.push({ path, method: init?.method, body: parsed })
      if (path.endsWith('/test')) {
        return Promise.resolve({ ok: true, detail: '草稿配置测试通过', message_id: 'om_draft_1', mode: parsed.mode })
      }
      if (parsed.mode === 'app') {
        return Promise.resolve(
          baseSettings({
            feishu_notification_mode: 'app',
            feishu_domain: 'feishu',
            feishu_app_id: String(parsed.app_id ?? ''),
            feishu_app_secret_set: true,
            feishu_recipient_open_id: String(parsed.recipient_open_id ?? ''),
          }),
        )
      }
      return Promise.resolve(
        baseSettings({
          feishu_notification_mode: 'webhook',
          feishu_webhook_url: String(parsed.webhook_url ?? ''),
          feishu_webhook_signing_secret_set: Boolean(parsed.webhook_signing_secret),
        }),
      )
    })

    await mountCard(baseSettings({ feishu_webhook_signing_secret_set: true }))

    // Expand manual panel
    await clickEl(findButton(container, '高级：手动配置已有应用 / Webhook 群机器人'))
    await flushMicrotasks()

    await setInputValue(findInput(container, 'app_id'), 'cli_manual_1')
    await setInputValue(findInput(container, 'app_secret'), 'sec_super_secret')
    await setInputValue(findInput(container, 'recipient_open_id'), 'ou_manual_user')

    // Test manual draft
    await clickEl(findButton(container, '测试配置'))
    await flushMicrotasks()
    expect(requests[0]).toEqual({
      path: '/api/member/workspace-settings/feishu/test',
      method: 'POST',
      body: {
        mode: 'app',
        domain: 'feishu',
        app_id: 'cli_manual_1',
        app_secret: 'sec_super_secret',
        recipient_open_id: 'ou_manual_user',
      },
    })
    expect(container.textContent).toContain('草稿配置测试通过')

    // Save manual app config -> clears app_secret input
    await clickEl(findButton(container, '保存配置'))
    await flushMicrotasks()
    expect(requests[1]).toEqual({
      path: '/api/member/workspace-settings/feishu',
      method: 'PUT',
      body: {
        mode: 'app',
        domain: 'feishu',
        app_id: 'cli_manual_1',
        app_secret: 'sec_super_secret',
        recipient_open_id: 'ou_manual_user',
      },
    })
    expect(findInput(container, 'app_secret').value).toBe('')

    // Type a secret in app mode, then switch to webhook mode -> app secret must NOT leak
    await setInputValue(findInput(container, 'app_secret'), 'ephemeral_secret')
    await clickEl(findButton(container, '飞书群机器人（Webhook）'))
    await flushMicrotasks()

    await setInputValue(findInput(container, 'webhook_url'), 'https://open.feishu.cn/open-apis/bot/v2/hook/abc123456789')
    await clickEl(findCheckboxByLabel(container, '清除已保存的签名密钥'))
    await clickEl(findButton(container, '保存配置'))
    await flushMicrotasks()

    expect(requests[2]).toEqual({
      path: '/api/member/workspace-settings/feishu',
      method: 'PUT',
      body: {
        mode: 'webhook',
        webhook_url: 'https://open.feishu.cn/open-apis/bot/v2/hook/abc123456789',
        clear_webhook_signing_secret: true,
      },
    })
  })

  it('masks webhook path, shows offline callback pill in app mode, and displays test error alerts', async () => {
    apiMock.mockResolvedValueOnce({
      ok: false,
      detail: '群机器人签名校验未通过',
      mode: 'webhook',
    })

    await mountCard(
      baseSettings({
        feishu_notification_mode: 'webhook',
        feishu_domain: 'feishu',
        feishu_webhook_url: 'https://open.larksuite.com/open-apis/bot/v2/hook/abcd1234-5678-90ef-ghij-klmn98765432',
        feishu_webhook_signing_secret_set: true,
        feishu_meta: {
          auth_source: 'webhook',
          bot_name: '',
          connected_at: '2026-12-14T05:00:00Z',
          last_test_at: null,
          last_test_ok: null,
          last_test_detail: '',
          last_delivery_at: null,
          last_delivery_kind: '',
          last_delivery_status: '',
          last_delivery_error_code: '',
          last_delivery_message_id: '',
        },
      }),
    )

    expect(container.textContent).toContain('飞书群 Webhook')
    expect(container.textContent).toContain('Lark 国际版')
    expect(container.textContent).toContain('open.larksuite.com/open-apis/bot/v2/hook/abcd…5432')
    expect(container.textContent).not.toContain('abcd1234-5678-90ef-ghij-klmn98765432')

    await clickEl(findButton(container, '发送测试消息'))
    await flushMicrotasks()
    expect(container.textContent).toContain('群机器人签名校验未通过')

    // Re-render in app mode with worker offline -> shows offline callback pill
    await act(async () => {
      root?.render(
        React.createElement(
          QueryClientProvider,
          { client: queryClient },
          React.createElement(FeishuConnectionCard, {
            data: baseSettings({
              feishu_notification_mode: 'app',
              feishu_recipient_open_id: 'ou_abcdef123456',
              feishu_worker_online: false,
            }),
          }),
        ),
      )
    })
    await flushMicrotasks()
    expect(container.textContent).toContain('卡片反馈连接中/未启用')
  })

  it('cancels previous session when switching QR brand and expires locally when countdown hits zero', async () => {
    const startBodies: Array<Record<string, unknown>> = []
    const cancelled: string[] = []
    let larkPolls = 0

    apiMock.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/member/workspace-settings/feishu/qr/start') {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        startBodies.push(body)
        const isLark = body.brand === 'lark'
        return Promise.resolve({
          session_id: isLark ? 'sess-lark' : 'sess-feishu',
          qr_url: isLark
            ? 'https://open.larksuite.com/connect/qr?code=LARK-1'
            : 'https://open.feishu.cn/connect/qr?code=FS-1',
          user_code: isLark ? 'LARK-1' : 'FS-1',
          expires_in: isLark ? 3 : 120,
          expires_at: new Date(Date.now() + (isLark ? 3000 : 120_000)).toISOString(),
          interval: 5,
          brand: isLark ? 'lark' : 'feishu',
        })
      }
      if (path.endsWith('/cancel')) {
        cancelled.push(path)
        return Promise.resolve({ cancelled: true })
      }
      if (path === '/api/member/workspace-settings/feishu/qr/sess-lark') {
        larkPolls += 1
        return Promise.resolve({
          session_id: 'sess-lark',
          status: 'pending',
          interval: 5,
          brand: 'lark',
          brand_switched: false,
          detail: '',
        })
      }
      return Promise.reject(new Error(`Unexpected call: ${path}`))
    })

    await mountCard(baseSettings())
    await clickEl(findButton(container, '扫码连接飞书'))
    await flushMicrotasks()
    expect(startBodies[0]).toEqual({ brand: 'feishu' })

    // Switch brand to Lark inside modal -> cancels feishu session and starts lark session
    await clickEl(findButton(container, 'Lark（国际版）'))
    await flushMicrotasks()
    expect(cancelled).toEqual(['/api/member/workspace-settings/feishu/qr/sess-feishu/cancel'])
    expect(startBodies[1]).toEqual({ brand: 'lark' })
    expect(container.textContent).toContain('LARK-1')

    // Local 3s countdown expires before the 5s poll -> stops polling & transitions to expired
    await act(async () => {
      vi.advanceTimersByTime(3500)
    })
    await flushMicrotasks()
    expect(container.textContent).toContain('二维码已过期')

    // Advancing past 5s must NOT fire stale poll
    await act(async () => {
      vi.advanceTimersByTime(6000)
    })
    await flushMicrotasks()
    expect(larkPolls).toBe(0)
  })
})

describe('DeliverySettings Feishu toggles', () => {
  let root: Root | null = null
  let container: FakeElement
  let queryClient: QueryClient

  beforeEach(() => {
    apiMock.mockReset()
    navigateMock.mockReset()
    messageSuccessMock.mockReset()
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

  function deliveryPayload(connected: boolean): DeliveryStatus {
    return {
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
      directions: [{ direction_id: 1, name: 'AI Agents' }],
      timezone: 'Asia/Shanghai',
      news_schedule: { next_run_at: null, status: 'idle' },
      paper_enabled: true,
      feishu_connected: connected,
      feishu_mode: connected ? 'app' : 'off',
      feishu_worker_online: connected,
    }
  }

  async function waitForQueryFlush() {
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 25))
    })
    await flushMicrotasks()
  }

  it('disables the 4 Feishu checkboxes when disconnected and navigates via SPA router to #feishu-connection', async () => {
    apiMock.mockResolvedValue(deliveryPayload(false))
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
    await waitForQueryFlush()

    expect(findCheckboxByLabel(container, '定时论文推送同步到飞书').disabled).toBe(true)
    expect(findCheckboxByLabel(container, '手动扫描论文也同步到飞书').disabled).toBe(true)
    expect(findCheckboxByLabel(container, '每日资讯汇总同步到飞书').disabled).toBe(true)
    expect(findCheckboxByLabel(container, '发现新资讯聚合推送到飞书').disabled).toBe(true)
    expect(container.textContent).toContain('未连接飞书')

    await clickEl(findButton(container, '前往连接飞书'))
    expect(navigateMock).toHaveBeenCalledWith('/settings?tab=connections#feishu-connection')
  })

  it('enables and persists the 4 Feishu checkboxes when connected', async () => {
    const initial = deliveryPayload(true)
    let savedBody: Record<string, unknown> | null = null
    apiMock.mockImplementation((path: string, init?: RequestInit) => {
      if (path === '/api/member/radar/delivery' && (!init || !init.method || init.method === 'GET')) {
        return Promise.resolve(initial)
      }
      if (path === '/api/member/radar/delivery' && init?.method === 'PUT') {
        savedBody = JSON.parse(String(init.body)) as Record<string, unknown>
        return Promise.resolve({ ...initial, preferences: { ...initial.preferences, ...savedBody } })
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
    await waitForQueryFlush()

    const cbPaper = findCheckboxByLabel(container, '定时论文推送同步到飞书')
    const cbManual = findCheckboxByLabel(container, '手动扫描论文也同步到飞书')
    const cbNews = findCheckboxByLabel(container, '每日资讯汇总同步到飞书')
    const cbRealtime = findCheckboxByLabel(container, '发现新资讯聚合推送到飞书')
    expect(cbPaper.disabled).toBe(false)
    expect(cbManual.disabled).toBe(false)
    expect(cbNews.disabled).toBe(false)
    expect(cbRealtime.disabled).toBe(false)

    await clickEl(cbPaper)
    await clickEl(cbRealtime)
    await clickEl(findButton(container, '保存推送设置'))
    await waitForQueryFlush()

    expect(savedBody).toMatchObject({
      paper_feishu: true,
      manual_scan_feishu: false,
      news_feishu: false,
      realtime_feishu: true,
    })
  })
})
