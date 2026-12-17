import { useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { ErrorNotice, linkClass, useProjectAction } from "@/components/ProjectControls"
import { cn } from "@/lib/utils"
import { projectItemPath, projectRoot, requestJson, saveJson } from "@/projectApi"
import type { DocumentVersion, Run, Workspace } from "@/projectApi"

type ReviewProps = { projectId: number; run: Run; documents: DocumentVersion[]; refresh: () => Promise<void> }

/** Items found in uploaded PDFs that haven't been added yet: name and one button, nothing else. */
export function ExtractedItems({ projectId, run, refresh }: ReviewProps) {
  const action = useProjectAction(refresh)
  const [saved, setSaved] = useState<Record<string, number>>({})
  return (
    <ul className="divide-y divide-border">
      {run.result?.items?.map((item, index) => {
        const id = run.accepted[index] || saved[index]
        return (
          <li key={index} className="flex flex-wrap items-center justify-between gap-3 py-2">
            <span className="min-w-0 font-medium wrap-anywhere">{item.name}</span>
            {id ? <a className={linkClass + " text-sm"} href={projectItemPath(projectId, id)}>Open</a>
              : <Button type="button" size="sm" disabled={action.busy} onClick={() => void action.run(async () => {
                const added = await saveJson<{ id: number }>(projectRoot(projectId) + "/runs/" + run.id + "/accept-item", { index })
                setSaved((current) => ({ ...current, [index]: added.id }))
              })}>Add</Button>}
          </li>
        )
      })}
      {action.error && <li className="py-2"><ErrorNotice error={action.error} /></li>}
    </ul>
  )
}

function UploadReview({ projectId, run, documents, refresh }: ReviewProps) {
  const action = useProjectAction(refresh)
  const docIds = new Set(run.spec_sources?.map((source) => source.document_version_id))
  const filenames = documents.filter((doc) => docIds.has(doc.id)).map((doc) => doc.filename).join(", ")
  if (run.status === "queued" || run.status === "running") {
    return <p role="status" className="text-sm text-muted-foreground wrap-anywhere">Reading {filenames || "your PDFs"}…</p>
  }
  if (run.status === "failed") {
    return <div className="flex flex-wrap items-center gap-3 text-sm">
      <span className="wrap-anywhere">Couldn't read {filenames || "these PDFs"}.</span>
      <Button type="button" variant="outline" size="sm" disabled={action.busy} onClick={() => void action.run(async () => {
        await saveJson(projectRoot(projectId) + "/runs/" + run.id + "/retry", {})
      })}>Try again</Button>
      <ErrorNotice error={action.error} />
    </div>
  }
  return <div className="rounded-xl border border-border bg-card px-4 py-2">
    <p className="pt-1 text-sm text-muted-foreground">Found in {filenames || "your PDFs"}</p>
    <ExtractedItems projectId={projectId} run={run} documents={documents} refresh={refresh} />
  </div>
}

export default function ProjectSpecUpload({ data, refresh, compact }: {
  data: Workspace; refresh: () => Promise<void>; compact: boolean
}) {
  const action = useProjectAction(refresh)
  const input = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)
  const runs = data.runs.filter((run) => run.kind === "extract_specs" && (
    run.status === "queued" || run.status === "running" || run.status === "failed" ||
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
      await requestJson<{ id: number }>(projectRoot(projectId) + "/spec-uploads", { method: "POST", body })
    })
  }

  return (
    <section className="space-y-4" aria-label="Create items from specifications">
      <div className={cn("rounded-xl border border-dashed border-input/60 bg-secondary/35 px-5",
        compact ? "flex flex-wrap items-center justify-between gap-3 py-3" : "py-8 text-center sm:py-10",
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
          <h3 className={cn("font-semibold", !compact && "text-lg")}>Add items from spec PDFs</h3>
          {!compact && <p className="mt-1 text-sm text-muted-foreground">Drop PDFs here or choose them.</p>}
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
      </div>
      <ErrorNotice error={action.error} />
      {reviews.length > 0 && <div aria-live="polite" className="space-y-3">{reviews}</div>}
    </section>
  )
}
