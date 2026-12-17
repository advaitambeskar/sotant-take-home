import { useMemo, useState } from "react"
import DataTable, { dataColumns } from "@/components/DataTable"
import { ErrorNotice, linkClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { currentPersonaId } from "@/persona"
import {
  itemVendorPath, projectRoot, saveJson, type Item, type RankedVendor, type Workspace,
} from "@/projectApi"

const negotiationLabels = {
  awaiting_vendor: "Negotiating", awaiting_officer: "Needs you", agreed: "Terms agreed",
  walked_away: "Ended", disqualified: "Doesn't meet spec", vendor_declined: "Declined",
}
const columns = dataColumns<RankedVendor>()

type SendResult = { queued: { draft_id: number }[]; skipped: { company_name: string; reason: string }[] }

function vendorStatus(vendor: RankedVendor) {
  if (vendor.negotiation_status) return negotiationLabels[vendor.negotiation_status]
  if (vendor.issued) return "RFQ sent"
  if (vendor.status === "disqualified") {
    const missed = vendor.disqualify_reasons.map((reason) => reason.requirement)
    return missed.length ? "Misses: " + missed.join("; ") : "Doesn't meet spec"
  }
  return vendor.status === "shortlisted" ? "RFQ ready to send" : "Not contacted"
}

/** Who this item's RFQs go to, with one status each. Other matches stay folded away. */
export default function VendorRanking({ data, item, refresh }: { data: Workspace; item: Item; refresh: () => Promise<void> }) {
  const projectId = data.project.id
  const ranking = data.rankings
  const action = useProjectAction(refresh)
  const [sent, setSent] = useState<SendResult | null>(null)
  const canAct = currentPersonaId() === "procurement"
  const ready = data.rfqs.filter((rfq) => rfq.next_action?.kind === "review_rfq").length
  const vendors = ranking?.vendors ?? []
  const shortlisted = vendors.filter((vendor) => vendor.status === "shortlisted")
  const contacted = shortlisted.filter((vendor) => !vendor.issued)
  const others = vendors.filter((vendor) => vendor.status === "eligible")
  const ruledOut = vendors.filter((vendor) => vendor.status === "disqualified")
  const keywordOnly = ranking?.generated_with === "keywords"
  const full = shortlisted.length >= (ranking?.shortlist_size ?? 5)

  const table = useMemo(() => columns.columns([
    columns.accessor("company_name", { header: "Vendor", meta: { rowHeader: true, cellClassName: "wrap-anywhere" },
      cell: ({ row, getValue }) => row.original.rfq_id
        ? <a className={linkClass} href={itemVendorPath(projectId, item.id, row.original.vendor_id)}>{getValue()}</a>
        : getValue() }),
    columns.display({ id: "status", header: "Status", cell: ({ row }) => vendorStatus(row.original) }),
    ...(canAct && !keywordOnly ? [columns.display({
      id: "actions", header: () => <span className="sr-only">Actions</span>,
      meta: { cellClassName: "text-right" }, cell: ({ row }) => {
        const vendor = row.original
        if (vendor.issued) return null
        const remove = vendor.status === "shortlisted"
        return <Button size="sm" variant="ghost" disabled={action.busy || (!remove && full)}
          onClick={() => void action.run(async () => {
            await saveJson(projectRoot(projectId) + "/rankings/" + vendor.id + (remove ? "/remove" : "/shortlist"), {})
          })}>
          {remove ? "Remove" : "Add"}<span className="sr-only"> {vendor.company_name}</span>
        </Button>
      },
    })] : []),
  ]), [projectId, item.id, canAct, keywordOnly, full, action])

  if (!ranking || (!contacted.length && !others.length && !ruledOut.length && !keywordOnly)) return null
  return (
    <section aria-labelledby="vendor-ranking" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 id="vendor-ranking" className="font-semibold">{contacted.length ? "Ready to send" : "More vendors"}</h3>
        {canAct && ready > 0 && <Button size="sm" disabled={action.busy} onClick={() => void action.run(async () => {
          setSent(await saveJson<SendResult>(projectRoot(projectId) + "/items/" + item.id + "/send-drafts", {}))
        })}>Send all RFQs ({ready})</Button>}
      </div>
      {keywordOnly && <p className="text-sm text-muted-foreground">Keyword matches only. Add an OpenAI key to check spec fit.</p>}
      <ErrorNotice error={action.error} />
      {sent && <p role="status" className="text-sm">
        {sent.queued.length} {sent.queued.length === 1 ? "RFQ" : "RFQs"} sent.
        {sent.skipped.length > 0 && " Skipped: " + sent.skipped.map((entry) => entry.company_name).join(", ") + "."}
      </p>}
      {contacted.length > 0 && <DataTable label="Ready to send" rows={contacted} columns={table} rowId={(row) => String(row.id)} />}
      {!shortlisted.length && !others.length && <p className="text-sm text-muted-foreground">No vendor met the spec.</p>}
      {others.length > 0 && <details className="text-sm">
        <summary className="cursor-pointer text-muted-foreground">Other matches ({others.length})</summary>
        <div className="mt-3"><DataTable label="Other matches" rows={others} columns={table} rowId={(row) => String(row.id)} /></div>
      </details>}
      {ruledOut.length > 0 && <details className="text-sm">
        <summary className="cursor-pointer text-muted-foreground">Don't meet the spec ({ruledOut.length})</summary>
        <p className="mt-2 text-muted-foreground">You can still add any of them if you want their quote.</p>
        <div className="mt-2"><DataTable label="Don't meet the spec" rows={ruledOut} columns={table} rowId={(row) => String(row.id)} /></div>
      </details>}
    </section>
  )
}
