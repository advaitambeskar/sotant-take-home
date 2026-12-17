import { withPersona } from "@/persona"

export type ProjectSummary = { id: number; name: string; created_at: string }
export type Project = ProjectSummary & {
  description: string
  default_need_by: string | null
  default_min_warranty_months: number | null
  target_discount_pct: number | string
  max_negotiation_rounds: number
}
type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue }
export type TargetField = "target_unit_price" | "walk_away_unit_price" | "need_by" | "min_warranty_months"
export type TargetSource = "officer" | "spec" | "project_default" | "derived"
export type TargetEvidence = {
  field: string; value: string; currency: string; excerpt: string; page: number; document_version_id: number
}
export type Item = {
  closed_at?: string | null
  id: number
  name: string
  reference: string
  quantity: string
  attributes: Record<string, JsonValue>
  target_unit_price: number | string | null
  walk_away_unit_price: number | string | null
  target_currency: string
  need_by: string | null
  min_warranty_months: number | null
  targets_source: Partial<Record<TargetField, TargetSource>>
  targets_evidence: TargetEvidence[]
}
export type DocumentVersion = {
  id: number
  document_id: number
  title: string
  version: number
  filename: string
  page_count: number
  size_bytes: number
}
export type Requirement = {
  id: string | null
  text: string
  mandatory: boolean
  document_version_id: number | null
  page: number | null
  excerpt: string
}
export type Revision = {
  id: number
  item_id: number
  number: number
  requirements: Requirement[]
  document_version_ids: number[]
  edit_version: number
  created_at: string
  updated_at: string | null
  approved_at: string | null
  approved_by: string | null
}
export type Vendor = { vendor_id: number; company_name: string; contact_name: string; contact_email: string }
export type VendorSelectionEvidence = {
  reason?: string | null
  capability_fit?: "strong" | "plausible" | null
  evidence: { label: string; text: string }[]
  source_url?: string
  source_sheet?: string
  source_row?: number
  preference_facts?: PreferenceFacts
  preference_criteria?: PreferenceCriterion[]
  open_requirements?: string[]
  open_mandatory_requirements?: string[]
  revision_number?: number | null
}
export type OutreachAction = { created_at: string } & (
  | { kind: "retry_send" | "review_regret" | "review_follow_up" | "review_rfq"; draft_id: number }
  | { kind: "review_quote"; run_id: number; index: number }
)
export type Rfq = Omit<Vendor, "vendor_id"> & {
  item_id: number | null
  id: number
  vendor_id: number
  item_ids?: number[]
  subject: string
  deadline: string | null
  gmail_thread_id: string | null
  mail_error: string | null
  refreshed_at: string | null
  closed_at: string | null
  issued_at?: string | null
  followup_issued?: boolean
  replied_at?: string | null
  ready_drafts?: number
  awaiting_reply?: boolean
  last_activity_at?: string
  sending?: boolean
  next_action?: OutreachAction | null
  selection_evidence?: VendorSelectionEvidence
}
export type IssuedItem = {
  item_id: number; item_name: string; revision_id: number; number: number; requirements: Requirement[]
  document_version_ids?: number[]
}
export type ItemChange = {
  item_id: number
  item_name: string
  previous_id: number
  previous_number: number
  revision_id: number
  number: number
  document_version_ids?: number[]
  documents_changed?: boolean
  changes: { id: string; before: Requirement | null; after: Requirement | null }[]
}
export type Impact = { rfq_id: number; company_name: string; subject: string; items: ItemChange[] }
export type Issue = { id: number; sent_at: string; recipient: string; message_id: number | null; items: IssuedItem[] }
export type Message = {
  id: number
  direction: "inbound" | "outbound"
  sender: string
  subject: string
  body: string
  sent_at: string
  internet_message_id: string | null
  attachments: { id: string; name: string; mime_type: string }[]
}
export type Draft = {
  id: number
  kind: "follow_up" | "rfq_draft" | "reply_follow_up" | "negotiation" | "regret"
  status: "ready" | "dismissed" | "superseded" | "sent"
  subject: string
  body: string
  edit_version: number
  supplemental_document_version_ids?: number[]
  input: { items: (IssuedItem | ItemChange)[] }
  result: { message_ids?: number[] } | null
  delivery_status: "queued" | "sending" | "sent" | "failed" | "cancelled" | null
  delivery_error: string | null
}
type ReplyResult = {
  summary: string
  facts: { information: string; excerpt: string; attachment: string | null; page: number | null }[]
  questions: string[]
  unread_attachments: string[]
}
export type NegotiationTerms = {
  unit_price: string | null
  currency: string | null
  lead_time_days: number | null
  warranty_months: number | null
  validity_days: number | null
}
export type NegotiationLimits = {
  currency: string
  target_unit_price: string | null
  walk_away_unit_price: string | null
  need_by: string | null
  min_warranty_months: number | null
  max_rounds: number
}
export type GuardrailResult = { check: string; passed: boolean; detail: string }
export type NegotiationTurn = {
  id: number
  round: number
  action: "ask" | "counter" | "accept" | "escalate" | "walk_away" | "close"
  outcome: string
  proposed_terms: NegotiationTerms | null
  questions: string[]
  rationale: string
  guardrail_results: GuardrailResult[]
  draft_id: number | null
  draft_status: Draft["status"] | null
  draft_body: string | null
  delivery_status: Draft["delivery_status"]
  inbound_message_id: number | null
  auto_sent: boolean
  sent_at: string | null
  created_at: string
}
export type Negotiation = {
  id: number
  item_id: number
  item_name: string
  status: "awaiting_vendor" | "awaiting_officer" | "agreed" | "walked_away" | "disqualified" | "vendor_declined"
  round: number
  limits: NegotiationLimits
  vendor_terms: NegotiationTerms & { final?: boolean }
  agreed_terms: NegotiationTerms | null
  agreed_offer_id: number | null
  paused: boolean
  escalation_reason: string | null
  simulated_scenario: string | null
  turns: NegotiationTurn[]
}
export type RfqDetail = {
  rfq: Rfq; issues: Issue[]; messages: Message[]; drafts: Draft[]
  negotiations: Negotiation[]
  active_draft_ids: number[]
  quote_proposals: QuoteProposal[]
  reply_reviews: { id: number; status: Run["status"]; error: string | null; message_id: number; result: ReplyResult | null }[]
  reminder: { status: Draft["delivery_status"]; error: string | null } | null
}
export type Assessment = { requirement_id: string; status: "meets" | "deviation" | "unclear"; excerpt: string }
export const preferenceLabels = {
  delivery: "Delivery timeline",
  price: "Price",
  warranty: "Warranty",
  proximity: "Proximity",
  relationship: "Prior relationship",
  spec_fit: "Fit to preferred specs",
}
export type PreferenceCriterion = keyof typeof preferenceLabels
type PreferenceFacts = Partial<Record<PreferenceCriterion, { summary: string; evidence: string }>>
type VendorPreferences = {
  version: number
  weights: Record<PreferenceCriterion, number>
  decision_count: number
  minimum_decisions: number
}
type QuoteComparison = {
  status: "eligible" | "awaiting_evidence" | "unmet" | "superseded" | "stale" | "reply_review"
  mandatory: Record<string, "met" | "unmet" | "awaiting_evidence">
  facts: PreferenceFacts
  criteria: PreferenceCriterion[]
  score: number | null
  ranking_active?: boolean
}
export type Offer = {
  id: number
  item_id: number
  item_name: string
  rfq_id: number
  issue_id: number
  revision_id: number
  revision_number: number
  company_name: string
  price: string
  currency: string
  lead_time: string
  notes: string
  message_id: number | null
  document_version_id: number | null
  document_page: number | null
  excerpt: string
  assessments: Assessment[]
  requirements: Requirement[]
  selected: boolean
  selection_rationale: string | null
  comparison: QuoteComparison
}
type EvidenceSource = { rfq_id: number; message_id: number | null; at: string }
export type EvidenceFact = {
  topic: "specification" | "requirement" | "price" | "delivery" | "warranty" | "validity" | "commercial" | "clarification" | "other"
  status: "confirmed" | "changed" | "exception" | "conditional" | "question" | "withdrawn" | "reported"
  information: string
  excerpt: string
  attachment: string | null
  page: number | null
}
type EvidenceEvent = EvidenceSource & {
  issue_id: number | null
  revision_number: number | null
  kind: "issued" | "inbound" | "outbound"
  subject: string
  analysis_status: Run["status"] | null
  manual_review: boolean
  attachment_count: number
  unread_attachments: string[]
  questions: string[]
  facts: EvidenceFact[]
}
export type DecisionCandidate = {
  agreed_terms: NegotiationTerms | null
  term_sources: Record<string, { message_id: number; excerpt: string; attachment?: string; page?: number }> | null
  company_name: string
  rfq_id: number
  offer_id: number | null
  quote_source: Pick<Offer, "rfq_id" | "message_id" | "document_version_id" | "document_page" | "excerpt"> | null
  open: boolean
  awaiting_reply: boolean
  comparison: QuoteComparison | null
  last_reply: (EvidenceSource & Pick<EvidenceEvent, "analysis_status" | "unread_attachments" | "manual_review">) | null
  current: (EvidenceFact & EvidenceSource)[]
  questions: string[]
  history: EvidenceEvent[]
  review_flags: (EvidenceSource & { reason: string })[]
}
export type DecisionPackage = {
  item_id: number
  revision_id: number | null
  revision_number: number | null
  reason: string
  recommendation: { offer_id: number; company_name: string; basis: "ranked" | "only_eligible"; criteria: PreferenceCriterion[] } | null
  unresolved: string[]
  candidates: DecisionCandidate[]
  token: string
}
export type DecisionResponse = { decision: DecisionPackage; offers: Offer[] }
type ProposedItem = Pick<Item, "name" | "reference" | "quantity"> & {
  requirements: Requirement[]
  attributes?: Item["attributes"]
}
type ProposedOffer = Pick<Offer, "item_id" | "price" | "currency" | "lead_time" | "notes" | "excerpt" | "assessments" | "document_page">
export type QuoteProposal = {
  run_id: number
  index: number
  message_id?: number
  document_version_id?: number | null
  offer: ProposedOffer
}
export type Run = {
  id: number
  kind: "follow_up" | "rfq_draft" | "extract_specs" | "match_vendors" | "extract_quote" | "analyze_reply"
    | "negotiate" | "vendor_reply" | "regret" | "draft_contract"
  rfq_id: number | null
  item_id?: number | null
  status: "queued" | "running" | "succeeded" | "failed" | "superseded"
  created_at: string
  finished_at: string | null
  error: string | null
  accepted: Record<string, number>
  dismissed_offers: Record<string, boolean>
  spec_sources?: { document_version_id: number }[] | null
  result: {
    items?: ProposedItem[]
    offers?: ProposedOffer[]
    vendors?: (Vendor & VendorSelectionEvidence & { rfq_id?: number; rfq_contact_email?: string })[]
    vendor_preferences?: VendorPreferences
    document_version_id?: number | null
    message_id?: number
    item_id?: number
    revision_id?: number
    issue_id?: number
    generated_with?: string
    summary?: string
    unread_document_version_ids?: number[]
    auto_accept_error?: string
  } | null
}
export type Activity = { kind: string; label: string; at: string; item_id: number | null; rfq_id: number | null }
export type Workspace = {
  project: Project
  items: Item[]
  revisions: Revision[]
  documents: DocumentVersion[]
  rfqs: Rfq[]
  offers: Offer[]
  vendor_preferences: VendorPreferences
  runs: Run[]
  next_run_cursor: number | null
  activity: Activity[]
  rankings: ItemRankings | null
}

export type CommercialFit = { fit: number; known: boolean; summary: string; weight: number }
export type DisqualifyReason = { requirement_id: string; requirement: string; label: string; excerpt: string }
export type RankedVendor = {
  id: number
  vendor_id: number
  supplier_id: number
  rank: number | null
  status: "shortlisted" | "eligible" | "disqualified"
  manual: boolean
  score: number | string | null
  score_breakdown: Partial<Record<"price" | "delivery" | "warranty", CommercialFit>>
  disqualify_reasons: DisqualifyReason[]
  meets_count: number
  open_mandatory_count: number
  company_name: string
  contact_name: string
  rfq_id: number | null
  issued: boolean | null
  negotiation_status: Negotiation["status"] | null
}
export type ItemRankings = {
  run_id: number
  revision_id: number
  revision_number: number
  generated_with: "model" | "keywords"
  ranked_at: string
  shortlist_size: number
  vendors: RankedVendor[]
}

export async function requestJson<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await fetch(url, withPersona(options))
  const data = await response.json().catch(() => null)
  if (!response.ok) {
    const detail = data?.detail
    const message = typeof detail === "string" ? detail : detail?.[0]?.msg
    throw new Error(message || "The request could not be completed.")
  }
  if (data === null) throw new Error("The API returned an unreadable response.")
  return data as T
}

export function saveJson<T = unknown>(url: string, data: unknown, method = "POST"): Promise<T> {
  return requestJson<T>(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  })
}

export const contractPath = (projectId: number, contractId: number) => "/project/" + projectId + "/contracts/" + contractId
const contractLabels: Record<string, string> = {
  requested: "Requested from Legal", drafting: "Drafting", draft_ready: "Draft ready",
  in_review: "In internal review", approved: "Approved for signature", sent: "Sent for signature",
  returned: "Returned", cancelled: "Cancelled", signed: "Signed",
}
export const contractStatus = (status: string) => contractLabels[status] ?? status
export const projectRoot = (id: number) => "/api/projects/" + id
export const projectItemsPath = (projectId: number) => "/project/" + projectId + "/items"
export type SpecificationTab = "requirements" | "details" | "history"
export const projectItemPath = (projectId: number, itemId: number, revisionId?: number, tab?: SpecificationTab) => {
  const params = new URLSearchParams()
  if (revisionId) params.set("revision", String(revisionId))
  if (tab && tab !== "requirements") params.set("tab", tab)
  return projectItemsPath(projectId) + "/" + itemId + (params.size ? "?" + params : "")
}
export const itemSections = [
  { id: "spec", label: "Specification" },
  { id: "rfqs", label: "Vendor outreach" },
  { id: "quotes", label: "Quotes" },
  { id: "activity", label: "Activity" },
] as const
export const projectItemSectionPath = (projectId: number, itemId: number, section: typeof itemSections[number]["id"]) =>
  projectItemPath(projectId, itemId) + (section === "spec" ? "" : "/" + section)
export const projectView = (id: number, view: string, params?: Record<string, string>) =>
  "/project/" + id + "?" + new URLSearchParams({ view, ...params }).toString()
export const isLocalMailbox = (email: string) => email.trim().toLowerCase().endsWith(".invalid")
export const rfqPath = (projectId: number, rfqId: number, itemId?: number) =>
  itemId ? projectItemSectionPath(projectId, itemId, "rfqs") + "/" + rfqId : projectView(projectId, "rfqs", { rfq: String(rfqId) })
export const itemVendorPath = (projectId: number, itemId: number, vendorId: number, rfqId?: number) =>
  projectItemSectionPath(projectId, itemId, "rfqs") + "/vendors/" + vendorId + (rfqId ? "?rfq=" + rfqId : "")
export const workspaceUrl = (projectId: number, itemId?: number, cursor?: number) => {
  const params = new URLSearchParams()
  if (itemId) params.set("item_id", String(itemId))
  if (cursor) params.set("run_cursor", String(cursor))
  return projectRoot(projectId) + (params.size ? "?" + params : "")
}
export const documentUrl = (projectId: number, version: number, page?: number | null) =>
  projectRoot(projectId) + "/document-versions/" + version + (page ? "#page=" + page : "")
export const documentDownloadUrl = (projectId: number, version: number) => documentUrl(projectId, version) + "?download=true"

export const dateLabel = (date: string) => new Date(date).toLocaleDateString(undefined, { dateStyle: "medium" })
export const timeLabel = (date: string) =>
  new Date(date).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })

export function rfqStatus(rfq: Rfq) {
  if (rfq.closed_at) return "Closed"
  if (rfq.ready_drafts) return "Draft ready"
  if (!rfq.issued_at) return "Preparing"
  if (!rfq.replied_at || new Date(rfq.replied_at) < new Date(rfq.issued_at)) {
    return rfq.followup_issued ? "Awaiting reconfirmation" : "Awaiting vendor"
  }
  return "Reply received"
}
