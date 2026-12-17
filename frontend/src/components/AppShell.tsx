import { ClipboardCheck, FolderKanban, Layers2, UsersRound } from "lucide-react"
import type { ReactNode } from "react"
import { switchPersona, usePersonas, type PersonaId } from "@/persona"

export type AppSection = "projects" | "vendors" | "approvals"

const navigation = [
  { id: "projects", href: "/project", label: "Projects", icon: FolderKanban },
  { id: "vendors", href: "/vendors", label: "Vendors", icon: UsersRound },
  { id: "approvals", href: "/approvals", label: "Approvals", icon: ClipboardCheck },
] as const

export default function AppShell({ section, pathname, children }: {
  section?: AppSection
  pathname: string
  children: ReactNode
}) {
  const { personas, current } = usePersonas()
  return (
    <>
      <a href="#main-content" onClick={(event) => {
        const main = document.getElementById("main-content")
        if (!main) return
        event.preventDefault()
        main.focus({ preventScroll: true })
        main.scrollIntoView()
      }} className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-30 focus:rounded-md focus:bg-card focus:px-3 focus:py-2">
        Skip to content
      </a>
      <header className="sticky top-0 z-20 border-b border-border bg-card">
        <div className="page-container flex h-15 items-center gap-4 sm:gap-8">
          <a href="/" aria-current={pathname === "/" ? "page" : undefined}
            className="inline-flex shrink-0 items-center gap-2 rounded-md text-lg font-semibold tracking-tight">
            <span className="grid size-8 place-items-center rounded-md bg-primary text-primary-foreground">
              <Layers2 aria-hidden="true" className="size-[18px]" />
            </span>
            Sotant
          </a>
          <nav aria-label="Main navigation" className="flex items-center gap-1">
            {navigation.map(({ id, href, label, icon: Icon }) => (
              <a key={id} href={href} aria-current={section === id ? (pathname === href ? "page" : "location") : undefined}
                className="inline-flex min-h-9 items-center gap-2 rounded-md px-2.5 text-sm font-medium text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground [&[aria-current]]:bg-accent [&[aria-current]]:text-primary sm:px-3">
                <Icon aria-hidden="true" className="hidden size-4 sm:block" /> {label}
              </a>
            ))}
          </nav>
          {personas && <label className="ml-auto flex items-center gap-2 text-sm">
            <span className="hidden text-muted-foreground md:inline">Acting as</span>
            <select aria-label="Demo persona" value={current?.id ?? personas.default}
              onChange={(event) => switchPersona(event.target.value as PersonaId)}
              className="h-9 rounded-md border border-input bg-card px-2 text-sm focus-visible:outline-2 focus-visible:outline-ring">
              {personas.items.map((entry) => <option key={entry.id} value={entry.id}>{entry.name} · {entry.role}</option>)}
            </select>
          </label>}
        </div>
        {current && current.id !== "procurement" && <div className="border-t border-border bg-secondary/60">
          <p className="page-container py-2 text-sm">
            Demo persona: <strong>{current.name}, {current.role}</strong>. {current.description} Sourcing
            records are read-only. <a href="/approvals" className="font-medium text-primary underline underline-offset-3">Open approvals</a>
          </p>
        </div>}
      </header>
      <main id="main-content" tabIndex={-1} className="page-container min-w-0 py-6 sm:py-9">
        {children}
      </main>
    </>
  )
}
