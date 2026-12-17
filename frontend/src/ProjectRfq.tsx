import { Bookmark, Ellipsis, Send, X } from "lucide-react"
import { DropdownMenu } from "radix-ui"
import { useCallback, useEffect, useState, type FormEvent } from "react"
import { ErrorNotice, Field, linkClass, panelClass, selectClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import NegotiationPanel from "@/NegotiationPanel"
import { EvidenceLink, SpecChanges, SpecFiles } from "@/ProjectSpecs"
import { QuoteProposalReview, RfqQuoteForm } from "@/ProjectOffers"
import VendorRfqWorkspace, {
  fileSize, PdfBadge, RfqAttachmentPicker, rfqAttachmentLimit, rfqSpecFiles, type RfqTab,
} from "@/VendorRfqWorkspace"
import {
  documentUrl, isLocalMailbox, projectItemPath, projectRoot, requestJson, saveJson, timeLabel,
  type Draft, type Message, type RfqDetail, type Workspace,
} from "@/projectApi"
import { actionAnchor, quoteProposalAnchor, type VendorOutreach } from "@/vendorOutreach"

function OutboundSelect({ messages, value, change }: {
  messages: Message[]; value: string; change: (value: string) => void
}) {
  const outbound = messages.filter((message) => message.direction === "outbound")
  if (!outbound.length) return null
  return (
    <Field label="Sent message">
      <select className={selectClass} value={value} onChange={(event) => change(event.target.value)}>
        <option value="">Record manually</option>
        {outbound.map((message) => (
          <option key={message.id} value={message.id}>{timeLabel(message.sent_at)} · {message.subject || "Outbound message"}</option>
        ))}
      </select>
    </Field>
  )
}

function IssuanceForm({ data, detail, itemId, collapsed, refresh }: {
  data: Workspace; detail: RfqDetail; itemId?: number; collapsed?: boolean; refresh: () => Promise<void>
}) {
  const owner = detail.rfq.item_id
  const approved = data.revisions.filter((record) => record.approved_at && (owner === null || owner === record.item_id))
  const defaultRevision = approved.find((record) => record.item_id === (owner ?? itemId))
  const [selected, setSelected] = useState<Record<number, string>>(
    defaultRevision ? { [defaultRevision.item_id]: String(defaultRevision.id) } : {},
  )
  const [sentMessage, setSentMessage] = useState("")
  const [sentAt, setSentAt] = useState("")
  const [notice, setNotice] = useState("")
  const action = useProjectAction(refresh)
  const revisionIds = Object.values(selected).filter(Boolean).map(Number)
  const base = projectRoot(data.project.id) + "/rfqs/" + detail.rfq.id

  if (!approved.length) return <p className="text-sm text-muted-foreground">Approve an item revision to prepare or record an RFQ.</p>

  return (
    <details className={panelClass} open={!collapsed && !detail.issues.length ? true : undefined}>
      <summary className="cursor-pointer font-medium">Issue an RFQ</summary>
      <div className="grid gap-3 sm:grid-cols-2">
        {data.items.filter((item) => approved.some((entry) => entry.item_id === item.id)).map((item) => (
          <Field key={item.id} label={item.name}>
            <select className={selectClass} value={selected[item.id] ?? ""} onChange={(event) =>
              setSelected({ ...selected, [item.id]: event.target.value })}>
              <option value="">{owner ? "Select a revision" : "Exclude item"}</option>
              {approved.filter((revision) => revision.item_id === item.id).map((revision) => (
                <option key={revision.id} value={revision.id}>Revision {revision.number}</option>
              ))}
            </select>
          </Field>
        ))}
        <OutboundSelect messages={detail.messages} value={sentMessage} change={setSentMessage} />
        {!sentMessage && <Field label="Sent time"><Input type="datetime-local" value={sentAt}
          onChange={(event) => setSentAt(event.target.value)} /></Field>}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" disabled={!revisionIds.length || action.busy} onClick={() => void action.run(async () => {
          await saveJson(base + "/draft", { revision_ids: revisionIds })
          setNotice("RFQ draft queued.")
        })}>Generate RFQ draft</Button>
        <Button disabled={!revisionIds.length || action.busy} onClick={() => void action.run(async () => {
          await saveJson(base + "/issues", {
            revision_ids: revisionIds, message_id: Number(sentMessage) || null,
            sent_at: sentAt ? new Date(sentAt).toISOString() : null,
          })
          setNotice("Issuance recorded.")
        })}>Record as issued</Button>
      </div>
      <ErrorNotice error={action.error} />
      {notice && <p role="status" className="text-sm text-muted-foreground">{notice}</p>}
    </details>
  )
}

const noAttachments: number[] = []

function DraftEditor({ draft, detail, data, compose, readOnly, refresh }: {
  draft: Draft; detail: RfqDetail; data: Workspace; compose?: boolean; readOnly?: boolean; refresh: () => Promise<void>
}) {
  const [subject, setSubject] = useState(draft.subject)
  const [body, setBody] = useState(draft.body)
  const savedExtras = draft.supplemental_document_version_ids ?? noAttachments
  const [extraIds, setExtraIds] = useState(savedExtras)
  const [outbound, setOutbound] = useState("")
  const [recording, setRecording] = useState(false)
  const [copied, setCopied] = useState(false)
  const [copyError, setCopyError] = useState("")
  const action = useProjectAction(refresh)
  const projectId = data.project.id
  const url = projectRoot(projectId) + "/drafts/" + draft.id
  const pending = draft.status === "ready" && !readOnly
  const delivering = draft.delivery_status === "queued" || draft.delivery_status === "sending"
  const status = readOnly && draft.status === "ready"
    ? (draft.delivery_status === "cancelled" ? "cancelled" : "outdated") : draft.status
  // Replies in an existing thread carry no spec attachments and can't be recorded as a new issuance.
  const clarification = draft.kind === "reply_follow_up" || draft.kind === "negotiation" || draft.kind === "regret"
  const replyLabel = draft.kind === "regret" ? "Regret email" : draft.kind === "negotiation" ? "Negotiation reply" : "Reply clarification"
  const threadSubject = detail.rfq.gmail_thread_id
    ? detail.messages.filter((message) => message.internet_message_id).at(-1)?.subject
    : undefined
  const dirty = subject !== draft.subject || body !== draft.body || extraIds.join(",") !== savedExtras.join(",")
  const changes = draft.input.items.filter((item) => "changes" in item).map((item) => ({
    ...item, document_version_ids: data.revisions.find((revision) => revision.id === item.revision_id)?.document_version_ids ?? [],
  }))
  const specs = draft.input.items.filter((item) => "requirements" in item)
  const pinnedFiles = clarification ? [] : rfqSpecFiles(data, draft.input.items).map((file) => file.document)
  const attachmentIds = pinnedFiles.map((file) => file.id)
  const extraFiles = extraIds.flatMap((id) => {
    const file = data.documents.find((document) => document.id === id)
    return file ? [file] : []
  })
  const allFiles = [...pinnedFiles, ...extraFiles]
  const oversize = allFiles.reduce((bytes, file) => bytes + file.size_bytes, 0) > rfqAttachmentLimit
  const editable = pending && !delivering && !action.busy
  const canSend = editable && !dirty && !oversize && draft.delivery_status !== "cancelled"

  async function copy() {
    setCopyError("")
    try {
      await navigator.clipboard.writeText(body)
      setCopied(true)
    } catch {
      setCopyError("Select and copy the message body.")
    }
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!editable || !dirty || (compose && oversize)) return
    void action.run(async () => {
      await saveJson(url, {
        edit_version: draft.edit_version, subject, body,
        ...(compose ? { supplemental_document_version_ids: extraIds } : {}),
      }, "PUT")
    })
  }

  function send() {
    void action.run(async () => { await saveJson(url + "/send", { edit_version: draft.edit_version }) })
  }

  function recordSent() {
    void action.run(async () => {
      await saveJson(url + "/sent", { edit_version: draft.edit_version, message_id: Number(outbound) || null })
    })
  }

  function dismiss() {
    void action.run(async () => { await saveJson(url + "/dismiss", { edit_version: draft.edit_version }) })
  }

  if (compose) {
    const available = data.documents.filter((file) => !attachmentIds.includes(file.id) && !extraIds.includes(file.id))
    const recipient = detail.rfq.contact_name ? detail.rfq.contact_name + " (" + detail.rfq.company_name + ")" : detail.rfq.contact_email
    return (
      <form id={"draft-" + draft.id} tabIndex={-1} className={panelClass + " scroll-mt-4 p-4 sm:p-[18px]"} onSubmit={save}>
        {clarification && <h2 className="text-sm font-semibold">{replyLabel}</h2>}
        {draft.kind === "follow_up" && <h2 className="text-sm font-semibold">Spec revision follow-up</h2>}
        <div className="grid min-w-0 grid-cols-[auto_minmax(0,1fr)] items-center gap-x-4 gap-y-2.5 text-sm sm:grid-cols-[4.1rem_minmax(0,1fr)]">
          <span className="font-medium text-muted-foreground">To</span>
          <div className="min-w-0">
            <span className="inline-block rounded-lg bg-secondary px-2.5 py-1.5 text-sm font-medium wrap-anywhere" title={detail.rfq.contact_email}>
              {recipient}
            </span>
          </div>
          <label htmlFor={"draft-subject-" + draft.id} className="font-medium text-muted-foreground">Subject</label>
          <Input id={"draft-subject-" + draft.id} className="h-8" value={threadSubject ?? subject}
            onChange={(event) => setSubject(event.target.value)} required maxLength={200}
            readOnly={!editable || Boolean(detail.rfq.gmail_thread_id)} />
        </div>
        <div className="flex min-w-0 flex-wrap items-start justify-between gap-2 sm:ml-[5.1rem]">
          {allFiles.length > 0 && <ul aria-label="Draft attachments" className="flex w-full min-w-0 flex-wrap gap-1.5 sm:w-auto sm:flex-1">
            {allFiles.map((file) => {
              const pinned = attachmentIds.includes(file.id)
              return (
                <li key={file.id} className="flex min-w-0 max-w-full items-center gap-2 rounded-lg bg-secondary px-2 py-1.5 text-xs">
                  <PdfBadge />
                  <a className="min-w-0 font-medium wrap-anywhere hover:text-primary hover:underline" title={file.filename}
                    href={documentUrl(projectId, file.id)} target="_blank" rel="noreferrer">{file.filename}</a>
                  <span className="shrink-0 text-muted-foreground">{fileSize(file.size_bytes)}</span>
                  {!pinned && <Button type="button" variant="ghost" size="icon-xs" className="size-5" disabled={!editable}
                    aria-label={"Remove " + file.filename} onClick={() => setExtraIds((ids) => ids.filter((id) => id !== file.id))}>
                    <X aria-hidden="true" />
                  </Button>}
                </li>
              )
            })}
          </ul>}
          <div className="ml-auto">
            <RfqAttachmentPicker available={available} disabled={!editable} add={(ids) => setExtraIds((previous) => [...previous, ...ids])} />
          </div>
        </div>
        <Textarea aria-label="Message body" className="h-[244px] min-h-44 field-sizing-fixed resize-y px-4 py-3 text-sm leading-normal"
          value={body} onChange={(event) => { setBody(event.target.value); setCopied(false) }}
          required maxLength={60000} rows={11} readOnly={!editable} />
        {changes.length > 0 && <SpecChanges projectId={projectId} documents={data.documents} items={changes} />}
        {Boolean(draft.result?.message_ids?.length) && <p className="flex flex-wrap gap-2 text-sm">
          Prior replies
          {draft.result?.message_ids?.map((id) => <a key={id} className={linkClass} href={"#message-" + id}>Message {id}</a>)}
        </p>}
        {recording && <div className="space-y-2 rounded-lg border border-border p-3">
          <OutboundSelect messages={detail.messages} value={outbound} change={setOutbound} />
          <Button type="button" variant="outline" size="sm" disabled={!editable || dirty} onClick={recordSent}>Record as sent</Button>
        </div>}
        {delivering && <p role="status" className="text-sm text-muted-foreground">
          {isLocalMailbox(detail.rfq.contact_email) ? "Sending to the demo mailbox"
            : draft.delivery_status === "queued" ? "Queued for Gmail" : "Confirming Gmail delivery"}
        </p>}
        {copied && <p role="status" className="text-sm text-muted-foreground">Message copied.</p>}
        <ErrorNotice error={action.error || copyError || draft.delivery_error || (oversize ? "Gmail attachments must total 25 MB or less." : "")} />
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-2.5">
          <div className="flex items-center gap-1.5">
            <Button type="submit" variant="outline" disabled={!editable || !dirty || oversize}>
              <Bookmark aria-hidden="true" /> Save draft
            </Button>
            <DropdownMenu.Root>
              <DropdownMenu.Trigger asChild>
                <Button type="button" size="icon-sm" variant="ghost" aria-label="More draft actions"><Ellipsis aria-hidden="true" /></Button>
              </DropdownMenu.Trigger>
              <DropdownMenu.Portal>
                <DropdownMenu.Content align="start" sideOffset={5} className="menu-content">
                  <DropdownMenu.Item className="menu-item" onSelect={() => void copy()}>Copy message</DropdownMenu.Item>
                  {!clarification && <DropdownMenu.Item className="menu-item" disabled={!editable || dirty}
                    onSelect={() => setRecording(!recording)}>Record as sent</DropdownMenu.Item>}
                  <DropdownMenu.Item className="menu-item" disabled={!editable} onSelect={dismiss}>Dismiss draft</DropdownMenu.Item>
                </DropdownMenu.Content>
              </DropdownMenu.Portal>
            </DropdownMenu.Root>
          </div>
          <div className="flex flex-wrap items-center justify-end gap-2">
            {dirty && <span className="text-xs text-muted-foreground">Save changes before sending.</span>}
            <Button type="button" className="min-w-32" disabled={!canSend} onClick={send}>
              <Send aria-hidden="true" /> {draft.delivery_status === "failed" ? "Retry send" : draft.kind === "rfq_draft" ? "Send RFQ" : draft.kind === "regret" ? "Approve and send" : "Send reply"}
            </Button>
          </div>
        </div>
      </form>
    )
  }

  return (
    <details id={"draft-" + draft.id} tabIndex={-1} className={panelClass + " scroll-mt-4"} open={pending ? true : undefined}>
      <summary className="cursor-pointer font-medium">
        {clarification ? replyLabel : draft.kind === "follow_up" ? "Spec revision follow-up" : "RFQ draft"} · {status}
      </summary>
      {changes.length > 0 && <SpecChanges projectId={projectId} documents={data.documents} items={changes} />}
      {!clarification && specs.length > 0 && <div className="space-y-2 text-sm">
        {specs.map((item) => (
          <div key={item.item_id}>
            <p className="font-medium"><a className={linkClass}
              href={projectItemPath(projectId, item.item_id, item.revision_id)}>{item.item_name}</a> · Rev {item.number}</p>
          </div>
        ))}
        <div className="space-y-1">
          <p className="font-medium">Specification PDF attachments</p>
          {attachmentIds.length > 0
            ? <SpecFiles projectId={projectId} documents={data.documents} versionIds={attachmentIds} />
            : <p className="text-muted-foreground">No specification PDFs selected on the approved revisions.</p>}
        </div>
      </div>}
      {extraIds.length > 0 && <div className="space-y-1 text-sm">
        <p className="font-medium">Supplemental attachments</p>
        <SpecFiles projectId={projectId} documents={data.documents} versionIds={extraIds} />
      </div>}
      {Boolean(draft.result?.message_ids?.length) && <p className="flex flex-wrap gap-2 text-sm">
        Prior replies
        {draft.result?.message_ids?.map((id) => <a key={id} className={linkClass} href={"#message-" + id}>Message {id}</a>)}
      </p>}
      {draft.kind === "rfq_draft" && pending && <p className="text-sm text-muted-foreground">
        Sending starts Gmail monitoring and schedules one reminder after 72 hours without a reply.
      </p>}
      {delivering && <p role="status" className="text-sm">{isLocalMailbox(detail.rfq.contact_email) ? "Sending to the demo mailbox"
            : draft.delivery_status === "queued" ? "Queued for Gmail" : "Confirming Gmail delivery"}</p>}
      <form className="space-y-3" onSubmit={save}>
        <Field label="Subject"><Input value={threadSubject ?? subject} onChange={(event) => setSubject(event.target.value)}
          required maxLength={200} readOnly={!pending || delivering || Boolean(detail.rfq.gmail_thread_id)} /></Field>
        <Field label="Message body"><Textarea value={body} onChange={(event) => {
          setBody(event.target.value)
          setCopied(false)
        }} required maxLength={60000} rows={8} readOnly={!pending || delivering} /></Field>
        {pending && !delivering && (
          <>
            {!clarification && <OutboundSelect messages={detail.messages} value={outbound} change={setOutbound} />}
            <div className="flex flex-wrap gap-2">
              <Button size="sm" type="submit" disabled={!dirty || action.busy}>Save draft</Button>
              <Button size="sm" type="button" disabled={!canSend} onClick={send}>
                {draft.delivery_status === "failed" ? "Retry send via Gmail" : draft.kind === "regret" ? "Approve and send" : "Send via Gmail"}</Button>
              <Button size="sm" type="button" variant="outline" onClick={() => void copy()}>{copied ? "Copied" : "Copy body"}</Button>
              <Button size="sm" asChild variant="outline"><a href="https://mail.google.com/" target="_blank" rel="noreferrer">Open Gmail</a></Button>
              {!clarification && <Button size="sm" type="button" variant="outline" disabled={dirty || action.busy} onClick={recordSent}>Record as sent</Button>}
              <Button size="sm" type="button" variant="ghost" disabled={action.busy} onClick={dismiss}>Dismiss draft</Button>
            </div>
          </>
        )}
        <ErrorNotice error={action.error || copyError || draft.delivery_error || ""} />
      </form>
    </details>
  )
}

/** The new part of an email: drops the quoted thread that mail clients append below a reply. */
function replyText(body: string) {
  const lines = body.replace(/\r\n/g, "\n").split("\n")
  const cut = lines.findIndex((line) => /^On .+wrote:$/.test(line.trim()) || line.trimStart().startsWith(">")
    || /^-{2,}\s*Original Message/i.test(line.trim()))
  return (cut > 0 ? lines.slice(0, cut) : lines).join("\n").trim()
}

function ThreadMessage({ message, vendor, latest, saving, savePdf }: {
  message: Message; vendor: string; latest: boolean; saving: boolean; savePdf: (attachmentId: string) => void
}) {
  const inbound = message.direction === "inbound"
  const text = replyText(message.body)
  const long = text.length > 320 || text.split("\n").length > 6
  const [expanded, setExpanded] = useState(latest)
  const pdfs = message.attachments.filter((entry) => entry.mime_type === "application/pdf" || entry.name.toLowerCase().endsWith(".pdf"))
  return (
    <li id={"message-" + message.id} tabIndex={-1} className={"flex scroll-mt-4 " + (inbound ? "justify-start" : "justify-end")}>
      <article className={"w-full max-w-[85%] space-y-2 rounded-2xl border border-border px-4 py-3 text-sm "
        + (inbound ? "bg-card" : "bg-secondary")}>
        <header className="flex items-baseline justify-between gap-3">
          <span className="font-medium wrap-anywhere">{inbound ? vendor : "You"}</span>
          <time dateTime={message.sent_at} className="shrink-0 text-xs text-muted-foreground">{timeLabel(message.sent_at)}</time>
        </header>
        <p className={"whitespace-pre-wrap wrap-anywhere " + (long && !expanded ? "line-clamp-4" : "")}>{text || message.body}</p>
        {long && <button type="button" className="text-xs font-medium text-primary" onClick={() => setExpanded(!expanded)}>
          {expanded ? "Show less" : "Show more"}</button>}
        {pdfs.map((entry) => <div key={entry.id} className="flex flex-wrap items-center gap-2 text-xs">
          <span className="rounded-md bg-background px-2 py-1 wrap-anywhere">{entry.name}</span>
          <Button size="sm" variant="ghost" disabled={saving} onClick={() => savePdf(entry.id)}>Save to project</Button>
        </div>)}
      </article>
    </li>
  )
}

function Correspondence({ detail, projectId, showMessageForm, refresh }: {
  detail: RfqDetail; projectId: number; showMessageForm: boolean; refresh: () => Promise<void>
}) {
  const base = projectRoot(projectId) + "/rfqs/" + detail.rfq.id
  const action = useProjectAction(refresh)
  const searchAction = useProjectAction()
  const [threads, setThreads] = useState<{ id: string; snippet: string }[] | null>(null)
  const [nextPage, setNextPage] = useState<string | null>(null)
  const [notice, setNotice] = useState("")

  function search(page?: string) {
    void searchAction.run(async () => {
      const query = page ? "?page=" + encodeURIComponent(page) : ""
      const searchResult = await requestJson<{ items: { id: string; snippet: string }[]; next_page_token: string | null }>(
        base + "/gmail/threads" + query,
      )
      setThreads((current) => page ? [...(current ?? []), ...searchResult.items] : searchResult.items)
      setNextPage(searchResult.next_page_token)
    })
  }

  function addMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const fields = Object.fromEntries(new FormData(form))
    void action.run(async () => {
      await saveJson(base + "/messages", { ...fields, sent_at: new Date(String(fields.sent_at)).toISOString() })
      form.reset()
    })
  }

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="font-semibold">Emails</h3>
        {detail.rfq.gmail_thread_id ? (
          <Button size="sm" variant="ghost" disabled={action.busy} onClick={() => void action.run(async () => {
            const result = await saveJson<{ imported: number }>(base + "/gmail/refresh", {})
            setNotice(result.imported ? result.imported + " new messages." : "Up to date.")
          })}>Refresh</Button>
        ) : !detail.rfq.contact_email.trim().toLowerCase().endsWith(".invalid") && (
          <Button size="sm" variant="ghost" disabled={searchAction.busy} onClick={() => search()}>Find Gmail thread</Button>
        )}
      </div>
      <ErrorNotice error={action.error || searchAction.error} />
      {notice && <p role="status" className="text-sm text-muted-foreground">{notice}</p>}
      {!detail.rfq.gmail_thread_id && threads && (
        <div className={panelClass}>
          {threads.length === 0 && <p className="text-sm text-muted-foreground">No conversations found for this vendor.</p>}
          {threads.map((thread) => (
            <div key={thread.id} className="flex flex-wrap items-center justify-between gap-2 text-sm">
              <p className="min-w-0 flex-1 wrap-anywhere">{thread.snippet || thread.id}</p>
              <Button size="sm" variant="outline" disabled={action.busy} onClick={() => void action.run(async () => {
                await saveJson(base + "/gmail", { thread_id: thread.id }, "PUT")
                setThreads(null)
              })}>Link thread</Button>
            </div>
          ))}
          {nextPage && <Button size="sm" variant="outline" onClick={() => search(nextPage)}>More conversations</Button>}
        </div>
      )}
      {detail.messages.length === 0 && <p className="text-sm text-muted-foreground">No messages yet.</p>}
      {detail.messages.length > 0 && <ol aria-label="Email thread" className="space-y-3">
        {detail.messages.map((message) => (
          <ThreadMessage key={message.id} message={message} vendor={detail.rfq.company_name}
            latest={message.id === detail.messages.at(-1)?.id} saving={action.busy}
            savePdf={(attachmentId) => void action.run(async () => {
              await saveJson(base + "/messages/" + message.id + "/attachments/" + encodeURIComponent(attachmentId), {})
              setNotice("PDF saved to the project.")
            })} />
        ))}
      </ol>}
      {showMessageForm && (
        <details className={panelClass}>
          <summary className="cursor-pointer text-sm font-medium">Log a message</summary>
          <form onSubmit={addMessage} className="space-y-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Direction">
                <select name="direction" className={selectClass}><option value="inbound">Vendor reply</option><option value="outbound">Sent message</option></select>
              </Field>
              <Field label="Message time"><Input name="sent_at" type="datetime-local" required /></Field>
              <Field label="Sender"><Input name="sender" maxLength={200} /></Field>
              <Field label="Message subject"><Input name="subject" maxLength={200} /></Field>
            </div>
            <Field label="Message text"><Textarea name="body" rows={4} required maxLength={60000} /></Field>
            <Button size="sm" type="submit" disabled={action.busy}>Save message</Button>
          </form>
        </details>
      )}
    </section>
  )
}

export default function ProjectRfq({ data, rfqId, itemId, focusedVendor, refresh }: {
  data: Workspace; rfqId: number; itemId?: number; focusedVendor?: VendorOutreach; refresh: () => Promise<void>
}) {
  const [detail, setDetail] = useState<RfqDetail | null>(null)
  const [error, setError] = useState("")
  const [hash, setHash] = useState(() => window.location.hash.slice(1))
  const [tabSelection, setTabSelection] = useState<RfqTab>()
  const [draftSelection, setDraftSelection] = useState<number>()
  const projectId = data.project.id
  const base = projectRoot(projectId) + "/rfqs/" + rfqId
  const revisionStamp = data.revisions.map(({ id, approved_at }) => id + "/" + approved_at).join(",")
  const rfqRuns = data.runs.filter((run) => run.rfq_id === rfqId)
  const runStamp = rfqRuns.map((run) => run.id + "/" + run.status).join(",")
  const summary = data.rfqs.find((rfq) => rfq.id === rfqId)
  const nextActionAnchor = summary?.next_action && actionAnchor(summary.next_action)
  const delivering = detail?.drafts.some((draft) => draft.delivery_status === "queued" || draft.delivery_status === "sending")
  const local = detail ? isLocalMailbox(detail.rfq.contact_email) : false
  const localPending = local && (detail?.negotiations.some((entry) => !entry.paused && entry.status === "awaiting_vendor")
    || Boolean(detail?.issues.length && !detail.messages.some((message) => message.direction === "inbound")))
  const watching = Boolean(detail && !detail.rfq.closed_at && (detail.rfq.gmail_thread_id || localPending))
  const loaded = detail !== null
  const vendorView = Boolean(focusedVendor)
  const drafts = detail?.drafts.filter((draft) => !vendorView || draft.input.items.some((item) => item.item_id === itemId)) ?? []
  const activeDrafts = vendorView ? drafts.filter((draft) => detail?.active_draft_ids.includes(draft.id)) : []
  const anchoredDraft = hash.startsWith("draft-") ? drafts.find((draft) => "draft-" + draft.id === hash) : undefined
  const focusedDraft = activeDrafts.find((draft) => draft.id === draftSelection)
    ?? activeDrafts.find((draft) => draft.id === anchoredDraft?.id)
    ?? activeDrafts.find((draft) => "draft-" + draft.id === nextActionAnchor)
    ?? activeDrafts[0]
  const hasCorrespondence = Boolean(detail?.issues.length || detail?.messages.length || detail?.rfq.gmail_thread_id || detail?.rfq.closed_at)
  let defaultTab: RfqTab = focusedDraft || !hasCorrespondence ? "compose" : "correspondence"
  if (/^(quote-|message-)/.test(hash)) defaultTab = "correspondence"
  if (anchoredDraft) defaultTab = activeDrafts.includes(anchoredDraft) ? "compose" : "details"
  const tab = tabSelection ?? defaultTab

  function selectTab(value: RfqTab) {
    if (hash) {
      if (anchoredDraft && activeDrafts.includes(anchoredDraft) && draftSelection === undefined) setDraftSelection(anchoredDraft.id)
      window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search)
      setHash("")
    }
    setTabSelection(value)
  }

  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      const result = await requestJson<RfqDetail>(base, { signal })
      if (!signal?.aborted) { setDetail(result); setError("") }
    } catch (failure) {
      if (!signal?.aborted) setError(failure instanceof Error ? failure.message : "Could not load the RFQ.")
    }
  }, [base])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load, runStamp, revisionStamp, nextActionAnchor, summary?.sending, summary?.last_activity_at])

  useEffect(() => {
    function updateHash() {
      setHash(window.location.hash.slice(1))
      setTabSelection(undefined)
      setDraftSelection(undefined)
    }
    window.addEventListener("hashchange", updateHash)
    return () => window.removeEventListener("hashchange", updateHash)
  }, [])

  useEffect(() => {
    if (!loaded || !hash || (vendorView && tabSelection)) return
    const frame = window.requestAnimationFrame(() => {
      const target = document.getElementById(hash)
      if (!target) return
      for (let element: HTMLElement | null = target; element; element = element.parentElement) {
        if (element instanceof HTMLDetailsElement) element.open = true
      }
      target.scrollIntoView()
      target.focus({ preventScroll: true })
    })
    return () => window.cancelAnimationFrame(frame)
  }, [loaded, hash, tab, tabSelection, vendorView, focusedDraft?.id])

  useEffect(() => {
    if (!watching && !delivering) return
    const controller = new AbortController()
    const interval = window.setInterval(() => void load(controller.signal), delivering || localPending ? 1000 : 15000)
    return () => {
      controller.abort()
      window.clearInterval(interval)
    }
  }, [load, watching, delivering, localPending])

  async function reload() {
    await Promise.all([load(), refresh()])
  }
  const action = useProjectAction(reload)

  if (!detail) return error ? <ErrorNotice error={error} /> : <p role="status" className="text-sm">Loading RFQ…</p>

  const pastDrafts = drafts.filter((draft) => !activeDrafts.includes(draft))
  const issues = detail.issues.filter((issue) => !vendorView || issue.items.some((item) => item.item_id === itemId))
  const proposals = detail.quote_proposals.filter((proposal) => !vendorView || proposal.offer.item_id === itemId)
  const quotePending = rfqRuns.some((run) => run.kind === "extract_quote" && (run.status === "queued" || run.status === "running"))
  const showQuoteReview = proposals.length > 0 || quotePending
  const correspondence = <Correspondence detail={detail} projectId={projectId} showMessageForm={!vendorView} refresh={reload} />
  const negotiationPanel = <NegotiationPanel projectId={projectId} negotiations={detail.negotiations} refresh={reload} />
  const toggleClosed = () => void action.run(async () => {
    await saveJson(base, { closed: !detail.rfq.closed_at }, "PATCH")
  })
  const statusNote = <>
    <ErrorNotice error={error || action.error || detail.rfq.mail_error || detail.reminder?.error || ""} />
    {localPending && !delivering && <p role="status" className="text-sm text-muted-foreground">Waiting for the simulated vendor…</p>}
    {detail.reminder?.status === "sent" && <p className="text-sm text-muted-foreground">Automatic reminder sent.</p>}
  </>
  const quoteReview = showQuoteReview && <div id="quote-review" tabIndex={-1} className={panelClass + " scroll-mt-4"}>
    <h3 className="font-medium">Quote review</h3>
    {quotePending && <p role="status" className="text-sm text-muted-foreground">Extracting quote…</p>}
    {proposals.map((proposal) => <QuoteProposalReview key={quoteProposalAnchor(proposal.run_id, proposal.index)}
      projectId={projectId} proposal={proposal} refresh={reload}
      itemName={data.items.find((item) => item.id === proposal.offer.item_id)?.name ?? "item " + proposal.offer.item_id}
      messageHref={proposal.message_id ? "#message-" + proposal.message_id : undefined} />)}
  </div>
  const pastDraftHistory = pastDrafts.length > 0 && <details className={panelClass} open={!vendorView ? true : undefined}>
    <summary className="cursor-pointer font-medium">{vendorView ? "Past drafts" : "Drafts"}</summary>
    {pastDrafts.map((draft) => <DraftEditor key={draft.id + "-" + draft.edit_version} draft={draft}
      detail={detail} data={data} readOnly={vendorView} refresh={reload} />)}
  </details>
  const replyReviews = detail.reply_reviews.length > 0 && <details className={panelClass} open={!vendorView ? true : undefined}>
    <summary className="cursor-pointer font-medium">What vendors reported</summary>
    {detail.reply_reviews.map((review) => (
      <div key={review.id} className={panelClass}>
        <a className={linkClass + " text-sm"} href={"#message-" + review.message_id}>View original reply</a>
        {review.result && <>
          <p className="text-sm whitespace-pre-wrap wrap-anywhere">{review.result.summary}</p>
          <ul className="space-y-2 text-sm">
            {review.result.facts.map((fact, index) => <li key={index}>
              <p>{fact.information}</p>
              <p className="text-muted-foreground">“{fact.excerpt}”{fact.attachment && " · " + fact.attachment + " p. " + fact.page}</p>
            </li>)}
          </ul>
          {review.result.unread_attachments.length > 0 && <p className="text-sm text-muted-foreground">
            Review these attachments for additional details. {review.result.unread_attachments.join(", ")}
          </p>}
        </>}
        {(review.status === "queued" || review.status === "running") && <p className="text-sm">Reviewing reply…</p>}
        <ErrorNotice error={review.error || ""} />
        {review.status === "failed" && <Button variant="outline" size="sm" disabled={action.busy}
          onClick={() => void action.run(async () => {
            await saveJson(projectRoot(projectId) + "/runs/" + review.id + "/retry", {})
          })}>Retry reply review</Button>}
      </div>
    ))}
  </details>
  const issuedSpecs = issues.length > 0 && <details className={panelClass} open={!vendorView ? true : undefined}>
    <summary className="cursor-pointer font-medium">Issued specifications</summary>
    {issues.map((issue) => (
      <details className={panelClass} key={issue.id}>
        <summary className="cursor-pointer text-sm font-medium">{timeLabel(issue.sent_at)} · {issue.recipient}</summary>
        {issue.message_id && <a className={linkClass + " text-sm"} href={"#message-" + issue.message_id}>Sent message</a>}
        {issue.items.filter((item) => !vendorView || item.item_id === itemId).map((item) => (
          <div className="space-y-1 text-sm" key={item.item_id}>
            <p className="font-medium"><a className={linkClass}
              href={projectItemPath(projectId, item.item_id, item.revision_id)}>{item.item_name}</a> · Rev {item.number}</p>
            <SpecFiles projectId={projectId} documents={data.documents} versionIds={item.document_version_ids ?? []} />
            <ul className="list-disc space-y-1 pl-5">
              {item.requirements.map((entry) => <li key={entry.id}>{entry.text}{" "}
                <EvidenceLink projectId={projectId} documents={data.documents} requirement={entry} />
              </li>)}
            </ul>
          </div>
        ))}
      </details>
    ))}
  </details>
  const issuanceForm = !detail.rfq.closed_at && <IssuanceForm data={data} detail={detail} itemId={itemId} collapsed={vendorView} refresh={reload} />
  const item = data.items.find((entry) => entry.id === itemId)

  if (focusedVendor && item) {
    return <VendorRfqWorkspace data={data} detail={detail} item={item} vendor={focusedVendor} draft={focusedDraft}
      tab={tab} setTab={selectTab} statusNote={statusNote} toggleClosed={toggleClosed} toggleBusy={action.busy}
      panels={{
        compose: focusedDraft ? <>
          {activeDrafts.length > 1 && <Field label="Active draft">
            <select className={selectClass} value={focusedDraft.id} onChange={(event) => setDraftSelection(Number(event.target.value))}>
              {activeDrafts.map((draft) => <option key={draft.id} value={draft.id}>{draft.subject}</option>)}
            </select>
          </Field>}
          <DraftEditor key={focusedDraft.id + "-" + focusedDraft.edit_version} draft={focusedDraft}
            detail={detail} data={data} compose refresh={reload} />
        </> : <section className={panelClass}>
          <h3 className="font-semibold">{detail.rfq.closed_at ? "This RFQ is closed" : "Prepare an RFQ"}</h3>
          {issuanceForm}
        </section>,
        correspondence: <>{negotiationPanel}{quoteReview}{correspondence}</>,
        details: <>
          <section className={panelClass}>
            <h3 className="font-semibold">{detail.rfq.subject}</h3>
            {detail.rfq.deadline && <p className="text-sm text-muted-foreground">Reply due {detail.rfq.deadline}</p>}
            {focusedDraft && issuanceForm}
          </section>
          {pastDraftHistory}
          {issuedSpecs}
        </>,
      }} />
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold wrap-anywhere">{detail.rfq.subject}</h2>
          <p className="text-sm text-muted-foreground wrap-anywhere">{detail.rfq.company_name} · {detail.rfq.contact_email}
            {detail.rfq.deadline ? " · Due " + detail.rfq.deadline : ""}</p>
        </div>
        <Button size="sm" variant="outline" disabled={action.busy} onClick={toggleClosed}>
          {detail.rfq.closed_at ? "Reopen RFQ" : "Close RFQ"}
        </Button>
      </div>
      {statusNote}
      {negotiationPanel}
      {showQuoteReview && (
        <section aria-label="Open actions" className="space-y-3">
          <h3 className="font-semibold">Open actions</h3>
          {quoteReview}
        </section>
      )}
      {issuanceForm}
      {pastDraftHistory}
      {replyReviews}
      {issuedSpecs}
      {!vendorView && issues.length > 0 && <RfqQuoteForm data={data} detail={detail} refresh={reload} />}
      {correspondence}
    </div>
  )
}
