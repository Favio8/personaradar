import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

/** Renders model-generated Markdown (report prose and AI answers). Raw HTML stays disabled. */
export default function Markdown({ children }: { children?: string | null }) {
  if (!children) return null
  return <div className="topic-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]}>{children}</ReactMarkdown></div>
}
