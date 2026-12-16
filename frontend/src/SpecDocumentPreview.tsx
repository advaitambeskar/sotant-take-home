import { ChevronLeft, ChevronRight, ExternalLink, FileText, Maximize, X } from "lucide-react"
import type { PDFDocumentLoadingTask, PDFDocumentProxy, RenderTask } from "pdfjs-dist"
import { Dialog } from "radix-ui"
import { useEffect, useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import { documentUrl, type DocumentVersion } from "@/projectApi"

function PdfPage({ pdf, page, thumbnail }: { pdf: PDFDocumentProxy; page: number; thumbnail?: boolean }) {
  const host = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const [width, setWidth] = useState(0)
  const [rendered, setRendered] = useState<{ page: number; failed: boolean }>()

  useEffect(() => {
    const element = host.current
    if (!element) return
    const observer = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)))
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const element = canvas.current
    if (!element || !width) return
    let active = true
    let render: RenderTask | undefined
    void pdf.getPage(page).then(async (source) => {
      if (!active) return
      const natural = source.getViewport({ scale: 1 })
      const viewport = source.getViewport({ scale: width / natural.width })
      const pixelRatio = Math.min(window.devicePixelRatio || 1, 2)
      element.width = Math.ceil(viewport.width * pixelRatio)
      element.height = Math.ceil(viewport.height * pixelRatio)
      render = source.render({
        canvas: element, viewport,
        transform: pixelRatio === 1 ? undefined : [pixelRatio, 0, 0, pixelRatio, 0, 0],
      })
      await render.promise
      if (active) setRendered({ page, failed: false })
    }).catch(() => {
      if (active) setRendered({ page, failed: true })
    })
    return () => {
      active = false
      render?.cancel()
    }
  }, [pdf, page, width])

  const current = rendered?.page === page ? rendered : undefined
  return (
    <div ref={host} className={thumbnail ? "relative h-full overflow-hidden" : "relative min-h-40 overflow-hidden"}>
      {!current && <p role="status" className="p-4 text-sm text-muted-foreground">Rendering page…</p>}
      {current?.failed && <p role="status" className="p-4 text-sm text-muted-foreground">Page preview unavailable. Open the PDF to read it.</p>}
      <canvas ref={canvas} role="img" aria-label={"PDF page " + page}
        className={current && !current.failed ? "block h-auto w-full" : "invisible absolute top-0 h-auto w-full"} />
    </div>
  )
}

function PageControls({ page, pageCount, selectPage }: {
  page: number; pageCount: number; selectPage: (page: number) => void
}) {
  return (
    <div className="flex items-center gap-1 rounded-md bg-foreground/90 px-1 py-0.5 text-white">
      <Button type="button" variant="ghost" size="icon-xs" aria-label="Previous PDF page" disabled={page <= 1}
        onClick={() => selectPage(page - 1)} className="hover:bg-white/20 hover:text-white">
        <ChevronLeft aria-hidden="true" />
      </Button>
      <span aria-live="polite" className="px-1 text-xs font-medium tabular-nums">{page} / {pageCount}</span>
      <Button type="button" variant="ghost" size="icon-xs" aria-label="Next PDF page" disabled={page >= pageCount}
        onClick={() => selectPage(page + 1)} className="hover:bg-white/20 hover:text-white">
        <ChevronRight aria-hidden="true" />
      </Button>
    </div>
  )
}

export default function SpecDocumentPreview({ projectId, file, sourceOnly, page, open, selectPage, expand, close }: {
  projectId: number; file?: DocumentVersion; sourceOnly?: boolean; page: number; open: boolean
  selectPage: (page: number) => void; expand: (trigger: HTMLElement) => void; close: () => void
}) {
  return (
    <section aria-labelledby="document-preview-title" id="document-preview" tabIndex={-1}
      className="surface space-y-3 p-4 sm:p-5">
      <h2 id="document-preview-title" className="flex items-center gap-2.5 text-lg font-semibold tracking-tight">
        <FileText aria-hidden="true" className="size-5 text-primary" /> Document Preview
      </h2>
      {file ? <PreviewFile key={file.id} projectId={projectId} file={file} sourceOnly={sourceOnly}
        page={page} open={open} selectPage={selectPage} expand={expand} close={close} />
        : <p className="text-sm text-muted-foreground">No PDF is linked to this revision.</p>}
    </section>
  )
}

function PreviewFile({ projectId, file, sourceOnly, page, open, selectPage, expand, close }: {
  projectId: number; file: DocumentVersion; sourceOnly?: boolean; page: number; open: boolean
  selectPage: (page: number) => void; expand: (trigger: HTMLElement) => void; close: () => void
}) {
  const [pdf, setPdf] = useState<PDFDocumentProxy>()
  const [failed, setFailed] = useState(false)
  const url = documentUrl(projectId, file.id)
  const pageCount = pdf?.numPages ?? file.page_count
  const currentPage = Math.max(1, Math.min(pageCount, page))
  const openUrl = documentUrl(projectId, file.id, currentPage)

  useEffect(() => {
    let active = true
    let task: PDFDocumentLoadingTask | undefined
    void Promise.all([import("pdfjs-dist"), import("pdfjs-dist/build/pdf.worker.min.mjs?url")]).then(async ([library, worker]) => {
      if (!active) return
      library.GlobalWorkerOptions.workerSrc = worker.default
      task = library.getDocument({ url })
      const loaded = await task.promise
      if (active) setPdf(loaded)
    }).catch(() => {
      if (active) setFailed(true)
    })
    return () => {
      active = false
      void task?.destroy().catch(() => undefined)
    }
  }, [url])

  const placeholder = (
    <p role="status" className="p-4 pr-24 text-sm text-muted-foreground">
      {failed ? "Preview unavailable. Open the PDF to read it." : "Loading PDF…"}
    </p>
  )
  const controls = <PageControls page={currentPage} pageCount={pageCount} selectPage={selectPage} />

  return (
    <>
      {sourceOnly && <p className="text-xs text-muted-foreground">Evidence source · {file.filename}</p>}
      <div className="relative aspect-[16/10] overflow-hidden rounded-xl border border-border bg-secondary/45 p-3 shadow-inner">
        <div className="h-full overflow-hidden rounded-sm border border-border bg-white shadow-sm">
          {pdf && !open ? <PdfPage pdf={pdf} page={currentPage} thumbnail /> : !pdf && placeholder}
        </div>
        <div className="absolute top-2.5 right-2.5">{controls}</div>
      </div>
      <div className="flex gap-2">
        <Button asChild variant="outline" size="lg" className="flex-1">
          <a href={openUrl} target="_blank" rel="noreferrer"><ExternalLink aria-hidden="true" /> Open PDF</a>
        </Button>
        <Button type="button" variant="outline" size="icon-lg" aria-label="Expand PDF preview"
          className="bg-card" onClick={(event) => expand(event.currentTarget)}>
          <Maximize aria-hidden="true" />
        </Button>
      </div>
      <Dialog.Root open={open} onOpenChange={(next) => { if (!next) close() }}>
        <Dialog.Portal>
          <Dialog.Overlay className="fixed inset-0 z-40 bg-foreground/50" />
          <Dialog.Content className="surface fixed inset-x-3 top-1/2 z-50 mx-auto flex max-h-[92dvh] max-w-4xl -translate-y-1/2 flex-col p-4 shadow-xl sm:inset-x-8 sm:p-5"
            onCloseAutoFocus={(event) => event.preventDefault()}>
            <div className="mb-3 flex items-start justify-between gap-3">
              <div className="min-w-0">
                <Dialog.Title className="text-lg font-semibold wrap-anywhere">{file.filename}</Dialog.Title>
                <Dialog.Description className="text-sm text-muted-foreground">PDF version {file.version}</Dialog.Description>
              </div>
              <Dialog.Close asChild>
                <Button type="button" variant="ghost" size="icon" aria-label="Close PDF preview"><X aria-hidden="true" /></Button>
              </Dialog.Close>
            </div>
            <div className="min-h-0 overflow-auto rounded-lg border border-border bg-secondary p-2 sm:p-4">
              {pdf ? <div className="mx-auto max-w-3xl bg-white"><PdfPage pdf={pdf} page={currentPage} /></div> : placeholder}
            </div>
            <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
              {controls}
              <Button asChild variant="outline"><a href={openUrl} target="_blank" rel="noreferrer">
                <ExternalLink aria-hidden="true" /> Open PDF
              </a></Button>
            </div>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </>
  )
}
