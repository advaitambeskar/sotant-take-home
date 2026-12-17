import { Inbox, FolderKanban, Layers2, UsersRound } from "lucide-react"
import { InboxContext, useInbox } from "@/InboxPage"
import type { ReactNode } from "react"
import { linkClass, selectClass } from "@/components/ProjectControls"
import { switchPersona, usePersonas, type PersonaId } from "@/persona"

export type AppSection = "projects" | "vendors" | "inbox"

const navigation = [
  { id: "projects", href: "/project", label: "Projects", icon: FolderKanban },
  { id: "vendors", href: "/vendors", label: "Vendors", icon: UsersRound },
  { id: "inbox", href: "/inbox", label: "Inbox", icon: Inbox },
] as const

export default function AppShell({ section, pathname, children }: {
  section?: AppSection
  pathname: string
  children: ReactNode
}) {
  const { personas, current } = usePersonas()
  const inbox = useInbox()
  const { data } = inbox
  return (
    <>
      <div aria-hidden="true" className="frosted-backdrop" />
      <a href="#main-content" onClick={(event) => {
        const main = document.getElementById("main-content")
        if (!main) return
        event.preventDefault()
        main.focus({ preventScroll: true })
        main.scrollIntoView()
      }} className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-30 focus:rounded-md focus:bg-card focus:px-3 focus:py-2">
        Skip to content
      </a>
      <header className="sticky top-0 z-20">
        <div className="app-header">
          <div className="page-container grid grid-cols-[auto_minmax(0,1fr)] items-center gap-x-4 gap-y-1.5 py-2 sm:flex sm:h-16 sm:gap-4 md:gap-8">
            <a href="/" aria-current={pathname === "/" ? "page" : undefined}
              className="inline-flex w-fit shrink-0 items-center gap-2 rounded-md font-display text-lg font-semibold">
              <span className="grid size-8 place-items-center rounded-md bg-primary text-primary-foreground shadow-[var(--primary-sheen)]">
                <Layers2 aria-hidden="true" className="size-[18px]" />
              </span>
              Sotant
            </a>
            <nav aria-label="Main navigation" className="col-span-2 row-start-2 flex items-center gap-1">
              {navigation.map(({ id, href, label, icon: Icon }) => (
                <a key={id} href={href} aria-current={section === id ? (pathname === href ? "page" : "location") : undefined}
                  className="app-nav-link">
                  <Icon aria-hidden="true" className="hidden size-4 lg:block" /> {label}
                  {id === "inbox" && Boolean(data?.unread) && <span className="rounded-full bg-primary px-1.5 text-xs text-primary-foreground">
                    {data?.unread}<span className="sr-only"> unread</span>
                  </span>}
                </a>
              ))}
            </nav>
            {personas && <label className="col-start-2 row-start-1 ml-auto flex min-w-0 items-center gap-2 text-sm">
              <span className="hidden shrink-0 text-muted-foreground md:inline">Acting as</span>
              <select aria-label="Demo persona" value={current?.id ?? personas.default}
                onChange={(event) => switchPersona(event.target.value as PersonaId)}
                className={selectClass}>
                {personas.items.map((entry) => <option key={entry.id} value={entry.id}>{entry.name} · {entry.role}</option>)}
              </select>
            </label>}
          </div>
        </div>
        {current && current.id !== "procurement" && <div className="persona-banner">
          <p className="page-container py-2 text-sm">
            Demo persona: <strong>{current.name}, {current.role}</strong>. {current.description} Sourcing
            records are read-only. <a href="/inbox" className={linkClass}>Open inbox</a>
          </p>
        </div>}
      </header>
      <main id="main-content" tabIndex={-1} className="page-container min-w-0 py-6 sm:py-9">
        <InboxContext.Provider value={inbox}>{children}</InboxContext.Provider>
      </main>
    </>
  )
}
