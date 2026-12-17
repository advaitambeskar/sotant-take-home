import { ErrorNotice, Field, linkClass, selectClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import {
  dateLabel, documentUrl, projectRoot, saveJson, type Item, type Project, type TargetField, type TargetSource,
} from "@/projectApi"

const sourceLabels: Record<TargetSource, string> = {
  officer: "Entered by procurement",
  spec: "From the spec sheet",
  project_default: "Project default",
  derived: "Below walk-away by the target discount",
}
const evidenceField: Record<TargetField, string> = {
  target_unit_price: "unit_budget", walk_away_unit_price: "unit_budget", need_by: "need_by",
  min_warranty_months: "min_warranty_months",
}

const amount = (value: number | string | null, currency: string) => value === null ? null
  : currency + " " + Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const optionalNumber = (value: FormDataEntryValue | null) => {
  const text = String(value ?? "").trim()
  return text ? Number(text) : null
}
const optionalText = (value: FormDataEntryValue | null) => String(value ?? "").trim() || null

/** What the negotiation aims for and may not cross, with where each value came from. */
export function ItemTargets({ item, projectId, refresh }: { item: Item; projectId: number; refresh: () => Promise<void> }) {
  const action = useProjectAction(refresh)
  const rows: [TargetField, string, string | null][] = [
    ["target_unit_price", "Target unit price", amount(item.target_unit_price, item.target_currency)],
    ["walk_away_unit_price", "Walk-away unit price", amount(item.walk_away_unit_price, item.target_currency)],
    ["need_by", "Need-by date", item.need_by ? dateLabel(item.need_by + "T00:00:00") : null],
    ["min_warranty_months", "Minimum warranty", item.min_warranty_months === null ? null : item.min_warranty_months + " months"],
  ]
  const officer = (field: TargetField) => item.targets_source[field] === "officer"

  return (
    <section aria-labelledby="item-targets" className="space-y-4">
      <div className="space-y-1">
        <h3 id="item-targets" className="text-lg font-semibold tracking-tight">Commercial targets</h3>
        <p className="text-sm text-muted-foreground">Matching and negotiation use these. Vendors never see them.</p>
      </div>
      <dl className="divide-y divide-border rounded-xl border border-border bg-card px-4 text-sm">
        {rows.map(([field, label, value]) => {
          const source = item.targets_source[field]
          const evidence = source === "spec"
            ? item.targets_evidence.find((entry) => entry.field === evidenceField[field]) : undefined
          return (
            <div key={field} className="grid gap-1 py-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
              <dt className="text-muted-foreground">{label}</dt>
              <dd className="space-y-0.5 wrap-anywhere">
                <p className={value ? "font-medium" : "text-muted-foreground"}>{value ?? "Not set"}</p>
                {source && <p className="text-muted-foreground">{sourceLabels[source]}
                  {evidence && <> · <a className={linkClass} target="_blank" rel="noreferrer"
                    href={documentUrl(projectId, evidence.document_version_id, evidence.page)}>
                    “{evidence.excerpt}”, page {evidence.page}</a></>}
                </p>}
              </dd>
            </div>
          )
        })}
      </dl>
      <details className="rounded-xl border border-border bg-card p-4 text-sm">
        <summary className="cursor-pointer font-semibold text-primary">Edit targets</summary>
        <form className="mt-3 space-y-3" onSubmit={(event) => {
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
          })
        }}>
          <p className="text-muted-foreground">
            Values you enter are kept as yours. Leave a field empty to use the spec sheet, the project default or
            the derived target instead.
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Target unit price">
              <Input name="target_unit_price" type="number" min="0" step="0.01"
                defaultValue={officer("target_unit_price") ? String(item.target_unit_price ?? "") : ""} />
            </Field>
            <Field label="Walk-away unit price">
              <Input name="walk_away_unit_price" type="number" min="0" step="0.01"
                defaultValue={officer("walk_away_unit_price") ? String(item.walk_away_unit_price ?? "") : ""} />
            </Field>
            <Field label="Currency">
              <select name="currency" className={selectClass} defaultValue={item.target_currency}>
                {["GBP", "EUR", "USD"].map((code) => <option key={code}>{code}</option>)}
              </select>
            </Field>
            <Field label="Need-by date">
              <Input name="need_by" type="date" defaultValue={officer("need_by") ? item.need_by ?? "" : ""} />
            </Field>
            <Field label="Minimum warranty (months)">
              <Input name="min_warranty_months" type="number" min="0" max="1200" step="1"
                defaultValue={officer("min_warranty_months") ? String(item.min_warranty_months ?? "") : ""} />
            </Field>
          </div>
          <ErrorNotice error={action.error} />
          <Button size="sm" type="submit" disabled={action.busy}>Save targets</Button>
        </form>
      </details>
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
