import { useState, type ReactNode } from "react"
import { cn } from "@/lib/utils"

export const panelClass = "surface space-y-4 p-4 sm:p-5"
export const linkClass = "font-medium text-accent-foreground underline underline-offset-3 hover:text-link-hover"
export const selectClass = "glass-control h-9 w-full min-w-0 rounded-md border px-2 text-sm focus-visible:outline-2 focus-visible:outline-ring"

export function Field({ label, children, className }: { label: string; children: ReactNode; className?: string }) {
  return (
    <label className={cn("block min-w-0 space-y-1.5", className)}>
      <span className="block text-sm font-medium">{label}</span>
      {children}
    </label>
  )
}

export function ErrorNotice({ error }: { error: string }) {
  return error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null
}

export function useProjectAction(refresh?: () => Promise<void>) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")

  async function run(work: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError("")
    try {
      await work()
      if (refresh) await refresh()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The request could not be completed.")
    } finally {
      setBusy(false)
    }
  }

  return { run, busy, error }
}
