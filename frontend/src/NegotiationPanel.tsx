import { useState, type FormEvent } from "react"
import { ErrorNotice, Field, panelClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { currentPersonaId } from "@/persona"
import {
  projectRoot, saveJson, timeLabel, type Negotiation, type NegotiationTerms, type NegotiationTurn,
} from "@/projectApi"

const statusLabels: Record<Negotiation["status"], string> = {
  awaiting_vendor: "Waiting for the vendor",
  awaiting_officer: "Needs your review",
  agreed: "Agreed, ready to approve",
  walked_away: "Walked away",
  disqualified: "Disqualified on spec",
  vendor_declined: "Vendor declined",
}
const actionLabels: Record<NegotiationTurn["action"], string> = {
  ask: "Asked for details", counter: "Countered", accept: "Accepted", escalate: "Escalated",
  walk_away: "Walked away", close: "Closed",
}
const scenarioLabels: Record<string, string> = {
  cooperative: "Cooperative", firm_on_price: "Firm on price", slow_delivery: "Slow delivery",
  spec_gap: "Spec gap", decline: "Declines",
}

function money(value: string | null, currency: string | null) {
  return value === null ? null
    : (currency ?? "") + " " + Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

function termsLabel(terms: NegotiationTerms | null) {
  if (!terms) return "—"
  return [
    money(terms.unit_price, terms.currency) ?? "price unknown",
    terms.lead_time_days === null ? "lead time unknown" : terms.lead_time_days + " days",
    terms.warranty_months === null ? "warranty unknown" : terms.warranty_months + " months warranty",
  ].join(" · ")
}

function LimitsForm({ negotiation, url, refresh }: { negotiation: Negotiation; url: string; refresh: () => Promise<void> }) {
  const action = useProjectAction(refresh)
  const limits = negotiation.limits

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const number = (key: string) => String(form.get(key) ?? "").trim() || null
    void action.run(async () => {
      await saveJson(url + "/limits", {
        currency: limits.currency, target_unit_price: number("target"), walk_away_unit_price: number("walk_away"),
        need_by: number("need_by"), min_warranty_months: number("warranty") === null ? null : Number(form.get("warranty")),
        max_rounds: Number(form.get("rounds")),
      }, "PUT")
    })
  }

  return (
    <form className="grid gap-3 sm:grid-cols-5" onSubmit={save}>
      <Field label={"Target (" + limits.currency + ")"}>
        <Input name="target" type="number" min="0" step="0.01" defaultValue={limits.target_unit_price ?? ""} />
      </Field>
      <Field label={"Walk-away (" + limits.currency + ")"}>
        <Input name="walk_away" type="number" min="0" step="0.01" defaultValue={limits.walk_away_unit_price ?? ""} />
      </Field>
      <Field label="Need by"><Input name="need_by" type="date" defaultValue={limits.need_by ?? ""} /></Field>
      <Field label="Min. warranty (months)">
        <Input name="warranty" type="number" min="0" max="1200" defaultValue={limits.min_warranty_months ?? ""} />
      </Field>
      <Field label="Max. rounds">
        <Input name="rounds" type="number" min="1" max="12" required defaultValue={limits.max_rounds} />
      </Field>
      <div className="flex items-center gap-3 sm:col-span-5">
        <Button size="sm" type="submit" disabled={action.busy}>Save limits</Button>
        <ErrorNotice error={action.error} />
      </div>
    </form>
  )
}

function Turn({ turn }: { turn: NegotiationTurn }) {
  const failed = turn.guardrail_results.filter((result) => !result.passed)
  return (
    <li className="space-y-2 border-t pt-3 text-sm first:border-t-0 first:pt-0">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="font-medium">{actionLabels[turn.action]}</span>
        {turn.proposed_terms && <span>{termsLabel(turn.proposed_terms)}</span>}
        {turn.auto_sent && <span className="rounded-md bg-secondary px-1.5 py-0.5 text-xs font-medium">Sent by the agent</span>}
        {!turn.auto_sent && turn.sent_at && <span className="rounded-md bg-secondary px-1.5 py-0.5 text-xs font-medium">Sent by procurement</span>}
        {turn.draft_status === "ready" && <a className="text-xs font-medium text-primary underline" href={"#draft-" + turn.draft_id}>Review draft</a>}
        <span className="text-xs text-muted-foreground">{timeLabel(turn.created_at)}</span>
      </div>
      <p className="text-muted-foreground">{turn.rationale}</p>
      {turn.inbound_message_id && <a className="text-xs font-medium text-primary underline" href={"#message-" + turn.inbound_message_id}>
        Vendor reply this answers</a>}
      {turn.guardrail_results.length > 0 && <details>
        <summary className="cursor-pointer text-xs font-medium">
          {failed.length ? `${failed.length} guardrail check${failed.length > 1 ? "s" : ""} failed` : "All guardrail checks passed"}
        </summary>
        <table className="mt-2 w-full text-left text-xs">
          <thead><tr><th scope="col" className="pr-3 font-medium">Check</th><th scope="col" className="pr-3 font-medium">Result</th>
            <th scope="col" className="font-medium">Detail</th></tr></thead>
          <tbody>
            {turn.guardrail_results.map((result) => <tr key={result.check}>
              <th scope="row" className="pr-3 font-normal">{result.check}</th>
              <td className={"pr-3 " + (result.passed ? "" : "font-medium text-destructive")}>{result.passed ? "Passed" : "Failed"}</td>
              <td className="wrap-anywhere">{result.detail}</td>
            </tr>)}
          </tbody>
        </table>
      </details>}
      {turn.draft_body && <details>
        <summary className="cursor-pointer text-xs font-medium">Email</summary>
        <p className="mt-2 whitespace-pre-wrap wrap-anywhere">{turn.draft_body}</p>
      </details>}
    </li>
  )
}

/** The negotiation agent's state for one RFQ: where it stands, what it may not cross, and each move it made. */
export default function NegotiationPanel({ projectId, negotiations, refresh }: {
  projectId: number; negotiations: Negotiation[]; refresh: () => Promise<void>
}) {
  const action = useProjectAction(refresh)
  const [editing, setEditing] = useState<number | null>(null)
  const procurement = currentPersonaId() === "procurement"
  if (!negotiations.length) return null

  return <>
    {negotiations.map((negotiation) => {
      const url = projectRoot(projectId) + "/negotiations/" + negotiation.id
      const open = !["agreed", "walked_away", "disqualified", "vendor_declined"].includes(negotiation.status)
      const limits = negotiation.limits
      return (
        <section key={negotiation.id} aria-label={"Negotiation for " + negotiation.item_name} className={panelClass}>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h3 className="font-semibold">Negotiation · {negotiation.item_name}</h3>
              <p className="text-sm">
                <span className="font-medium">{statusLabels[negotiation.status]}</span>
                {negotiation.paused && " · Paused"} · Round {negotiation.round} of {limits.max_rounds}
                {negotiation.simulated_scenario && " · Simulated vendor: " + (scenarioLabels[negotiation.simulated_scenario] ?? negotiation.simulated_scenario)}
              </p>
            </div>
            {procurement && open && <div className="flex gap-2">
              <Button size="sm" variant="outline" disabled={action.busy} onClick={() => void action.run(async () => {
                await saveJson(url + (negotiation.paused ? "/resume" : "/pause"), {})
              })}>{negotiation.paused ? "Resume" : "Pause"}</Button>
              <Button size="sm" variant="outline" aria-expanded={editing === negotiation.id}
                onClick={() => setEditing(editing === negotiation.id ? null : negotiation.id)}>Edit limits</Button>
            </div>}
          </div>
          <ErrorNotice error={action.error} />
          {negotiation.escalation_reason && negotiation.status === "awaiting_officer" &&
            <p role="status" className="text-sm"><span className="font-medium">Why it stopped:</span> {negotiation.escalation_reason}</p>}
          <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
            <div><dt className="text-muted-foreground">Vendor's current terms</dt>
              <dd>{termsLabel(negotiation.vendor_terms)}{negotiation.vendor_terms.final ? " (final offer)" : ""}</dd></div>
            {negotiation.agreed_terms && <div><dt className="text-muted-foreground">Agreed terms</dt>
              <dd>{termsLabel(negotiation.agreed_terms)} · subject to contract and approval</dd></div>}
            {procurement && <div><dt className="text-muted-foreground">Limits (procurement only)</dt>
              <dd>Target {money(limits.target_unit_price, limits.currency) ?? "not set"} ·
                Walk-away {money(limits.walk_away_unit_price, limits.currency) ?? "not set"} ·
                Need by {limits.need_by ?? "not set"} · Min. warranty {limits.min_warranty_months ?? "not set"}
                {limits.min_warranty_months !== null && " months"}</dd></div>}
          </dl>
          {procurement && editing === negotiation.id && <LimitsForm negotiation={negotiation} url={url} refresh={async () => {
            setEditing(null)
            await refresh()
          }} />}
          {negotiation.turns.length > 0 && <ol aria-label="Agent turns" className="space-y-3">
            {negotiation.turns.map((turn) => <Turn key={turn.id} turn={turn} />)}
          </ol>}
        </section>
      )
    })}
  </>
}
