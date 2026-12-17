import { useEffect, useMemo, useState, type ReactNode } from "react"
import DataTable, { dataColumns } from "@/components/DataTable"
import { ErrorNotice, Field, linkClass, panelClass, selectClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { usePersonas } from "@/persona"
import { ContractLink, useProjectContracts } from "@/ProjectContracts"
import ProjectDecision, { DecisionEvidence, EligibilityBadge } from "@/ProjectDecision"
import { EvidenceLink } from "@/ProjectSpecs"
import {
  documentUrl, preferenceLabels, projectItemSectionPath, projectRoot, projectView, requestJson, rfqPath, saveJson, timeLabel,
  type Assessment, type DecisionResponse, type Offer, type PreferenceCriterion, type QuoteProposal, type RfqDetail, type Workspace,
} from "@/projectApi"
import { quoteProposalAnchor } from "@/vendorOutreach"

const criteria = Object.keys(preferenceLabels) as PreferenceCriterion[]

function comparisonTerms(fields: FormData) {
  const text = (name: string) => String(fields.get(name) ?? "").trim()
  const amount = text("comparison-price")
  const arrival = text("comparison-delivery-date")
  const lead = text("comparison-delivery-days")
  const months = text("comparison-warranty")
  if (arrival && lead) throw new Error("Enter an arrival date or lead time in days for comparison.")
  return {
    price: amount ? {
      amount, currency: text("comparison-currency"), basis: text("comparison-price-basis"),
      evidence: text("comparison-price-evidence"),
    } : undefined,
    delivery: arrival ? { kind: "date", date: arrival, evidence: text("comparison-delivery-evidence") }
      : lead ? { kind: "days_from_order", days: Number(lead), evidence: text("comparison-delivery-evidence") } : undefined,
    warranty: months ? {
      months: Number(months), coverage: text("comparison-warranty-coverage"), evidence: text("comparison-warranty-evidence"),
    } : undefined,
  }
}

function ComparisonTermsFields({ currency }: { currency?: string }) {
  return (
    <details className="space-y-3 rounded-md border border-border p-3">
      <summary className="cursor-pointer text-sm font-medium">Terms for ranking (optional)</summary>
      <p className="text-sm text-muted-foreground">Use evidence from the linked reply or quote PDF. Use the same coverage label for comparable warranties.</p>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Comparable price"><Input name="comparison-price" type="number" min={0} step="0.0001" /></Field>
        <Field label="Currency code"><Input name="comparison-currency" defaultValue={currency} maxLength={3} /></Field>
        <Field label="Price basis">
          <select className={selectClass} name="comparison-price-basis">
            <option value="item_total">Total for the requested scope</option>
            <option value="unit_price">Per unit for the requested scope</option>
          </select>
        </Field>
        <div className="sm:col-span-3"><Field label="Price evidence"><Input name="comparison-price-evidence" maxLength={1000} /></Field></div>
        <Field label="Promised arrival date"><Input name="comparison-delivery-date" type="date" /></Field>
        <Field label="Calendar days from order"><Input name="comparison-delivery-days" type="number" min={0} max={36500} /></Field>
        <Field label="Delivery evidence"><Input name="comparison-delivery-evidence" maxLength={1000} /></Field>
        <Field label="Warranty months"><Input name="comparison-warranty" type="number" min={0} max={1200} /></Field>
        <Field label="Warranty coverage"><Input name="comparison-warranty-coverage" maxLength={200} /></Field>
        <Field label="Warranty evidence"><Input name="comparison-warranty-evidence" maxLength={1000} /></Field>
      </div>
    </details>
  )
}

export function QuoteProposalReview({ projectId, proposal, itemName, messageHref, recorded, dismissed, refresh }: {
  projectId: number; proposal: QuoteProposal; itemName: string; messageHref?: string
  recorded?: boolean; dismissed?: boolean; refresh: () => Promise<void>
}) {
  const { offer, run_id, index, document_version_id } = proposal
  const [resolution, setResolution] = useState<"recorded" | "dismissed">()
  const action = useProjectAction(refresh)

  function resolve(result: "recorded" | "dismissed", fields?: FormData) {
    void action.run(async () => {
      const operation = result === "recorded" ? "accept-offer" : "dismiss-offer"
      await saveJson(projectRoot(projectId) + "/runs/" + run_id + "/" + operation, {
        index, ...(fields ? { comparison_terms: comparisonTerms(fields) } : {}),
      })
      setResolution(result)
    })
  }

  return (
    <section id={quoteProposalAnchor(run_id, index)} tabIndex={-1} className="scroll-mt-4 space-y-2 border-t border-border pt-3 text-sm">
      <h4 className="font-medium">Proposed quote for {itemName}</h4>
      <p>{[offer.currency, offer.price, offer.lead_time].filter(Boolean).join(" · ") || "Commercial terms need review"}</p>
      {offer.excerpt && <p>“{offer.excerpt}”</p>}
      {offer.notes && <p>{offer.notes}</p>}
      {messageHref && <p><a className={linkClass} href={messageHref}>View source reply</a></p>}
      {document_version_id && <p><a target="_blank" rel="noreferrer" className={linkClass}
        href={documentUrl(projectId, document_version_id, offer.document_page)}>
        {offer.document_page ? "Quote PDF page " + offer.document_page : "Quote PDF"}
      </a></p>}
      {offer.assessments.length > 0 && <details>
        <summary className="cursor-pointer font-medium">Proposed assessments</summary>
        <ul className="list-disc space-y-1 pl-5">
          {offer.assessments.map(({ requirement_id, status, excerpt }, position) => (
            <li key={requirement_id + "-" + position}>{status} · “{excerpt}”</li>
          ))}
        </ul>
      </details>}
      <ErrorNotice error={action.error} />
      {recorded || resolution === "recorded" ? <a className={linkClass}
        href={projectItemSectionPath(projectId, offer.item_id, "quotes")}>View recorded quote</a>
        : dismissed || resolution === "dismissed" ? <p role="status" className="text-muted-foreground">Proposal dismissed.</p>
          : <form className="space-y-3" onSubmit={(event) => {
            event.preventDefault()
            resolve("recorded", new FormData(event.currentTarget))
          }}>
            <ComparisonTermsFields currency={offer.currency} />
            <div className="flex flex-wrap gap-2">
              <Button type="submit" variant="outline" size="sm" disabled={action.busy}>Record reviewed offer</Button>
              <Button type="button" variant="ghost" size="sm" disabled={action.busy} onClick={() => resolve("dismissed")}>Dismiss proposal</Button>
            </div>
          </form>}
    </section>
  )
}

export function RfqQuoteForm({ data, detail, itemId, reviewHref, refresh }: {
  data: Workspace; detail: RfqDetail; itemId?: number; reviewHref?: string; refresh: () => Promise<void>
}) {
  const issues = detail.issues.filter((issue) => itemId === undefined || issue.items.some((entry) => entry.item_id === itemId))
  const [issueId, setIssueId] = useState(issues[0]?.id)
  const issue = issues.find((entry) => entry.id === issueId) ?? issues[0]
  if (!issue) return null

  return (
    <details className={panelClass}>
      <summary className="cursor-pointer font-medium">Record or extract a vendor quote</summary>
      <Field label="Issued specification">
        <select className={selectClass} value={issue.id} onChange={(event) => setIssueId(Number(event.target.value))}>
          {issues.map((entry) => <option key={entry.id} value={entry.id}>Issued {timeLabel(entry.sent_at)}</option>)}
        </select>
      </Field>
      <QuoteDetails key={issue.id} data={data} detail={detail} issue={issue} scopedItemId={itemId}
        reviewHref={reviewHref} refresh={refresh} />
    </details>
  )
}

function QuoteDetails({ data, detail, issue, scopedItemId, reviewHref, refresh }: {
  data: Workspace; detail: RfqDetail; issue: RfqDetail["issues"][number]; scopedItemId?: number
  reviewHref?: string; refresh: () => Promise<void>
}) {
  const [itemId, setItemId] = useState(scopedItemId ?? issue.items[0].item_id)
  const [messageId, setMessageId] = useState("")
  const [documentId, setDocumentId] = useState("")
  const [notice, setNotice] = useState("")
  const action = useProjectAction(refresh)
  const item = issue.items.find((entry) => entry.item_id === itemId) ?? issue.items[0]
  const base = projectRoot(data.project.id)
  const inbound = detail.messages.filter((entry) => entry.direction === "inbound")
  const activityPath = scopedItemId ? projectItemSectionPath(data.project.id, scopedItemId, "activity")
    : projectView(data.project.id, "activity")

  return (
    <form className="space-y-4" onSubmit={(event) => {
      event.preventDefault()
      const form = event.currentTarget
      const fields = new FormData(form)
      const assessments = item.requirements.flatMap((entry) => {
        const status = String(fields.get("assessment-" + entry.id) ?? "")
        if (!status) return []
        return [{ requirement_id: entry.id, status, excerpt: String(fields.get("excerpt-" + entry.id) ?? "") }]
      })
      void action.run(async () => {
        await saveJson(base + "/offers", {
          issue_id: issue.id, item_id: item.item_id, message_id: Number(messageId) || null,
          document_version_id: Number(documentId) || null, document_page: Number(fields.get("page")) || null,
          price: fields.get("price"), currency: fields.get("currency"), lead_time: fields.get("lead_time"),
          notes: fields.get("notes"), excerpt: fields.get("excerpt"), assessments, comparison_terms: comparisonTerms(fields),
        })
        form.reset()
        setNotice("recorded")
      })
    }}>
      <div className="grid gap-3 sm:grid-cols-2">
        {scopedItemId === undefined && <Field label="Quoted item">
          <select className={selectClass} value={itemId} onChange={(event) => setItemId(Number(event.target.value))}>
            {issue.items.map((entry) => <option key={entry.item_id} value={entry.item_id}>{entry.item_name} · Rev {entry.number}</option>)}
          </select>
        </Field>}
        <Field label="Vendor reply">
          <select className={selectClass} value={messageId} onChange={(event) => setMessageId(event.target.value)}>
            <option value="">Choose a reply</option>
            {inbound.map((message) => <option key={message.id} value={message.id}>{timeLabel(message.sent_at)} · {message.subject}</option>)}
          </select>
        </Field>
        <Field label="Quote PDF">
          <select className={selectClass} value={documentId} onChange={(event) => setDocumentId(event.target.value)}>
            <option value="">Choose a PDF version</option>
            {data.documents.map((entry) => <option key={entry.id} value={entry.id}>{entry.title} v{entry.version}</option>)}
          </select>
        </Field>
        <Field label="Quote PDF page"><Input name="page" type="number" min={1} disabled={!documentId} /></Field>
      </div>
      <Button type="button" variant="outline" size="sm" disabled={!messageId || action.busy}
        onClick={() => void action.run(async () => {
          await saveJson(base + "/rfqs/" + detail.rfq.id + "/extract-quote", {
            issue_id: issue.id, message_id: Number(messageId), document_version_id: Number(documentId) || null,
            item_id: scopedItemId ?? null,
          })
          setNotice("queued")
        })}>Extract quote</Button>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Price"><Input name="price" maxLength={200} /></Field>
        <Field label="Currency"><Input name="currency" maxLength={200} /></Field>
        <Field label="Lead time"><Input name="lead_time" maxLength={200} /></Field>
      </div>
      <ComparisonTermsFields />
      <Field label="Quote excerpt"><Textarea name="excerpt" rows={2} maxLength={4000} /></Field>
      <Field label="Notes"><Textarea name="notes" rows={2} maxLength={4000} /></Field>
      {item.requirements.length > 0 && (
        <details className="space-y-3 rounded-md border border-border p-3" key={item.item_id}>
          <summary className="cursor-pointer text-sm font-medium">Assess issued requirements</summary>
          {item.requirements.map((entry) => (
            <div key={entry.id} className="grid gap-2 border-b border-border pb-3 sm:grid-cols-2">
              <p className="text-sm font-medium sm:col-span-2">{entry.text} · {entry.mandatory ? "Mandatory" : "Preference"}</p>
              <Field label="Assessment">
                <select className={selectClass} name={"assessment-" + entry.id}>
                  <option value="">Awaiting evidence</option>
                  <option value="meets">Meets</option>
                  <option value="deviation">Deviation</option>
                  <option value="unclear">Unclear</option>
                </select>
              </Field>
              <Field label="Supporting excerpt"><Input name={"excerpt-" + entry.id} maxLength={4000} /></Field>
            </div>
          ))}
        </details>
      )}
      <ErrorNotice error={action.error} />
      {notice && <p role="status" className="text-sm text-muted-foreground">
        {notice === "queued" ? <>Quote extraction queued. <a className={linkClass} href={reviewHref ?? activityPath}>
          {reviewHref ? "Go to quote review" : "Review proposals in Activity"}
        </a></>
          : <>Offer recorded. <a className={linkClass} href={projectItemSectionPath(data.project.id, item.item_id, "quotes")}>
            Compare quotes
          </a></>}
      </p>}
      <Button type="submit" disabled={action.busy || (!messageId && !documentId)}>Save offer</Button>
    </form>
  )
}

type ComparisonRow = { id: string; label: ReactNode; values: Record<number, ReactNode> }
const helper = dataColumns<ComparisonRow>()

function comparisonRows(offers: Offer[], data: Workspace): ComparisonRow[] {
  const projectId = data.project.id
  const rows: ComparisonRow[] = [
    { id: "eligibility", label: "Eligibility", values: Object.fromEntries(offers.map((offer) => [
      offer.id, <EligibilityBadge status={offer.comparison.status} />,
    ])) },
    { id: "score", label: "Preference score", values: Object.fromEntries(offers.map((offer) => [
      offer.id, <span className="block text-right tabular-nums">
        {offer.comparison.score === null ? "—" : offer.comparison.score.toFixed(1) + " / 100"}
      </span>,
    ])) },
    ...criteria.map((criterion) => ({
      id: criterion,
      label: preferenceLabels[criterion],
      values: Object.fromEntries(offers.map((offer) => {
        const fact = offer.comparison.facts[criterion]
        const quoted = criterion === "price" ? [offer.currency, offer.price].filter(Boolean).join(" ")
          : criterion === "delivery" ? offer.lead_time : ""
        const className = criterion === "price" ? "space-y-1 text-right tabular-nums" : "space-y-1"
        return [offer.id, fact ? <div className={className}>
          <p>{fact.summary}</p>
          <p className="text-xs text-muted-foreground">{fact.evidence}</p>
        </div> : quoted ? <div className={className}>
          <p>{quoted}</p><p className="text-xs text-muted-foreground">Comparison term unconfirmed</p>
        </div> : "Awaiting evidence"]
      })),
    })),
    { id: "evidence", label: "Quote evidence", values: Object.fromEntries(offers.map((offer) => [offer.id, (
      <div key={offer.id} className="space-y-1">
        {offer.message_id && <a className={linkClass} href={rfqPath(projectId, offer.rfq_id, offer.item_id) +
          "#message-" + offer.message_id}>Vendor reply</a>}
        {offer.document_version_id && <p><a className={linkClass} target="_blank" rel="noreferrer"
          href={documentUrl(projectId, offer.document_version_id, offer.document_page)}>Quote PDF</a></p>}
        {offer.excerpt && <p>“{offer.excerpt}”</p>}
        {offer.notes && <p className="text-muted-foreground">{offer.notes}</p>}
        {offer.selection_rationale && <p>Selection rationale · {offer.selection_rationale}</p>}
      </div>
    )])) },
  ]
  for (const requirement of offers[0].requirements) {
    rows.push({
      id: requirement.id || requirement.text,
      label: <div className="space-y-1"><p>{requirement.text}</p>
        <p className="text-xs text-muted-foreground">{requirement.mandatory ? "Mandatory" : "Preference"}</p>
        <EvidenceLink projectId={projectId} documents={data.documents} requirement={requirement} /></div>,
      values: Object.fromEntries(offers.map((offer) => {
        const assessment = offer.assessments.find((entry) => entry.requirement_id === requirement.id)
        const mandatoryStatus = requirement.id ? offer.comparison.mandatory[requirement.id] : undefined
        const status = mandatoryStatus === "met" || (!requirement.mandatory && assessment?.status === "meets") ? "Meets"
          : mandatoryStatus === "unmet" || (!requirement.mandatory && assessment?.status === "deviation") ? "Deviation"
            : "Awaiting evidence"
        return [offer.id, <div key={offer.id} className="space-y-1">
          <p className={status === "Deviation" ? "font-medium text-destructive" : "font-medium"}>
            {status}
          </p>
          {assessment?.excerpt && <p>{assessment.excerpt}</p>}
        </div>]
      })),
    })
  }
  return rows
}

export default function ProjectOffers({ data, itemId, refresh }: {
  data: Workspace; itemId?: number; refresh: () => Promise<void>
}) {
  const items = data.items
  const [selectedItemId, setSelectedItemId] = useState<number>()
  const [revisionId, setRevisionId] = useState<number>()
  const item = itemId ? data.items.find((entry) => entry.id === itemId)
    : items.find((entry) => entry.id === selectedItemId) ?? items[0]
  const base = projectRoot(data.project.id)
  const [decisionState, setDecisionState] = useState<{ url: string; result?: DecisionResponse; error?: string }>()
  const decisionUrl = item && base + "/items/" + item.id + "/decision-package"
  const activeDecision = decisionState?.url === decisionUrl ? decisionState : undefined
  const decision = activeDecision?.result
  const { current } = usePersonas()
  const contracts = useProjectContracts(item && data.project.id, data)
  const selection = contracts.error ? undefined : contracts.data?.items.find((entry) => entry.item_id === item?.id)
  const recommendedId = decision?.decision.recommendation?.offer_id
  useEffect(() => {
    if (!decisionUrl) return
    const controller = new AbortController()
    requestJson<DecisionResponse>(decisionUrl, { signal: controller.signal }).then((result) => {
      if (!controller.signal.aborted) setDecisionState({ url: decisionUrl, result })
    }).catch((failure: unknown) => {
      if (!controller.signal.aborted) setDecisionState({
        url: decisionUrl, error: failure instanceof Error ? failure.message : "Could not load the decision package.",
      })
    })
    return () => controller.abort()
  }, [data, decisionUrl])
  const itemOffers = decision?.offers ?? []
  const revisions = Array.from(new Map(itemOffers.map((offer) => [offer.revision_id, offer.revision_number])))
    .sort((left, right) => right[1] - left[1])
  const revision = revisions.find(([id]) => id === revisionId) ?? revisions[0]
  const compared = useMemo(() => (decision?.offers ?? []).filter((offer) => offer.revision_id === revision?.[0])
    .sort((left, right) => (right.comparison.score ?? -1) - (left.comparison.score ?? -1)
      || Number(left.comparison.status === "superseded") - Number(right.comparison.status === "superseded")),
    [decision, revision?.[0]])
  const columns = useMemo(() => helper.columns([
    // Render the label node itself: the default cell stringifies values, turning requirement labels into "[object Object]".
    helper.accessor("label", { header: "Comparison", cell: ({ row }) => row.original.label,
      meta: { rowHeader: true, cellClassName: "min-w-44 max-w-64" } }),
    ...compared.map((offer) => {
      const highlight = offer.id === recommendedId ? "leading-offer" : undefined
      return helper.display({
        id: String(offer.id),
        header: offer.company_name + (offer.selected ? " · Approved" : " · Offer " + offer.id),
        meta: { headerClassName: highlight, cellClassName: "min-w-44 max-w-64 " + (highlight ?? "") },
        cell: ({ row }) => row.original.values[offer.id],
      })
    }),
  ]), [compared, recommendedId])
  const action = useProjectAction(refresh)
  const latest = data.revisions.filter((entry) => entry.item_id === item?.id && entry.approved_at)
    .reduce((number, entry) => Math.max(number, entry.number), 0)
  const eligible = compared.filter((offer) => offer.comparison.status === "eligible" &&
    !(selection && offer.selected && selection.return_to !== "procurement"))
  const policy = data.vendor_preferences

  if (!item) return <p className="text-sm text-muted-foreground">Add an item to start comparing vendors.</p>

  return (
    <section className="space-y-4">
      {itemId === undefined && <div className="flex flex-wrap items-start justify-between gap-3">
        <Field label="Procurement item">
          <select className={selectClass} value={item.id} onChange={(event) => {
            setSelectedItemId(Number(event.target.value))
            setRevisionId(undefined)
          }}>{items.map((entry) => <option key={entry.id} value={entry.id}>{entry.name}</option>)}</select>
        </Field>
      </div>}
      {activeDecision?.error && <div className="flex items-center gap-3">
        <ErrorNotice error={activeDecision.error} />
        <Button type="button" variant="outline" onClick={() => void refresh()}>Retry</Button>
      </div>}
      {!activeDecision && <p role="status" className="text-sm text-muted-foreground">Loading decision package…</p>}
      {decision && <ProjectDecision decision={decision.decision} offers={decision.offers}
        projectId={data.project.id} refresh={refresh} />}
      <ErrorNotice error={contracts.error} />
      {selection && <ContractLink contract={selection} />}
      {selection && current?.id === "procurement" && eligible.length > 0 &&
        <p className="text-sm text-muted-foreground">Approving another offer cancels this contract and creates a new request for Legal.</p>}
      {decision && !revision && <p className="text-sm text-muted-foreground">
        Record an offer from an issued RFQ to compare quotes here.
      </p>}
      {revision && <>
        <h2 className="text-base font-semibold">Quote comparison</h2>
        <div className="grid gap-3 sm:max-w-xl sm:grid-cols-2">
          <Field label="Issued revision">
            <select className={selectClass} value={revision[0]} onChange={(event) => setRevisionId(Number(event.target.value))}>
              {revisions.map(([id, number]) => <option key={id} value={id}>Revision {number}</option>)}
            </select>
          </Field>
        </div>
        {latest > revision[1] && <p className="text-sm text-muted-foreground">
          These quotes cover revision {revision[1]}. The latest approved spec is revision {latest}.
        </p>}
        <details className="text-sm">
          <summary className="cursor-pointer font-medium">{compared.some((offer) => offer.comparison.ranking_active)
            ? "Baseline company preference weights" : "Company preference weights"}</summary>
          <p className="mt-2 text-muted-foreground">{policy.decision_count < policy.minimum_decisions
            ? `Baseline weights · ${policy.decision_count} of ${policy.minimum_decisions} qualifying decisions`
            : `Weights informed by ${policy.decision_count} qualifying decisions`}</p>
          <dl className="mt-1 grid gap-x-6 sm:grid-cols-2 xl:grid-cols-3">
            {criteria.map((key) => <div key={key} className="flex justify-between gap-2">
              <dt>{preferenceLabels[key]}</dt><dd>{(100 * policy.weights[key]).toFixed(1)}%</dd>
            </div>)}
          </dl>
        </details>
        <DataTable label="Quote comparison" rows={comparisonRows(compared, data)} columns={columns} rowId={(row) => row.id} />
      </>}
      {decision && <DecisionEvidence decision={decision.decision} projectId={data.project.id} />}
      {current?.id === "procurement" && revision && eligible.length > 0 && <form key={item.id + "-" + revision[0]} className={panelClass} onSubmit={(event) => {
        event.preventDefault()
        const form = event.currentTarget
        const fields = new FormData(form)
        void action.run(async () => {
          await saveJson(base + "/offers/" + Number(fields.get("offer_id")) + "/select", {
            rationale: fields.get("rationale"), deciding_criterion: fields.get("deciding_criterion") || null,
          })
          form.reset()
        })
      }}>
        <h3 className="font-semibold">Approve a vendor with a written rationale</h3>
        <Field label="Offer">
          <select name="offer_id" className={selectClass} required>
            <option value="">Choose an offer</option>
            {eligible.map((offer) => <option key={offer.id} value={offer.id}>{offer.company_name} · Offer {offer.id}</option>)}
          </select>
        </Field>
        <Field label="Deciding criterion (optional)">
          <select name="deciding_criterion" className={selectClass}>
            <option value="">Choose a criterion</option>
            {criteria.map((key) => <option key={key} value={key}>{preferenceLabels[key]}</option>)}
          </select>
        </Field>
        <Field label="Selection rationale"><Textarea name="rationale" rows={3} maxLength={4000} required /></Field>
        <ErrorNotice error={action.error} />
        <Button type="submit" disabled={action.busy}>Approve vendor</Button>
      </form>}
    </section>
  )
}
