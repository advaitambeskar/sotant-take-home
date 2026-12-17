import { withPersona } from "@/persona"
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react"
import VendorTable, { type Vendor } from "@/VendorTable"
import { PageHeader } from "@/components/PageLayout"
import { panelClass } from "@/components/ProjectControls"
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

export default function VendorRolodex() {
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
        {vendors.length > 0 && <VendorTable vendors={vendors} />}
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
