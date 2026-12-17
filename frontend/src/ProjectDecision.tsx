import { ErrorNotice, linkClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { currentPersonaId } from "@/persona"
import {
  documentUrl, preferenceLabels, projectRoot, rfqPath, saveJson, timeLabel,
  type DecisionCandidate, type DecisionPackage, type EvidenceFact, type Offer,
} from "@/projectApi"

type Eligibility = Offer["comparison"]["status"]

const eligibilityLabels: Record<Eligibility, string> = {
  eligible: "Eligible for approval",
  awaiting_evidence: "Awaiting mandatory evidence",
  unmet: "Mandatory deviation",
  superseded: "Earlier offer",
  stale: "Older spec revision",
  reply_review: "Review newer reply",
}

const eligibilityTones: Record<Eligibility, string> = {
  eligible: "success",
  awaiting_evidence: "warning",
  unmet: "destructive",
  superseded: "neutral",
  stale: "neutral",
  reply_review: "info",
}

export function EligibilityBadge({ status }: { status: Eligibility }) {
  return <span className="status-badge" data-tone={eligibilityTones[status]}>{eligibilityLabels[status]}</span>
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

const evidenceFills = ["bg-glass-control", "bg-glass-subtle", "bg-glass-faint"] as const

function EvidenceCitation({ fact, href, at, age = 0 }: { fact: EvidenceFact; href: string; at: string; age?: number }) {
  return (
    <li className={"glass-tile min-w-0 space-y-1 px-3 py-2.5 " + evidenceFills[Math.min(age, 2)]}>
      <p className="text-xs text-muted-foreground">
        <time dateTime={at}>{timeLabel(at)}</time> · {topics[fact.topic]} · {statuses[fact.status]}
      </p>
      <p className="text-sm font-medium">{fact.information}</p>
      {fact.excerpt && <p className="text-[13px] text-muted-foreground italic wrap-anywhere">“{fact.excerpt}”</p>}
      <a className={linkClass + " text-xs"} href={href}>
        {fact.attachment ? [fact.attachment, fact.page && "page " + fact.page].filter(Boolean).join(" · ") : "Vendor reply"}
      </a>
    </li>
  )
}

function CandidateEvidence({ candidate, projectId, itemId }: {
  candidate: DecisionCandidate; projectId: number; itemId: number
}) {
  const path = (source: { rfq_id: number; message_id?: number | null }) =>
    rfqPath(projectId, source.rfq_id, itemId) + (source.message_id ? "#message-" + source.message_id : "")
  const inactiveState = candidate.awaiting_reply ? "Awaiting reply" : candidate.open ? "No current reviewed quote" : "RFQ closed"
  const visibleFacts = candidate.current.slice(0, 4)
  const hiddenFacts = candidate.current.slice(4)
  const latest = candidate.last_reply
  const review = candidate.review_flags[0]
  const source = candidate.quote_source
  const score = candidate.comparison?.score
  const missing = Object.values(candidate.comparison?.mandatory ?? {}).filter((status) => status === "awaiting_evidence").length
  const terms = candidate.agreed_terms
  const rankedTerms = candidate.comparison?.criteria.flatMap((criterion) => {
    const term = candidate.comparison?.facts[criterion]
    return term ? [term.summary] : []
  }) ?? []

  return (
    <article className="glass-tile min-w-0 space-y-2.5 p-4 text-sm wrap-anywhere sm:p-5">
      <header className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <h3 className="text-base font-semibold">{candidate.company_name}</h3>
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          {candidate.comparison ? <EligibilityBadge status={candidate.comparison.status} />
            : <span className="status-badge" data-tone="neutral">{inactiveState}</span>}
          {score != null && <span className="text-right text-xs font-medium text-muted-foreground tabular-nums">
            {score.toFixed(1)} / 100
          </span>}
        </div>
      </header>
      {terms && <div className="space-y-1">
        <p className="font-medium">Agreed · {terms.currency} {terms.unit_price} per unit</p>
        <p>{terms.lead_time_days} days from order · {terms.warranty_months} months warranty · Valid for {terms.validity_days} days</p>
        <details>
          <summary className="cursor-pointer font-medium">Agreed term sources</summary>
          <ul className="mt-2 space-y-2">
            {Object.entries(candidate.term_sources ?? {}).map(([key, citation]) => <li key={key}>
              <a href={path({ rfq_id: source?.rfq_id ?? candidate.rfq_id, message_id: citation.message_id })} className={linkClass}>
                {key.replaceAll("_", " ")}{citation.attachment && " · " + citation.attachment}
                {citation.page && " · p. " + citation.page}
              </a> “{citation.excerpt}”
            </li>)}
          </ul>
        </details>
      </div>}
      {!terms && rankedTerms.length > 0 && <p>{rankedTerms.join(" · ")}</p>}
      {missing > 0 && <p className="text-muted-foreground">
        Evidence needed for {missing} mandatory {missing === 1 ? "requirement" : "requirements"}.
      </p>}
      {review && <p>
        {review.reason} <a className={linkClass} href={path(review)}>Review reply {timeLabel(review.at)}</a>
        {candidate.review_flags.length > 1 && <> · {candidate.review_flags.length} replies to review</>}
      </p>}
      {visibleFacts.length ? <ul className="space-y-2">
        {visibleFacts.map((fact, index) =>
          <EvidenceCitation key={index} fact={fact} href={path(fact)} at={fact.at} />)}
      </ul> : candidate.open && <p className="text-muted-foreground">No item-specific evidence for this revision yet.</p>}
      {hiddenFacts.length > 0 && <details>
        <summary className="cursor-pointer font-medium">More current evidence ({hiddenFacts.length})</summary>
        <ul className="mt-2 space-y-2">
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
      {candidate.history.length > 0 && <details className="border-t border-border pt-2.5">
        <summary className="cursor-pointer font-medium">Correspondence timeline ({candidate.history.length})</summary>
        <ol className="mt-2 space-y-3 border-l border-border pl-3">
          {candidate.history.map((event, age) => (
            <li className="py-1" key={event.kind + "-" + (event.message_id ?? event.issue_id)}>
              <p className="text-xs text-muted-foreground">
                {timeLabel(event.at)}{event.revision_number != null && " · Rev " + event.revision_number}
              </p>
              <a className={linkClass} href={path(event)}>
                {event.kind === "issued" ? "Specification issued" : event.kind === "inbound" ? "Vendor reply" : "Message sent"}
              </a>
              {event.subject && <span> · {event.subject}</span>}
              {event.facts.length > 0 && <ul className="mt-2 space-y-2">
                {event.facts.map((fact, index) => (
                  <EvidenceCitation key={index} fact={fact} href={path(event)} at={event.at} age={age} />
                ))}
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

export function DecisionEvidence({ decision, projectId }: { decision: DecisionPackage; projectId: number }) {
  if (decision.candidates.length === 0) return null
  return (
    <div className="grid items-start gap-3 lg:grid-cols-2">
      {decision.candidates.map((candidate) =>
        <CandidateEvidence key={candidate.rfq_id} candidate={candidate} projectId={projectId} itemId={decision.item_id} />)}
    </div>
  )
}

export default function ProjectDecision({ decision, offers, projectId, refresh }: {
  decision: DecisionPackage; offers: Offer[]; projectId: number; refresh: () => Promise<void>
}) {
  const action = useProjectAction()
  const recommended = decision.recommendation
  const chosen = offers.find((offer) => offer.selected)
  // Always show the approval action; explain why it's unavailable instead of hiding it.
  const blocked = currentPersonaId() !== "procurement" ? "Only the procurement officer can approve vendors."
    : !recommended ? "No eligible quote to approve yet."
      : recommended.offer_id === chosen?.id ? "This vendor is already approved."
        : undefined
  return (
    <section className="surface recommendation space-y-3 p-5 sm:p-6" aria-labelledby="decision-heading">
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-4">
        <div className="min-w-0 flex-1 basis-72 space-y-1.5">
          {recommended && <p className="text-xs font-semibold tracking-[0.04em] text-accent-foreground uppercase">
            Decision package · recommended
          </p>}
          <h2 id="decision-heading" className="font-display text-2xl leading-tight font-semibold wrap-anywhere">
            {recommended?.company_name ?? "Decision package"}
          </h2>
          <p className="font-medium">{decision.reason}</p>
          {recommended && recommended.criteria.length > 0 && <p className="text-muted-foreground">
            Compared on {recommended.criteria.map((criterion) => preferenceLabels[criterion].toLowerCase()).join(", ")}.
          </p>}
          {decision.unresolved.length > 0 && <p className="text-muted-foreground">
            Still under review · {decision.unresolved.join(", ")}
          </p>}
        </div>
        <div className="flex max-w-full flex-col items-start gap-1.5 sm:items-end">
          <Button size="lg" className="h-auto min-h-[46px] max-w-full py-2 whitespace-normal wrap-anywhere"
            aria-describedby={blocked ? "approve-vendor-reason" : undefined}
            disabled={action.busy || Boolean(blocked)} onClick={() => {
              if (!recommended) return
              void action.run(async () => {
                try {
                  await saveJson(projectRoot(projectId) + "/offers/" + recommended.offer_id + "/select", {
                    decision_token: decision.token,
                  })
                } finally {
                  await refresh()
                }
              })
            }}>Approve vendor</Button>
          {blocked && <p id="approve-vendor-reason" className="text-sm text-muted-foreground">{blocked}</p>}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2 text-muted-foreground">
        {decision.revision_number == null ? <p>Approve a specification to start evaluating offers.</p>
          : <p className="page-fact">Approved specification · Revision {decision.revision_number}</p>}
        {chosen && <p className="page-fact font-semibold text-foreground">
          Approved · {chosen.company_name} · Rev {chosen.revision_number}
        </p>}
      </div>
      <ErrorNotice error={action.error} />
    </section>
  )
}
