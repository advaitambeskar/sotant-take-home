# Sotant procurement flow: implementation plan

Dec 17, 2026 · @Advait

> Exported from the shared Claude Doc on 17 Dec 2026 (rev 17). The live doc, including the end-to-end flow diagram that this export leaves out, is at https://claude.ai/artifact/WrNeEGxPnwyJka5pMm48uv.

## Overview

Sotant takes one engineering spec sheet to a signed vendor contract in five stages. This plan extends the current Sotant codebase (FastAPI API, background worker, PostgreSQL, React). It adds vendor commercial data, a negotiation agent and a contract stage, and reshapes the approval chain built for the demo personas.

1. **Match.** Dom, the procurement officer, creates a project and uploads the spec sheet. The agent extracts the items and immediately finds matching vendors.
2. **Shortlist and send.** Vendors that can’t meet every mandatory spec are disqualified. The rest are ranked on price, warranty and delivery, and the top 5 or fewer get RFQ drafts. Dom approves each draft before it’s sent.
3. **Negotiate.** A simulated vendor replies. A negotiation agent gathers missing facts and negotiates terms on its own within set limits, and hands over to Dom outside them. It ends in an agreement or a walk-away.
4. **Approve and contract.** Dom approves the vendor. Terry in Legal is notified and drafts the contract from the agreed terms.
5. **Final approval and signature.** Sam (Finance), and Alex (Director) above the spend threshold, review the contract with all communications and evidence. Once approved, it goes to the vendor, whose simulated reply signs it.

*Diagram (in the live doc): Agents source and negotiate; people approve at each hand-off (end-to-end flow · 5 roles, 11 steps)*

The agents do the matching, ranking and negotiating. People act at four points: Dom sends RFQs and approves the vendor, Terry drafts and sends the contract, and Sam and Alex approve it. Dashed lines are the exceptions: a negotiation outside its limits goes to Dom, and a reviewer can return the contract to Legal.

**Decisions already made**

| Decision | Choice |
| --- | --- |
| Build approach | Extend the current codebase; each phase names the modules it changes |
| Negotiation autonomy | The agent sends on its own within price, delivery, warranty and round limits; anything else goes to Dom |
| Vendor replies | Simulated by an LLM vendor persona with hidden, rule-based limits |
| Contract signature | Simulated: the vendor persona accepts the contract by reply, and the app records the signature |
| Spec compliance | Disqualifying: no negotiation can trade away a mandatory requirement |
| Shortlist size | At most 5 vendors per item |
| People | The existing demo personas: Dom (Procurement), Terry (Legal), Sam (Finance), Alex (Director) |

Out of scope for the prototype: real e-signature, purchase orders and payment, and multi-currency conversion.

## Current state and gaps

Steps 1 and 2 mostly exist but need commercial vendor data and fewer manual gates. Steps 3 to 5 are new. The approval chain from the persona work moves from approving the selection to approving the contract.

| Step | What the code does today | What’s missing |
| --- | --- | --- |
| 1. Match | `extract_specs` proposes items from the PDFs. Dom accepts each item and approves its spec revision, and only then does `match_vendors` run. Vendors have name, email, category and free-form extra fields. | Matching straight after upload, with no accept-and-approve gate. Vendor price band, standard warranty, typical lead time and certifications. Item targets: budget, need-by date, minimum warranty. |
| 2. Shortlist and send | Rule-based capability scoring (`vendor_matching.py`), then a model picks up to 5 evidenced suppliers from up to 60. `rfq_draft` runs create drafts, and Dom sends each one via Gmail. | A spec-fit gate that disqualifies explicitly, with reasons stored. A commercial score on price, warranty and delivery. A ranked shortlist with a score breakdown. Approving several drafts at once. |
| 3. Negotiate | `project_demo_replies.py` sends one simulated reply per send, from 4 scenarios. `analyze_reply` extracts cited facts and drafts a clarification for Dom to send. | A vendor simulator with hidden limits that concedes over several rounds. A negotiation agent with targets, walk-away limits, guardrails in code and auto-send. Negotiation state per RFQ. Agreed terms recorded as an offer automatically. |
| 4. Approve and contract | `select_offer` records Dom’s choice. The persona approval chain asks Legal, Finance and the Director to approve the selection. | Approving the vendor creates a contract request and notifies Legal. A contract template and a drafting agent. Contract records and versions. A Legal inbox. |
| 5. Final approval and signature | The procurement pack zip (decision, threads, evidence PDFs), downloadable once the selection is approved. | Finance and Director review of the contract plus pack. Sending the contract to the vendor. Simulated signature and an executed-contract state. Notifications per persona. |

## Data model changes

The new stages need eight tables and two column groups, all added through the idempotent schema in `backend/project_store.py` and `backend/vendor_store.py`. Monetary values are GBP for the prototype; other currencies are stored but not converted.

| Table or columns | Key fields | Purpose |
| --- | --- | --- |
| `vendor_profiles` (new, one per supplier) | `supplier_id`, `capabilities` (text), `certifications` (text\[\]), `price_band_low`, `price_band_high`, `currency`, `warranty_months`, `lead_time_days`, `region`, `source` (seed, import or manual), `updated_at` | The commercial facts matching ranks on. These are typical values; a vendor’s quote always overrides them. |
| `project_items` targets (new columns) | `target_unit_price`, `walk_away_unit_price`, `need_by` (date), `min_warranty_months`, `targets_source` (spec, project default or officer) | What the negotiation agent aims for and the limits it may not cross |
| `projects` defaults (new columns) | `default_need_by`, `default_min_warranty_months`, `target_discount_pct`, `max_negotiation_rounds` | Fill item targets the spec sheet doesn’t give |
| `match_rankings` (new) | `run_id`, `item_id`, `vendor_id`, `rank`, `status` (shortlisted, eligible or disqualified), `disqualify_reasons` (jsonb), `score`, `score_breakdown` (jsonb) | Why each vendor was shortlisted or ruled out |
| `negotiations` (new, one per RFQ and item) | `rfq_id`, `item_id`, `revision_id`, `status`, `round`, `limits` (jsonb snapshot), `vendor_terms` (jsonb, with the excerpt behind each term), `requirement_status` (jsonb), `proposed_terms`, `agreed_terms`, `agreed_offer_id`, `paused` (bool), `escalation_reason`; `projects.negotiate_real_vendors` (bool, off) | Negotiation state |
| `negotiation_turns` (new) | `negotiation_id`, `run_id`, `inbound_message_id`, `round`, `action` (ask, counter, accept, escalate, walk away or close), `outcome`, `proposed_terms`, `questions`, `rationale`, `guardrail_results` (jsonb), `cited_fact_ids`, `draft_id`, `auto_sent` (bool), `sent_at` | An audit trail of every agent decision and whether it went out on its own |
| `vendor_sim_profiles` (new, hidden from the agent) | `rfq_id`, `scenario`, `currency`, `list_unit_price`, `floor_unit_price`, `lead_time_days`, `best_lead_time_days`, `warranty_months`, `max_warranty_months`, `fails_requirement_id`, `concession_step`, `rounds_to_final`, `seed`, `state` (each reply’s position and body, keyed by delivery) | The simulated vendor’s private position |
| `contracts` (new) | `project_id`, `item_id`, `selection_id`, `status`, `version`, `terms` (jsonb), `body_markdown`, `document_version_id` (PDF), `requested_at`, `drafted_by`, `sent_at`, `signed_at`, `signed_by_name`, `signature_message_id` | The contract and its lifecycle |
| `contract_reviews` (replaces `project_approvals`) | `contract_id`, `version`, `stage` (finance or director), `decision`, `return_to` (legal or procurement), `note`, `decided_by` | Final stakeholder approval of a specific contract version |
| `notifications` (new) | `persona`, `kind`, `project_id`, `subject_type`, `subject_id`, `title`, `created_at`, `read_at` | Inboxes for Legal, Finance and the Director, and Dom’s escalations |

Contract statuses: `requested` → `drafting` → `draft_ready` → `in_review` → `approved` → `sent` → `signed`, with `returned` from review. Negotiation statuses: `open`, `awaiting_vendor`, `awaiting_officer`, `agreed`, `walked_away`, `disqualified`, `vendor_declined`.

## Phase 1: Vendor commercial data and matching on upload

Built on 17 Dec 2026, on branch vendor-decisions-and-approvals and not yet committed. Uploading a spec sheet saves, approves and matches every extracted item within one worker cycle, with no clicks in between. The vendor rolodex now has the price, warranty and lead-time facts that matching ranks on.

**Vendor commercial profiles**

- `vendor_profiles` holds one profile per supplier. `agents/vendor_profile.py` reads it from import columns headed price range, warranty, lead time, certifications, products or capabilities, and region. A value with no unit, such as a bare “24”, counts only when the heading names the unit.
- `backend/seed_demo_vendors.py` loads 29 fictional biogas suppliers across pumps, valves, mixers, gas analysis and treatment, CHP, tanks, heat exchangers, flares and more, on `.invalid` email domains. Four carry deliberate gaps or conflicts: cast iron only, no ATEX, no price, and price on application. Email addresses are unique in the rolodex, so `DEMO_VENDOR_EMAIL` adds one demo vendor, Demo Pump Works, not one per category.
- The rolodex shows the price band, warranty and lead time, or “Unknown”, and Dom can edit any profile. A manual edit survives later imports and seeding, and edited capabilities and certifications feed matching. Ranking treats an unknown value as neutral, never as a pass.

**Immediate matching**

- When a spec upload’s extraction finishes, the worker saves each extracted item and approves its first revision as “Spec extraction agent (auto)”. If saving fails, the items stay in **PDF imports** for manual review. Page-range extraction from a saved document still waits for review.
- Extraction also returns the need-by date, budget and minimum warranty where the spec states them, each with an excerpt checked against the page text. A total budget is divided by a numeric quantity to give a unit price. Item targets resolve in this order: procurement’s value, the spec, then the project defaults. The target price defaults to the walk-away price less the project’s target discount, 10% by default. `targets_source` records where each value came from.
- Approving any revision with requirements queues one `match_vendors` run for it, keyed by revision so a repeat doesn’t duplicate work. This needs `OPENAI_API_KEY`, as matching did before.
- Approving a changed revision re-queues matching for that item, and the existing logic in `project_sourcing` supersedes its unsent RFQ drafts. Changing targets doesn’t re-match yet. That arrives with commercial scoring in Phase 2.
- Because the extracted revision is approved before matching, RFQs only ever attach approved specs and `approved_specs` keeps that guarantee unchanged. Dom can still correct a spec through a new revision.

**Done when**

- [ ] Seeding the demo vendors and uploading the sample pump spec leaves RFQ drafts for every item after the worker’s next cycles, with no clicks in between.
- [x] Each vendor in the rolodex shows a price band, warranty and lead time, or “Unknown”.
- [x] Approving a changed spec revision re-runs matching and supersedes the unsent drafts.

## Phase 2: Ranked shortlist, RFQ drafts and sending

Built on 17 Dec 2026, on branch vendor-decisions-and-approvals and not yet committed. Spec fit decides who may compete; price, delivery and warranty decide the order among the rest. `match_vendors` in `backend/project_worker.py` runs the three steps below, `backend/project_rankings.py` writes every candidate to `match_rankings`, and the top 5 or fewer get RFQ drafts.

1. **Candidates.** Keep the current rule-based capability scoring in `backend/vendor_matching.py` against category, capabilities and certifications. Up to 60 suppliers move on.
2. **Spec-fit gate.** For each requirement, the model reports whether the vendor’s own records confirm or contradict it, quoting the field it relied on; anything else counts as `unknown`. A contradicted mandatory requirement disqualifies the vendor, and so does a required certification missing from its certifications list. The reasons are stored with the quoted text. `unknown` stays eligible, and the RFQ asks the vendor to confirm that requirement in writing.
3. **Commercial score.** `agents/vendor_ranking.py` scores each eligible vendor from 0 to 100 against the item’s targets, using the profile’s typical price, lead time and warranty. Ties go to the vendor with more `meets` verdicts, then the stronger capability fit, then the company preferences.

```latex
\text{score} = w_p\,f_{\text{price}} + w_d\,f_{\text{delivery}} + w_w\,f_{\text{warranty}}
```

| Fit | 1.0 when | 0.0 when | Between | Unknown |
| --- | --- | --- | --- | --- |
| Price | band low ≤ target price | band low > walk-away price | linear | 0.5 |
| Delivery | lead time fits before the need-by date | lead time is 1.5 × the days available or more | linear | 0.5 |
| Warranty | warranty ≥ minimum | no warranty | warranty ÷ minimum | 0.5 |

The weights are 0.40 price, 0.35 delivery and 0.25 warranty, under `commercial_weights` in `agents/vendor_preferences.json`. A price in another currency than the targets counts as unknown. The existing preference criteria now only break ties. The learned outreach ranker in `backend/project_learning.py` stays in shadow mode, or breaks ties when piloted, and re-ranks are left out of its training data.

**RFQ drafts and sending**

- Each shortlisted vendor gets an RFQ drafted from the existing `rfq_draft` template. It gives the item’s need-by date and a reply deadline 7 days out, and lists every `unknown` mandatory requirement for the vendor to confirm. The target and walk-away prices are never included.
- The item’s Vendor outreach tab shows the ranking: the shortlist and the vendors below the cut, each with its score and price, delivery and warranty breakdown, and a Disqualified list that quotes each reason. Dom can remove a vendor whose RFQ hasn’t been sent, which dismisses its draft, or shortlist one from below the cut while there are fewer than 5. Those choices carry over when the item is re-ranked.
- “Approve and send all” sends every ready RFQ draft for the item, and reports any it skipped and why. Only the procurement persona can send or change the shortlist. Sending one draft, threading and the 72-hour reminder are unchanged (`project_outreach.py`, `project_mail.py`).
- Changing an item’s targets re-ranks it from the earlier assessments without another model call. Vendors who leave the shortlist lose their unsent drafts, and those who join get new ones. The `negotiations` and `vendor_sim_profiles` rows a send creates are built with Phase 3.

**Done when**

- [x] A vendor whose profile contradicts one mandatory requirement never appears in the shortlist, and its stored reason quotes the conflict.
- [x] At most 5 drafts per item, ordered by score, with a visible breakdown.
- [x] Legal, Finance and Director personas get a 403 when they try to send.

## Phase 3: Vendor simulator and negotiation agent

Built on 17 Dec 2026, on branch vendor-decisions-and-approvals and not yet committed. The agent turns every vendor reply into ask, counter, accept, escalate or walk away. Code plans each move in `agents/negotiator.py` and the model only words the email. Guardrails written in code decide whether it goes out on its own or waits for Dom. Code also sets the simulated vendor’s position, so demos repeat and tests are deterministic. Negotiations open only for RFQs the agent sent to a shortlisted vendor; RFQs Dom raises by hand keep the clarification flow.

**Vendor simulator** (`backend/vendor_simulator.py`, replacing the scenario picker in `project_demo_replies.py`)

- A `vendor_sim_profiles` row is made from the vendor’s rolodex profile and a stored random seed, on the vendor’s first reply or when a scenario is pinned. The list price falls inside the price band, and the floor is 85 to 95% of list. Lead time and warranty have a starting value and a best value.
- Scenario mix: cooperative 35%, firm on price 25%, slow delivery 15%, spec gap 15% (fails one mandatory requirement and says so), decline 10%. Tests and demos pin a scenario with `PUT /rfqs/{id}/simulation` before the vendor first replies.
- Each reply is computed in code first. A buyer counter at or above the floor is accepted. Otherwise the vendor moves one `concession_step` toward its floor, and after `rounds_to_final` rounds it calls the offer final. Lead time and warranty follow the same rule.
- The model writes only a short paragraph in the vendor’s voice and may not state any number. Code writes the terms block and the requirement confirmations around it. A paragraph with digits is retried once, then replaced by a stock sentence.
- The vendor answers every “please confirm” requirement explicitly: confirmed, or the deviation in the spec-gap scenario.
- Seeded vendors (the `demo-seed` source, on `.invalid` addresses) use a local mailbox: their emails never touch Gmail, and the simulator’s replies arrive through a `vendor_reply` run. The Gmail inbox set as `DEMO_VENDOR_EMAIL` gets the same simulator through the existing demo-reply flow.

**Negotiation agent** (`agents/negotiator.py`, a new `negotiate` run kind)

- **Trigger.** Queued by `project_worker.finish` after `analyze_reply` succeeds on an inbound message for an RFQ whose negotiation is open and not paused. This replaces the current `reply_follow_up` chain for those RFQs.
- **Inputs.** The item’s mandatory requirements and which are confirmed by a cited vendor statement. The targets and limits snapshot. Extracted facts with citations from `project_evidence.py`. The thread, the round number, and whether the vendor called its offer final. The best competing terms for the same item, anonymised.
- **Output.** Structured: `action`, `proposed_terms` (unit price, lead time, warranty months, validity), `questions`, `email_body`, `rationale`, `cited_fact_ids`. Code computes the action and proposed terms from the strategy below; the model must return them unchanged.
- **Strategy.**
  1. Completeness first: ask for any missing price, lead time, warranty or validity, and any unconfirmed mandatory requirement.
  2. A stated deviation from a mandatory requirement means walk away. Requirements are never negotiated.
  3. Counter on the one or two terms furthest from target. Open at target, and concede at most a third of the remaining gap per round. Offer trades such as a later delivery for a lower price, within limits.
  4. Accept when every term is within limits and is at target, or the vendor calls it final, or the rounds are used up.
  5. Walk away when a final offer is outside a limit.
  6. A vendor that declines to quote closes the negotiation as `vendor_declined`, with no email.

**Guardrails** (`backend/negotiation_guardrails.py`). The agent sends on its own only when every check passes. Otherwise the draft is saved, the negotiation moves to `awaiting_officer`, and the RFQ page shows the failed checks. Inbox notifications for Dom arrive with Phase 4.

| Check | Blocks auto-send when |
| --- | --- |
| Limits | A proposed or accepted price is above walk-away, delivery is after the need-by date, or warranty is below the minimum |
| Spec | Accepting while any mandatory requirement lacks a cited vendor confirmation |
| Rounds | The round would exceed `max_negotiation_rounds` (default 4) |
| Disclosure | The email names another vendor or states a competitor’s price, the target or the walk-away price |
| Commitment | The email promises the award, or raises terms outside price, delivery, warranty, validity and spec confirmation (payment, penalties, exclusivity) |
| Consistency | A number in the email isn’t in `proposed_terms`, the vendor’s quoted terms or a requirement, or the action or terms differ from the code’s plan |
| Recipient | The recipient isn’t a simulated vendor (seeded or `DEMO_VENDOR_EMAIL`), unless the project’s `negotiate_real_vendors` is on (off by default) |
| Action | The action is `escalate`, or Dom has paused the negotiation |

**Agreement.** On `accept`, the agent sends an acceptance “subject to contract and internal approval”. The app records a `project_offers` row with comparison terms and requirement assessments built from the cited facts. The negotiation becomes `agreed`, and the ranking table and RFQ page show the vendor as ready to approve. On `walk_away`, the vendor gets a polite close-out and the negotiation becomes `walked_away` or `disqualified`.

**On the RFQ page:** negotiation status, round and Dom-only limits; each turn’s action, rationale, guardrail results and an auto-sent badge; Pause, Resume and Edit limits. An escalated draft opens in the draft editor to approve, edit or discard. Saving new limits or resuming plans again from the latest reply.

**Done when**

- [x] With the scenario pinned to cooperative, the thread reaches `agreed` within 4 rounds with no officer action, and an offer is recorded with citations.
- [x] The spec-gap scenario ends in `disqualified` without any counter-offer.
- [x] A final offer above walk-away ends in `walked_away`. A model draft that leaks the target price is blocked and escalated.
- [x] Every agent email is in the vendor thread (Gmail for the demo inbox, the local mailbox for seeded vendors) and in `negotiation_turns`.

## Phase 4: Vendor approval and contract drafting

Built on 17 Dec 2026 on branch vendor-decisions-and-approvals. Dom’s approval requests a contract in Terry’s inbox. Legal drafts and submits a version for Finance review. Reviewer decisions and signature follow in Phase 5.

**Implementation notes**

- The new `/inbox` page shows each persona’s handoffs. Requests link to `/project/{id}/contracts/{contract_id}`. The project overview keeps the budget alongside current contracts. Old selection decisions are archived as `legacy_selection_approvals`.
- `backend/project_contracts.py` manages contract requests, versions and events. The drafting worker uses `backend/contract_drafting.py` to fill the template deterministically and render a PDF. Missing manual terms read “Not stated”. The demo buyer is GMT. The standard warranty is 12 months. When only lead time is known, the warning estimates delivery using the request date as the order date.
- Versions retain their Markdown and PDF. The review check compares numeric figures and protected term lines against a fresh rendering of the snapshot. Finance is notified once the checked version enters `in_review`.

**Approving the vendor**

- The item’s decision package (`project_evidence.decision_package`) lists agreed negotiations as the comparable offers, with the negotiated terms and their citations. Dom keeps the manual path: choosing any eligible offer with a written rationale.
- “Approve vendor” stays `select_offer`, procurement only. It also:
  - creates a `contracts` row in `requested`, holding a terms snapshot (vendor, item, approved spec revision, unit price, quantity, total, delivery, warranty, validity, cited sources);
  - pauses the item’s other open negotiations;
  - drafts a short regret email for each other shortlisted vendor, which Dom approves before it’s sent;
  - notifies Legal.
- Remove `project_approvals` and its endpoints, and keep the budget fields. Approving a different vendor before the contract is signed cancels the open contract and starts a new request.

**Drafting the contract** (a new `draft_contract` run kind)

- Terry opens the request from the Legal inbox and selects “Draft contract”.
- The template `backend/contract_templates/supply_agreement.md` holds the fixed clauses with placeholders for the parties, price, delivery, warranty, validity and governing law (England and Wales).
- The agent fills placeholders only from the terms snapshot. It writes Schedule 1 (technical specification: the approved revision’s requirements, verbatim) and Schedule 2 (commercial terms with their sources).
- It flags any clause that needs a lawyer’s eye: warranty shorter than the template’s standard, a requirement confirmed only by email rather than a datasheet, or a delivery date within 14 days of need-by.
- The draft renders to PDF, stored as a project document version, and the contract moves to `draft_ready`.
- Terry edits the Markdown, which saves a new contract version, then selects “Send for internal review”. A check blocks this if any price, date or warranty figure in the body differs from the terms snapshot.

**Done when**

- [x] Approving an agreed vendor creates exactly one contract request and one Legal notification, and pauses the item’s other negotiations.
- [x] The drafted contract’s schedules match the approved revision and the agreed terms, and changing a price in the body blocks review.
- [x] Only the Legal persona can draft, edit or send a contract for review.

## Phase 5: Stakeholder approval and signature

A contract version in review goes to Finance and, above the spend threshold, to the Director, bundled with every communication and piece of evidence. Once all required reviewers approve, Legal sends it to the vendor, and the simulated vendor’s acceptance reply records the signature.

**Implementation notes**

- The per-contract ZIP is available from `GET /handoff?contract_id={id}`. The project ZIP includes executed agreements after all current selections are signed.
- The Director threshold is captured when each version enters review. Budget overruns are visible to reviewers.
- The simulated acceptance refers to one delivered contract version. The executed PDF appends the signatory, title and source message identifiers to the approved PDF. The signed PDF gets a new document version while the contract retains the reviewed version number.

**Review package.** One page per contract (`/project/{id}/contracts/{contract_id}`), plus the same content as a zip that extends today’s `GET /handoff`:

- the contract PDF and the list of clauses Legal flagged;
- the decision package: the comparison, the ranking from `match_rankings`, and why other vendors were disqualified or not chosen;
- the full negotiation log (each turn, action, rationale, guardrail result and auto-sent badge) and the complete email threads;
- the evidence PDFs and cited excerpts behind each agreed term;
- the budget position: project budget, committed spend and remaining.

**Reviews** (`contract_reviews`, reusing the rules from `backend/project_approvals.py`)

- Finance always reviews. The Director reviews when the total is at or above `DIRECTOR_APPROVAL_THRESHOLD_GBP`, isn’t in GBP, or isn’t established. The Director reviews after Finance approves.
- Each review approves or returns, with a note. A return names who it goes back to: Legal for contract wording, or Procurement for the vendor or terms. Procurement can reopen the negotiation.
- Reviews belong to one contract version. A new version after a return starts the reviews again.

**Signature**

- When every required review approves, the contract is `approved`, and Legal selects “Send for signature”. The PDF goes to the vendor in the existing RFQ thread, and the contract is `sent`.
- The vendor simulator replies in the thread. In the cooperative and firm-on-price scenarios it accepts, naming a signatory and title. In 1 run in 10 it asks one clarifying question about a clause first, and the contract returns to Legal.
- `analyze_reply` recognises an unconditional acceptance. The app appends a signature page to the PDF with the signatory, the timestamp and the Gmail message ID, stores it as a new document version, and sets the contract to `signed`.
- Signing notifies every persona and closes the project item. The procurement pack download then includes the signed contract.

**Done when**

- [x] A contract below the threshold needs only Finance. One above it needs Finance then the Director, and the Director can’t act first.
- [x] Returning to Legal creates a new version, which needs fresh reviews.
- [x] A simulated acceptance produces a signed PDF and the `signed` status, with the vendor’s reply linked as evidence.

## Personas, notifications and audit trail

Each persona gets an inbox of what is waiting on them, and every state change records who or what made it. Persona switching and server-side checks already exist (`backend/personas.py`, the `X-Sotant-Persona` header). The permissions change as follows.

| Persona | Inbox shows | Can do |
| --- | --- | --- |
| Dom · Procurement officer | Escalated negotiation drafts, agreed vendors ready to approve, reviews returned to Procurement, regret emails to send | Everything in projects, vendors and RFQs; approve and send RFQs; pause and edit negotiations; approve a vendor |
| Terry · Legal counsel | Contract requests, reviews returned to Legal, vendor questions on a sent contract | Draft and edit contracts, send for review, send for signature |
| Sam · Finance controller | Contracts awaiting Finance review | Set budgets, approve or return contracts at the Finance stage |
| Alex · Operations director | Contracts awaiting Director review | Approve or return contracts at the Director stage |
| Negotiation agent (system actor) | n/a | Send negotiation emails that pass every guardrail |

- **Notifications.** Write a `notifications` row at each hand-off: a negotiation escalated or agreed, a contract requested, ready for review, returned or signed. The `/approvals` page becomes `/inbox`. The header shows the unread count for the current persona, and opening an item marks it read. Email notifications are out of scope.
- **Audit trail.** Record each change as an actor string, for example `Dom (Procurement officer)` or `Negotiation agent (auto)`, plus a timestamp. Add negotiation turns, contract status changes and reviews to the activity timeline in `project_store.workspace`.
- **Read-only views.** Keep reads open to every persona, so Finance and the Director can follow a negotiation as it happens.

## Build order, testing and demo script

Build the phases in order, and finish each phase’s checks before starting the next. Two pieces can start early: the vendor simulator’s concession logic and the guardrail checks are pure functions that need no other phase.

**Build order**

1. Data model and seed vendors, including all new tables, so later phases only add behaviour.
2. Phase 1: immediate matching on upload.
3. Phase 2: spec gate, commercial score, shortlist UI, bulk send.
4. Vendor simulator and guardrails, unit-tested on their own.
5. Phase 3: the negotiation agent, wired into the worker and the RFQ page.
6. Phase 4: vendor approval, notifications, contract drafting.
7. Phase 5: reviews, review package, signature.
8. Inbox, activity timeline and the end-to-end demo test.

**Testing.** Follow the existing pattern in `tests/test_projects.py`: a disposable PostgreSQL schema per test, `OPENAI_API_KEY` blank, and model calls patched with fixed structured outputs.

- Unit tests: the scoring and fit functions, every guardrail row (one passing and one blocked case each), and simulator concessions for each scenario from a fixed seed.
- Workflow tests: upload to drafts with no clicks; cooperative to agreed; spec gap to disqualified; final offer above walk-away to walked away; a leaked target to escalated; approve vendor to contract request; review routing above and below the threshold; return to new version; acceptance to signed.
- Persona tests: each write endpoint returns 403 for every persona that may not use it.

**Demo script** (about 10 minutes, with `DEMO_VENDOR_MODE=alias` and seeded vendors)

1. As Dom, create “Riverbank AD plant” and upload the slurry pump spec sheet.
2. Watch the items appear, then the ranked shortlist: 5 vendors drafted, one disqualified for a seal material conflict.
3. Approve and send all. Within a few worker cycles, the vendor replies arrive.
4. Open the cooperative vendor’s RFQ to see the agent ask for the warranty, counter on price and reach agreement, all auto-sent. Open the firm-on-price vendor to see an escalated draft, and approve it.
5. Approve the best agreed vendor from the decision package.
6. Switch to Terry, open the contract request, draft the contract, review the flagged clause and send it for review.
7. Switch to Sam and approve. Switch to Alex (the spend is above the threshold) and approve.
8. Switch to Terry and send for signature. The vendor accepts, the contract shows as signed, and the procurement pack downloads with everything in it.

## Risks and open questions

The biggest risk is an agent emailing real vendors on its own, so autonomy stays limited to the simulated vendor unless a project turns it on. The other risks come from model output, which the code-side checks contain.

| Risk | Mitigation |
| --- | --- |
| The agent emails a real supplier with terms nobody approved | Auto-send only to the simulated vendor by default; a per-project switch, procurement only, for real vendors |
| The model invents terms or misreads a reply | Terms come only from cited facts; the consistency and limits checks; Dom sees every turn |
| “Unknown” spec fit lets a non-compliant vendor through matching | The RFQ asks for written confirmation, and accepting is blocked until each mandatory requirement is confirmed |
| Vendor profile data is thin, so rankings look arbitrary | Seeded profiles for the demo; “Unknown” scores neutral; the score breakdown is always shown |
| The contract body drifts from the agreed terms after edits | The number check against the terms snapshot before review and before signature |

**Open questions**

- [ ] Should “unknown” spec fit stay eligible for the shortlist (this plan’s assumption), or should only vendors with evidence of meeting every mandatory requirement be shortlisted?
- [ ] Where do targets and walk-away prices come from when the spec sheet has no budget: a project default discount off the cheapest price band, or Dom entering them before sending?
- [ ] Should regret emails to the vendors not chosen go out automatically after approval, or wait for Dom?
- [ ] Who sends the contract for signature: Legal (this plan) or Procurement?
- [ ] Is 50,000 GBP the right Director threshold, and should Finance also block when a contract exceeds the remaining budget?
