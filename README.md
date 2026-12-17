# sotant-take-home

A local procurement copilot for project specifications, vendor correspondence, and sourcing decisions.

- `frontend/` uses Vite, React, TypeScript, Tailwind CSS, and shadcn/ui.
- `backend/` serves the FastAPI project, vendor, agent, and Google demo endpoints and runs project pipelines.
- `agents/` contains the vendor header mapping and classification workflow and the UTC time demo.

## Run with Docker Compose

With Docker running, start the frontend, API, project worker, and local PostgreSQL from the repository root.

```sh
docker compose up --build --wait
```

Open [Projects](http://localhost:5173/project), the [vendor rolodex](http://localhost:5173/vendors), or the [API docs](http://127.0.0.1:8011/docs). The [health endpoint](http://127.0.0.1:8011/api/health) verifies the PostgreSQL connection. Set `OPENAI_API_KEY` in `.env` to use spec and quote extraction, vendor selection, reply analysis, vendor classification, and the [agent playground](http://localhost:5173/playground).

PostgreSQL is available at `127.0.0.1:5433` with database and user `sotant` and local password `sotant-local`. The database settings and all three host ports can be overridden in `.env` using the variables in `.env.example`. Set the database name, user, and password before the first start, when PostgreSQL initializes the volume.

Run `docker compose down` to stop and remove the containers. PostgreSQL keeps its data in the `postgres_data` volume across restarts and rebuilds.

Authorize the Google account on the host using the setup below. The Compose backend and project worker read the token from the read-only `.google/` mount.

## Track a procurement project

1. Open a project to see its **Items** and upload one or more spec PDFs. The worker infers item names, references, quantities, attributes, requirements, and any cited need-by date, budget, or minimum warranty. Each inferred item is saved, and its first revision is approved as the spec extraction agent, which starts vendor selection straight away. **PDF imports** links each saved item, and lists items for manual review when one can't be saved. Page-range extraction from a saved document still waits for review. Open an item to see its **Specification**, **Vendor outreach**, **Quotes**, and **Activity**.
2. Approving a revision with requirements starts vendor selection. The worker compares up to 60 distinct suppliers from the rolodex. A vendor whose own records contradict a mandatory requirement, or lack a required certification, is disqualified, with the quoted reason. The rest are ordered by a 0–100 score of their typical price, lead time, and warranty against the item's targets. An unknown value counts as neutral. The top five get RFQ drafts with the need-by date, a reply deadline seven days out, and any mandatory requirements they still need to confirm. Prices and targets stay internal. **Vendor outreach** shows the ranking with each score's breakdown. Select **Remove** or **Shortlist** to change who gets an RFQ before it's sent, or **Approve and send all** to send every ready draft. Changing an item's targets re-ranks it without another model call. Use **Find vendors** to rerun matching or look for keyword results without an OpenAI key.
3. Review each draft and select **Send via Gmail**. Gmail sends the PDFs pinned to the approved revisions. The worker checks linked threads about once a minute and sends one reminder in the same conversation after 72 hours without a reply. A newer exchange, a new applicable spec revision, or closing the RFQ stops the reminder.
4. Open the RFQ to see the incoming messages, the agent’s summary and cited facts, and any draft clarification. The agent reads searchable text in available PDF attachments and flags attachments that need manual review.
   For a vendor the agent shortlisted, each analyzed reply goes to the negotiation agent instead. Code plans the move: ask for missing terms or confirmations, counter on the terms furthest from target, accept within limits, or walk away from a spec deviation or a final offer past a limit. The model writes the email. It goes out on its own only if every guardrail passes: within walk-away, need-by and minimum warranty, every mandatory requirement confirmed before accepting, within the round limit, no targets or other vendors disclosed, no award or payment terms, numbers matching the plan, a simulated vendor, and not paused. Otherwise the RFQ shows **Needs your review** with the failed checks, and the draft waits for you to edit, send, or dismiss. An acceptance records an offer with its cited terms and confirmations, subject to contract and internal approval. **Pause**, **Resume** and **Edit limits** sit on the RFQ's negotiation panel.
5. Create a spec revision when requirements change. **Preview RFQ impact** shows affected open RFQs, and approval queues follow-ups. Record or extract offers from an issued RFQ, then record or dismiss the extracted proposals in the vendor’s correspondence. Compare recorded offers in **Quotes**. Approve a vendor to request a contract from Legal.

Each item's **Details** tab shows its commercial targets and where each came from. A value entered by procurement wins. Otherwise the spec sheet, then the project's **Commercial defaults** on **Overview**, supplies it. The target price defaults to the walk-away price less the project's target discount. Vendors never see these targets.

Upload up to 20 searchable PDFs at a time, with up to 100 pages and 50 MB combined and 25 MB per file. Gmail attachments total up to 25 MB. Requirement editing, RFQ issuance, and correspondence logs are available from the project workspace.

## Company preferences for sourcing and quotes

Use **Quotes** to review eligible offers, comparison evidence, and company weights. Mark any binding engineering or commercial requirement as **Mandatory** on the item's specification. A newer approved spec or a missing mandatory assessment blocks finalization until a current offer has the required evidence.

When recording or reviewing a quote, enter **Terms for ranking** from the vendor reply or PDF. Use the same currency, price basis, delivery basis, and warranty coverage label for comparable terms. The agent applies the company weights to the available evidence in both **Quotes** and **Vendor matching**. Unconfirmed prices, delivery promises, and warranties remain questions for the RFQ.

The demo starts with equal weights from [agents/vendor_preferences.json](agents/vendor_preferences.json). To supply verified demo facts, use `vendor_facts` with company-name keys and `previous_relationship` and `evidence` fields. In `project_distances_km`, use project IDs as keys, then company names, each with `km` and `evidence` fields. Restart the API and worker after editing this file. With Docker Compose, rebuild both images to include the updated configuration.

Finalizing a choice records the comparison and any qualifying preference signal in PostgreSQL. Weights stay at baseline until three independent decisions qualify. Change the policy version to start a fresh learning baseline while keeping earlier decisions in the procurement history.

### Train and pilot vendor rankings

The worker records the candidate funnel and its selection-time facts. Outreach training uses the first issued RFQ for each item, revision, and supplier. It checks for a usable recorded quote by the reply deadline, or within 14 days when a deadline is unavailable. Drafts and still-open observation windows are unlabeled. Quote training compares finalized choices with other eligible offers using the terms captured at finalization. Historical records that predate these snapshots keep their existing workflow behavior.

Run `python -m backend.train_vendor_rankings` with `DATABASE_URL` set to evaluate both models. In Compose, use `docker compose exec backend python -m backend.train_vendor_rankings`. The command reports manually added suppliers by funnel stage, project-held-out agreement, and 30-day outreach pilot outcomes. Add `--publish` to register artifacts for shadow evaluation. Each model requires at least 20 training items and a later project holdout. A project pilot requires improved agreement over baseline on at least five evaluable holdout items.

Use comma-separated project IDs in `VENDOR_OUTREACH_PILOT_PROJECTS` for the worker and `VENDOR_QUOTES_PILOT_PROJECTS` for the API. Empty lists use baseline ordering. Compare pilot and baseline cohorts for the same artifact before expanding outreach, using usable quotes per item, manual RFQs per item, and any drafted suppliers with a known mandatory conflict. Clear the corresponding list and relaunch the service with the updated environment to restore baseline ordering. Buyers send RFQs and finalize offers through the existing actions.

## Build a vendor decision from correspondence

Open an item's **Quotes** tab to see its **Decision package**. Each vendor has a summary for the current approved revision and a dated timeline with links to the RFQ, original messages, and quote PDFs. The timeline retains earlier revisions and superseded terms. For example, a vendor can confirm the spec on Monday and revise delivery from two weeks to four on Thursday. The confirmation and revised delivery appear together in the current view, and both delivery statements remain visible in the timeline.

1. **Capture.** Gmail sync or a manually logged reply saves the message on the RFQ. The reply worker uses the issued item and revision to extract explicit spec confirmations, deviations, prices, delivery commitments, warranties, validity dates, conditions, and questions from the reply and searchable attachments. Each extracted statement carries a verified excerpt and message or PDF page reference. The existing clarification draft workflow gives the user a place to review proposed questions.
2. **Update.** PostgreSQL keeps each reply's evidence with the run that analyzed it. The decision endpoint groups exchanges by item and vendor and derives the latest evidence by topic or requirement. Earlier replies stay in the timeline. Older free-text analyses retain their original citations in RFQs and, when attributable to one item, in its timeline.
3. **Compare.** Reviewed quotes supply the ranking terms. The comparison checks the approved revision and mandatory requirements, then applies company preferences to comparable terms across eligible quotes. Later replies that change terms or need review can hold the recommendation until the quote is refreshed. The package shows outstanding vendors and clarification questions alongside the comparable offers.
4. **Confirm.** When one eligible quote clearly leads the comparison, or only one eligible quote remains and there are no unresolved competing vendors, the package offers **Approve vendor**. The selection endpoint checks the displayed package against current evidence and saves the decision with the evidence and ranking it used. The user can also choose an eligible offer with a written rationale. Approval records the choice and requests a contract.

## Demo personas and contract drafting

Use **Acting as** in the header to switch demo personas. The browser sends the choice in the `X-Sotant-Persona` header. This demo has no sign-in. Requests without a header act as Dom.

1. **Dom · Procurement** opens **Quotes**, checks the negotiated offers and sources, then chooses **Approve vendor**. Dom can also select any eligible offer with a written rationale. Approval snapshots the terms and specification, pauses competing negotiations, and creates a request in Terry’s **Inbox**. Dom reviews regret drafts in the vendor threads and decides whether to send them. Choosing another offer cancels the unsigned contract and replaces outstanding regret drafts.
2. **Terry · Legal** opens the request from **Inbox** and selects **Draft contract**. The worker fills the supply agreement template for GMT using the snapshot. Missing terms display as “Not stated”. Legal sees warnings for email-only confirmation, warranty below 12 months, and delivery with at most 14 days to spare. Relative delivery estimates assume an order on the request date.
3. Terry edits the Markdown and chooses **Save new version**. Each version retains its PDF. **Send for internal review** validates the approved figures and sends the version to Sam’s inbox.
4. **Sam · Finance** reviews every contract. **Alex · Director** reviews after Finance when the total reaches the configured threshold (GBP 50,000 by default), is unknown, or uses another currency. Reviewers record a note and can return the agreement to Legal or Procurement. Edits after a Legal return start a fresh review.
5. Terry selects **Send for signature** after approval. The PDF goes to the original RFQ thread. Cooperative and firm-on-price demo vendors can return a signature or ask one question first. The app keeps the acceptance message with the signed PDF and closes the item.
6. **Review package** on the contract page gives reviewers the decision evidence, vendor correspondence, negotiation logs and budget. The project procurement pack includes the signed agreements once each selected vendor’s contract is signed.

The API archives previous selection decisions as `legacy_selection_approvals` on upgrade. Dom can request contracts for previously selected offers by approving them again on **Quotes**. All personas can follow the decision and open saved PDFs. Only Legal can draft, edit and submit a contract.

## Import vendors

1. Share a Google Sheet or an XLSX file in Drive with the connected Google account and allow downloads. For account setup, use the OAuth client, `GOOGLE_DEMO_EMAIL`, and sign-in steps in the [Gmail and Drive demo](#gmail-and-drive-demo).
2. Put the headings `name`, `company name`, `contact email`, and `category` on the first nonblank row of the first worksheet. Include any additional columns you want to keep. The importer accepts common heading variations and can ask the configured OpenAI model to map unfamiliar headings.
3. Paste the file link into the rolodex and select **Import**. Check the counts and any row errors. Each imported contact links back to the file and shows its worksheet, row, and additional fields.

Contacts use a case-insensitive email key. The first valid entry for an email supplies the saved values. Re-import a file to append new contacts or finish pending suggestions. The importer sends the source category and recognized product, service, and capability fields to OpenAI for a separate suggested category. A standard set of headings lets imports run when suggestions are unavailable.

Columns headed price range, warranty, lead time, certifications, region, or products fill each vendor's commercial profile, which the rolodex shows as price band, warranty, and lead time. A value that can't be read stays **Unknown**. Select **Edit profile** to correct one. Edits are kept when the file is imported again, and edited capabilities and certifications are used in vendor matching.

To load about 30 fictional biogas suppliers with profiles, run `uv run python -m backend.seed_demo_vendors`, or with Compose `docker compose exec backend python -m backend.seed_demo_vendors`. Some suppliers have gaps or conflicts on purpose. When `DEMO_VENDOR_EMAIL` is set, the seed also adds Demo Pump Works at that address, so it can receive simulated replies. Running the seed again adds nothing new.

Imports support a 10 MB download, a 50 MB expanded workbook, 5,000 data rows, and 128 columns. Each run can classify up to 50 distinct combinations of category and product information. The import summary shows when more suggestions are pending.

## Run locally

Use Node.js 22.13 or newer and uv with Python 3.11 or newer. Copy `.env.example` to `.env` in the repository root and set `OPENAI_API_KEY` for model calls. The default model is `gpt-5.4-mini`. Set `OPENAI_MODEL` to use another OpenAI model. The rolodex uses structured output and the playground uses tool calling.

For project and vendor storage, start PostgreSQL with `docker compose up -d db` and set the host-run `DATABASE_URL` in `.env` to match the database settings.

Start the API from the repository root.

```sh
uv run --locked uvicorn backend.main:app --reload --port 8010
```

Start the project worker in another terminal.

```sh
uv run --locked python -m backend.project_worker
```

Start Vite from the repository root.

```sh
cd frontend
npm ci
npm run dev
```

Open the [vendor rolodex](http://localhost:5173/vendors) or ask for the current time in UTC in the [agent playground](http://localhost:5173/playground). Vite proxies `/api` requests to FastAPI on port 8010. The [API docs](http://127.0.0.1:8010/docs) and [health endpoint](http://127.0.0.1:8010/api/health) are available without an API key.

Run the checks with `uv run --locked python -m unittest discover -s tests`. Set `PROJECT_TEST_DATABASE_URL` and `VENDOR_TEST_DATABASE_URL` to a PostgreSQL database where the test user can create disposable schemas to include the database checks.

## Gmail and Drive demo

Run the demo from FastAPI’s `/docs` using one Google account and Google’s free Standard tier. [Google API pricing](https://developers.google.com/workspace/guides/quota-usage-tiers)

1. Sign in to Google Cloud as the demo account. Create a **Personal mode** OAuth client of type **Desktop app**, enable the **Gmail API** and **Google Drive API** in its project, and download the client JSON. Save it as `.google/client.json` in the repository root. [Personal mode setup](https://support.google.com/cloud/answer/15544987#quick-setup-for-personal-use)
2. Upload a private `.xlsx` workbook that the demo account can download. Use `name` and `email` as the first worksheet’s column headings. For example, use `Example Pumps` with `pumps@example.com` and `Example Valves` with `valves@example.com`. Copy the file ID from the `/file/d/{file-id}/view` portion of its Drive link.
3. Copy `.env.example` to `.env` if you haven’t already, and set the three Google values. Use an address you control for the test recipient.

   ```dotenv
   GOOGLE_DEMO_EMAIL=ambeskaradvait@gmail.com
   GOOGLE_TEST_RECIPIENT=your-second-inbox@example.com
   GOOGLE_DRIVE_FILE_ID=your-drive-file-id
   ```

4. Run the sign-in command and approve Gmail and Drive access in the browser. Start FastAPI on loopback. The sign-in command saves the refresh token in the gitignored `.google/` directory. Repeat it if the token is revoked or you change the demo account.

   ```sh
   uv run --locked python -m backend.google_auth
   uv run --locked uvicorn backend.main:app --host 127.0.0.1 --port 8010
   ```

Open the [FastAPI docs](http://127.0.0.1:8010/docs) and expand **Google demo**.

1. Execute `GET /api/google/drive/vendors`. Edit a vendor row in the workbook and execute it again to see the change.
2. Execute `POST /api/google/gmail/send` with `{"subject": "Demo RFQ for a pump seal", "body": "Please quote one seal and include your lead time."}`. It sends to `GOOGLE_TEST_RECIPIENT` and returns a `thread_id`.
3. Reply from the test inbox with a quote in the body. Execute `GET /api/google/gmail/threads/{thread_id}` with the saved ID to see both messages. The demo shows the plain-text body when available and the Gmail snippet for HTML-only messages.

## Simulated vendor replies

Vendors with reserved `.invalid` email addresses reply through the local demo mailbox, including imported vendors and vendors loaded by `backend.seed_demo_vendors`. The simulator uses preset wording for local replies so the first response needs no Gmail or model call. For each RFQ it draws a hidden position from the vendor's profile: cooperative, firm on price, slow delivery, spec gap, or decline. Code decides every price, lead time, warranty, and requirement confirmation, and the configured OpenAI model only writes a short number-free paragraph. To fix the scenario for a demo, call `PUT /api/projects/{project_id}/rfqs/{rfq_id}/simulation` with `{"scenario": "cooperative"}` after the RFQ is sent and before the vendor replies.

The project worker can also reply as one demo vendor after Gmail confirms an RFQ, specification revision, or clarification sent from the app. On an RFQ the agent is negotiating, it uses the same scenario simulator. It picks a quote, partial quote, clarification request, or decline and uses the configured OpenAI model to write the email. The reply appears in the original Gmail conversation and under **Correspondence** for reply review.

1. For the one-account setup, add and verify `ambeskaradvait+alias@gmail.com` under **Gmail → Settings → Accounts and Import → Send mail as**. Set these values in `.env` alongside the buyer account and `OPENAI_API_KEY`. [Gmail Send mail as setup](https://support.google.com/mail/answer/22370)

   ```dotenv
   DEMO_VENDOR_MODE=alias
   DEMO_VENDOR_EMAIL=ambeskaradvait+alias@gmail.com
   ```

2. Import a demo vendor contact with that exact email address and start a fresh RFQ. Send it from the app and verify that Gmail shows the alias as the sender in the original conversation. Check **Correspondence** for the vendor reply and its review.
3. If Gmail cannot verify the alias or the reply fails the sender or threading check, set `DEMO_VENDOR_MODE=mailbox` and use a separate Gmail account's primary address as `DEMO_VENDOR_EMAIL`. While signed in to Google Cloud as that vendor account, create a Personal mode Desktop OAuth client, enable the Gmail API, and save the client JSON to `.google/vendor-client.json`. Personal mode clients authorize only the account that created them. [Google Personal mode setup](https://support.google.com/cloud/answer/15544987#quick-setup-for-personal-use)
4. Run `uv run --locked python -m backend.google_auth --vendor` and sign in to the vendor account. The command saves `.google/vendor-token.json`. Import a demo contact with the separate address and repeat the check with a fresh RFQ.

For Docker Compose, apply the schema and worker settings with `docker compose up -d --build backend project-worker`. For a host-run setup, start the API to apply the schema, then restart the worker to pick up `.env`. Set `DEMO_VENDOR_MODE=off` to pause simulated replies. When a reply fails or Gmail cannot confirm delivery, the worker logs the buyer delivery ID and the reason.

## Product notes

[Biogas plant procurement](docs/README.md)
