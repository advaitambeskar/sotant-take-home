import { type OutreachAction, type Rfq } from "@/projectApi"

const actions = {
  retry_send: { label: "Retry send", priority: 0 },
  review_regret: { label: "Review regret email", priority: 1 },
  review_follow_up: { label: "Review follow-up", priority: 1 },
  review_quote: { label: "Review quote", priority: 2 },
  review_rfq: { label: "Review RFQ draft", priority: 3 },
}

export type VendorOutreach = {
  id: number
  name: string
  threads: Rfq[]
  defaultThread: Rfq
  lastActivity?: string
  replyDue?: string
  action?: OutreachAction
  status: string
}

const timestamp = (value?: string) => value ? Date.parse(value) : 0
const byRecent = (a: Rfq, b: Rfq) => timestamp(b.last_activity_at) - timestamp(a.last_activity_at) || b.id - a.id
const compareActions = (a: OutreachAction, b: OutreachAction) =>
  actions[a.kind].priority - actions[b.kind].priority || timestamp(a.created_at) - timestamp(b.created_at)

export const quoteProposalAnchor = (runId: number, index: number) => "quote-" + runId + "-" + index
export const actionAnchor = (action: OutreachAction) =>
  action.kind === "review_quote" ? quoteProposalAnchor(action.run_id, action.index) : "draft-" + action.draft_id

export function outreachStatus(rfq: Rfq) {
  if (rfq.next_action) return actions[rfq.next_action.kind].label
  if (rfq.sending) return "Sending"
  if (rfq.closed_at) return "Closed"
  if (rfq.awaiting_reply) return rfq.followup_issued ? "Awaiting reconfirmation" : "Awaiting vendor"
  if (rfq.replied_at) return "Reply received"
  return "Preparing RFQ"
}

export function vendorOutreach(rfqs: Rfq[]): VendorOutreach[] {
  const companies = new Map<string, Rfq[]>()
  for (const rfq of rfqs) {
    const company = rfq.company_name.trim().replace(/\s+/g, " ").toLowerCase()
    const key = company || "contact:" + rfq.vendor_id
    const threads = companies.get(key)
    if (threads) threads.push(rfq)
    else companies.set(key, [rfq])
  }
  return Array.from(companies.values(), (threads) => {
    threads.sort(byRecent)
    const representative = threads.reduce((first, thread) => thread.vendor_id < first.vendor_id ? thread : first)
    const actionable = threads.flatMap((thread) => thread.next_action ? [{ thread, action: thread.next_action }] : [])
      .sort((a, b) => compareActions(a.action, b.action) || a.thread.id - b.thread.id)[0]
    const defaultThread = actionable?.thread ?? threads[0]
    const statusThread = actionable?.thread ?? threads.find((thread) => thread.sending) ??
      threads.find((thread) => !thread.closed_at) ?? defaultThread
    const replyDue = threads.flatMap((thread) =>
      !thread.closed_at && thread.awaiting_reply && thread.deadline ? [thread.deadline] : []).sort()[0]
    return {
      id: representative.vendor_id,
      name: representative.company_name.trim().replace(/\s+/g, " ") || representative.contact_email,
      threads,
      defaultThread,
      lastActivity: threads[0].last_activity_at,
      replyDue,
      action: actionable?.action,
      status: outreachStatus(statusThread),
    }
  }).sort((a, b) => {
    if (a.action && b.action) return compareActions(a.action, b.action) || a.name.localeCompare(b.name) || a.id - b.id
    if (a.action || b.action) return a.action ? -1 : 1
    return timestamp(b.lastActivity) - timestamp(a.lastActivity) || a.name.localeCompare(b.name) || a.id - b.id
  })
}
