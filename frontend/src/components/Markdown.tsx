import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { safeHttpUrl } from './safeUrl'

/** Renders model-generated or release-note Markdown. Raw HTML and remote images stay disabled. */
export default function Markdown({ children }: { children?: string | null }) {
  if (!children) return null
  return <div className="topic-markdown">
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      disallowedElements={['img']}
      components={{
        a: ({ href, children: content }) => {
          const safe = safeHttpUrl(href)
          return safe
            ? <a href={safe} target="_blank" rel="noopener noreferrer">{content}</a>
            : <span>{content}</span>
        },
      }}
    >
      {children}
    </ReactMarkdown>
  </div>
}
