import { useCallback, useEffect, useState } from "react"
import { PageHeader } from "@/components/PageLayout"
import { ErrorNotice, linkClass, panelClass } from "@/components/ProjectControls"
import { BudgetPanel, SelectionApprovalCard, type Budget, type SelectionApproval } from "@/ProjectApprovals"
import { usePersonas } from "@/persona"
import { projectView, requestJson } from "@/projectApi"

export default function ApprovalsPage() {
  const { current } = usePersonas()
  const [data, setData] = useState<{ items: SelectionApproval[]; budgets: Record<string, Budget> }>()
  const [error, setError] = useState("")
  const [showAll, setShowAll] = useState(false)
  const load = useCallback(async () => {
    try {
      setData(await requestJson("/api/approvals"))
      setError("")
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not load approvals.")
    }
  }, [])
  useEffect(() => { void load() }, [load])

  const mine = data?.items.filter((entry) => current?.approval_stage
    ? entry.can_decide : current?.id === "procurement" && entry.status === "returned") ?? []
  const shown = showAll ? data?.items ?? [] : mine
  const projects = [...new Map(shown.map((entry) => [entry.project_id, entry.project_name])).entries()]
  const description = !current ? "" : current.approval_stage
    ? `Selections waiting for ${current.name}'s ${current.role.toLowerCase()} decision.`
    : `Selections returned to ${current.name} by an approver.`

  return (
    <div className="space-y-5">
      <PageHeader title="Approvals" description={description} />
      <ErrorNotice error={error} />
      {data && <div className="flex gap-1" role="group" aria-label="Filter approvals">
        {[false, true].map((all) => (
          <button key={String(all)} type="button" aria-pressed={showAll === all} onClick={() => setShowAll(all)}
            className="min-h-8 rounded-md px-3 text-sm font-medium text-muted-foreground hover:bg-secondary aria-pressed:bg-accent aria-pressed:text-primary">
            {all ? `All selections (${data.items.length})` : `Needs me (${mine.length})`}
          </button>
        ))}
      </div>}
      {data && !shown.length && <p className="text-sm text-muted-foreground">
        {showAll ? "No vendor selections yet." : "Nothing is waiting on you."}
      </p>}
      {projects.map(([projectId, name]) => (
        <section key={projectId} className={panelClass}>
          <h2 className="text-lg font-semibold"><a className={linkClass} href={projectView(projectId, "overview")}>{name}</a></h2>
          {data?.budgets[String(projectId)] && <BudgetPanel projectId={projectId} budget={data.budgets[String(projectId)]}
            canEdit={Boolean(current?.permissions.includes("set_budget"))} refresh={load} />}
          <div className="space-y-3">
            {shown.filter((entry) => entry.project_id === projectId).map((selection) => (
              <SelectionApprovalCard key={selection.selection_id} selection={selection} persona={current} refresh={load} />
            ))}
          </div>
        </section>
      ))}
    </div>
  )
}
