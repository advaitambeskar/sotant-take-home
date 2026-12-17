import {
  CalendarDays, Check, ChevronDown, Download, Ellipsis, Eye, FileCheck, FileText,
  History, Info, Layers, ListChecks, Paperclip, ScanLine, UserRound,
} from "lucide-react"
import { DropdownMenu, Tabs } from "radix-ui"
import { useEffect, useRef, useState, type ReactNode } from "react"
import { ErrorNotice, selectClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { ItemTargets } from "@/ItemTargets"
import { ImpactPreview, ItemEditor, RevisionDraftEditor } from "@/ProjectSpecs"
import SpecDocumentPreview from "@/SpecDocumentPreview"
import {
  documentDownloadUrl, projectItemPath, projectRoot, saveJson, timeLabel,
  type DocumentVersion, type Item, type Requirement, type Revision, type SpecificationTab, type Workspace,
} from "@/projectApi"

const tabs = [
  { id: "requirements", label: "Key Requirements", icon: Layers },
  { id: "details", label: "Details", icon: Info },
  { id: "history", label: "Revision History", icon: History },
] as const

function readLocation(): { revisionId: number; tab: SpecificationTab } {
  const params = new URLSearchParams(window.location.search)
  const tab = params.get("tab")
  return { revisionId: Number(params.get("revision")), tab: tab === "details" || tab === "history" ? tab : "requirements" }
}

function compact(text: string, limit: number) {
  const value = text.replace(/\s+/g, " ").trim()
  if (value.length <= limit) return value
  const shortened = value.slice(0, limit)
  const boundary = shortened.lastIndexOf(" ")
  return (boundary > limit / 2 ? shortened.slice(0, boundary) : shortened) + "…"
}

function fileSize(bytes: number) {
  if (!Number.isFinite(bytes)) return null
  if (bytes < 1000) return bytes + " B"
  if (bytes < 1_000_000) return (bytes / 1000).toLocaleString(undefined, { maximumFractionDigits: 1 }) + " KB"
  return (bytes / 1_000_000).toLocaleString(undefined, { maximumFractionDigits: 1 }) + " MB"
}

export default function ItemSpecification({ data, item, refresh }: { data: Workspace; item: Item; refresh: () => Promise<void> }) {
  const [location, setLocation] = useState(readLocation)
  const revisions = data.revisions.filter((entry) => entry.item_id === item.id)
  const revision = revisions.find((entry) => entry.id === location.revisionId) ?? revisions[0]
  useEffect(() => {
    const restore = () => setLocation(readLocation())
    window.addEventListener("popstate", restore)
    return () => window.removeEventListener("popstate", restore)
  }, [])

  function navigate(revisionId?: number, tab = location.tab) {
    const path = projectItemPath(data.project.id, item.id, revisionId, tab)
    if (path !== window.location.pathname + window.location.search) window.history.pushState(null, "", path)
    setLocation({ revisionId: revisionId ?? 0, tab })
  }

  return <RevisionScreen key={revision?.id ?? "new"} data={data} item={item} revision={revision}
    revisions={revisions} tab={location.tab} navigate={navigate} refresh={refresh} />
}

function RevisionScreen({ data, item, revision, revisions, tab, navigate, refresh }: {
  data: Workspace; item: Item; revision?: Revision; revisions: Revision[]; tab: SpecificationTab
  navigate: (revisionId?: number, tab?: SpecificationTab) => void; refresh: () => Promise<void>
}) {
  const [editing, setEditing] = useState(false)
  const [showAll, setShowAll] = useState(false)
  const [selection, setSelection] = useState<{ id: number; page: number }>()
  const [previewOpen, setPreviewOpen] = useState(false)
  const previewTrigger = useRef<HTMLElement | null>(null)
  const action = useProjectAction(refresh)
  const projectId = data.project.id
  const revisionRoot = projectRoot(projectId) + "/items/" + item.id + "/revisions"
  const requirements = revision?.requirements ?? []
  const keyRequirements = requirements.filter((requirement) => requirement.mandatory).slice(0, 5)
  const attachments = (revision?.document_version_ids ?? []).flatMap((id) => {
    const file = data.documents.find((document) => document.id === id)
    return file ? [file] : []
  })
  const evidenceIds = new Set(requirements.map((requirement) => requirement.document_version_id))
  const selectedFile = selection && data.documents.find((file) => file.id === selection.id &&
    (attachments.some((attached) => attached.id === file.id) || evidenceIds.has(file.id)))
  const firstEvidence = requirements.find((requirement) => requirement.document_version_id)
  const file = selectedFile ?? attachments[0] ?? data.documents.find((document) => document.id === firstEvidence?.document_version_id)
  const page = selectedFile && selection ? selection.page : 1
  const activeAttachment = attachments.find((attachment) => attachment.id === file?.id) ?? attachments[0]
  const evidenceCount = requirements.filter(({ page, document_version_id }) => page !== null && page > 0 &&
    data.documents.some((document) => document.id === document_version_id && page <= document.page_count)).length

  function createRevision() {
    void action.run(async () => {
      const created = await saveJson<Revision>(revisionRoot, {})
      navigate(created.id, "requirements")
    })
  }

  function expand(trigger: HTMLElement) {
    previewTrigger.current = trigger
    setPreviewOpen(true)
  }

  function selectEvidence(id: number, evidencePage: number, trigger: HTMLElement) {
    setSelection({ id, page: evidencePage })
    if (window.matchMedia("(min-width: 1200px)").matches) {
      const preview = document.getElementById("document-preview")
      preview?.scrollIntoView({ block: "nearest" })
      preview?.focus({ preventScroll: true })
    } else {
      expand(trigger)
    }
  }

  return (
    <div className="grid min-w-0 items-start gap-5 min-[1200px]:grid-cols-[minmax(0,1fr)_clamp(344px,26.7vw,388px)]">
      <article aria-labelledby="spec-title" className="surface min-w-0 p-4 sm:p-5">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
              <h2 id="spec-title" className="text-xl font-semibold tracking-tight">
                {revision ? "Spec Revision " + revision.number : "Specification"}
              </h2>
              {revision && <RevisionBadge approved={Boolean(revision.approved_at)} />}
            </div>
            <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-muted-foreground">
              {revision?.approved_by && <span className="inline-flex min-w-0 items-center gap-2">
                <UserRound aria-hidden="true" className="size-4 shrink-0" /> <span className="wrap-anywhere">Approved by {revision.approved_by}</span>
              </span>}
              {revision && <span className="inline-flex items-center gap-2">
                <CalendarDays aria-hidden="true" className="size-4" />
                <time dateTime={revision.approved_at ?? revision.created_at}>
                  {!revision.approved_at && "Created "}{timeLabel(revision.approved_at ?? revision.created_at)}
                </time>
              </span>}
            </div>
          </div>
          {revision && <DropdownMenu.Root>
            <DropdownMenu.Trigger asChild>
              <Button type="button" variant="outline" size="icon-lg" aria-label="Revision actions">
                <Ellipsis aria-hidden="true" />
              </Button>
            </DropdownMenu.Trigger>
            <DropdownMenu.Portal>
              <DropdownMenu.Content align="end" sideOffset={6}
                className="menu-content">
                <DropdownMenu.Item onSelect={createRevision} disabled={action.busy}
                  className="menu-item">
                  New revision
                </DropdownMenu.Item>
              </DropdownMenu.Content>
            </DropdownMenu.Portal>
          </DropdownMenu.Root>}
        </div>
        <div className="mt-5"><ErrorNotice error={action.error} /></div>
        <div className="mt-4"><ItemTargets item={item} projectId={projectId} refresh={refresh} /></div>
        {activeAttachment && (
          <AttachmentBanner projectId={projectId} file={activeAttachment} attachments={attachments}
            select={(id) => setSelection({ id, page: 1 })} preview={(trigger) => {
              if (file?.id !== activeAttachment.id) setSelection({ id: activeAttachment.id, page: 1 })
              expand(trigger)
            }} />
        )}
        {revision && <div className="mt-6 grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
          <Metric icon={<Check />} label="Status" value={revision.approved_at ? "Approved" : "Draft"}
            tone={revision.approved_at ? "success" : "warning"} />
          <Metric icon={<Paperclip />} label="Attachments" value={attachments.length + (attachments.length === 1 ? " PDF" : " PDFs")} />
          <Metric icon={<Layers />} label="Key requirements" value={keyRequirements.length} />
          <Metric icon={<ScanLine />} label="PDF evidence"
            value={requirements.length ? evidenceCount + " of " + requirements.length : "—"}
            title="Requirements with a cited PDF page" />
        </div>}
        <Tabs.Root value={tab} onValueChange={(value) => navigate(revision?.id, value as SpecificationTab)} className="mt-6">
          <Tabs.List aria-label="Specification sections" className="section-nav">
            {tabs.map(({ id, label, icon: Icon }) => (
              <Tabs.Trigger key={id} value={id} className="section-link">
                <Icon aria-hidden="true" className="hidden size-4 shrink-0 sm:block" /> <span>{label}{id === "requirements" && revision && " (" + keyRequirements.length + ")"}</span>
              </Tabs.Trigger>
            ))}
          </Tabs.List>
          <Tabs.Content value="requirements" forceMount className="mt-6 space-y-5 data-[state=inactive]:hidden">
            {!revision ? <div className="space-y-3">
              <p className="text-sm text-muted-foreground">No specification has been saved for this item.</p>
              <Button disabled={action.busy} onClick={createRevision}>Create spec revision</Button>
            </div> : <>
              {!revision.approved_at && editing ? <RevisionDraftEditor projectId={projectId} item={item} spec={revision}
                documents={data.documents} refresh={refresh} onClose={() => setEditing(false)} /> : <>
                <RequirementList requirements={requirements} keyRequirements={keyRequirements} showAll={showAll}
                  toggleAll={() => setShowAll(!showAll)} documents={data.documents} selectEvidence={selectEvidence} />
                {!revision.approved_at && (
                  <div className="space-y-3">
                    <ImpactPreview projectId={projectId} itemId={item.id} documents={data.documents} endpoint={revisionRoot + "/" + revision.id} />
                    <div className="flex flex-wrap gap-2">
                      <Button variant="outline" disabled={action.busy} onClick={() => setEditing(true)}>Edit draft</Button>
                      <Button disabled={action.busy} onClick={() => void action.run(async () => {
                        await saveJson(revisionRoot + "/" + revision.id + "/approve", { edit_version: revision.edit_version })
                      })}>Approve revision</Button>
                    </div>
                  </div>
                )}
              </>}
            </>}
          </Tabs.Content>
          <Tabs.Content value="details" className="mt-6">
            <ItemDetails item={item} projectId={projectId} refresh={refresh} />
          </Tabs.Content>
          <Tabs.Content value="history" className="mt-6 space-y-4">
            <h3 className="text-lg font-semibold tracking-tight">Revision History</h3>
            <RevisionTimeline revisions={revisions} selected={revision?.id} select={(id) => navigate(id)} />
          </Tabs.Content>
        </Tabs.Root>
      </article>
      <aside aria-label="Revision overview" className="min-w-0 space-y-4">
        <QuickSummary item={item} revision={revision} keyRequirements={keyRequirements} />
        <SpecDocumentPreview projectId={projectId} file={file} sourceOnly={file && !attachments.some((entry) => entry.id === file.id)}
          page={page} open={previewOpen} expand={expand}
          selectPage={(next) => { if (file) setSelection({ id: file.id, page: next }) }}
          close={() => {
            setPreviewOpen(false)
            window.requestAnimationFrame(() => previewTrigger.current?.focus())
          }} />
        <section aria-labelledby="timeline-title" className="surface space-y-4 p-4 sm:p-5">
          <h2 id="timeline-title" className="flex items-center gap-2.5 text-lg font-semibold tracking-tight">
            <History aria-hidden="true" className="size-5" /> Revision Timeline
          </h2>
          <RevisionTimeline revisions={revisions} selected={revision?.id} select={(id) => navigate(id)} />
        </section>
      </aside>
    </div>
  )
}

function RevisionBadge({ approved }: { approved: boolean }) {
  return (
    <span className="status-badge" data-tone={approved ? "success" : "warning"}>
      {approved ? <Check aria-hidden="true" className="size-4" /> : <FileText aria-hidden="true" className="size-4" />}
      {approved ? "Approved" : "Draft"}
    </span>
  )
}

function AttachmentBanner({ projectId, file, attachments, select, preview }: {
  projectId: number; file: DocumentVersion; attachments: DocumentVersion[]
  select: (id: number) => void; preview: (trigger: HTMLElement) => void
}) {
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-xl border border-border bg-secondary/55 px-4 py-3">
      <div aria-hidden="true" className="flex size-12 shrink-0 flex-col items-center justify-center rounded-md bg-destructive-soft text-destructive">
        <FileText className="size-5" /><span className="text-[10px] leading-none font-bold">PDF</span>
      </div>
      <div className="min-w-36 flex-1">
        <p className="font-semibold wrap-anywhere">{file.filename}</p>
        <p className="mt-0.5 text-sm text-muted-foreground">{["PDF", fileSize(file.size_bytes), "Version " + file.version].filter(Boolean).join(" · ")}</p>
        {attachments.length > 1 && <select aria-label="PDF attachment" value={file.id}
          className={selectClass + " mt-2 max-w-64"} onChange={(event) => select(Number(event.target.value))}>
          {attachments.map((entry) => <option key={entry.id} value={entry.id}>{entry.filename} · v{entry.version}</option>)}
        </select>}
      </div>
      <div className="flex gap-2.5">
        <Button type="button" variant="outline" size="lg" onClick={(event) => preview(event.currentTarget)}>
          <Eye aria-hidden="true" /> Preview
        </Button>
        <Button asChild variant="outline" size="icon-lg">
          <a href={documentDownloadUrl(projectId, file.id)} aria-label={"Download " + file.filename} title="Download PDF">
            <Download aria-hidden="true" />
          </a>
        </Button>
      </div>
    </div>
  )
}

function Metric({ icon, label, value, tone, title }: {
  icon: ReactNode; label: string; value: ReactNode; tone?: "success" | "warning"; title?: string
}) {
  return (
    <div title={title} className="flex min-h-[82px] items-center gap-2 rounded-xl border border-border bg-secondary/55 px-2.5 py-3 sm:gap-3 sm:px-4">
      <span aria-hidden="true" className={cn("grid size-6 shrink-0 place-items-center rounded-md sm:size-9 [&>svg]:size-4 sm:[&>svg]:size-5",
        tone === "success" ? "bg-success-soft text-success" : tone === "warning" ? "bg-warning-soft text-warning" : "text-primary")}>{icon}</span>
      <div className="min-w-0">
        <p className="text-sm leading-tight text-muted-foreground">{label}</p>
        <p className="mt-1 text-sm leading-tight font-semibold sm:text-base">{value}</p>
      </div>
    </div>
  )
}

function RequirementList({ requirements, keyRequirements, showAll, toggleAll, documents, selectEvidence }: {
  requirements: Requirement[]; keyRequirements: Requirement[]; showAll: boolean; toggleAll: () => void
  documents: DocumentVersion[]; selectEvidence: (id: number, page: number, trigger: HTMLElement) => void
}) {
  const rows = showAll ? requirements : keyRequirements
  return (
    <section aria-labelledby="key-requirements-title" className="space-y-4">
      <div>
        <h3 id="key-requirements-title" className="text-lg font-semibold tracking-tight">
          {showAll ? "All Requirements" : "Key Requirements"}
        </h3>
        {requirements.length > 0 && <p className="mt-0.5 text-sm text-muted-foreground">
          {showAll ? "Mandatory requirements and preferences in saved order." : "Review the mandatory requirements and their source evidence."}
        </p>}
      </div>
      <div id="revision-requirements" className="space-y-2.5">
        {rows.length === 0 && <p className="rounded-xl border border-border bg-card p-4 text-sm text-muted-foreground">
          {requirements.length ? "No mandatory requirements in this revision." : "No requirements have been recorded."}
        </p>}
        {rows.map((requirement, index) => {
          const source = documents.find((entry) => entry.id === requirement.document_version_id)
          const headline = compact(requirement.text, 95)
          const excerpt = requirement.excerpt && requirement.excerpt.trim() !== requirement.text.trim()
            ? compact(requirement.excerpt, 140) : null
          return (
            <details key={requirement.id ?? index} className="surface group">
              <summary className="grid cursor-pointer list-none grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 gap-y-2 rounded-xl px-3 py-3 hover:bg-secondary/35 sm:px-4 [&::-webkit-details-marker]:hidden">
                <span className="row-span-2 grid size-11 place-items-center rounded-md bg-accent text-primary sm:row-span-1">
                  <ListChecks aria-hidden="true" className="size-[22px]" />
                </span>
                <span className="min-w-0 sm:flex sm:items-center sm:justify-between sm:gap-3">
                  <span className="block min-w-0">
                    <span className="block font-semibold leading-snug wrap-anywhere">{headline}</span>
                    {excerpt && <span className="mt-0.5 block text-sm leading-snug text-muted-foreground wrap-anywhere">{excerpt}</span>}
                  </span>
                  <span className={cn("status-badge mt-1 shrink-0 sm:mt-0",
                    requirement.mandatory ? "bg-accent text-accent-foreground" : "bg-secondary text-secondary-foreground")}>
                    {requirement.mandatory ? "Mandatory" : "Preference"}
                  </span>
                </span>
                <span className="flex items-center gap-2 text-xs font-medium">
                  <span className="sr-only sm:not-sr-only">View details</span>
                  <ChevronDown aria-hidden="true" className="size-4 transition-transform group-open:rotate-180" />
                </span>
              </summary>
              <div className="space-y-2 border-t border-border px-4 py-3 text-sm sm:pl-[4.5rem]">
                <p className="whitespace-pre-wrap wrap-anywhere">{requirement.text}</p>
                {requirement.excerpt && requirement.excerpt !== requirement.text && (
                  <blockquote className="border-l-2 border-border pl-3 text-muted-foreground wrap-anywhere">“{requirement.excerpt}”</blockquote>
                )}
                {source && <Button type="button" variant="link" className="h-auto p-0 text-left whitespace-normal"
                  onClick={(event) => selectEvidence(source.id, requirement.page ?? 1, event.currentTarget)}>
                  <FileText aria-hidden="true" /> {source.filename}{requirement.page ? " · Page " + requirement.page : ""}
                </Button>}
              </div>
            </details>
          )
        })}
      </div>
      {keyRequirements.length < requirements.length && (
        <Button type="button" variant="secondary" aria-controls="revision-requirements" aria-expanded={showAll}
          onClick={toggleAll} className="w-full">
          <ChevronDown aria-hidden="true" className={cn("size-4", showAll && "rotate-180")} />
          {showAll ? "Show key requirements" : "View all requirements"} <span className="font-normal text-muted-foreground">({requirements.length})</span>
        </Button>
      )}
    </section>
  )
}

function ItemDetails({ item, projectId, refresh }: { item: Item; projectId: number; refresh: () => Promise<void> }) {
  const attributes = Object.entries(item.attributes)
  return (
    <section aria-labelledby="item-details" className="space-y-4">
      <h3 id="item-details" className="text-lg font-semibold tracking-tight">Item details</h3>
      <dl className="divide-y divide-border rounded-xl border border-border bg-card px-4 text-sm">
        {[["Name", item.name], ["Reference", item.reference || "—"], ["Quantity", item.quantity || "—"], ...attributes].map(([key, value], index) => (
          <div key={String(key) + index} className="grid gap-1 py-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
            <dt className="text-muted-foreground wrap-anywhere">{key}</dt>
            <dd className="whitespace-pre-wrap wrap-anywhere">{typeof value === "string" ? value : JSON.stringify(value)}</dd>
          </div>
        ))}
      </dl>
      <details className="rounded-xl border border-border bg-card p-4 text-sm">
        <summary className="cursor-pointer font-semibold text-primary">Edit item details</summary>
        <ItemEditor projectId={projectId} item={item} refresh={refresh} />
      </details>
    </section>
  )
}

function QuickSummary({ item, revision, keyRequirements }: { item: Item; revision?: Revision; keyRequirements: Requirement[] }) {
  const highlights = (keyRequirements.length ? keyRequirements : revision?.requirements ?? []).slice(0, 2)
  const timestamp = revision?.updated_at ?? revision?.approved_at ?? revision?.created_at
  return (
    <section aria-labelledby="quick-summary-title" className="surface space-y-3 p-4 sm:p-5">
      <h2 id="quick-summary-title" className="flex items-center gap-2.5 text-lg font-semibold tracking-tight">
        <FileCheck aria-hidden="true" className="size-5 text-primary" /> Quick Summary
      </h2>
      <p className="text-sm leading-relaxed text-muted-foreground wrap-anywhere">
        {revision ? <>Revision {revision.number} for {item.name} is {revision.approved_at ? "approved" : "a draft"}.
          {highlights.length > 0 && <> {highlights.map((requirement) => {
            const line = compact(requirement.text, 120)
            return /[.!?…]$/.test(line) ? line : line + "."
          }).join(" ")}</>}</> : "This item does not have a specification revision yet."}
      </p>
      <dl className="divide-y divide-border border-t border-border text-sm">
        <SummaryField icon={<Layers />} label="Item scope">{item.name}
          {item.reference && item.reference !== item.name && <span className="whitespace-nowrap"> · {item.reference}</span>}
        </SummaryField>
        {revision && <SummaryField icon={<ScanLine />} label="Requirements">{keyRequirements.length} key ({revision.requirements.length} total)</SummaryField>}
        {timestamp && <SummaryField icon={<CalendarDays />} label={revision?.updated_at ? "Last updated" : revision?.approved_at ? "Approved" : "Created"}>
          <time dateTime={timestamp}>{timeLabel(timestamp)}</time>
        </SummaryField>}
      </dl>
    </section>
  )
}

function SummaryField({ icon, label, children }: { icon: ReactNode; label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.22fr)] gap-2 py-2.5 last:pb-0">
      <dt className="flex items-start gap-2 text-muted-foreground">
        <span aria-hidden="true" className="shrink-0 pt-0.5 [&>svg]:size-4">{icon}</span>{label}
      </dt>
      <dd className="font-medium wrap-anywhere">{children}</dd>
    </div>
  )
}

function RevisionTimeline({ revisions, selected, select }: { revisions: Revision[]; selected?: number; select: (id: number) => void }) {
  const events = revisions.flatMap((revision) => [
    { revision, at: revision.created_at, approval: false },
    ...(revision.approved_at ? [{ revision, at: revision.approved_at, approval: true }] : []),
  ]).sort((a, b) => Date.parse(b.at) - Date.parse(a.at) || Number(b.approval) - Number(a.approval))
  if (!events.length) return <p className="text-sm text-muted-foreground">No revisions yet.</p>
  return (
    <ol className="relative space-y-1">
      {events.map(({ revision, at, approval }) => {
        const current = revision.id === selected && (approval || !revision.approved_at)
        return (
          <li key={revision.id + (approval ? "-approved" : "-created")}
            className="relative not-last:before:absolute not-last:before:top-6 not-last:before:bottom-[-18px] not-last:before:left-[23px] not-last:before:z-10 not-last:before:w-px not-last:before:bg-border not-last:before:content-['']">
            <button type="button" onClick={() => select(revision.id)} aria-current={current ? "true" : undefined}
              className={cn("relative flex w-full items-start gap-3 rounded-xl px-3 py-2.5 text-left transition-colors hover:bg-secondary",
                current && "bg-accent hover:bg-accent")}>
              <span aria-hidden="true" className="relative z-20 flex size-6 shrink-0 items-center justify-center">
                {approval ? <Check className="size-5 rounded-full bg-success-soft p-0.5 text-success" />
                  : <span className="size-2.5 rounded-full bg-input" />}
              </span>
              <span className="min-w-0 text-sm">
                <span className="block font-semibold">Revision {revision.number}
                  <span className={cn("mx-1.5", approval && "text-primary")}>·</span>
                  <span className={approval ? "text-primary" : "text-muted-foreground"}>{approval ? "Approved" : "Created"}</span>
                </span>
                <time dateTime={at} className="mt-0.5 block text-muted-foreground">{timeLabel(at)}</time>
                {approval && revision.approved_by && <span className="block text-muted-foreground wrap-anywhere">by {revision.approved_by}</span>}
              </span>
            </button>
          </li>
        )
      })}
    </ol>
  )
}
