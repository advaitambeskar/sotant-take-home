import { useMemo, useState, type FormEvent } from "react"
import DataTable, { dataColumns } from "@/components/DataTable"
import { ErrorNotice, Field, linkClass, panelClass, selectClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import ProjectRfq from "@/ProjectRfq"
import VendorRanking from "@/VendorRanking"
import { RfqThreadSelector } from "@/VendorRfqWorkspace"
import {
  dateLabel, itemVendorPath, preferenceLabels, projectItemSectionPath, projectRoot, projectView, requestJson, rfqPath,
  rfqStatus, saveJson, timeLabel, type Item, type Rfq, type Vendor, type VendorSelectionEvidence, type Workspace,
} from "@/projectApi"
import { actionAnchor, vendorOutreach, type VendorOutreach } from "@/vendorOutreach"

const helper = dataColumns<Rfq>()
const vendorColumns = dataColumns<VendorOutreach>()

function RfqForm({ data, item, vendorId }: { data: Workspace; item: Item; vendorId: number }) {
  const [query, setQuery] = useState("")
  const proposed = data.runs.flatMap((run) => run.result?.vendors ?? []).find((entry) => entry.vendor_id === vendorId)
  const [vendors, setVendors] = useState<Vendor[]>(proposed ? [proposed] : [])
  const [selected, setSelected] = useState(proposed ? String(proposed.vendor_id) : "")
  const [searched, setSearched] = useState(false)
  const search = useProjectAction()
  const create = useProjectAction()
  const projectId = data.project.id
  const base = projectRoot(projectId)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    void create.run(async () => {
      const response = await saveJson<Pick<Rfq, "id">>(base + "/rfqs", {
        item_id: item.id, vendor_id: Number(selected), subject: fields.get("subject"), deadline: fields.get("deadline") || null,
      })
      window.location.assign(rfqPath(projectId, response.id, item.id))
    })
  }

  return (
    <details className={panelClass} open={data.rfqs.length === 0 || proposed ? true : undefined}>
      <summary className="cursor-pointer font-medium">Add an RFQ</summary>
      <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
        event.preventDefault()
        void search.run(async () => {
          const result = await requestJson<{ items: Vendor[] }>(base + "/vendors?q=" + encodeURIComponent(query))
          setVendors(result.items)
          setSelected((current) => result.items.some((entry) => String(entry.vendor_id) === current) ? current : "")
          setSearched(true)
        })
      }}>
        <Field label="Find a vendor" className="flex-1">
          <Input value={query} onChange={(event) => setQuery(event.target.value)}
            placeholder="Company, contact, or category" maxLength={200} />
        </Field>
        <Button variant="outline" type="submit" disabled={search.busy}>Search vendors</Button>
      </form>
      <ErrorNotice error={search.error} />
      {searched && !vendors.length && <p className="text-sm text-muted-foreground">No matching contacts in the vendor rolodex.</p>}
      <form onSubmit={submit} className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Vendor contact" className="sm:col-span-2">
            <select className={selectClass} required value={selected} onChange={(event) => setSelected(event.target.value)}>
              <option value="">Choose a contact</option>
              {vendors.map((entry) => <option key={entry.vendor_id} value={entry.vendor_id}>
                {entry.company_name} · {entry.contact_name} · {entry.contact_email}
              </option>)}
            </select>
          </Field>
          <Field label="RFQ subject"><Input name="subject" maxLength={200} required /></Field>
          <Field label="Reply deadline"><Input name="deadline" type="date" /></Field>
        </div>
        <ErrorNotice error={create.error} />
        <Button type="submit" disabled={!selected || create.busy}>Create RFQ</Button>
      </form>
    </details>
  )
}

function VendorTable({ projectId, itemId, vendors }: { projectId: number; itemId: number; vendors: VendorOutreach[] }) {
  const columns = useMemo(() => vendorColumns.columns([
    vendorColumns.accessor("name", { header: "Vendor", meta: { rowHeader: true }, cell: ({ row, getValue }) => {
      return <a className={linkClass} href={itemVendorPath(projectId, itemId, row.original.id)}>{getValue()}</a>
    } }),
    vendorColumns.accessor("status", { header: "Status", cell: ({ row, getValue }) => {
      const { id, action, defaultThread } = row.original
      return action ? <a className="status-badge underline underline-offset-4" data-tone="warning"
        href={itemVendorPath(projectId, itemId, id, defaultThread.id) + "#" + actionAnchor(action)}>{getValue()}</a>
        : <span>{getValue()}</span>
    } }),
    vendorColumns.accessor("lastActivity", { header: "Last activity", cell: ({ getValue }) => {
      const value = getValue()
      return value ? <time dateTime={value}>{timeLabel(value)}</time> : "—"
    } }),
  ]), [projectId, itemId])

  return <DataTable label="Vendors" rows={vendors} columns={columns} rowId={(row) => String(row.id)}
    rowClassName={(row) => row.action ? "bg-accent" : undefined} />
}

function VendorCorrespondence({ data, itemId, vendor, rfqId, refresh }: {
  data: Workspace; itemId: number; vendor: VendorOutreach; rfqId: number; refresh: () => Promise<void>
}) {
  const projectId = data.project.id
  const [threadId] = useState(() => rfqId || vendor.defaultThread.id)
  const selected = vendor.threads.find((thread) => thread.id === threadId)
  if (selected) {
    return <ProjectRfq key={selected.id} data={data} rfqId={selected.id} itemId={itemId}
      focusedVendor={vendor} refresh={refresh} />
  }

  return (
    <section className="space-y-4" aria-labelledby="vendor-correspondence">
      <a className={linkClass + " text-sm"} href={projectItemSectionPath(projectId, itemId, "rfqs")}>All vendors for this item</a>
      <h2 id="vendor-correspondence" className="text-xl font-semibold wrap-anywhere">{vendor.name} correspondence</h2>
      <RfqThreadSelector projectId={projectId} itemId={itemId} vendor={vendor} rfqId={threadId} />
      <p role="alert" className="text-sm text-destructive">RFQ not found for this vendor.</p>
    </section>
  )
}

export default function ProjectSourcing({ data, item, rfqId, itemVendorId, vendorId, refresh }: {
  data: Workspace; item?: Item; rfqId: number; itemVendorId?: number; vendorId: number; refresh: () => Promise<void>
}) {
  const projectId = data.project.id
  const itemId = item?.id
  const selected = data.rfqs.find((rfq) => rfq.id === rfqId)
  const vendors = useMemo(() => itemId ? vendorOutreach(data.rfqs) : [], [data.rfqs, itemId])
  const unassigned = data.rfqs.filter((rfq) => !rfq.item_ids?.length)
  const hasApprovedSpec = data.revisions.some((revision) => revision.item_id === itemId && revision.approved_at)
  const matching = data.runs.find((run) => run.kind === "match_vendors" && (run.item_id ?? run.result?.item_id) === itemId)
  const matchingBusy = matching?.status === "queued" || matching?.status === "running"
  const noMatches = matching?.status === "succeeded" && matching.result?.vendors?.length === 0
  const action = useProjectAction(refresh)
  const columns = useMemo(() => helper.columns([
    helper.accessor("subject", { header: "RFQ", meta: { rowHeader: true }, cell: ({ row }) => (
      <a className={linkClass} href={rfqPath(projectId, row.original.id)}>{row.original.subject}</a>
    ) }),
    helper.accessor("company_name", { header: "Vendor" }),
    helper.display({ id: "status", header: "Status", cell: ({ row }) => rfqStatus(row.original) }),
    helper.accessor("deadline", { header: "Reply deadline", cell: ({ getValue }) => getValue() || "—" }),
  ]), [projectId])

  if (itemId && (itemVendorId || rfqId > 0)) {
    const vendor = vendors.find((entry) => itemVendorId
      ? entry.threads.some((thread) => thread.vendor_id === itemVendorId)
      : entry.threads.some((thread) => thread.id === rfqId))
    return vendor ? <VendorCorrespondence data={data} itemId={itemId} vendor={vendor} rfqId={rfqId} refresh={refresh} />
      : <section className="space-y-4">
        <a className={linkClass + " text-sm"} href={projectItemSectionPath(projectId, itemId, "rfqs")}>All vendors for this item</a>
        <p role="alert" className="text-sm text-destructive">{itemVendorId ? "Vendor not found for this item." : "RFQ not found for this item."}</p>
      </section>
  }

  if (rfqId > 0) {
    return (
      <section className="space-y-4">
        <a className={linkClass + " text-sm"} href={projectView(projectId, "rfqs")}>Unassigned RFQs</a>
        {selected ? <ProjectRfq key={selected.id} data={data} rfqId={selected.id} refresh={refresh} />
          : <p role="alert" className="text-sm text-destructive">RFQ not found in this project.</p>}
      </section>
    )
  }

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-lg font-semibold">{item ? "Vendors" : "Unassigned RFQs"}</h2>
        {item && hasApprovedSpec && <Button size="sm" variant="outline" disabled={action.busy || matchingBusy}
          onClick={() => void action.run(async () => {
            await saveJson(projectRoot(projectId) + "/items/" + item.id + "/match-vendors", {})
          })}>{matchingBusy ? "Finding vendors…" : "Find vendors"}</Button>}
      </div>
      <ErrorNotice error={action.error || matching?.error || ""} />
      {item && !hasApprovedSpec && <p className="text-sm text-muted-foreground">Approve a spec revision to start vendor matching.</p>}
      {item && noMatches && <p role="status" className="text-sm text-muted-foreground">
        No suppliers had enough evidence to match this spec. Search the rolodex to add an RFQ or run Find vendors again.
      </p>}
      {item && (vendors.length ? <VendorTable projectId={projectId} itemId={item.id} vendors={vendors} />
        : !noMatches && !matchingBusy && <p className="text-sm text-muted-foreground">No RFQs for this item yet.</p>)}
      {item && <VendorRanking data={data} item={item} refresh={refresh} />}
      {!item && (unassigned.length ? <DataTable label="Unassigned RFQs" rows={unassigned} columns={columns} rowId={(row) => String(row.id)} />
        : <p className="text-sm text-muted-foreground">No unassigned RFQs.</p>)}
      {item && <RfqForm key={vendorId} data={data} item={item} vendorId={vendorId} />}
    </section>
  )
}
