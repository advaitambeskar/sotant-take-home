import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react"
import { PageHeader, projectsLink, SectionLinks } from "@/components/PageLayout"
import { ErrorNotice, Field, linkClass, panelClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { ProjectDefaults } from "@/ItemTargets"
import ProjectActivity from "@/ProjectActivity"
import { currentPersonaId } from "@/persona"
import ProjectContracts from "@/ProjectContracts"
import ProjectOffers from "@/ProjectOffers"
import ProjectSpecs from "@/ProjectSpecs"
import {
  isLocalMailbox, projectItemPath, projectItemsPath, projectRoot, projectView, requestJson, rfqPath, rfqStatus,
  saveJson, workspaceUrl, type itemSections, type Workspace,
} from "@/projectApi"

const ProjectItem = lazy(() => import("@/ProjectItem"))
const ProjectSourcing = lazy(() => import("@/ProjectSourcing"))

const sections = [
  { id: "items", label: "Items" },
  { id: "overview", label: "Overview" },
  { id: "activity", label: "Activity" },
] as const

function Overview({ data, refresh }: { data: Workspace; refresh: () => Promise<void> }) {
  const action = useProjectAction(refresh)
  const { project } = data
  const drafts = data.revisions.filter((entry) => !entry.approved_at)
  const rfqsWithWork = data.rfqs.filter((rfq) => !rfq.closed_at)
  const pending = data.runs.filter((run) => run.status === "queued" || run.status === "running" || run.status === "failed")

  return (
    <div className="space-y-5">
      <ProjectContracts projectId={project.id} watch={data} />
      <section className={panelClass}>
        <h2 className="text-lg font-semibold">Needs attention</h2>
        {!drafts.length && !rfqsWithWork.length && !pending.length &&
          <p className="text-sm text-muted-foreground">Nothing needs attention.</p>}
        <ul className="space-y-2 text-sm">
          {drafts.map((spec) => (
            <li key={spec.id}><a className={linkClass} href={projectItemPath(project.id, spec.item_id, spec.id)}>
              {data.items.find((item) => item.id === spec.item_id)?.name} · Review revision {spec.number}
            </a></li>
          ))}
          {rfqsWithWork.map((rfq) => (
            <li key={rfq.id}><a className={linkClass} href={rfqPath(project.id, rfq.id, rfq.item_ids?.[0])}>
              {rfq.company_name} · {rfq.subject}
            </a> <span className="text-muted-foreground">· {rfqStatus(rfq)}</span></li>
          ))}
          {pending.length > 0 && currentPersonaId() === "director" && <li><a className={linkClass} href={projectView(project.id, "activity")}>
            {pending.length} pending or failed pipeline {pending.length === 1 ? "run" : "runs"}
          </a></li>}
        </ul>
      </section>
      <ProjectDefaults project={project} refresh={refresh} />
      <details className={panelClass}>
        <summary className="cursor-pointer font-medium">Edit project details</summary>
        <form className="space-y-3" onSubmit={(event) => {
          event.preventDefault()
          const fields = Object.fromEntries(new FormData(event.currentTarget))
          void action.run(async () => { await saveJson(projectRoot(project.id), fields, "PATCH") })
        }}>
          <Field label="Project name"><Input name="name" defaultValue={project.name} required maxLength={200} /></Field>
          <Field label="Description"><Textarea name="description" defaultValue={project.description} rows={4} maxLength={4000} /></Field>
          <ErrorNotice error={action.error} />
          <Button size="sm" type="submit" disabled={action.busy}>Save project details</Button>
        </form>
      </details>
    </div>
  )
}

export default function ProjectWorkspace({ projectId, itemsRoute, itemId, itemView, rfqId, itemVendorId }: {
  projectId: number; itemsRoute: boolean; itemId?: number; itemView: typeof itemSections[number]["id"]
  rfqId?: number; itemVendorId?: number
}) {
  const query = new URLSearchParams(window.location.search)
  const requested = query.get("view")
  const view = !itemsRoute && (requested === "overview" || requested === "rfqs" || requested === "quotes" || requested === "activity")
    ? requested : "items"
  const [data, setData] = useState<Workspace | null>(null)
  const [error, setError] = useState("")
  const requestId = useRef(0)
  const running = Boolean(data?.runs.some((run) => run.status === "queued" || run.status === "running") ||
    data?.rfqs.some((rfq) => rfq.sending))
  const demoPending = data?.rfqs.some((rfq) => !rfq.closed_at && isLocalMailbox(rfq.contact_email) &&
    (rfq.sending || (rfq.awaiting_reply && !rfq.replied_at))) ?? false
  const monitoring = data?.rfqs.some((rfq) => rfq.gmail_thread_id && !rfq.closed_at) ?? false
  const item = data?.items.find((entry) => entry.id === itemId)
  const links: { id: string; label: string; href: string }[] = sections.filter(({ id }) => id !== "activity" || currentPersonaId() === "director").map(({ id, label }) => ({ id, label,
    href: id === "items" ? projectItemsPath(projectId) : projectView(projectId, id),
  }))
  if (view === "rfqs" || data?.rfqs.some((rfq) => !rfq.item_ids?.length)) {
    links.push({ id: "rfqs", label: "Unassigned RFQs", href: projectView(projectId, "rfqs") })
  }
  if (view === "quotes") links.push({ id: "quotes", label: "Quotes", href: projectView(projectId, "quotes") })

  const load = useCallback(async (signal?: AbortSignal) => {
    const id = ++requestId.current
    try {
      const result = await requestJson<Workspace>(workspaceUrl(projectId, itemId), { signal })
      if (id === requestId.current && !signal?.aborted) {
        setData(result)
        setError("")
      }
    } catch (failure) {
      if (id === requestId.current && !signal?.aborted) {
        setError(failure instanceof Error ? failure.message : "Could not load the project.")
      }
    }
  }, [projectId, itemId])

  useEffect(() => {
    if (data) document.title = item ? item.name + " · " + data.project.name : data.project.name
  }, [data, item])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  useEffect(() => {
    if (!running && !monitoring && !demoPending) return
    const controller = new AbortController()
    const interval = window.setInterval(() => void load(controller.signal), demoPending ? 1000 : running ? 2500 : 15000)
    return () => {
      controller.abort()
      window.clearInterval(interval)
    }
  }, [load, running, monitoring, demoPending])

  return (
    <>
      {(!data || (itemId !== undefined && !item)) && <PageHeader title={itemId === undefined ? "Project workspace" : "Item workspace"}
        ancestors={data ? [projectsLink, { href: projectItemsPath(projectId), label: data.project.name }] : [projectsLink]} />}
      {error && <div className="mb-4 flex flex-wrap items-center gap-3"><ErrorNotice error={error} />
        <Button size="sm" variant="outline" onClick={() => void load()}>Retry</Button></div>}
      {!data && !error && <p role="status" className="text-sm text-muted-foreground">Loading project…</p>}
      {data && itemId !== undefined && !item && <ErrorNotice error="Item not found in this project." />}
      {data && item && <Suspense fallback={<p role="status" className="text-sm text-muted-foreground">Loading item…</p>}>
        <ProjectItem key={item.id} data={data} item={item} view={itemView}
          rfqId={rfqId ?? (itemVendorId ? Number(query.get("rfq")) : 0)} itemVendorId={itemVendorId}
          vendorId={Number(query.get("vendor"))} refresh={load} />
      </Suspense>}
      {data && itemId === undefined && (
        <>
          <PageHeader title={data.project.name} ancestors={[projectsLink]}
            description={data.project.description && <p className="whitespace-pre-wrap wrap-anywhere">{data.project.description}</p>} />
          <SectionLinks label="Project sections" links={links} active={view} nested={view === "rfqs" && Number(query.get("rfq")) > 0} />
          <div>
            {view === "overview" && <Overview data={data} refresh={load} />}
            {view === "items" && <ProjectSpecs data={data} refresh={load} />}
            {view === "rfqs" && <Suspense fallback={<p role="status" className="text-sm text-muted-foreground">Loading RFQs…</p>}>
              <ProjectSourcing data={data} rfqId={Number(query.get("rfq"))} vendorId={Number(query.get("vendor"))} refresh={load} />
            </Suspense>}
            {view === "quotes" && <ProjectOffers data={data} refresh={load} />}
            {view === "activity" && <ProjectActivity data={data} refresh={load} />}
          </div>
        </>
      )}
    </>
  )
}
