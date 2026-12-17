import { useCallback, useEffect, useState } from "react"
import { ErrorNotice, Field, panelClass, selectClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { usePersonas } from "@/persona"
import { contractPath, contractStatus, projectRoot, requestJson, saveJson } from "@/projectApi"

type Money = { amount: number | string; currency: string }
export type ContractSummary = {
  id: number
  project_id: number
  item_id: number
  vendor: string
  item: string
  version: number
  status: string
  return_to: "legal" | "procurement" | null
  rationale: string
  spend: Money | null
}
export type Budget = {
  amount: number | string | null
  currency: string
  committed: number | string
  remaining: number | string | null
  unpriced_selections: number
  over_budget: boolean
}

export const money = ({ amount, currency }: Money) =>
  currency + " " + Number(amount).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })

export function ContractLink({ contract }: { contract: ContractSummary }) {
  return <article className="glass-tile flex flex-wrap items-center justify-between gap-3 p-4 text-sm">
    <div className="min-w-0 space-y-1 wrap-anywhere">
      <h3 className="font-semibold">{contract.vendor} · {contract.item}</h3>
      <p>{contract.rationale}</p>
      <p className="text-muted-foreground">
        {contract.spend && money(contract.spend) + " · "}{contractStatus(contract.status)}
        {contract.version > 0 && " · Version " + contract.version}
      </p>
    </div>
    <Button variant="outline" asChild>
      <a href={contractPath(contract.project_id, contract.id)}>Open contract</a>
    </Button>
  </article>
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

export function useProjectContracts(projectId: number | undefined, watch?: unknown) {
  const [data, setData] = useState<{ items: ContractSummary[]; budget: Budget }>()
  const [error, setError] = useState("")
  const load = useCallback(async () => {
    if (projectId === undefined) return
    try {
      setData(await requestJson(projectRoot(projectId) + "/contracts"))
      setError("")
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not load contracts.")
    }
  }, [projectId])
  useEffect(() => { void load() }, [load, watch])
  return { data, error, load }
}

export default function ProjectContracts({ projectId, watch }: { projectId: number; watch?: unknown }) {
  const { current } = usePersonas()
  const { data, error, load } = useProjectContracts(projectId, watch)
  if (error) return <ErrorNotice error={error} />
  if (!data) return null
  const signed = data.items.length > 0 && data.items.every((entry) => entry.status === "signed")

  return (
    <section className={panelClass}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-base font-semibold">Contracts and budget</h2>
        {signed && <Button size="sm" variant="outline" asChild>
          <a href={projectRoot(projectId) + "/handoff"}>Download procurement pack</a>
        </Button>}
      </div>
      <BudgetPanel projectId={projectId} budget={data.budget}
        canEdit={Boolean(current?.permissions.includes("set_budget"))} refresh={load} />
      {!data.items.length && <p className="text-sm text-muted-foreground">
        Approve a vendor on the item's Quotes tab to request a contract.
      </p>}
      {data.items.map((entry) => <ContractLink key={entry.id} contract={entry} />)}
    </section>
  )
}
