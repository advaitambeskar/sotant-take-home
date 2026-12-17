import { useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { ErrorNotice, linkClass, panelClass, useProjectAction } from "@/components/ProjectControls"
import { cn } from "@/lib/utils"
import { documentUrl, projectItemPath, projectRoot, requestJson, saveJson, timeLabel } from "@/projectApi"
import type { DocumentVersion, Run, Workspace } from "@/projectApi"

type ReviewProps = { projectId: number; run: Run; documents: DocumentVersion[]; refresh: () => Promise<void> }

export function ExtractedItems({ projectId, run, documents, refresh }: ReviewProps) {
  const action = useProjectAction(refresh)
  const [saved, setSaved] = useState<Record<string, number>>({})
  const unread = run.result?.unread_document_version_ids ?? []
  const filename = (id: number) => documents.find((doc) => doc.id === id)?.filename ?? "Spec PDF"

  return (
    <div className="space-y-4">
      {unread.length > 0 && <p role="status" className="text-sm text-muted-foreground">
        No searchable text in {unread.map(filename).join(", ")}.
      </p>}
      {run.result?.auto_accept_error && <p role="status" className="text-sm text-muted-foreground">
        These items weren't added automatically: {run.result.auto_accept_error} Review and add them below.
      </p>}
      <ErrorNotice error={action.error} />
      {run.result?.items?.map((item, index) => {
        const id = run.accepted[index] || saved[index]
        return (
          <article key={index} className="space-y-3 border-t border-border pt-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <h4 className="font-medium wrap-anywhere">{item.name}</h4>
                {(item.reference || item.quantity) && <p className="text-sm text-muted-foreground">
                  {[item.reference, item.quantity && "Quantity " + item.quantity].filter(Boolean).join(" · ")}
                </p>}
              </div>
              {id ? <a className={linkClass + " text-sm"} href={projectItemPath(projectId, id)}>
                Open item
              </a> : <Button type="button" size="sm" disabled={action.busy} onClick={() => void action.run(async () => {
                const item = await saveJson<{ id: number }>(projectRoot(projectId) + "/runs/" + run.id + "/accept-item", { index })
                setSaved((current) => ({ ...current, [index]: item.id }))
              })}>Add item</Button>}
            </div>
            <details className="space-y-3 text-sm">
              <summary className="cursor-pointer font-medium">View inferred specs</summary>
              {item.attributes && Object.keys(item.attributes).length > 0 &&
                <dl className="grid gap-x-4 gap-y-2 sm:grid-cols-[auto_1fr]">
                  {Object.entries(item.attributes).map(([name, value]) => (
                    <div key={name} className="sm:contents">
                      <dt className="text-muted-foreground">{name}</dt>
                      <dd className="wrap-anywhere">{typeof value === "string" ? value : JSON.stringify(value)}</dd>
                    </div>
                  ))}
                </dl>}
              <ul className="list-disc space-y-2 pl-5">
                {item.requirements.map((requirement, position) => (
                  <li key={position}>
                    <p>{requirement.text} · {requirement.mandatory ? "Mandatory" : "Preference"}</p>
                    {requirement.excerpt && <p className="text-muted-foreground">“{requirement.excerpt}”</p>}
                    {requirement.document_version_id && <a target="_blank" rel="noreferrer" className={linkClass}
                      href={documentUrl(projectId, requirement.document_version_id, requirement.page)}>
                      {filename(requirement.document_version_id)} · page {requirement.page}
                    </a>}
                  </li>
                ))}
              </ul>
            </details>
          </article>
        )
      })}
    </div>
  )
}

function UploadReview({ projectId, run, documents, refresh }: ReviewProps) {
  const action = useProjectAction(refresh)
  const docIds = new Set(run.spec_sources?.map((source) => source.document_version_id))
  const filenames = documents.filter((doc) => docIds.has(doc.id)).map((doc) => doc.filename)
  const pending = run.status === "queued" || run.status === "running"

  return (
    <section className={panelClass}>
      <div>
        <h3 className="font-medium">{pending ? "Reading specifications…" :
          run.status === "failed" ? "Could not extract items" : "Review inferred items"}</h3>
        <p className="text-sm text-muted-foreground wrap-anywhere">{filenames.join(", ") || timeLabel(run.created_at)}</p>
      </div>
      <ErrorNotice error={action.error || run.error || ""} />
      {run.status === "failed" && <Button type="button" variant="outline" size="sm" disabled={action.busy}
        onClick={() => void action.run(async () => {
          await saveJson(projectRoot(projectId) + "/runs/" + run.id + "/retry", {})
        })}>Retry extraction</Button>}
      {run.status === "succeeded" && <ExtractedItems projectId={projectId} run={run} documents={documents} refresh={refresh} />}
    </section>
  )
}

export default function ProjectSpecUpload({ data, refresh, compact }: {
  data: Workspace; refresh: () => Promise<void>; compact: boolean
}) {
  const action = useProjectAction(refresh)
  const input = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)
  const [latestRunId, setLatestRunId] = useState<number>()
  const runs = data.runs.filter((run) => run.kind === "extract_specs" && (
    run.id === latestRunId || run.status === "queued" || run.status === "running" || run.status === "failed" ||
    run.result?.items?.some((_, index) => !run.accepted[index])
  ))
  const projectId = data.project.id
  const reviews = runs.map((run) =>
    <UploadReview key={run.id} projectId={projectId} run={run} documents={data.documents} refresh={refresh} />)

  function upload(files: File[]) {
    if (!files.length) return
    void action.run(async () => {
      if (files.some((file) => file.type !== "application/pdf" && !file.name.toLowerCase().endsWith(".pdf"))) {
        throw new Error("Choose PDF specification files.")
      }
      if (files.length > 20 || files.reduce((bytes, file) => bytes + file.size, 0) > 50 * 1024 * 1024) {
        throw new Error("Choose up to 20 PDFs totaling 50 MB or less.")
      }
      if (files.some((file) => file.size > 25 * 1024 * 1024)) {
        throw new Error("Choose PDFs of 25 MB or less each.")
      }
      const body = new FormData()
      files.forEach((file) => body.append("files", file))
      const run = await requestJson<{ id: number }>(projectRoot(projectId) + "/spec-uploads", { method: "POST", body })
      setLatestRunId(run.id)
    })
  }

  return (
    <section className="space-y-4" aria-label="Create items from specifications">
      <div className={cn("rounded-xl border border-dashed border-input/60 bg-secondary/35 px-5",
        compact ? "flex flex-wrap items-center justify-between gap-3 py-4" : "py-8 text-center sm:py-10",
        dragging && !action.busy && "border-primary bg-secondary")}
        onDragOver={(event) => {
          if (!event.dataTransfer.types.includes("Files")) return
          event.preventDefault()
          if (!action.busy) setDragging(true)
        }}
        onDragLeave={(event) => {
          const next = event.relatedTarget
          if (!(next instanceof Node) || !event.currentTarget.contains(next)) setDragging(false)
        }}
        onDrop={(event) => {
          event.preventDefault()
          setDragging(false)
          if (!action.busy) upload(Array.from(event.dataTransfer.files))
        }}>
        <div>
          <h3 className={cn("font-semibold", !compact && "text-lg")}>Upload specifications</h3>
          <p className="mt-1 text-sm text-muted-foreground">Drop searchable PDFs to infer procurement items.</p>
        </div>
        <input ref={input} type="file" multiple accept=".pdf,application/pdf" hidden disabled={action.busy}
          onChange={(event) => {
            const files = Array.from(event.currentTarget.files ?? [])
            event.currentTarget.value = ""
            upload(files)
          }} />
        <Button type="button" className={compact ? undefined : "mt-4"} disabled={action.busy} onClick={() => input.current?.click()}>
          {action.busy ? "Uploading…" : "Choose PDFs"}
        </Button>
        {!compact && <p className="mt-3 text-xs text-muted-foreground">Up to 100 pages per upload</p>}
      </div>
      <ErrorNotice error={action.error} />
      <div aria-live="polite" className="space-y-4">
        {compact && reviews.length > 0 ? (
          <details key={latestRunId ?? "imports"} open={latestRunId !== undefined ? true : undefined}
            className="space-y-3 rounded-xl border border-border bg-card p-4">
            <summary className="cursor-pointer text-sm font-medium">PDF imports <span className="ml-1 text-muted-foreground">
              {reviews.length} {reviews.length === 1 ? "batch" : "batches"}
            </span></summary>
            <div className="space-y-3">{reviews}</div>
          </details>
        ) : reviews}
      </div>
    </section>
  )
}
