import { useCallback, useEffect, useState } from "react"
import { ErrorNotice, Field, linkClass, panelClass, selectClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { usePersonas, type ApprovalStage, type Persona } from "@/persona"
import { projectItemSectionPath, projectRoot, requestJson, saveJson, timeLabel } from "@/projectApi"

type Money = { amount: number | string; currency: string }
export type ApprovalDecision = {
  id: number
  stage: ApprovalStage
  decision: "approved" | "returned"
  note: string
  decided_by: string
  decided_at: string
}
export type SelectionApproval = {
  selection_id: number
  selected_by: string
  selected_at: string
  rationale: string
  offer_id: number
  item_id: number
  item_name: string
  project_id: number
  project_name: string
  rfq_id: number
  company_name: string
  spend: (Money & { basis: string }) | null
  required_stages: ApprovalStage[]
  requirement_reason: string
  decisions: ApprovalDecision[]
  status: "pending" | "approved" | "returned"
  open_stages: ApprovalStage[]
  can_decide: boolean
}
export type Budget = {
  amount: number | string | null
  currency: string
  committed: number | string
  remaining: number | string | null
  unpriced_selections: number
  over_budget: boolean
}

const stageLabels: Record<ApprovalStage, string> = { legal: "Legal", finance: "Finance", director: "Director" }
const statusLabels = { pending: "Awaiting approval", approved: "Approved", returned: "Returned to procurement" }
const statusClasses = {
  pending: "bg-secondary text-secondary-foreground",
  approved: "bg-accent text-primary",
  returned: "bg-destructive/10 text-destructive",
}

export const money = ({ amount, currency }: Money) =>
  currency + " " + Number(amount).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })

function stageState(selection: SelectionApproval, stage: ApprovalStage) {
  const decision = selection.decisions.find((entry) => entry.stage === stage)
  if (decision) return decision.decision === "approved" ? "Approved" : "Returned"
  if (selection.status === "returned") return "Not reached"
  return selection.open_stages.includes(stage) ? "Waiting" : "After Legal and Finance"
}

export function SelectionApprovalCard({ selection, persona, refresh, showProject = false }: {
  selection: SelectionApproval
  persona?: Persona
  refresh: () => Promise<void>
  showProject?: boolean
}) {
  const action = useProjectAction(refresh)
  const stage = persona?.approval_stage

  function decide(decision: "approved" | "returned", form: HTMLFormElement) {
    const note = String(new FormData(form).get("note") ?? "")
    void action.run(async () => {
      await saveJson(projectRoot(selection.project_id) + "/selections/" + selection.selection_id + "/approvals",
        { decision, note })
    })
  }

  return (
    <article className="space-y-3 rounded-md border border-border p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="font-semibold wrap-anywhere">
            <a className={linkClass} href={projectItemSectionPath(selection.project_id, selection.item_id, "quotes")}>
              {selection.item_name}</a> · {selection.company_name}
          </h3>
          {showProject && <p className="text-sm text-muted-foreground">{selection.project_name}</p>}
        </div>
        <span className={"rounded-md px-2 py-0.5 text-xs font-medium " + statusClasses[selection.status]}>
          {statusLabels[selection.status]}
        </span>
      </div>
      <dl className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
        <div><dt className="inline text-muted-foreground">Spend </dt>
          <dd className="inline">{selection.spend ? money(selection.spend) + " · " + selection.spend.basis : "Not established"}</dd></div>
        <div><dt className="inline text-muted-foreground">Selected by </dt>
          <dd className="inline">{selection.selected_by} · {timeLabel(selection.selected_at)}</dd></div>
      </dl>
      <p className="text-sm wrap-anywhere"><span className="text-muted-foreground">Rationale </span>{selection.rationale}</p>
      <p className="text-sm text-muted-foreground">{selection.requirement_reason}</p>
      <ol className="grid gap-2 text-sm sm:grid-cols-3">
        {selection.required_stages.map((entry) => {
          const decision = selection.decisions.find((row) => row.stage === entry)
          return (
            <li key={entry} className="rounded-md bg-secondary/60 p-2">
              <p className="font-medium">{stageLabels[entry]} · {stageState(selection, entry)}</p>
              {decision && <p className="text-muted-foreground">{decision.decided_by} · {timeLabel(decision.decided_at)}</p>}
              {decision?.note && <p className="mt-1 wrap-anywhere">{decision.note}</p>}
            </li>
          )
        })}
      </ol>
      {selection.status === "returned" && persona?.id === "procurement" &&
        <p className="text-sm">Record a new selection on the item's Quotes tab to restart approval.</p>}
      {selection.can_decide && stage && <form className="space-y-2" onSubmit={(event) => {
        event.preventDefault()
        decide("approved", event.currentTarget)
      }}>
        <Field label={stageLabels[stage] + " note (required to return)"}>
          <Textarea name="note" rows={2} maxLength={4000} />
        </Field>
        <ErrorNotice error={action.error} />
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={action.busy}>Approve as {stageLabels[stage]}</Button>
          <Button type="button" variant="outline" disabled={action.busy} onClick={(event) => {
            const form = event.currentTarget.form
            if (form) decide("returned", form)
          }}>Return to procurement</Button>
        </div>
      </form>}
    </article>
  )
}

export function BudgetPanel({ projectId, budget, canEdit, refresh }: {
  projectId: number
  budget: Budget
  canEdit: boolean
  refresh: () => Promise<void>
}) {
  const action = useProjectAction(refresh)
  const committed = money({ amount: budget.committed, currency: budget.currency })
  return (
    <div className="space-y-2 text-sm">
      <p>
        <span className="text-muted-foreground">Budget </span>
        {budget.amount === null ? "Not set" : money({ amount: budget.amount, currency: budget.currency })}
        <span className="text-muted-foreground"> · Committed </span>{committed}
        {budget.remaining !== null && <><span className="text-muted-foreground"> · Remaining </span>
          {money({ amount: budget.remaining, currency: budget.currency })}</>}
      </p>
      {budget.over_budget && <p className="font-medium text-destructive">Selections exceed the project budget.</p>}
      {budget.unpriced_selections > 0 && <p className="text-muted-foreground">
        {budget.unpriced_selections} {budget.unpriced_selections === 1 ? "selection has" : "selections have"} no
        {" "}{budget.currency} spend from reviewed price terms and {budget.unpriced_selections === 1 ? "isn't" : "aren't"} counted.
      </p>}
      {canEdit && <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
        event.preventDefault()
        const fields = new FormData(event.currentTarget)
        const amount = String(fields.get("amount") ?? "").trim()
        void action.run(async () => {
          await saveJson(projectRoot(projectId) + "/budget",
            { amount: amount ? Number(amount) : null, currency: fields.get("currency") }, "PUT")
        })
      }}>
        <Field label="Budget amount" className="w-40">
          <Input name="amount" type="number" min="0" step="0.01" defaultValue={budget.amount ?? ""} />
        </Field>
        <Field label="Currency" className="w-24">
          <select name="currency" className={selectClass} defaultValue={budget.currency}>
            {["GBP", "EUR", "USD"].map((code) => <option key={code}>{code}</option>)}
          </select>
        </Field>
        <Button type="submit" variant="outline" disabled={action.busy}>Save budget</Button>
        <ErrorNotice error={action.error} />
      </form>}
    </div>
  )
}

/** Internal approval for a project's current selections, or for one item's selection. */
export default function ProjectApprovals({ projectId, itemId, watch }: {
  projectId: number
  itemId?: number
  watch?: unknown
}) {
  const { current } = usePersonas()
  const [data, setData] = useState<{ items: SelectionApproval[]; budget: Budget }>()
  const [error, setError] = useState("")
  const load = useCallback(async () => {
    try {
      setData(await requestJson(projectRoot(projectId) + "/approvals"))
      setError("")
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not load approvals.")
    }
  }, [projectId])
  useEffect(() => { void load() }, [load, watch])

  if (error) return <ErrorNotice error={error} />
  if (!data) return null
  const selections = data.items.filter((entry) => itemId === undefined || entry.item_id === itemId)
  if (itemId !== undefined && !selections.length) return null
  const allApproved = data.items.length > 0 && data.items.every((entry) => entry.status === "approved")

  return (
    <section className={panelClass}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <h2 className="text-lg font-semibold">Internal approval</h2>
        {itemId === undefined && allApproved && <Button size="sm" variant="outline" asChild>
          <a href={projectRoot(projectId) + "/handoff"}>Download procurement pack</a>
        </Button>}
      </div>
      {itemId === undefined && <BudgetPanel projectId={projectId} budget={data.budget}
        canEdit={Boolean(current?.permissions.includes("set_budget"))} refresh={load} />}
      {!selections.length && <p className="text-sm text-muted-foreground">
        Select a vendor for an item to start internal approval.
      </p>}
      {itemId === undefined && data.items.length > 0 && !allApproved && <p className="text-sm text-muted-foreground">
        The procurement pack is available once every selection is approved.
      </p>}
      <div className="space-y-3">
        {selections.map((selection) => <SelectionApprovalCard key={selection.selection_id} selection={selection}
          persona={current} refresh={load} />)}
      </div>
    </section>
  )
}
