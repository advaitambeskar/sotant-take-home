import { useState } from "react"
import { ErrorNotice, Field, selectClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import {
  dateLabel, projectRoot, saveJson, type Item, type Project,
} from "@/projectApi"

const amount = (value: number | string | null, currency: string) => value === null ? null
  : currency + " " + Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const optionalNumber = (value: FormDataEntryValue | null) => {
  const text = String(value ?? "").trim()
  return text ? Number(text) : null
}
const optionalText = (value: FormDataEntryValue | null) => String(value ?? "").trim() || null

/** Budget and terms for an item, set once: every vendor negotiation for the item uses them. Vendors never see them.
 * Opens as a short form, pre-filled from the spec sheet, until a budget is set. */
export function ItemTargets({ item, projectId, refresh }: { item: Item; projectId: number; refresh: () => Promise<void> }) {
  const action = useProjectAction(refresh)
  const missing = item.walk_away_unit_price === null
  const [editing, setEditing] = useState(false)
  const summary = [
    amount(item.walk_away_unit_price, item.target_currency) && "Budget " + amount(item.walk_away_unit_price, item.target_currency),
    amount(item.target_unit_price, item.target_currency) && "aiming for " + amount(item.target_unit_price, item.target_currency),
    item.need_by && "need by " + dateLabel(item.need_by + "T00:00:00"),
    item.min_warranty_months !== null && item.min_warranty_months + " mo warranty min.",
  ].filter(Boolean).join(" · ")

  if (!missing && !editing) {
    return (
      <section aria-labelledby="item-targets" className="flex items-center gap-3 rounded-xl border border-border bg-card px-4 py-2 text-sm">
        <p className="min-w-0 flex-1"><span id="item-targets" className="font-medium">Budget & terms</span>
          <span className="text-muted-foreground"> · {summary}</span></p>
        <Button size="sm" variant="ghost" className="shrink-0" onClick={() => setEditing(true)}>Edit</Button>
      </section>
    )
  }
  const derived = item.targets_source.target_unit_price === "derived"
  return (
    <section aria-labelledby="item-targets" className="space-y-3 rounded-xl border border-border bg-card p-4 text-sm">
      <div>
        <h3 id="item-targets" className="font-semibold">{missing ? "Set the budget for this item" : "Budget & terms"}</h3>
        <p className="text-muted-foreground">Used for every vendor negotiation. Vendors never see these.</p>
      </div>
      <form className="space-y-3" onSubmit={(event) => {
        event.preventDefault()
        const fields = new FormData(event.currentTarget)
        void action.run(async () => {
          await saveJson(projectRoot(projectId) + "/items/" + item.id + "/targets", {
            target_unit_price: optionalNumber(fields.get("target_unit_price")),
            walk_away_unit_price: optionalNumber(fields.get("walk_away_unit_price")),
            currency: fields.get("currency"),
            need_by: optionalText(fields.get("need_by")),
            min_warranty_months: optionalNumber(fields.get("min_warranty_months")),
          }, "PUT")
          setEditing(false)
        })
      }}>
        <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_6rem]">
          <Field label="Max price per unit">
            <Input name="walk_away_unit_price" type="number" min="0" step="0.01" required
              defaultValue={item.walk_away_unit_price ?? ""} />
          </Field>
          <Field label="Target price (optional)">
            <Input name="target_unit_price" type="number" min="0" step="0.01"
              defaultValue={derived ? "" : item.target_unit_price ?? ""} />
          </Field>
          <Field label="Currency">
            <select name="currency" className={selectClass} defaultValue={item.target_currency}>
              {["GBP", "EUR", "USD"].map((code) => <option key={code}>{code}</option>)}
            </select>
          </Field>
          <Field label="Need by">
            <Input name="need_by" type="date" defaultValue={item.need_by ?? ""} />
          </Field>
          <Field label="Min. warranty (months)">
            <Input name="min_warranty_months" type="number" min="0" max="1200" step="1"
              defaultValue={item.min_warranty_months ?? ""} />
          </Field>
        </div>
        <ErrorNotice error={action.error} />
        <div className="flex gap-2">
          <Button size="sm" type="submit" disabled={action.busy}>Save</Button>
          {!missing && <Button size="sm" type="button" variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>}
        </div>
      </form>
    </section>
  )
}

/** Defaults that fill any item target the spec sheet doesn't state. */
export function ProjectDefaults({ project, refresh }: { project: Project; refresh: () => Promise<void> }) {
  const action = useProjectAction(refresh)
  return (
    <details className="surface space-y-4 p-4 sm:p-5">
      <summary className="cursor-pointer font-medium">Commercial defaults</summary>
      <form className="mt-3 space-y-3" onSubmit={(event) => {
        event.preventDefault()
        const fields = new FormData(event.currentTarget)
        void action.run(async () => {
          await saveJson(projectRoot(project.id) + "/defaults", {
            default_need_by: optionalText(fields.get("default_need_by")),
            default_min_warranty_months: optionalNumber(fields.get("default_min_warranty_months")),
            target_discount_pct: optionalNumber(fields.get("target_discount_pct")) ?? 10,
            max_negotiation_rounds: optionalNumber(fields.get("max_negotiation_rounds")) ?? 4,
          }, "PUT")
        })
      }}>
        <p className="text-sm text-muted-foreground">
          Items use these when the spec sheet doesn't state a need-by date or minimum warranty. The target price sits
          this far below the walk-away price unless procurement sets it.
        </p>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Default need-by date">
            <Input name="default_need_by" type="date" defaultValue={project.default_need_by ?? ""} />
          </Field>
          <Field label="Default minimum warranty (months)">
            <Input name="default_min_warranty_months" type="number" min="0" max="1200" step="1"
              defaultValue={project.default_min_warranty_months ?? ""} />
          </Field>
          <Field label="Target discount below walk-away (%)">
            <Input name="target_discount_pct" type="number" min="0" max="99.99" step="0.01"
              defaultValue={String(project.target_discount_pct)} />
          </Field>
          <Field label="Maximum negotiation rounds">
            <Input name="max_negotiation_rounds" type="number" min="1" max="10" step="1"
              defaultValue={project.max_negotiation_rounds} />
          </Field>
        </div>
        <ErrorNotice error={action.error} />
        <Button size="sm" type="submit" disabled={action.busy}>Save defaults</Button>
      </form>
    </details>
  )
}
