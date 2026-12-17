import { ErrorNotice, linkClass, panelClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import {
  documentUrl, preferenceLabels, projectRoot, rfqPath, saveJson, timeLabel,
  type DecisionCandidate, type DecisionPackage, type EvidenceFact, type Offer,
} from "@/projectApi"

export const eligibilityLabels: Record<Offer["comparison"]["status"], string> = {
  eligible: "Eligible to finalize",
  awaiting_evidence: "Awaiting mandatory evidence",
  unmet: "Mandatory deviation",
  superseded: "Earlier offer",
  stale: "Older spec revision",
  reply_review: "Review newer reply",
}

const topics: Record<EvidenceFact["topic"], string> = {
  specification: "Specification",
  requirement: "Requirement",
  price: "Price",
  delivery: "Delivery",
  warranty: "Warranty",
  validity: "Quote validity",
  commercial: "Commercial terms",
  clarification: "Clarification",
  other: "Reply evidence",
}

const statuses: Record<EvidenceFact["status"], string> = {
  confirmed: "Confirmed",
  changed: "Changed",
  exception: "Exception",
  conditional: "Conditional",
  question: "Question",
  withdrawn: "Withdrawn",
  reported: "Reported",
}

function EvidenceCitation({ fact, href, at }: { fact: EvidenceFact; href: string; at?: string }) {
  return (
    <li className="min-w-0 space-y-0.5 py-1.5">
      <p><span className="font-medium">{topics[fact.topic]} · {statuses[fact.status]}</span> · {fact.information}</p>
      <p className="text-xs text-muted-foreground wrap-anywhere">“{fact.excerpt}”</p>
      <a className={linkClass + " text-xs"} href={href}>
        {fact.attachment ? [fact.attachment, fact.page && "page " + fact.page].filter(Boolean).join(" · ") : "Vendor reply"}
        {at && " · " + timeLabel(at)}
      </a>
    </li>
  )
}

function CandidateEvidence({ candidate, projectId, itemId }: {
  candidate: DecisionCandidate; projectId: number; itemId: number
}) {
  const path = (source: { rfq_id: number; message_id?: number | null }) =>
    rfqPath(projectId, source.rfq_id, itemId) + (source.message_id ? "#message-" + source.message_id : "")
  const state = candidate.comparison ? eligibilityLabels[candidate.comparison.status]
    : candidate.awaiting_reply ? "Awaiting reply" : candidate.open ? "No current reviewed quote" : "RFQ closed"
  const visibleFacts = candidate.current.slice(0, 4)
  const hiddenFacts = candidate.current.slice(4)
  const latest = candidate.last_reply
  const review = candidate.review_flags[0]
  const source = candidate.quote_source
  const missing = Object.values(candidate.comparison?.mandatory ?? {}).filter((status) => status === "awaiting_evidence").length
  const rankedTerms = candidate.comparison?.criteria.flatMap((criterion) => {
    const term = candidate.comparison?.facts[criterion]
    return term ? [term.summary] : []
  }) ?? []

  return (
    <article className="min-w-0 space-y-2.5 rounded-lg border bg-card p-4 text-sm wrap-anywhere">
      <header className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h3 className="font-semibold">{candidate.company_name}</h3>
        <p className="text-xs font-medium text-muted-foreground">
          {state}{candidate.comparison?.score != null && " · " + candidate.comparison.score.toFixed(1) + " / 100"}
        </p>
      </header>
      {rankedTerms.length > 0 && <p>{rankedTerms.join(" · ")}</p>}
      {missing > 0 && <p className="text-muted-foreground">
        Evidence needed for {missing} mandatory {missing === 1 ? "requirement" : "requirements"}.
      </p>}
      {review && <p>
        {review.reason} <a className={linkClass} href={path(review)}>Review reply {timeLabel(review.at)}</a>
        {candidate.review_flags.length > 1 && <> · {candidate.review_flags.length} replies to review</>}
      </p>}
      {visibleFacts.length ? <ul className="divide-y">
        {visibleFacts.map((fact, index) =>
          <EvidenceCitation key={index} fact={fact} href={path(fact)} at={fact.at} />)}
      </ul> : candidate.open && <p className="text-muted-foreground">No item-specific evidence for this revision yet.</p>}
      {hiddenFacts.length > 0 && <details>
        <summary className="cursor-pointer font-medium">More current evidence ({hiddenFacts.length})</summary>
        <ul className="divide-y">
          {hiddenFacts.map((fact, index) => <EvidenceCitation key={index} fact={fact} href={path(fact)} at={fact.at} />)}
        </ul>
      </details>}
      {latest && !review && (latest.manual_review || latest.analysis_status !== "succeeded") && <p>
        <a className={linkClass} href={path(latest)}>Latest reply</a> · {latest.manual_review ? "Awaiting manual review"
          : latest.analysis_status === "failed"
          ? "Analysis failed" : latest.analysis_status ? "Analysis pending" : "Awaiting manual review"}
      </p>}
      {latest && latest.unread_attachments.length > 0 && <p className="text-muted-foreground">
        Attachments to review · {latest.unread_attachments.join(", ")}
      </p>}
      {candidate.questions.length > 0 && <div>
        <p className="font-medium">Questions from the latest reply</p>
        <ul className="list-disc space-y-0.5 pl-5 text-muted-foreground">
          {candidate.questions.map((question, index) => <li key={index}>{question}</li>)}
        </ul>
      </div>}
      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
        <a className={linkClass} href={path(candidate)}>Open vendor thread</a>
        {source?.message_id && <a className={linkClass} href={path(source)}>Quote reply</a>}
        {source?.document_version_id && <a className={linkClass} target="_blank" rel="noreferrer"
          href={documentUrl(projectId, source.document_version_id, source.document_page)}>Quote PDF</a>}
      </div>
      {candidate.history.length > 0 && <details className="border-t pt-2.5">
        <summary className="cursor-pointer font-medium">Correspondence timeline ({candidate.history.length})</summary>
        <ol className="mt-2 space-y-2 border-l pl-3">
          {candidate.history.map((event) => (
            <li className="py-1" key={event.kind + "-" + (event.message_id ?? event.issue_id)}>
              <p className="text-xs text-muted-foreground">
                {timeLabel(event.at)}{event.revision_number != null && " · Rev " + event.revision_number}
              </p>
              <a className={linkClass} href={path(event)}>
                {event.kind === "issued" ? "Specification issued" : event.kind === "inbound" ? "Vendor reply" : "Message sent"}
              </a>
              {event.subject && <span> · {event.subject}</span>}
              {event.facts.length > 0 && <ul>
                {event.facts.map((fact, index) => <EvidenceCitation key={index} fact={fact} href={path(event)} />)}
              </ul>}
              {event.attachment_count > 0 && <p className="text-xs text-muted-foreground">
                {event.attachment_count} {event.attachment_count === 1 ? "attachment" : "attachments"}
              </p>}
            </li>
          ))}
        </ol>
      </details>}
    </article>
  )
}

export default function ProjectDecision({ decision, offers, projectId, refresh }: {
  decision: DecisionPackage; offers: Offer[]; projectId: number; refresh: () => Promise<void>
}) {
  const action = useProjectAction()
  const recommended = decision.recommendation
  const chosen = offers.find((offer) => offer.selected)
  return (
    <section className={panelClass} aria-labelledby="decision-heading">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <h2 id="decision-heading" className="text-lg font-semibold">Decision package</h2>
          <p className="text-sm text-muted-foreground">
            {decision.revision_number == null ? "Approve a specification to start evaluating offers."
              : "Approved specification · Revision " + decision.revision_number}
          </p>
        </div>
        {chosen && <p className="text-sm font-medium">Finalized · {chosen.company_name} · Rev {chosen.revision_number}</p>}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3 border-y py-3">
        <div className="space-y-1 text-sm">
          <p className="font-medium">{decision.reason}</p>
          {recommended && recommended.criteria.length > 0 && <p className="text-muted-foreground">
            Compared on {recommended.criteria.map((criterion) => preferenceLabels[criterion].toLowerCase()).join(", ")}.
          </p>}
          {decision.unresolved.length > 0 && <p className="text-muted-foreground">
            Still under review · {decision.unresolved.join(", ")}
          </p>}
        </div>
        {recommended && recommended.offer_id !== chosen?.id && <Button disabled={action.busy} onClick={() => {
          void action.run(async () => {
            try {
              await saveJson(projectRoot(projectId) + "/offers/" + recommended.offer_id + "/select", {
                decision_token: decision.token,
              })
            } finally {
              await refresh()
            }
          })
        }}>Finalize {recommended.company_name}</Button>}
      </div>
      <ErrorNotice error={action.error} />
      {decision.candidates.length > 0 && <div className="grid items-start gap-3 lg:grid-cols-2">
        {decision.candidates.map((candidate) =>
          <CandidateEvidence key={candidate.rfq_id} candidate={candidate} projectId={projectId} itemId={decision.item_id} />)}
      </div>}
    </section>
  )
}
