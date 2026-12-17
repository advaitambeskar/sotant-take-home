import { useEffect, useState } from "react"
import { Button } from "@/components/ui/button"
import { ErrorNotice, linkClass, panelClass } from "@/components/ProjectControls"
import DataTable, { dataColumns } from "@/components/DataTable"
import { money, type Budget } from "@/ProjectContracts"
import {
  documentUrl, projectRoot, requestJson, rfqPath, timeLabel,
  type DecisionCandidate, type Negotiation, type Message,
} from "@/projectApi"

type RankedSupplier = {
  company_name: string
  rank: number | null
  status: string
  score: number | string | null
  score_breakdown: Record<string, number | string | null>
  disqualify_reasons: { reason?: string; excerpt?: string; text?: string }[]
}
type ReviewPackage = {
  contract: { terms: { vendor: string; offer_id: number; rfq_id: number; sources: Record<string, Citation> } }
  comparison: { reason: string; candidates: DecisionCandidate[] } | null
  ranking: RankedSupplier[]
  budget: Budget
  threads: { rfq: { id: number; company_name: string; subject: string }; messages: Message[]; negotiations: Negotiation[] }[]
  evidence_pdfs: { id: number; filename: string }[]
  attachments: { id: number; source_message_id: number; source_attachment_id: string }[]
}

type Citation = { message_id?: number; excerpt?: string; attachment_id?: string; document_version_id?: number; page?: number }
const rankColumns = dataColumns<RankedSupplier>()
const columns = rankColumns.columns([
  rankColumns.accessor("company_name", { header: "Vendor" }),
  rankColumns.accessor("rank", { header: "Rank", cell: ({ row }) => row.original.rank ?? "—" }),
  rankColumns.accessor("status", { header: "Shortlist status", cell: ({ row }) => row.original.status.replaceAll("_", " ") }),
  rankColumns.accessor("score", { header: "Score", cell: ({ row }) => row.original.score ?? "—" }),
  rankColumns.display({ id: "evidence", header: "Scoring and evidence", cell: ({ row }) =>
    <div className="space-y-1">
      {Object.entries(row.original.score_breakdown).map(([key, value]) => <p key={key}>{key} · {String(value ?? "Unknown")}</p>)}
      {row.original.disqualify_reasons.map((reason, index) => <p key={index}>
        {reason.reason ?? reason.text}{reason.excerpt && <> “{reason.excerpt}”</>}
      </p>)}
    </div>,
  }),
])

export default function ContractReviewPackage({ projectId, itemId, contractId, stamp }: {
  projectId: number; itemId: number; contractId: number; stamp: string
}) {
  const [data, setData] = useState<ReviewPackage>()
  const [error, setError] = useState("")
  const base = projectRoot(projectId)
  useEffect(() => {
    const controller = new AbortController()
    requestJson<ReviewPackage>(base + "/contracts/" + contractId + "/package", { signal: controller.signal })
      .then((value) => { if (!controller.signal.aborted) { setData(value); setError("") } })
      .catch((failure) => { if (!controller.signal.aborted) setError(String(failure.message ?? failure)) })
    return () => controller.abort()
  }, [base, contractId, stamp])
  const terms = data?.contract.terms
  const budget = data?.budget
  const threadLink = (id: number, message?: number) => rfqPath(projectId, id, itemId) + (message ? "#message-" + message : "")
  return <section className={panelClass + " mt-5"} aria-labelledby="review-package">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 id="review-package" className="text-lg font-semibold">Review package</h2>
      <Button variant="outline" asChild><a href={base + "/handoff?contract_id=" + contractId}>Download review package</a></Button>
    </div>
    <ErrorNotice error={error} />
    {!data && !error && <p role="status">Loading evidence…</p>}
    {data && terms && budget && <>
      <dl className="flex flex-wrap gap-4 text-sm">
        <div><dt>Budget</dt><dd className="font-medium">{budget.amount === null ? "Not set" : money({ ...budget, amount: budget.amount })}</dd></div>
        <div><dt>Committed</dt><dd className="font-medium">{money({ ...budget, amount: budget.committed })}</dd></div>
        <div><dt>Remaining</dt><dd className="font-medium">{budget.remaining === null ? "—" : money({ ...budget, amount: budget.remaining })}</dd></div>
      </dl>
      {budget.over_budget && <p className="text-sm text-destructive">Committed spend exceeds the project budget.</p>}
      {budget.unpriced_selections > 0 && <p className="text-sm text-muted-foreground">
        {budget.unpriced_selections} {budget.unpriced_selections === 1 ? "selection is" : "selections are"} excluded from committed
        spend because the total is unknown or uses another currency.
      </p>}
      <details className="space-y-3">
        <summary className="cursor-pointer font-medium">Decision and supplier ranking</summary>
        {data.comparison && <p className="text-sm">{data.comparison.reason}</p>}
        <ul className="list-disc space-y-1 pl-5 text-sm">
          {data.comparison?.candidates.map((entry) => <li key={entry.rfq_id}>
            <a className={linkClass} href={threadLink(entry.rfq_id)}>{entry.company_name}</a>
            {" · "}{entry.offer_id === terms.offer_id ? "Approved vendor" : entry.comparison
              ? entry.comparison.status.replaceAll("_", " ") + " · Not selected" : "No reviewed offer"}
            {entry.comparison?.score != null && " · Score " + entry.comparison.score.toFixed(1)}
            {entry.review_flags[0] && " · " + entry.review_flags[0].reason}
            {entry.comparison && <ul className="mt-1 space-y-1 pl-3 text-muted-foreground">
              {Object.entries(entry.comparison.facts).map(([key, fact]) => <li key={key}>{fact.summary}</li>)}
            </ul>}
          </li>)}
        </ul>
        {data.ranking.length > 0 && <DataTable label="Supplier ranking" rows={data.ranking} columns={columns}
          rowId={(row) => row.company_name + "-" + row.rank} />}
      </details>
      <details className="space-y-3">
        <summary className="cursor-pointer font-medium">Citations and evidence PDFs</summary>
        <ul className="space-y-2 text-sm">
          {Object.entries(terms.sources).map(([key, citation]) => {
            const pdf = citation.document_version_id ?? data.attachments.find((entry) =>
              entry.source_message_id === citation.message_id && entry.source_attachment_id === citation.attachment_id)?.id
            const href = pdf ? documentUrl(projectId, pdf, citation.page) : threadLink(terms.rfq_id, citation.message_id)
            return <li key={key}><a className={linkClass} href={href}>{key.replaceAll("_", " ")}</a> · “{citation.excerpt}”</li>
          })}
          {data.evidence_pdfs.map((pdf) => <li key={pdf.id}>
            <a className={linkClass} href={documentUrl(projectId, pdf.id)}>{pdf.filename}</a>
          </li>)}
        </ul>
      </details>
      {data.threads.map(({ rfq, messages, negotiations }) => <details key={rfq.id} className="glass-tile space-y-3 p-4">
        <summary className="cursor-pointer font-medium">{rfq.company_name} · {rfq.subject}</summary>
        <a className={linkClass + " text-sm"} href={threadLink(rfq.id)}>Open vendor correspondence</a>
        {negotiations.flatMap((negotiation) => negotiation.turns).map((turn) => <div key={turn.id} className="space-y-1 text-sm">
          <p className="font-medium">{turn.action.replaceAll("_", " ")}{turn.auto_sent && " · Auto-sent"}</p>
          <p>{turn.rationale}</p>
          <ul className="list-disc space-y-1 pl-5">
            {turn.guardrail_results.map((check) => <li key={check.check}>
              {check.check} · {check.passed ? "Passed" : "Blocked"} · {check.detail}
            </li>)}
          </ul>
        </div>)}
        {messages.map((message) => <details key={message.id} className="border-t border-border pt-2 text-sm">
          <summary className="cursor-pointer">{timeLabel(message.sent_at)} · {message.sender} · {message.subject}</summary>
          <p className="mt-2 whitespace-pre-wrap wrap-anywhere">{message.body}</p>
          <a className={linkClass} href={threadLink(rfq.id, message.id)}>Message and attachments</a>
        </details>)}
      </details>)}
    </>}
  </section>
}
