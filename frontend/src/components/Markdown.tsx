import ReactMarkdown, { type Components } from "react-markdown"
import remarkBreaks from "remark-breaks"
import remarkGfm from "remark-gfm"
import { cn } from "@/lib/utils"

// Raw HTML in the source is not rendered (react-markdown's default), so agreement text can't inject markup.
const components: Components = {
  h1: ({ node: _, ...props }) => <h2 className="font-display text-2xl font-semibold tracking-tight" {...props} />,
  h2: ({ node: _, ...props }) => <h3 className="pt-2 text-lg font-semibold tracking-tight" {...props} />,
  h3: ({ node: _, ...props }) => <h4 className="pt-1 font-semibold" {...props} />,
  p: ({ node: _, ...props }) => <p className="leading-relaxed" {...props} />,
  ul: ({ node: _, ...props }) => <ul className="list-disc space-y-1 pl-5" {...props} />,
  ol: ({ node: _, ...props }) => <ol className="list-decimal space-y-1 pl-5" {...props} />,
  a: ({ node: _, ...props }) => <a className="text-primary underline underline-offset-4" target="_blank" rel="noreferrer" {...props} />,
  table: ({ node: _, ...props }) => <div className="overflow-x-auto"><table className="w-full text-left text-sm" {...props} /></div>,
  th: ({ node: _, ...props }) => <th className="border-b border-border px-3 py-2 font-semibold" {...props} />,
  td: ({ node: _, ...props }) => <td className="border-b border-border px-3 py-2 align-top" {...props} />,
  hr: () => <hr className="border-border" />,
}

/** Renders Markdown (headings, lists, tables, emphasis) as styled HTML. */
export default function Markdown({ children, className }: { children: string; className?: string }) {
  return (
    <div className={cn("space-y-3 text-sm wrap-anywhere", className)}>
      <ReactMarkdown remarkPlugins={[remarkGfm, remarkBreaks]} components={components}>{children}</ReactMarkdown>
    </div>
  )
}
