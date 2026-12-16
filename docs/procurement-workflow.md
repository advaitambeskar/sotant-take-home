# Proposed procurement workflow

The whiteboard sketches a procurement plan that starts with an engineering spec package and uses the approved vendor list to source each item.

```mermaid
flowchart TD
    spec["Engineering spec package"] --> plan["Start a plan and extract the item list"]
    plan --> specReview["Dom approves the item list and specs"]
    specReview --> match["Find compatible vendors for each item"]
    vendors["Approved vendor list"] --> match
    match --> draft["Draft RFQs"]
    draft --> draftReview["Reviewer approves drafts"]
    draftReview --> send["Send approved RFQs"]
    send --> replies["Monitor incoming email and match vendor replies"]
    replies --> compare["Summarize quotes and clarifications"]
    compare --> followUp["Follow up on missing or unclear details"]
    followUp --> replies
    compare --> choice["Dom selects and approves a vendor"]
    choice --> pack["Prepare the contract and procurement pack"]
    pack --> spendApproval["Internal stakeholder approves the purchase"]
    spendApproval --> finance["Finance handles payment"]
```

Each RFQ draft includes a deadline and the relevant specification attachment. The sketch uses the individual item's spec sheet as the attachment. Match incoming replies to the relevant vendor and RFQ so the agent can summarize quotes and surface unanswered questions for follow-up.

## Quote comparison

1. Check the quote against mandatory engineering specifications and applicable certification requirements. Flag missing or unclear claims for review.
2. Compare eligible quotes using preset weights for criteria such as price, delivery timeline, warranty, proximity, prior relationship, and supplier risk. Show Dom how each quote performed and point to the supporting quote or email.
3. Later, use Dom's selections as feedback to learn preferences and adjust future recommendations. The sketch leaves the initial weights and how to update them open.

## Procurement pack

When Dom approves a vendor, retain the evidence list and the email chain that support the decision. Use the shared procurement pack to bring that material together with the relevant quotes and contract documents for internal approval.

## Questions to confirm

- What formats does engineering use for the spec package, and which fields and attachments are needed per item?
- How should the approved vendor list be maintained, and who approves newly vetted vendors?
- Which mailbox should the app monitor, and who approves initial RFQs and follow-up messages?
- Which delivery, warranty, and certification requirements are mandatory for a given item, and who sets the initial comparison weights?
- Which costs trigger different approvals, who approves each tier, and which documents belong in the procurement pack?
