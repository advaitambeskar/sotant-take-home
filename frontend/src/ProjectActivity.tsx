import { useState } from "react"
import { ErrorNotice, linkClass, panelClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { QuoteProposalReview } from "@/ProjectOffers"
import { ExtractedItems } from "@/ProjectSpecUpload"
import {
  preferenceLabels, projectItemPath, projectItemSectionPath, projectItemsPath, projectRoot, requestJson, rfqPath,
  saveJson, timeLabel, workspaceUrl, type Run, type Workspace,
} from "@/projectApi"

const runLabels: Record<Run["kind"], string> = {
  follow_up: "Follow-up draft",
  rfq_draft: "RFQ draft",
  extract_specs: "Spec extraction",
  match_vendors: "Vendor matching",
  extract_quote: "Quote extraction",
  analyze_reply: "Vendor reply review",
  negotiate: "Negotiation",
  vendor_reply: "Simulated reply",
  regret: "Regret email",
  draft_contract: "Contract drafting",
}

function RunCard({ data, itemId, run, refresh }: {
  data: Workspace; itemId?: number; run: Run; refresh: () => Promise<void>
}) {
  const { project: { id: projectId }, documents } = data
  const action = useProjectAction(refresh)
  const url = projectRoot(projectId) + "/runs/" + run.id
  const matchingItemId = run.item_id ?? run.result?.item_id

  function associatedRfqPath(rfqId: number) {
    const linkedItems = data.rfqs.find((rfq) => rfq.id === rfqId)?.item_ids
    const preferredItem = itemId ?? matchingItemId
    return rfqPath(projectId, rfqId, preferredItem && linkedItems?.includes(preferredItem) ? preferredItem : linkedItems?.[0])
  }

  return (
    <details className={panelClass}>
      <summary className="cursor-pointer text-sm font-medium">
        {runLabels[run.kind]} · {run.status} · {timeLabel(run.created_at)}
      </summary>
      <ErrorNotice error={action.error || run.error || ""} />
      {run.status === "failed" && run.kind !== "draft_contract" && <Button variant="outline" size="sm" disabled={action.busy}
        onClick={() => void action.run(async () => { await saveJson(url + "/retry", {}) })}>Retry run</Button>}
      {run.rfq_id && <a className={linkClass + " block text-sm"} href={associatedRfqPath(run.rfq_id)}>Open associated RFQ</a>}
      {run.result?.summary && <p className="text-sm whitespace-pre-wrap">{run.result.summary}</p>}
      {run.kind === "extract_specs" && run.status === "succeeded" &&
        <ExtractedItems run={run} projectId={projectId} documents={documents} refresh={refresh} />}
      {run.result?.generated_with === "keywords" &&
        <p className="text-sm text-muted-foreground">Keyword matches. Configure OpenAI to automatically select vendors and prepare RFQs.</p>}
      {run.result?.vendors?.length === 0 && <p className="text-sm text-muted-foreground">No vendor capabilities supported a match.</p>}
      {run.result?.vendors?.map((vendor) => (
        <section key={vendor.vendor_id} className="space-y-2 border-t border-border pt-3">
          <h4 className="font-medium">{vendor.company_name} · {vendor.contact_name}</h4>
          {vendor.rfq_contact_email && vendor.rfq_contact_email !== vendor.contact_email && (
            <p className="text-sm text-muted-foreground">Existing RFQ contact · {vendor.rfq_contact_email}</p>
          )}
          {vendor.reason && <p className="text-sm">{vendor.reason}</p>}
          {vendor.preference_criteria && vendor.preference_criteria.length > 0 && (
            <p className="text-sm text-muted-foreground">Ranked within {vendor.capability_fit ?? "keyword"} matches using{" "}
              {vendor.preference_criteria.map((key) => preferenceLabels[key].toLowerCase()).join(", ")}.</p>
          )}
          {vendor.preference_facts && Object.values(vendor.preference_facts).length > 0 && (
            <ul className="list-disc space-y-1 pl-5 text-sm">
              {Object.values(vendor.preference_facts).map((fact) => (
                <li key={fact.summary}>{fact.summary} · {fact.evidence}</li>
              ))}
            </ul>
          )}
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {vendor.evidence.map((entry, index) => <li key={index}>{entry.label} · {entry.text}</li>)}
          </ul>
          {vendor.open_requirements && <div className="space-y-1 text-sm text-muted-foreground">
            <p>Confirm price, delivery, warranty, and any open requirements in the RFQ.</p>
            {vendor.open_requirements.length > 0 && <ul className="list-disc pl-5">
              {vendor.open_requirements.map((entry, index) => <li key={index}>{entry}</li>)}
            </ul>}
          </div>}
          {vendor.source_url && <p className="text-sm"><a className={linkClass} href={vendor.source_url}
            target="_blank" rel="noreferrer">Vendor source · {vendor.source_sheet} row {vendor.source_row}</a></p>}
          {vendor.rfq_id ? <a className={linkClass + " text-sm"} href={associatedRfqPath(vendor.rfq_id)}>Open vendor RFQ</a>
            : matchingItemId && <a className={linkClass + " text-sm"}
              href={projectItemSectionPath(projectId, matchingItemId, "rfqs") + "?vendor=" + vendor.vendor_id}>Start RFQ for this vendor</a>}
        </section>
      ))}
      {run.result?.offers?.map((offer, index) => (
        (itemId === undefined || itemId === offer.item_id) &&
        <QuoteProposalReview key={index} projectId={projectId}
          itemName={data.items.find((item) => item.id === offer.item_id)?.name ?? "item " + offer.item_id}
          proposal={{ run_id: run.id, index, offer, document_version_id: run.result?.document_version_id }}
          messageHref={run.rfq_id && run.result?.message_id
            ? rfqPath(projectId, run.rfq_id, offer.item_id) + "#message-" + run.result.message_id : undefined}
          recorded={Boolean(run.accepted[index])} dismissed={run.dismissed_offers[index]} refresh={refresh} />
      ))}
    </details>
  )
}

export default function ProjectActivity({ data, itemId, refresh }: { data: Workspace; itemId?: number; refresh: () => Promise<void> }) {
  const [olderRuns, setOlderRuns] = useState<Run[]>([])
  const [olderCursor, setOlderCursor] = useState<number | null | undefined>()
  const action = useProjectAction()
  const projectId = data.project.id
  const cursor = olderCursor === undefined ? data.next_run_cursor : olderCursor
  const runs = Array.from(new Map([...olderRuns, ...data.runs].map((run) => [run.id, run])).values())
    .sort((left, right) => right.id - left.id)

  function activityPath(entry: Workspace["activity"][number]) {
    const relatedItemId = entry.item_id ?? itemId
    if (relatedItemId && (entry.kind === "selection" || entry.kind === "quote")) {
      return projectItemSectionPath(projectId, relatedItemId, "quotes")
    }
    if (entry.rfq_id) {
      return rfqPath(projectId, entry.rfq_id, relatedItemId ?? data.rfqs.find((rfq) => rfq.id === entry.rfq_id)?.item_ids?.[0])
    }
    return relatedItemId ? projectItemPath(projectId, relatedItemId) : projectItemsPath(projectId)
  }

  return (
    <div className="space-y-8">
      <section className="space-y-3">
        <h2 className="text-lg font-semibold">{itemId ? "Item history" : "Project history"}</h2>
        {data.activity.length === 0 && <p className="text-sm text-muted-foreground">No activity yet.</p>}
        {data.activity.length > 0 && (
          <ol className="divide-y divide-border rounded-xl border border-border bg-card px-4">
            {data.activity.map((entry, index) => (
              <li key={entry.at + "-" + index} className="flex flex-wrap justify-between gap-2 py-3 text-sm">
                <a className={linkClass} href={activityPath(entry)}>{entry.label}</a>
                <time className="text-muted-foreground" dateTime={entry.at}>{timeLabel(entry.at)}</time>
              </li>
            ))}
          </ol>
        )}
      </section>
      <section className="space-y-3">
        <h2 className="text-lg font-semibold">Pipeline runs</h2>
        {runs.length === 0 && <p className="text-sm text-muted-foreground">No runs yet.</p>}
        {runs.map((run) => <RunCard key={run.id} data={data} itemId={itemId} run={run} refresh={refresh} />)}
        {cursor && <Button variant="outline" disabled={action.busy} onClick={() => void action.run(async () => {
          const page = await requestJson<Workspace>(workspaceUrl(projectId, itemId, cursor))
          setOlderRuns((current) => [...current, ...page.runs])
          setOlderCursor(page.next_run_cursor)
        })}>Load earlier runs</Button>}
        <ErrorNotice error={action.error} />
      </section>
    </div>
  )
}
