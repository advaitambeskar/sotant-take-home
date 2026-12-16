import { FolderKanban, Layers2, UsersRound } from "lucide-react"
import type { ReactNode } from "react"

export type AppSection = "projects" | "vendors"

const navigation = [
  { id: "projects", href: "/project", label: "Projects", icon: FolderKanban },
  { id: "vendors", href: "/vendors", label: "Vendors", icon: UsersRound },
] as const

export default function AppShell({ section, pathname, children }: {
  section?: AppSection
  pathname: string
  children: ReactNode
}) {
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
        </div>
      </header>
      <main id="main-content" tabIndex={-1} className="page-container min-w-0 py-6 sm:py-9">
        {children}
      </main>
    </>
  )
}
