import { ErrorNotice, linkClass, panelClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { currentPersonaId } from "@/persona"
import {
  projectItemPath, projectRoot, saveJson, timeLabel, type Negotiation, type NegotiationTerms, type NegotiationTurn,
} from "@/projectApi"

const statusLabels: Record<Negotiation["status"], string> = {
  awaiting_vendor: "Waiting for vendor",
  awaiting_officer: "Needs you",
  agreed: "Agreed",
  walked_away: "Ended",
  disqualified: "Doesn't meet spec",
  vendor_declined: "Vendor declined",
}
const statusTones: Partial<Record<Negotiation["status"], string>> = {
  awaiting_officer: "warning", agreed: "success", walked_away: "destructive", disqualified: "destructive", vendor_declined: "destructive",
}
const actionLabels: Record<NegotiationTurn["action"], string> = {
  ask: "Asked for details", counter: "Countered", accept: "Accepted", escalate: "Paused for review",
  walk_away: "Walked away", close: "Closed",
}

function money(value: string | null, currency: string | null) {
  return value === null ? null
    : (currency ?? "") + " " + Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

function termsLabel(terms: NegotiationTerms | null) {
  if (!terms || terms.unit_price === null) return null
  return [
    money(terms.unit_price, terms.currency),
    terms.lead_time_days !== null && terms.lead_time_days + " days",
    terms.warranty_months !== null && terms.warranty_months + " mo warranty",
  ].filter(Boolean).join(" · ")
}

/** One plain sentence on what the officer should do, instead of the agent's internal reason. */
function nextStep(negotiation: Negotiation, itemHref: string) {
  if (negotiation.status !== "awaiting_officer") return null
  const reason = negotiation.escalation_reason ?? ""
  if (/can't meet a mandatory requirement/i.test(reason)) {
    const missed = [...reason.matchAll(/deviation from a mandatory requirement: ([^;]+)/gi)].map((match) => match[1].trim())
    return <>They can't meet {missed.length ? <>“{missed.join("”, “")}”</> : "a mandatory requirement"}.
      {" "}Approve them anyway, or end the negotiation.</>
  }
  if (/final offer misses/i.test(reason)) {
    const misses = [
      /above the walk-away/i.test(reason) && "over your max price",
      /misses the need-by/i.test(reason) && "later than your need-by date",
      /below the minimum/i.test(reason) && "under your minimum warranty",
      /limits are in/i.test(reason) && "in a different currency",
    ].filter(Boolean)
    return <>Their final offer is {misses.join(", ") || "outside your targets"}. Approve them anyway, or end the negotiation.</>
  }
  if (/target or walk-away price|no price limit/i.test(reason)) {
    return <>Set a budget for this item so the agent can negotiate. <a className={linkClass} href={itemHref}>Set budget</a></>
  }
  const draft = [...negotiation.turns].reverse().find((turn) => turn.draft_status === "ready")
  if (draft) return <>Review the agent's reply before it goes out. <a className={linkClass} href={"#draft-" + draft.draft_id}>Review draft</a></>
  return "Review the vendor's latest reply."
}

/** Where the negotiation stands with this vendor, in one glance. */
export default function NegotiationPanel({ projectId, negotiations, refresh }: {
  projectId: number; negotiations: Negotiation[]; refresh: () => Promise<void>
}) {
  const action = useProjectAction(refresh)
  const procurement = currentPersonaId() === "procurement"
  if (!negotiations.length) return null

  return <>
    {negotiations.map((negotiation) => {
      const url = projectRoot(projectId) + "/negotiations/" + negotiation.id
      const open = !["agreed", "walked_away", "disqualified", "vendor_declined"].includes(negotiation.status)
      const quote = termsLabel(negotiation.agreed_terms) ?? termsLabel(negotiation.vendor_terms)
      const step = nextStep(negotiation, projectItemPath(projectId, negotiation.item_id))
      const sent = negotiation.turns.filter((turn) => turn.sent_at)
      return (
        <section key={negotiation.id} aria-label={"Negotiation for " + negotiation.item_name} className={panelClass}>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="font-semibold">Negotiation</h3>
              <span className="status-badge" data-tone={statusTones[negotiation.status]}>
                {negotiation.paused ? "Paused" : statusLabels[negotiation.status]}
              </span>
            </div>
            {procurement && open && <Button size="sm" variant="ghost" disabled={action.busy} onClick={() => void action.run(async () => {
              await saveJson(url + (negotiation.paused ? "/resume" : "/pause"), {})
            })}>{negotiation.paused ? "Resume" : "Pause"}</Button>}
          </div>
          <div>
            <p className="text-xs text-muted-foreground">{negotiation.agreed_terms ? "Agreed quote" : "Latest quote"}</p>
            <p className="text-lg font-semibold tabular-nums">{quote ?? "Waiting for prices"}</p>
          </div>
          {step && <p role="status" className="text-sm">{step}</p>}
          {procurement && /final offer misses|can't meet a mandatory/i.test(negotiation.escalation_reason ?? "") && negotiation.status === "awaiting_officer" &&
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="outline" disabled={action.busy} onClick={() => void action.run(async () => {
                await saveJson(url + "/end", {})
              })}>End negotiation</Button>
            </div>}
          <ErrorNotice error={action.error} />
          {sent.length > 0 && <details className="text-sm">
            <summary className="cursor-pointer text-muted-foreground">History ({sent.length})</summary>
            <ol className="mt-2 space-y-1">
              {sent.map((turn) => <li key={turn.id} className="flex flex-wrap gap-x-2">
                <span>{actionLabels[turn.action]}</span>
                {turn.proposed_terms && <span className="text-muted-foreground">{termsLabel(turn.proposed_terms)}</span>}
                <span className="text-muted-foreground">· {timeLabel(turn.sent_at ?? turn.created_at)}</span>
              </li>)}
            </ol>
          </details>}
        </section>
      )
    })}
  </>
}
