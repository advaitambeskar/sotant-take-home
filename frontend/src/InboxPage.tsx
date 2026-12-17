import { createContext, useContext, useEffect, useState } from "react"
import { ArrowUpRight } from "lucide-react"
import { PageHeader } from "@/components/PageLayout"
import { ErrorNotice, useProjectAction } from "@/components/ProjectControls"
import { contractPath, projectItemSectionPath, requestJson, rfqPath, saveJson, timeLabel } from "@/projectApi"

type Notification = {
  id: number
  project_id: number
  project_name: string
  item_id: number
  item_name: string
  subject_type: "contract" | "rfq"
  subject_id: number
  kind: string
  title: string
  created_at: string
  read_at: string | null
}
type Inbox = { items: Notification[]; unread: number }
export const InboxContext = createContext<{ data?: Inbox; error: string }>({ error: "" })

export function useInbox() {
  const [data, setData] = useState<Inbox>()
  const [error, setError] = useState("")
  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      try {
        setData(await requestJson<Inbox>("/api/inbox", { signal: controller.signal }))
        setError("")
      } catch (failure) {
        if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : "Could not load inbox.")
      }
    }
    void load()
    const interval = window.setInterval(load, 15000)
    return () => { controller.abort(); window.clearInterval(interval) }
  }, [])
  return { data, error }
}

function destination(entry: Notification) {
  if (entry.subject_type === "contract") return contractPath(entry.project_id, entry.subject_id)
  if (entry.kind === "agreed") return projectItemSectionPath(entry.project_id, entry.item_id, "quotes")
  return rfqPath(entry.project_id, entry.subject_id, entry.item_id)
}

export default function InboxPage() {
  const { data, error } = useContext(InboxContext)
  const action = useProjectAction()
  return <>
    <PageHeader title="Inbox" description={data && (data.unread ? data.unread + " unread" : "No unread messages")} />
    <ErrorNotice error={error || action.error} />
    {!data && !error && <p role="status">Loading inbox…</p>}
    {data && <section className="surface divide-y divide-border" aria-label="Notifications">
      {!data.items.length && <p className="p-6 text-sm text-muted-foreground">Nothing in your inbox yet.</p>}
      {data.items.map((entry) => <a key={entry.id} href={destination(entry)}
        className="flex items-center gap-4 p-4 hover:bg-glass-control sm:px-6" onClick={(event) => {
          if (entry.read_at || event.metaKey || event.ctrlKey || event.shiftKey) return
          event.preventDefault()
          void action.run(async () => {
            await saveJson("/api/inbox/" + entry.id + "/read", {})
            window.location.assign(destination(entry))
          })
        }}>
        <span className={"size-2 shrink-0 rounded-full " + (entry.read_at ? "bg-transparent" : "bg-primary")}>
          {!entry.read_at && <span className="sr-only">Unread</span>}
        </span>
        <div className="min-w-0 flex-1 space-y-1 wrap-anywhere">
          <h2 className={entry.read_at ? "font-medium" : "font-semibold"}>{entry.title}</h2>
          <p className="text-sm text-muted-foreground">{entry.project_name} · {entry.item_name}</p>
          <time className="text-xs text-muted-foreground" dateTime={entry.created_at}>{timeLabel(entry.created_at)}</time>
        </div>
        <ArrowUpRight aria-hidden="true" className="size-4 text-muted-foreground" />
      </a>)}
    </section>}
  </>
}
