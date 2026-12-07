import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

/** Renders model-generated or release-note Markdown. Raw HTML stays disabled. */
export default function Markdown({ children }: { children?: string | null }) {
  if (!children) return null
  return <div className="topic-markdown">
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      components={{
        a: ({ href, children: content }) => (
          <a href={href} target="_blank" rel="noopener noreferrer">{content}</a>
        ),
      }}
    >
      {children}
    </ReactMarkdown>
  </div>
}
