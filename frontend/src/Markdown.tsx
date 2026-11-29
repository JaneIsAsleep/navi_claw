import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import s from './App.module.css'

export function Markdown({ children, feed = false }: { children: string; feed?: boolean }) {
  return <div className={s.markdown}><ReactMarkdown
    skipHtml={feed}
    remarkPlugins={[remarkGfm]}
    components={{
      a: ({ href, children }) => feed
        ? <span>{children}</span>
        : <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>,
      ...(feed ? { img: () => null } : {}),
    }}
  >{children}</ReactMarkdown></div>
}
