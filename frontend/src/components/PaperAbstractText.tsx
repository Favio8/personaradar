import type { Parent, PhrasingContent, Root, RootContent } from 'mdast'
import ReactMarkdown from 'react-markdown'
import rehypeKatex from 'rehype-katex'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import 'katex/dist/katex.min.css'
import { safeHttpUrl } from './safeUrl'

function normalizeMathDelimiters(source: string) {
  // Keep Markdown code spans and fences intact while accepting arXiv's TeX delimiters.
  return source.replace(
    /(?<!\x60)(\x60+)[\s\S]*?\1(?!\x60)|(?<!\\)\\\(([^\r\n]+?)\\\)|(?<!\\)(?:\\\[([\s\S]+?)\\\]|\$\$([^\r\n]+?)\$\$)/g,
    (match, code, inline, bracketBlock, dollarBlock) => {
      if (code) return match
      if (inline !== undefined) return '$' + inline + '$'
      return '\n\n$$\n' + (bracketBlock ?? dollarBlock).trim() + '\n$$\n\n'
    },
  )
}

function groupEnd(value: string, start: number) {
  let depth = 1
  for (let index = start; index < value.length; index++) {
    if (value[index] === '\\') index++
    else if (value[index] === '{') depth++
    else if (value[index] === '}' && --depth === 0) return index
  }
  return -1
}

function formatTexText(value: string, depth = 0): PhrasingContent[] {
  const nodes: PhrasingContent[] = []
  const style = /(?<!\\)\\(textbf|textit|emph)\{/g
  let cursor = 0
  for (let match = style.exec(value); match && depth < 16; match = style.exec(value)) {
    const start = style.lastIndex
    const end = groupEnd(value, start)
    if (end < 0) break
    if (match.index > cursor) nodes.push({ type: 'text', value: value.slice(cursor, match.index) })
    const children = formatTexText(value.slice(start, end), depth + 1)
    nodes.push({ type: match[1] === 'textbf' ? 'strong' : 'emphasis', children })
    cursor = style.lastIndex = end + 1
  }
  if (cursor < value.length) nodes.push({ type: 'text', value: value.slice(cursor) })
  return nodes
}

function remarkTexProse() {
  function visit(parent: Parent) {
    parent.children = parent.children.flatMap<RootContent>(node => {
      if (node.type === 'text') return formatTexText(node.value)
      if ('children' in node) visit(node)
      return node
    })
  }
  return (root: Root) => visit(root)
}

export default function PaperAbstractText({ text, lang }: { text: string; lang?: string }) {
  return <div className="abstract-text" lang={lang}>
    <ReactMarkdown
      remarkPlugins={[remarkGfm, remarkMath, remarkTexProse]}
      rehypePlugins={[[rehypeKatex, { trust: false, strict: 'ignore', maxSize: 20 }]]}
      disallowedElements={['img']}
      components={{
        a: ({ href, children: content }) => {
          const safe = safeHttpUrl(href)
          return safe
            ? <a href={safe} target="_blank" rel="noopener noreferrer">{content}</a>
            : <span>{content}</span>
        },
      }}
    >{normalizeMathDelimiters(text)}</ReactMarkdown>
  </div>
}
