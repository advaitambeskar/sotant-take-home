import { useMemo, useState } from "react"
import DataTable, { dataColumns } from "@/components/DataTable"
import { ErrorNotice, linkClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { currentPersonaId } from "@/persona"
import {
  itemVendorPath, projectRoot, saveJson, timeLabel, type CommercialFit, type Item, type RankedVendor, type Workspace,
} from "@/projectApi"

const criteria = [["price", "Price"], ["delivery", "Delivery"], ["warranty", "Warranty"]] as const
const statusLabels = { shortlisted: "Shortlisted", eligible: "Below the cut", disqualified: "Disqualified" }
const negotiationLabels = {
  awaiting_vendor: "Negotiating", awaiting_officer: "Negotiation needs review", agreed: "Terms agreed",
  walked_away: "Walked away", disqualified: "Ruled out in negotiation", vendor_declined: "Declined to quote",
}
const columns = dataColumns<RankedVendor>()

function FitCell({ fit }: { fit?: CommercialFit }) {
  if (!fit) return <span className="text-muted-foreground">—</span>
  return (
    <div className="min-w-36 space-y-0.5">
      <p className={fit.known ? "font-medium" : "text-muted-foreground"}>
        {fit.known ? Math.round(fit.fit * 100) + "%" : "Unknown"}
      </p>
      <p className="text-xs text-muted-foreground">{fit.summary}</p>
    </div>
  )
}

type SendResult = { queued: { draft_id: number }[]; skipped: { company_name: string; reason: string }[] }

/** The item's latest ranking: who gets an RFQ, who sits below the cut, and who was ruled out and why. */
export default function VendorRanking({ data, item, refresh }: { data: Workspace; item: Item; refresh: () => Promise<void> }) {
  const projectId = data.project.id
  const ranking = data.rankings
  const action = useProjectAction(refresh)
  const [sent, setSent] = useState<SendResult | null>(null)
  const canAct = currentPersonaId() === "procurement"
  const ready = data.rfqs.filter((rfq) => rfq.next_action?.kind === "review_rfq").length
  const vendors = ranking?.vendors ?? []
  const ranked = vendors.filter((vendor) => vendor.status !== "disqualified")
  const ruledOut = vendors.filter((vendor) => vendor.status === "disqualified")
  const shortlisted = ranked.filter((vendor) => vendor.status === "shortlisted").length
  const keywordOnly = ranking?.generated_with === "keywords"

  const table = useMemo(() => columns.columns([
    columns.accessor("rank", { header: "Rank", cell: ({ getValue }) => getValue() ?? "—" }),
    columns.accessor("company_name", { header: "Vendor", meta: { rowHeader: true, cellClassName: "max-w-56 wrap-anywhere" },
      cell: ({ row, getValue }) => <>
        {row.original.rfq_id ? <a className={linkClass} href={itemVendorPath(projectId, item.id, row.original.vendor_id)}>{getValue()}</a>
          : <span>{getValue()}</span>}
        <p className="text-xs text-muted-foreground">
          {statusLabels[row.original.status]}{row.original.manual ? " by procurement" : ""}
          {row.original.negotiation_status && " · " + negotiationLabels[row.original.negotiation_status]}
        </p>
      </> }),
    columns.accessor("score", {
      header: "Score",
      meta: { headerClassName: "text-right", cellClassName: "text-right font-semibold tabular-nums" },
      cell: ({ getValue }) => {
        const value = getValue()
        return value === null ? "—" : Math.round(Number(value))
      },
    }),
    ...criteria.map(([key, label]) => columns.display({
      id: key, header: label, cell: ({ row }) => <FitCell fit={row.original.score_breakdown[key]} />,
    })),
    columns.display({ id: "spec", header: "Spec", cell: ({ row }) => {
      const { meets_count: meets, open_mandatory_count: open } = row.original
      return <div className="min-w-28 text-xs">
        <p>{meets} confirmed</p>
        {open > 0 && <p className="text-muted-foreground">{open} mandatory to confirm</p>}
      </div>
    } }),
    ...(canAct && !keywordOnly ? [columns.display({
      id: "actions", header: () => <span className="sr-only">Actions</span>, cell: ({ row }) => {
        const vendor = row.original
        if (vendor.issued) return <span className="text-xs text-muted-foreground">RFQ sent</span>
        const remove = vendor.status === "shortlisted"
        return <Button size="sm" variant="outline" disabled={action.busy || (!remove && shortlisted >= (ranking?.shortlist_size ?? 5))}
          onClick={() => void action.run(async () => {
            await saveJson(projectRoot(projectId) + "/rankings/" + vendor.id + (remove ? "/remove" : "/shortlist"), {})
          })}>
          {remove ? "Remove" : "Shortlist"}<span className="sr-only"> {vendor.company_name}</span>
        </Button>
      },
    })] : []),
  ]), [projectId, item.id, canAct, keywordOnly, shortlisted, ranking?.shortlist_size, action])

  if (!ranking) return null
  return (
    <section aria-labelledby="vendor-ranking" className="space-y-3">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="space-y-1">
          <h3 id="vendor-ranking" className="font-semibold">Vendor ranking</h3>
          <p className="text-sm text-muted-foreground">
            Revision {ranking.revision_number} · ranked <time dateTime={ranking.ranked_at}>{timeLabel(ranking.ranked_at)}</time>.{" "}
            {keywordOnly ? "Keyword matches only: set an OpenAI key to check spec fit and draft RFQs."
              : `Vendors that meet the spec are ordered by typical price, delivery and warranty against this item's targets. The top ${ranking.shortlist_size} get RFQ drafts.`}
          </p>
        </div>
        {canAct && ready > 0 && <Button size="sm" disabled={action.busy} onClick={() => void action.run(async () => {
          setSent(await saveJson<SendResult>(projectRoot(projectId) + "/items/" + item.id + "/send-drafts", {}))
        })}>Approve and send all ({ready})</Button>}
      </div>
      <ErrorNotice error={action.error} />
      {sent && <div role="status" className="text-sm">
        <p>{sent.queued.length} {sent.queued.length === 1 ? "RFQ" : "RFQs"} queued for Gmail.</p>
        {sent.skipped.map((entry) => <p key={entry.company_name} className="text-muted-foreground">
          {entry.company_name}: {entry.reason}
        </p>)}
      </div>}
      {ranked.length > 0 ? <DataTable label="Vendor ranking" rows={ranked} columns={table} rowId={(row) => String(row.id)}
        rowClassName={(row) => row.status === "shortlisted" ? "bg-accent/40" : undefined} />
        : <p className="text-sm text-muted-foreground">No vendor met the spec.</p>}
      {ruledOut.length > 0 && <details className="rounded-xl border border-border bg-card p-4 text-sm">
        <summary className="cursor-pointer font-medium">Disqualified ({ruledOut.length})</summary>
        <ul className="mt-3 space-y-3">
          {ruledOut.map((vendor) => <li key={vendor.id}>
            <p className="font-medium">{vendor.company_name}</p>
            <ul className="list-disc space-y-1 pl-5 text-muted-foreground">
              {vendor.disqualify_reasons.map((reason) => <li key={reason.requirement_id}>
                Fails “{reason.requirement}”: {reason.label} says “{reason.excerpt}”
              </li>)}
            </ul>
          </li>)}
        </ul>
      </details>}
    </section>
  )
}
