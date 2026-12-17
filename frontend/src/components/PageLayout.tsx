import { ChevronRight } from "lucide-react"
import type { ReactNode } from "react"

type PageLink = { href: string; label: string }

export const projectsLink: PageLink = { href: "/project", label: "Projects" }

export function PageHeader({ title, ancestors, description, facts, actions }: {
  title: string
  ancestors?: PageLink[]
  description?: ReactNode
  facts?: { label: string; value: ReactNode }[]
  actions?: ReactNode
}) {
  return (
    <header className="mb-6 space-y-3">
      {ancestors && (
        <nav aria-label="Breadcrumb">
          <ol className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground">
            {ancestors.map(({ href, label }) => (
              <li key={href} className="flex min-w-0 items-center gap-2">
                <a href={href} className="rounded-sm wrap-anywhere hover:underline">{label}</a>
                <ChevronRight aria-hidden="true" className="size-3.5 shrink-0" />
              </li>
            ))}
            <li aria-current="page" className="min-w-0 font-medium text-foreground wrap-anywhere">{title}</li>
          </ol>
        </nav>
      )}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 space-y-2">
          <h1 className="font-display text-[34px] leading-tight font-semibold tracking-[-0.01em] wrap-anywhere">{title}</h1>
          {description && <div className="max-w-3xl text-sm leading-relaxed text-muted-foreground">{description}</div>}
          {facts && facts.length > 0 && <dl className="flex flex-wrap gap-2 wrap-anywhere">
            {facts.map(({ label, value }) => (
              <div key={label} className="page-fact">
                <dt className="inline text-muted-foreground">{label}</dt>{" "}
                <dd className="inline font-semibold">{value}</dd>
              </div>
            ))}
          </dl>}
        </div>
        {actions}
      </div>
    </header>
  )
}

export function SectionLinks({ label, links, active, nested = false }: {
  label: string
  links: (PageLink & { id: string })[]
  active: string
  nested?: boolean
}) {
  return (
    <nav aria-label={label} className="section-nav mb-6">
      {links.map(({ id, href, label: name }) => (
        <a key={id} href={href} aria-current={active === id ? (nested ? "location" : "page") : undefined} className="section-link">
          {name}
        </a>
      ))}
    </nav>
  )
}
