import { useCallback, useEffect, useState } from "react"
import { FileText } from "lucide-react"
import { PageHeader, projectsLink } from "@/components/PageLayout"
import { ErrorNotice, Field, linkClass, panelClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"
import Markdown from "@/components/Markdown"
import ContractReviewPackage from "@/ContractReviewPackage"
import { currentPersonaId } from "@/persona"
import {
  contractStatus, documentUrl, projectItemPath, projectItemSectionPath, projectRoot, projectView,
  requestJson, rfqPath, saveJson, timeLabel,
} from "@/projectApi"

type Contract = {
  id: number
  project_id: number
  item_id: number
  status: string
  version: number
  requested_at: string
  selected_by: string
  rationale: string
  terms: { item: string; project: string; vendor: string; rfq_id: number; revision_id: number; revision_number: number }
  commercial: Record<string, string>
  draft_error: string | null
  document_version_id: number | null
  required_stages: Stage[]
  pending_stage: Stage | null
  return_to: "legal" | "procurement" | null
  can_reopen: boolean
  vendor_question_id: number | null
  signature_message_id: number | null
  signed_at: string | null
  signed_by_name: string | null
  signature_delivery: { status: string; error: string | null } | null
  reviews: Review[]
  body_markdown: string | null
  flags: string[]
  versions: { version: number; document_version_id: number; created_at: string; created_by: string }[]
}

type Stage = "finance" | "director"
type Review = {
  id: number
  stage: Stage
  version: number
  decision: "approved" | "returned"
  return_to: "legal" | "procurement" | null
  note: string
  decided_by: string
  decided_at: string
}
const stageLabels = { finance: "Finance", director: "Director" }

function Reviews({ contract, url, refresh }: { contract: Contract; url: string; refresh: () => Promise<void> }) {
  const action = useProjectAction(refresh)
  const [decision, setDecision] = useState<"approved" | "returned">("approved")
  const persona = currentPersonaId()
  const { pending_stage, version } = contract
  return <section className={panelClass}>
    <h2 className="text-base font-semibold">Internal review</h2>
    <p className="text-sm">{contract.required_stages.map((stage) => stageLabels[stage]).join(" → ")}</p>
    {pending_stage && <p className="text-sm font-medium">Waiting for {stageLabels[pending_stage]} · Version {version}</p>}
    {contract.reviews.map((review) => <div className="border-t border-border pt-2 text-sm" key={review.id}>
      <p className="font-medium">Version {review.version} · {stageLabels[review.stage]} {review.decision}
        {review.return_to && (review.return_to === "legal" ? " to Legal" : " to Procurement")}</p>
      <p>{review.note}</p>
      <p className="text-xs text-muted-foreground">{review.decided_by} · {timeLabel(review.decided_at)}</p>
    </div>)}
    {pending_stage === persona && <form className="space-y-3" onSubmit={(event) => {
      event.preventDefault()
      const form = new FormData(event.currentTarget)
      void action.run(async () => {
        await saveJson(url + "/reviews", { version, decision, note: form.get("note"), return_to: form.get("return_to") })
      })
    }}>
      <Field label="Decision"><select className="glass-control w-full rounded-md border p-2" value={decision}
        onChange={(event) => setDecision(event.target.value === "returned" ? "returned" : "approved")}>
        <option value="approved">Approve</option><option value="returned">Return for changes</option>
      </select></Field>
      {decision === "returned" && <Field label="Return to">
        <select name="return_to" className="glass-control w-full rounded-md border p-2" required>
          <option value="legal">Legal</option><option value="procurement">Procurement</option>
        </select>
      </Field>}
      <Field label="Review note"><Textarea name="note" required rows={3} maxLength={4000} /></Field>
      <Button type="submit" disabled={action.busy}>{decision === "approved" ? "Approve this version" : "Return contract"}</Button>
    </form>}
    <ErrorNotice error={action.error} />
  </section>
}

function DraftPanel({ contract, url, refresh }: { contract: Contract; url: string; refresh: () => Promise<void> }) {
  const { version, status, body_markdown, draft_error } = contract
  const [body, setBody] = useState(body_markdown ?? "")
  const [editingText, setEditingText] = useState(false)
  const action = useProjectAction(refresh)
  const legal = currentPersonaId() === "legal"
  const returned = status === "returned" && contract.return_to === "legal"
  const editable = legal && (status === "draft_ready" || returned)
  const delivery = contract.signature_delivery
  const sending = delivery?.status === "queued" || delivery?.status === "sending"
  const thread = rfqPath(contract.project_id, contract.terms.rfq_id, contract.item_id)
  const dirty = body.trim() !== body_markdown
  const waiting = status === "drafting" && !draft_error
  return <section className={panelClass + " min-w-0"}>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-lg font-semibold">Supply agreement{version > 0 && " · Version " + version}</h2>
      {contract.document_version_id && <Button asChild variant="outline" size="sm">
        <a href={documentUrl(contract.project_id, contract.document_version_id)} target="_blank" rel="noreferrer">
          <FileText aria-hidden="true" /> {status === "signed" ? "Open signed PDF" : "Open PDF"}
        </a>
      </Button>}
    </div>
    {status === "requested" && <p className="text-sm text-muted-foreground">
      Legal can now draft the agreement from the approved specification and commercial terms.
    </p>}
    {waiting && <p role="status" className="text-sm">Preparing the agreement, schedules and PDF…</p>}
    {status === "cancelled" && <p className="text-sm">Procurement replaced this request. This copy is for reference only.</p>}
    {status === "returned" && <p className="text-sm">Returned to {contract.return_to === "legal" ? "Legal" : "Procurement"}.</p>}
    {status === "returned" && contract.vendor_question_id && <a className={linkClass} href={thread + "#message-" + contract.vendor_question_id}>
      Read vendor question
    </a>}
    {status === "sent" && <p role="status" className="text-sm">Sent to the vendor. Waiting for their acceptance.</p>}
    {sending && <p role="status" className="text-sm">Emailing the contract to the vendor…</p>}
    {status === "signed" && <p className="text-sm">
      Signed by {contract.signed_by_name} {contract.signed_at && "· " + timeLabel(contract.signed_at)}
      {" · "}<a className={linkClass} href={thread + "#message-" + contract.signature_message_id}>Vendor acceptance</a>
    </p>}
    {contract.flags.length > 0 && <aside className="glass-tile space-y-2 p-4 text-sm">
      <h3 className="font-semibold">For Legal to check</h3>
      <ul className="list-disc space-y-1 pl-5">
        {contract.flags.map((note) => <li key={note}>{note}</li>)}
      </ul>
    </aside>}
    {body_markdown && editable && <div className="flex justify-end">
      <Button size="sm" variant="ghost" onClick={() => setEditingText(!editingText)}>{editingText ? "Preview" : "Edit text"}</Button>
    </div>}
    {body_markdown && (editable && editingText ? <Field label="Agreement text">
      <Textarea value={body} onChange={(event) => setBody(event.target.value)} disabled={action.busy}
        className="h-[52vh] min-h-72 field-sizing-fixed resize-y p-4 font-mono text-sm leading-relaxed" />
    </Field> : <Markdown className="rounded-xl border border-border bg-card p-5 sm:p-6">{editable ? body : body_markdown}</Markdown>)}
    <ErrorNotice error={action.error || draft_error || delivery?.error || ""} />
    {legal && (status === "requested" || (status === "drafting" && draft_error)) &&
      <Button disabled={action.busy} onClick={() => void action.run(async () => { await saveJson(url + "/draft", {}) })}>
        {draft_error ? "Retry drafting" : "Draft contract"}
      </Button>}
    {editable && <>
      <p className="text-sm text-muted-foreground">Keep the approved figures and schedules unchanged. Save edits as a new version before sending.</p>
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" disabled={(!dirty && !returned) || !body.trim() || action.busy}
          onClick={() => void action.run(async () => { await saveJson(url, { version, body_markdown: body }, "PUT") })}>
          Save new version
        </Button>
        {!returned && <Button disabled={dirty || action.busy}
          onClick={() => void action.run(async () => { await saveJson(url + "/review", { version }) })}>
          Send for internal review
        </Button>}
      </div>
    </>}
    {status === "approved" && !sending && (currentPersonaId() === "procurement" ? <div className="flex flex-wrap items-center gap-3">
      <Button disabled={action.busy}
        onClick={() => void action.run(async () => { await saveJson(url + "/send-for-signature", { version }) })}>
        {delivery?.status === "failed" ? "Try sending again" : "Email contract to vendor"}
      </Button>
      <p className="text-sm text-muted-foreground">Sends the agreement and spec PDFs to {contract.terms.vendor}.</p>
    </div> : <p className="text-sm text-muted-foreground">Approved. Procurement will email it to the vendor.</p>)}
    {currentPersonaId() === "procurement" && status === "returned" && contract.return_to === "procurement" &&
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" asChild><a href={projectItemSectionPath(contract.project_id, contract.item_id, "quotes")}>
          Review vendor offers
        </a></Button>
        {contract.can_reopen && <Button variant="outline" disabled={action.busy} onClick={() => void action.run(async () => {
          await saveJson(url + "/reopen", { version })
          window.location.assign(thread)
        })}>Reopen negotiation</Button>}
      </div>}
  </section>
}

export default function ContractPage({ projectId, contractId }: { projectId: number; contractId: number }) {
  const url = projectRoot(projectId) + "/contracts/" + contractId
  const [contract, setContract] = useState<Contract>()
  const [error, setError] = useState("")
  const refresh = useCallback(async () => {
    try {
      setContract(await requestJson<Contract>(url))
      setError("")
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not load contract.")
    }
  }, [url])
  useEffect(() => { void refresh() }, [refresh])
  useEffect(() => {
    if (!contract || !["drafting", "in_review", "approved", "sent"].includes(contract.status) || contract.draft_error) return
    const timer = window.setTimeout(refresh, contract.status === "drafting" ? 1800 : 4000)
    return () => window.clearTimeout(timer)
  }, [contract, refresh])
  if (error) return <div className="space-y-2">
    <ErrorNotice error={error} /><Button variant="outline" onClick={() => void refresh()}>Retry</Button>
  </div>
  if (!contract) return <p role="status">Loading contract…</p>
  const { item_id, terms } = contract
  return <>
    <PageHeader title={terms.vendor} ancestors={[projectsLink,
      { label: terms.project, href: projectView(projectId, "overview") },
      { label: terms.item, href: projectItemSectionPath(projectId, item_id, "quotes") }]}
      description={"Requested by " + contract.selected_by + " · " + timeLabel(contract.requested_at)}
      facts={[{ label: "Contract", value: contractId }, { label: "Status", value: contractStatus(contract.status) }]} />
    <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <DraftPanel key={contract.version} contract={contract} url={url} refresh={refresh} />
      <aside className="min-w-0 space-y-4 text-sm wrap-anywhere">
        {contract.version > 0 && <Reviews key={contract.version} contract={contract} url={url} refresh={refresh} />}
        <section className={panelClass}>
          <h2 className="text-base font-semibold">Approved terms</h2>
          <p>{contract.rationale}</p>
          <dl className="space-y-2">
            {Object.entries(contract.commercial).map(([key, value]) => <div key={key}>
              <dt className="text-muted-foreground first-letter:uppercase">{key.replaceAll("_", " ")}</dt>
              <dd className="font-medium">{value}</dd>
            </div>)}
          </dl>
          <div className="flex flex-col items-start gap-1">
            <a className={linkClass} href={projectItemPath(projectId, item_id, terms.revision_id)}>
              Specification · Revision {terms.revision_number}
            </a>
            <a className={linkClass} href={rfqPath(projectId, terms.rfq_id, item_id)}>Vendor thread</a>
            <a className={linkClass} href={projectItemSectionPath(projectId, item_id, "quotes")}>Decision package</a>
          </div>
        </section>
        {contract.versions.length > 0 && <section className={panelClass}>
          <h2 className="text-base font-semibold">Version history</h2>
          {contract.versions.map((entry) => <div key={entry.version}>
            <a href={documentUrl(projectId, entry.document_version_id)} target="_blank" rel="noreferrer" className={linkClass}>
              Version {entry.version} · PDF
            </a>
            <p>{entry.created_by}</p>
            <p className="text-xs text-muted-foreground">{timeLabel(entry.created_at)}</p>
          </div>)}
        </section>}
      </aside>
    </div>
    <ContractReviewPackage projectId={projectId} itemId={item_id} contractId={contractId}
      stamp={contract.status + "/" + contract.version + "/" + contract.pending_stage} />
  </>
}
