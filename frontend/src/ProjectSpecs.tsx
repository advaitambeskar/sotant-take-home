import { useMemo, useState, type FormEvent } from "react"
import DataTable, { dataColumns } from "@/components/DataTable"
import { ErrorNotice, Field, linkClass, panelClass, selectClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import ProjectSpecUpload from "@/ProjectSpecUpload"
import { cn } from "@/lib/utils"
import {
  documentUrl, projectItemPath, projectRoot, requestJson, rfqPath, saveJson, timeLabel,
  type DocumentVersion, type Impact, type Item, type ItemChange, type Requirement, type Revision, type Workspace,
} from "@/projectApi"

const emptyRequirement: Requirement = {
  id: null, text: "", mandatory: true, document_version_id: null, page: null, excerpt: "",
}

export function EvidenceLink({ projectId, documents, requirement }: {
  projectId: number; documents: DocumentVersion[]; requirement: Requirement
}) {
  if (!requirement.document_version_id) return null
  const source = documents.find((entry) => entry.id === requirement.document_version_id)
  const title = source ? source.title + " v" + source.version : "Spec PDF"
  return (
    <a target="_blank" rel="noreferrer" className={linkClass}
      href={documentUrl(projectId, requirement.document_version_id, requirement.page)}>
      {title}{requirement.page ? " · page " + requirement.page : ""}
    </a>
  )
}

export function SpecFiles({ projectId, documents, versionIds }: {
  projectId: number; documents: DocumentVersion[]; versionIds: number[]
}) {
  if (!versionIds.length) return null
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
      {versionIds.map((id) => {
        const file = documents.find((document) => document.id === id)
        return <li key={id}><a className={linkClass} target="_blank" rel="noreferrer" href={documentUrl(projectId, id)}>
          {file ? file.title + " v" + file.version : "Spec PDF " + id}
        </a></li>
      })}
    </ul>
  )
}

export function SpecChanges({ projectId, documents, items }: {
  projectId: number; documents: DocumentVersion[]; items: ItemChange[]
}) {
  return (
    <div className="space-y-3 text-sm">
      {items.map((item) => (
        <section key={item.item_id} className="rounded-md bg-secondary/60 p-3">
          <h4 className="font-medium">{item.item_name} · Rev {item.previous_number} to {item.number}</h4>
          {item.documents_changed && <p className="mt-2 text-sm">Specification files updated</p>}
          <SpecFiles projectId={projectId} documents={documents} versionIds={item.document_version_ids ?? []} />
          <ul className="mt-2 space-y-2">
            {item.changes.map((change) => (
              <li key={change.id} className="space-y-0.5 wrap-anywhere">
                {change.before && (
                  <p><span className="text-muted-foreground">Issued </span>{change.before.text}{" "}
                    ({change.before.mandatory ? "mandatory" : "preference"}){" "}
                    <EvidenceLink projectId={projectId} documents={documents} requirement={change.before} />
                  </p>
                )}
                <p><span className="text-muted-foreground">{change.before ? "Revised " : "Added "}</span>
                  {change.after ? <>{change.after.text} ({change.after.mandatory ? "mandatory" : "preference"}){" "}
                    <EvidenceLink projectId={projectId} documents={documents} requirement={change.after} /></> : "Requirement removed"}
                </p>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  )
}

export function ImpactPreview({ projectId, itemId, documents, endpoint }: {
  projectId: number; itemId: number; documents: DocumentVersion[]; endpoint: string
}) {
  const [impacts, setImpacts] = useState<Impact[] | null>(null)
  const action = useProjectAction()
  return (
    <details className="space-y-3 rounded-md border border-border p-3" onToggle={(event) => {
      if (event.currentTarget.open && impacts === null && !action.error) {
        void action.run(async () => setImpacts((await requestJson<{ items: Impact[] }>(endpoint + "/impact")).items))
      }
    }}>
      <summary className="cursor-pointer text-sm font-medium">
        {impacts ? impacts.length + " open RFQs affected" : "Preview RFQ impact"}
      </summary>
      {action.busy && <p role="status" className="text-sm text-muted-foreground">Checking issued revisions…</p>}
      <ErrorNotice error={action.error} />
      {action.error && <Button size="sm" variant="outline" onClick={() => void action.run(async () => {
        setImpacts((await requestJson<{ items: Impact[] }>(endpoint + "/impact")).items)
      })}>Retry</Button>}
      {impacts?.map((impact) => (
        <div key={impact.rfq_id} className="space-y-2">
          <a className={linkClass} href={rfqPath(projectId, impact.rfq_id, itemId)}>
            {impact.company_name} · {impact.subject}
          </a>
          <SpecChanges projectId={projectId} documents={documents} items={impact.items} />
        </div>
      ))}
    </details>
  )
}

export function RevisionDraftEditor({ projectId, item, spec, documents, refresh, onClose }: {
  projectId: number; item: Item; spec: Revision; documents: DocumentVersion[]; refresh: () => Promise<void>; onClose: () => void
}) {
  const [requirements, setRequirements] = useState(spec.requirements)
  const [files, setFiles] = useState(spec.document_version_ids)
  const [editVersion] = useState(spec.edit_version)
  const action = useProjectAction(refresh)
  const dirty = JSON.stringify(requirements) !== JSON.stringify(spec.requirements)
    || JSON.stringify(files) !== JSON.stringify(spec.document_version_ids)
  const url = projectRoot(projectId) + "/items/" + item.id + "/revisions/" + spec.id
  const update = (index: number, fields: Partial<Requirement>) => setRequirements((rows) =>
    rows.map((row, position) => position === index ? { ...row, ...fields } : row))

  return (
    <form className={panelClass} onSubmit={(event) => {
      event.preventDefault()
      void action.run(async () => {
        await saveJson(url, { edit_version: editVersion, requirements, document_version_ids: files }, "PUT")
        onClose()
      })
    }}>
      <h3 className="font-semibold">Revision {spec.number} · Draft</h3>
      {documents.length > 0 && <details className="space-y-2 rounded-md border border-border p-3">
        <summary className="cursor-pointer text-sm font-medium">RFQ attachments
          <span className="ml-2 font-normal text-muted-foreground">{files.length} selected</span>
        </summary>
        {files.length > 0 && <SpecFiles projectId={projectId} documents={documents} versionIds={files} />}
        <fieldset aria-label="PDF versions to attach" className="max-h-44 space-y-1 overflow-y-auto">
          {documents.map((document) => (
            <label key={document.id} className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={files.includes(document.id)} disabled={files.length >= 20 && !files.includes(document.id)}
                onChange={(event) => setFiles((current) => event.target.checked
                  ? [...current, document.id] : current.filter((id) => id !== document.id))} />
              {document.title} v{document.version}
            </label>
          ))}
        </fieldset>
        <p className="text-xs text-muted-foreground">Select the specification PDFs to send to the vendor.</p>
      </details>}
      {requirements.map((requirement, index) => (
        <fieldset key={requirement.id ?? "new-" + index} className="space-y-3 rounded-md border border-border p-3">
          <legend className="px-1 text-sm font-medium">Requirement {index + 1}</legend>
          <Textarea aria-label={"Requirement " + (index + 1)} value={requirement.text}
            onChange={(event) => update(index, { text: event.target.value })} required maxLength={2000} rows={2} />
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={requirement.mandatory}
              onChange={(event) => update(index, { mandatory: event.target.checked })} />
            Mandatory
          </label>
          <div className="grid gap-3 sm:grid-cols-[1fr_7rem]">
            <Field label="Evidence PDF">
              <select className={selectClass} value={requirement.document_version_id ?? ""} onChange={(event) => {
                update(index, { document_version_id: Number(event.target.value) || null, page: null, excerpt: "" })
              }}>
                <option value="">Choose a PDF version</option>
                {documents.map((entry) => <option key={entry.id} value={entry.id}>{entry.title} v{entry.version}</option>)}
              </select>
            </Field>
            <Field label="Page">
              <Input type="number" min={1} max={documents.find((entry) => entry.id === requirement.document_version_id)?.page_count}
                disabled={!requirement.document_version_id} value={requirement.page ?? ""}
                onChange={(event) => update(index, { page: Number(event.target.value) || null })} />
            </Field>
          </div>
          {requirement.document_version_id && (
            <Field label="Evidence excerpt">
              <Textarea value={requirement.excerpt} rows={2} maxLength={2000}
                onChange={(event) => update(index, { excerpt: event.target.value })} />
            </Field>
          )}
          <Button type="button" variant="outline" size="sm"
            onClick={() => setRequirements((rows) => rows.filter((_, position) => position !== index))}>Remove requirement</Button>
        </fieldset>
      ))}
      <ErrorNotice error={action.error} />
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" onClick={() => setRequirements((rows) => [...rows, { ...emptyRequirement }])}>
          Add requirement
        </Button>
        <Button type="submit" disabled={!dirty || action.busy || requirements.some((row) => !row.text.trim())}>Save revision</Button>
        <Button type="button" variant="ghost" disabled={action.busy} onClick={onClose}>Cancel</Button>
      </div>
    </form>
  )
}

const itemColumns = dataColumns<Item>()

export function ItemEditor({ projectId, item, refresh }: { projectId: number; item: Item; refresh: () => Promise<void> }) {
  const action = useProjectAction(refresh)
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = Object.fromEntries(new FormData(event.currentTarget))
    void action.run(async () => {
      const { attributes, ...details } = fields
      let parsed: unknown
      try {
        parsed = JSON.parse(String(attributes).trim() || "{}")
      } catch {
        throw new Error("Enter valid JSON for the item attributes.")
      }
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("Enter the item attributes as a JSON object.")
      }
      await saveJson(projectRoot(projectId) + "/items/" + item.id, { ...details, attributes: parsed }, "PATCH")
    })
  }
  return (
    <form onSubmit={submit} className="mt-3 space-y-3">
      <div className="grid gap-3">
        <Field label="Item name"><Input name="name" defaultValue={item.name} required maxLength={200} /></Field>
        <Field label="Equipment reference"><Input name="reference" defaultValue={item.reference} maxLength={200} /></Field>
        <Field label="Quantity"><Input name="quantity" defaultValue={item.quantity} maxLength={200} /></Field>
      </div>
      <Field label="Item attributes (JSON)">
        <Textarea name="attributes" rows={3}
          defaultValue={Object.keys(item.attributes).length > 0 ? JSON.stringify(item.attributes, null, 2) : ""} />
      </Field>
      <Button size="sm" type="submit" disabled={action.busy}>Save item</Button>
      <ErrorNotice error={action.error} />
    </form>
  )
}

export function SpecStatus({ revision }: { revision?: Revision }) {
  return (
    <span className={cn("status-badge",
      revision?.approved_at ? "bg-success-soft text-success" : revision && "bg-warning-soft text-warning")}>
      {revision?.approved_at ? "Approved" : revision ? "Needs approval" : "No spec revision"}
    </span>
  )
}

export default function ProjectSpecs({ data, refresh }: { data: Workspace; refresh: () => Promise<void> }) {
  const projectId = data.project.id
  const latestRevisions = useMemo(() => {
    const latest = new Map<number, Revision>()
    for (const revision of data.revisions) {
      if ((latest.get(revision.item_id)?.number ?? 0) < revision.number) latest.set(revision.item_id, revision)
    }
    return latest
  }, [data.revisions])
  const rfqCounts = useMemo(() => {
    const counts = new Map<number, number>()
    for (const rfq of data.rfqs) {
      if (rfq.closed_at) continue
      for (const id of rfq.item_ids ?? []) counts.set(id, (counts.get(id) ?? 0) + 1)
    }
    return counts
  }, [data.rfqs])
  const columns = useMemo(() => itemColumns.columns([
    itemColumns.accessor("name", { header: "Item", meta: { rowHeader: true, cellClassName: "min-w-48" }, cell: ({ row }) => (
      <div className="space-y-1">
        <a className="font-semibold text-primary hover:underline focus-visible:underline"
          href={projectItemPath(projectId, row.original.id)}>{row.original.name}</a>
        {row.original.reference && <p className="text-xs font-normal text-muted-foreground">{row.original.reference}</p>}
      </div>
    ) }),
    itemColumns.accessor("quantity", { header: "Quantity", cell: ({ getValue }) => getValue() || "—" }),
    itemColumns.display({ id: "spec", header: "Specification", meta: { cellClassName: "min-w-36" }, cell: ({ row }) => (
      <div className="space-y-1">
        <SpecStatus revision={latestRevisions.get(row.original.id)} />
        {latestRevisions.has(row.original.id) &&
          <p className="text-xs text-muted-foreground">Revision {latestRevisions.get(row.original.id)?.number}</p>}
      </div>
    ) }),
    itemColumns.display({ id: "outreach", header: "Outreach", meta: { cellClassName: "min-w-28" }, cell: ({ row }) => (
      <span className="text-muted-foreground">{rfqCounts.get(row.original.id) ?? 0} open RFQs</span>
    ) }),
  ]), [latestRevisions, projectId, rfqCounts])

  return (
    <div className="space-y-6">
      <h2 className="text-xl font-semibold tracking-tight">Procurement items</h2>
      <ProjectSpecUpload key={projectId} data={data} refresh={refresh} compact={data.items.length > 0} />
      {data.items.length > 0 && <DataTable label="Procurement items" rows={data.items} columns={columns} rowId={(row) => String(row.id)} />}
    </div>
  )
}
