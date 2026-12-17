import { ArrowLeft, Building2, Clock3, Download, Ellipsis, Eye, FileText, Mail, Paperclip } from "lucide-react"
import { Dialog, DropdownMenu, Tabs } from "radix-ui"
import { useEffect, useState, type ReactNode } from "react"
import { linkClass, selectClass } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { currentPersonaId } from "@/persona"
import {
  documentDownloadUrl, documentUrl, itemVendorPath, projectItemSectionPath, projectRoot, requestJson, saveJson,
  type DecisionResponse, type DocumentVersion, type Draft, type Item, type RfqDetail, type Workspace,
} from "@/projectApi"
import { outreachStatus, type VendorOutreach } from "@/vendorOutreach"

const tabs = [
  { id: "compose", label: "Compose", icon: Mail },
  { id: "correspondence", label: "Correspondence", icon: Clock3 },
  { id: "details", label: "Details", icon: FileText },
] as const
export type RfqTab = typeof tabs[number]["id"]

const card = "surface min-w-0 p-4 sm:p-5"
export const rfqAttachmentLimit = 25 * 1024 * 1024

type SpecFile = { document: DocumentVersion; revision: number }

export function rfqSpecFiles(data: Workspace, items: { number: number; revision_id: number; document_version_ids?: number[] }[]) {
  const files = new Map<number, SpecFile>()
  for (const item of items) {
    const ids = item.document_version_ids ?? data.revisions.find((revision) => revision.id === item.revision_id)?.document_version_ids ?? []
    for (const id of ids) {
      const document = data.documents.find((entry) => entry.id === id)
      if (document && !files.has(id)) files.set(id, { document, revision: item.number })
    }
  }
  return Array.from(files.values())
}

export function fileSize(bytes: number) {
  if (bytes >= 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + " MB"
  return Math.max(1, Math.round(bytes / 1024)) + " KB"
}

export function PdfBadge() {
  return <span aria-hidden="true" className="inline-flex h-5 shrink-0 items-center rounded-sm bg-destructive-soft px-1.5 text-[10px] font-bold text-destructive">PDF</span>
}

export function RfqThreadSelector({ projectId, itemId, vendor, rfqId }: {
  projectId: number; itemId: number; vendor: VendorOutreach; rfqId: number
}) {
  if (vendor.threads.length < 2) return null
  const selected = vendor.threads.some((thread) => thread.id === rfqId)

  return (
    <label className="flex flex-wrap items-center gap-2 text-sm font-medium">
      <span>RFQ thread</span>
      <select value={selected ? rfqId : ""} className={selectClass + " max-w-md font-normal"}
        onChange={(event) => window.location.assign(itemVendorPath(projectId, itemId, vendor.id, Number(event.target.value)))}>
        {!selected && <option value="" disabled>Choose an RFQ thread</option>}
        {vendor.threads.map((thread) => (
          <option key={thread.id} value={thread.id}>{thread.subject} · {thread.contact_name || thread.contact_email} · {outreachStatus(thread)}</option>
        ))}
      </select>
    </label>
  )
}

export function RfqAttachmentPicker({ available, disabled, add }: {
  available: DocumentVersion[]; disabled: boolean; add: (ids: number[]) => void
}) {
  const [open, setOpen] = useState(false)
  const [selected, setSelected] = useState<number[]>([])
  const [query, setQuery] = useState("")
  const filtered = available.filter((entry) => (entry.filename + " " + entry.title).toLowerCase().includes(query.trim().toLowerCase()))

  return (
    <Dialog.Root open={open} onOpenChange={(value) => {
      if (value) {
        setQuery("")
        setSelected([])
      }
      setOpen(value)
    }}>
      <Dialog.Trigger asChild>
        <Button type="button" variant="outline" disabled={disabled} size="sm">
          <Paperclip aria-hidden="true" /> Add attachment
        </Button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-foreground/50" />
        <Dialog.Content className="floating-surface fixed top-1/2 left-1/2 z-50 max-h-[90dvh] w-[calc(100%-2rem)] max-w-lg -translate-x-1/2 -translate-y-1/2 space-y-4 overflow-y-auto rounded-panel p-5 text-foreground">
          <div>
            <Dialog.Title className="text-lg font-semibold">Add an attachment</Dialog.Title>
            <Dialog.Description className="mt-1 text-sm text-muted-foreground">Choose saved PDF versions from this project.</Dialog.Description>
          </div>
          {available.length > 0 && <Input type="search" aria-label="Search project PDFs" placeholder="Search PDFs" value={query}
            onChange={(event) => setQuery(event.target.value)} />}
          <div className="max-h-64 space-y-1 overflow-y-auto">
            {filtered.map((entry) => (
              <label key={entry.id} className="flex cursor-pointer items-center gap-3 rounded-lg px-2 py-2 hover:bg-secondary">
                <input type="checkbox" checked={selected.includes(entry.id)} className="accent-primary" onChange={(event) =>
                  setSelected((previous) => event.target.checked ? [...previous, entry.id] : previous.filter((id) => id !== entry.id))} />
                <PdfBadge />
                <span className="min-w-0 flex-1">
                  <span className="block text-sm font-medium wrap-anywhere">{entry.filename}</span>
                  <span className="block text-xs text-muted-foreground">Version {entry.version} · {fileSize(entry.size_bytes)}</span>
                </span>
              </label>
            ))}
            {filtered.length === 0 && <p className="py-2 text-sm text-muted-foreground">
              {available.length ? "No PDFs match your search." : "There are no other project PDFs to attach."}
            </p>}
          </div>
          <div className="flex justify-end gap-2">
            <Dialog.Close asChild><Button type="button" variant="outline">Cancel</Button></Dialog.Close>
            <Button type="button" disabled={!selected.length} onClick={() => {
              add(selected)
              setOpen(false)
            }}>Add {selected.length > 0 ? selected.length : ""} {selected.length === 1 ? "PDF" : "PDFs"}</Button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  )
}

const blockedReasons: Record<string, string> = {
  awaiting_evidence: "Confirm every mandatory requirement with evidence first.",
  superseded: "This vendor has a newer quote to review.",
  stale: "This quote covers an older spec revision.",
  reply_review: "Review the newer replies and record the current quote first.",
}

// Approve this vendor's quote from its RFQ page: one click when it's the recommendation, otherwise with a rationale.
function ApproveVendor({ projectId, itemId, rfqId }: { projectId: number; itemId: number; rfqId: number }) {
  const url = projectRoot(projectId) + "/items/" + itemId + "/decision-package"
  const [decision, setDecision] = useState<DecisionResponse>()
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string>()
  const load = () => requestJson<DecisionResponse>(url).then(setDecision).catch(() => setDecision(undefined))
  useEffect(() => { void load() }, [url])
  const offers = decision?.offers.filter((offer) => offer.rfq_id === rfqId) ?? []
  const offer = offers.find((entry) => entry.selected) ?? offers.find((entry) => entry.comparison.status === "eligible") ?? offers[0]
  const recommended = offer && decision?.decision.recommendation?.offer_id === offer.id
  const blocked = currentPersonaId() !== "procurement" ? "Only the procurement officer can approve vendors."
    : !decision ? "Loading quotes…"
      : !offer ? "No quote recorded from this vendor yet."
        : offer.selected ? "This vendor is approved."
          : blockedReasons[offer.comparison.status]
  const approve = async (body: Record<string, unknown>) => {
    if (!offer) return
    setBusy(true)
    setError(undefined)
    try {
      await saveJson(projectRoot(projectId) + "/offers/" + offer.id + "/select", body)
      setOpen(false)
      await load()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not approve this vendor.")
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="flex max-w-56 flex-col items-end gap-1 text-right">
      <Button disabled={busy || Boolean(blocked)} aria-describedby="rfq-approve-reason" onClick={() => {
        if (recommended) void approve({ decision_token: decision?.decision.token })
        else setOpen(true)
      }}>Approve vendor</Button>
      {(error || blocked) && <p id="rfq-approve-reason" className="text-xs text-muted-foreground">{error ?? blocked}</p>}
      <Dialog.Root open={open} onOpenChange={setOpen}>
        <Dialog.Portal>
          <Dialog.Overlay className="fixed inset-0 z-40 bg-foreground/50" />
          <Dialog.Content className="floating-surface fixed top-1/2 left-1/2 z-50 w-[calc(100%-2rem)] max-w-lg -translate-x-1/2 -translate-y-1/2 space-y-4 rounded-panel p-5 text-left text-foreground">
            <Dialog.Title className="text-lg font-semibold">Approve this vendor</Dialog.Title>
            <Dialog.Description className="text-sm text-muted-foreground">
              {offer?.comparison.status === "unmet" ? "This quote doesn't meet a mandatory requirement."
                : "This quote isn't the recommended one."} Say why you're choosing it.
            </Dialog.Description>
            <form className="space-y-3" onSubmit={(event) => {
              event.preventDefault()
              void approve({ rationale: new FormData(event.currentTarget).get("rationale") })
            }}>
              <Textarea name="rationale" rows={3} maxLength={4000} required aria-label="Selection rationale" />
              {error && <p className="text-sm text-destructive">{error}</p>}
              <div className="flex justify-end gap-2">
                <Dialog.Close asChild><Button type="button" variant="outline">Cancel</Button></Dialog.Close>
                <Button type="submit" disabled={busy}>Approve vendor</Button>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  )
}

export default function VendorRfqWorkspace({
  data, detail, item, vendor, draft, tab, setTab, panels, statusNote, toggleClosed, toggleBusy,
}: {
  data: Workspace; detail: RfqDetail; item: Item; vendor: VendorOutreach; draft?: Draft; tab: RfqTab
  setTab: (tab: RfqTab) => void; panels: Record<RfqTab, ReactNode>; statusNote: ReactNode
  toggleClosed: () => void; toggleBusy: boolean
}) {
  const projectId = data.project.id
  const { rfq } = detail
  const back = projectItemSectionPath(projectId, item.id, "rfqs")
  const latest = data.revisions.find((entry) => entry.item_id === item.id && entry.approved_at)
  const specItems = draft && (draft.kind === "rfq_draft" || draft.kind === "follow_up") ? draft.input.items
    : (detail.issues.find((issue) => issue.items.some((entry) => entry.item_id === item.id))?.items
      ?? (latest ? [{ ...latest, revision_id: latest.id }] : []))
  const files = rfqSpecFiles(data, specItems)
  const status = rfq.closed_at ? "Closed"
    : draft?.delivery_status === "queued" || draft?.delivery_status === "sending" ? "Sending"
      : draft?.delivery_status === "failed" ? "Send failed"
        : draft ? "Draft" : detail.issues.length ? "Issued" : rfq.gmail_thread_id ? "In correspondence" : "Preparing"

  return (
    <section aria-labelledby="vendor-rfq-title" className="space-y-4">
      <a href={back} className={linkClass + " inline-flex items-center gap-2 text-sm"}>
        <ArrowLeft aria-hidden="true" className="size-4" /> All vendors for this item
      </a>
      <header className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <h2 id="vendor-rfq-title" className="text-xl font-semibold tracking-tight wrap-anywhere">{rfq.company_name}</h2>
            <span className="status-badge">
              <span aria-hidden="true" className="size-1.5 rounded-full bg-current" /> {status}
            </span>
          </div>
          <p className="mt-1 text-sm text-muted-foreground wrap-anywhere">{rfq.subject}</p>
        </div>
        <ApproveVendor projectId={projectId} itemId={item.id} rfqId={rfq.id} />
        <DropdownMenu.Root>
          <DropdownMenu.Trigger asChild>
            <Button variant="outline" size="icon-sm" aria-label="RFQ actions"><Ellipsis aria-hidden="true" /></Button>
          </DropdownMenu.Trigger>
          <DropdownMenu.Portal>
            <DropdownMenu.Content align="end" sideOffset={5} className="menu-content">
              <DropdownMenu.Item asChild className="menu-item"><a href="https://mail.google.com/" target="_blank" rel="noreferrer">Open Gmail</a></DropdownMenu.Item>
              <DropdownMenu.Item className="menu-item" disabled={toggleBusy} onSelect={toggleClosed}>
                {rfq.closed_at ? "Reopen RFQ" : "Close RFQ"}
              </DropdownMenu.Item>
            </DropdownMenu.Content>
          </DropdownMenu.Portal>
        </DropdownMenu.Root>
      </header>
      <RfqThreadSelector projectId={projectId} itemId={item.id} vendor={vendor} rfqId={rfq.id} />
      {statusNote}
      <Tabs.Root value={tab} onValueChange={(value) => setTab(value as RfqTab)}
        className="grid min-w-0 items-start gap-4 min-[960px]:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <div className="min-w-0 space-y-4">
          <Tabs.List aria-label="RFQ sections" className="section-nav">
            {tabs.map(({ id, label, icon: Icon }) => (
              <Tabs.Trigger key={id} value={id} className="section-link">
                <Icon aria-hidden="true" className="hidden size-4 shrink-0 sm:block" /> <span>{label}</span>
              </Tabs.Trigger>
            ))}
          </Tabs.List>
          {tabs.map(({ id }) => (
            <Tabs.Content key={id} value={id} forceMount className="min-w-0 space-y-4 data-[state=inactive]:hidden">
              {panels[id]}
            </Tabs.Content>
          ))}
        </div>
        <aside aria-label="RFQ context" className="min-w-0 space-y-4 min-[960px]:pt-15">
          <section className={card}>
            <h3 className="mb-3 text-base font-semibold">Specification</h3>
            <div className="space-y-2">
              {files.map(({ document, revision }) => (
                <div key={document.id} className="flex min-w-0 items-center gap-2 rounded-lg border border-border/70 bg-background/50 px-2.5 py-2">
                  <PdfBadge />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-[11px] leading-snug font-semibold" title={document.filename}>{document.filename}</p>
                    <p className="text-xs text-muted-foreground">Revision {revision} · {fileSize(document.size_bytes)}</p>
                  </div>
                  <Button variant="ghost" size="icon-xs" asChild>
                    <a href={documentUrl(projectId, document.id)} target="_blank" rel="noreferrer" aria-label={"Preview " + document.filename}>
                      <Eye aria-hidden="true" />
                    </a>
                  </Button>
                  <Button variant="ghost" size="icon-xs" asChild>
                    <a href={documentDownloadUrl(projectId, document.id)} aria-label={"Download " + document.filename}><Download aria-hidden="true" /></a>
                  </Button>
                </div>
              ))}
              {files.length === 0 && <p className="text-sm text-muted-foreground">No PDFs are pinned to this specification.</p>}
            </div>
          </section>
          <section className={card}>
            <h3 className="mb-3 text-base font-semibold">Vendor</h3>
            <div className="flex items-start gap-3">
              <span className="grid size-10 shrink-0 place-items-center rounded-lg bg-secondary text-muted-foreground">
                <Building2 aria-hidden="true" className="size-5" />
              </span>
              <div className="min-w-0 space-y-0.5">
                <p className="text-sm font-semibold wrap-anywhere">{rfq.company_name}</p>
                {rfq.contact_name && <p className="text-sm text-muted-foreground wrap-anywhere">{rfq.contact_name}</p>}
                <a href={"mailto:" + rfq.contact_email}
                  className="block text-xs text-muted-foreground wrap-anywhere hover:text-primary hover:underline">
                  {rfq.contact_email}
                </a>
              </div>
            </div>
          </section>
        </aside>
      </Tabs.Root>
    </section>
  )
}
