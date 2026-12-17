import { withPersona } from "@/persona"
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react"
import VendorTable, { type Vendor } from "@/VendorTable"
import { PageHeader } from "@/components/PageLayout"
import { Field, panelClass, selectClass } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"

type VendorPage = { items: Vendor[]; next_cursor: number | null }

type ImportResult = {
  worksheet: string
  added: number
  duplicates: number
  invalid: number
  row_errors: { row: number; reason: string }[]
  classification: { suggested: number; pending: number; no_suggestion: number } | null
  classification_notice: string | null
}

async function requestJson<T>(url: string, options?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(url, withPersona(options))
  } catch {
    throw new Error("Could not reach the API. Check that the backend is running.")
  }

  const data = await response.json().catch(() => null)
  if (!response.ok) {
    throw new Error(typeof data?.detail === "string" ? data.detail : "The request could not be completed.")
  }
  if (data === null) {
    throw new Error("The API returned an unreadable response.")
  }
  return data as T
}

function ImportSummary({ result }: { result: ImportResult }) {
  return (
    <div role="status" className="space-y-2 rounded-md bg-secondary px-4 py-3 text-sm">
      <p className="font-medium">
        {result.added} added · {result.duplicates} duplicates · {result.invalid} invalid
      </p>
      <p className="text-muted-foreground">Worksheet {result.worksheet}</p>
      {result.row_errors.length > 0 && (
        <ul className="list-disc space-y-1 pl-5">
          {result.row_errors.map(({ row, reason }) => (
            <li key={row}>Row {row} · {reason}</li>
          ))}
          {result.invalid > result.row_errors.length && (
            <li>{result.invalid - result.row_errors.length} more invalid rows</li>
          )}
        </ul>
      )}
      {result.classification && (
        <p className="text-muted-foreground">
          {result.classification.suggested} suggested · {result.classification.pending} pending
          {result.classification.no_suggestion > 0 &&
            <> · {result.classification.no_suggestion} without a suggestion</>}
        </p>
      )}
      {result.classification_notice && <p>{result.classification_notice}</p>}
    </div>
  )
}

const numberOrNull = (value: FormDataEntryValue | null) => {
  const text = String(value ?? "").trim()
  return text ? Number(text) : null
}

function ProfileEditor({ vendor, close, saved }: { vendor: Vendor; close: () => void; saved: () => void }) {
  const [error, setError] = useState("")
  const [busy, setBusy] = useState(false)
  const profile = vendor.profile

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    setBusy(true)
    setError("")
    try {
      await requestJson("/api/vendors/" + vendor.id + "/profile", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          capabilities: String(fields.get("capabilities") ?? "").trim(),
          certifications: String(fields.get("certifications") ?? "").split(/[,;]/).map((entry) => entry.trim()).filter(Boolean),
          price_band_low: numberOrNull(fields.get("price_band_low")),
          price_band_high: numberOrNull(fields.get("price_band_high")),
          currency: fields.get("currency"),
          warranty_months: numberOrNull(fields.get("warranty_months")),
          lead_time_days: numberOrNull(fields.get("lead_time_days")),
          region: String(fields.get("region") ?? "").trim(),
        }),
      })
      saved()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not save the profile.")
    } finally {
      setBusy(false)
    }
  }

  return (
    <form onSubmit={save} className={panelClass} aria-labelledby="profile-editor-heading">
      <div className="space-y-1">
        <h3 id="profile-editor-heading" className="font-semibold">Commercial profile · {vendor.company_name}</h3>
        <p className="text-sm text-muted-foreground">
          Typical values used to rank vendors. A vendor's quote always overrides them. Saved edits are kept when the
          source file is imported again. Leave a field empty when it's unknown.
        </p>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Capabilities" className="sm:col-span-2">
          <Input name="capabilities" autoFocus defaultValue={profile?.capabilities ?? ""} maxLength={4000} />
        </Field>
        <Field label="Certifications (comma-separated)" className="sm:col-span-2">
          <Input name="certifications" defaultValue={profile?.certifications.join(", ") ?? ""} />
        </Field>
        <Field label="Price band low"><Input name="price_band_low" type="number" min="0" step="0.01"
          defaultValue={profile?.price_band_low ?? ""} /></Field>
        <Field label="Price band high"><Input name="price_band_high" type="number" min="0" step="0.01"
          defaultValue={profile?.price_band_high ?? ""} /></Field>
        <Field label="Currency">
          <select name="currency" className={selectClass} defaultValue={profile?.currency ?? "GBP"}>
            {["GBP", "EUR", "USD"].map((code) => <option key={code}>{code}</option>)}
          </select>
        </Field>
        <Field label="Region"><Input name="region" defaultValue={profile?.region ?? ""} maxLength={200} /></Field>
        <Field label="Standard warranty (months)"><Input name="warranty_months" type="number" min="0" max="1200"
          step="1" defaultValue={profile?.warranty_months ?? ""} /></Field>
        <Field label="Typical lead time (days)"><Input name="lead_time_days" type="number" min="0" max="3650"
          step="1" defaultValue={profile?.lead_time_days ?? ""} /></Field>
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <div className="flex gap-2">
        <Button type="submit" disabled={busy}>{busy ? "Saving…" : "Save profile"}</Button>
        <Button type="button" variant="outline" onClick={close}>Cancel</Button>
      </div>
    </form>
  )
}

export default function VendorRolodex() {
  const [editing, setEditing] = useState<Vendor | null>(null)
  const [sourceUrl, setSourceUrl] = useState("")
  const [isImporting, setIsImporting] = useState(false)
  const [importError, setImportError] = useState("")
  const [result, setResult] = useState<ImportResult | null>(null)
  const [vendors, setVendors] = useState<Vendor[]>([])
  const [nextCursor, setNextCursor] = useState<number | null>(null)
  const [listError, setListError] = useState("")
  const [isLoading, setIsLoading] = useState(true)
  const listRequest = useRef<AbortController | null>(null)

  const loadVendors = useCallback(async (cursor?: number) => {
    listRequest.current?.abort()
    const controller = new AbortController()
    listRequest.current = controller
    setIsLoading(true)
    setListError("")
    try {
      const url = cursor === undefined ? "/api/vendors" : `/api/vendors?cursor=${cursor}`
      const page = await requestJson<VendorPage>(url, { signal: controller.signal })
      if (controller.signal.aborted) return
      setVendors((current) => cursor === undefined ? page.items : [...current, ...page.items])
      setNextCursor(page.next_cursor)
    } catch (error) {
      if (!controller.signal.aborted) {
        setListError(error instanceof Error ? error.message : "Could not load the vendor list.")
      }
    } finally {
      if (!controller.signal.aborted) setIsLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadVendors()
    return () => listRequest.current?.abort()
  }, [loadVendors])

  async function importVendors(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!sourceUrl.trim() || isImporting) return
    setIsImporting(true)
    setImportError("")
    setResult(null)
    try {
      const response = await requestJson<ImportResult>("/api/vendors/imports", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source_url: sourceUrl.trim() }),
      })
      setResult(response)
      void loadVendors()
    } catch (error) {
      setImportError(error instanceof Error ? error.message : "Could not complete the import.")
    } finally {
      setIsImporting(false)
    }
  }

  return (
    <>
      <PageHeader title="Vendor rolodex" />
      <form
        onSubmit={importVendors}
        className={panelClass}
      >
        <div className="space-y-2">
          <label htmlFor="source-url" className="block text-sm font-medium">Google Drive file link</label>
          <div className="flex flex-col gap-2 sm:flex-row">
            <Input
              id="source-url"
              type="url"
              value={sourceUrl}
              onChange={(event) => setSourceUrl(event.target.value)}
              aria-describedby="source-help"
              aria-invalid={Boolean(importError)}
              placeholder="https://docs.google.com/spreadsheets/d/…"
              disabled={isImporting}
              maxLength={2048}
              required
            />
            <Button type="submit" disabled={isImporting || !sourceUrl.trim()}>
              {isImporting ? "Importing…" : "Import"}
            </Button>
          </div>
          <p id="source-help" className="text-sm text-muted-foreground">
            Use a Google Sheet or XLSX that the connected Google account can download.
          </p>
        </div>
        {importError && <p role="alert" className="text-sm text-destructive">{importError}</p>}
        {result && <ImportSummary result={result} />}
      </form>

      <section aria-labelledby="vendors-heading" className="mt-8 space-y-3">
        <h2 id="vendors-heading" className="text-lg font-semibold">Vendors</h2>
        {listError && (
          <div className="flex flex-wrap items-center gap-3">
            <p role="alert" className="text-sm text-destructive">{listError}</p>
            <Button variant="outline" size="sm" onClick={() => void loadVendors()}>Retry</Button>
          </div>
        )}
        {editing && <ProfileEditor key={editing.id} vendor={editing} close={() => setEditing(null)} saved={() => {
          setEditing(null)
          void loadVendors()
        }} />}
        {vendors.length > 0 && <VendorTable vendors={vendors} onEdit={setEditing} />}
        {isLoading && <p role="status" className="text-sm text-muted-foreground">Loading vendors…</p>}
        {!isLoading && !listError && vendors.length === 0 && (
          <p className="text-sm text-muted-foreground">Imported contacts will appear here.</p>
        )}
        {nextCursor !== null && !listError && (
          <Button variant="outline" disabled={isLoading} onClick={() => void loadVendors(nextCursor)}>
            Load more
          </Button>
        )}
      </section>
    </>
  )
}
