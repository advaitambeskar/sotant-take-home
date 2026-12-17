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

1. Open a project to see its **Items** and upload one or more spec PDFs. The worker infers item names, references, quantities, attributes, and requirements. Review the proposed items in **PDF imports**, then open a saved item to see its **Specification**, **Vendor outreach**, **Quotes**, and **Activity**.
2. Approving the first revision with requirements starts vendor selection. The worker compares up to 60 distinct suppliers from the approved rolodex and automatically prepares RFQs for up to five evidenced matches. The drafts ask vendors to confirm any open mandatory requirements. **Vendor outreach** shows prepared drafts and exceptions. **Activity** holds supporting evidence. Use **Find vendors** to rerun matching or look for keyword results without an OpenAI key.
3. Review each draft and select **Send via Gmail**. Gmail sends the PDFs pinned to the approved revisions. The worker checks linked threads about once a minute and sends one reminder in the same conversation after 72 hours without a reply. A newer exchange, a new applicable spec revision, or closing the RFQ stops the reminder.
4. Open the RFQ to see the incoming messages, the agent’s summary and cited facts, and any draft clarification. The agent reads searchable text in available PDF attachments and flags attachments that need manual review.
5. Create a spec revision when requirements change. **Preview RFQ impact** shows affected open RFQs, and approval queues follow-ups. Record or extract offers from an issued RFQ, then record or dismiss the extracted proposals in the vendor’s correspondence. Compare recorded offers in **Quotes**. After selecting a vendor, download the procurement pack from the project **Overview**.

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
4. **Confirm.** When one eligible quote clearly leads the comparison, or only one eligible quote remains and there are no unresolved competing vendors, the package offers **Finalize [vendor]**. The selection endpoint checks the displayed package against current evidence and saves the decision with the evidence and ranking it used. The user can also choose an eligible offer with a written rationale. The finalization records the choice in the project.

## Demo personas and internal approval

Use **Acting as** in the header to switch between four demo personas. The choice is saved in the browser and sent with each API request in the `X-Sotant-Persona` header. The server checks it. This is a demo role switcher, not sign-in. Requests without the header act as the procurement officer.

| Persona | Can do |
| --- | --- |
| Dom · Procurement officer | Everything in projects, RFQs, quotes and the vendor rolodex, including selecting vendors |
| Terry · Legal counsel | Read everything, approve or return selections at the legal stage |
| Sam · Finance controller | Read everything, set project budgets, approve or return selections at the finance stage |
| Alex · Operations director | Read everything, give final sign-off on selections that need it |

Selecting a vendor starts internal approval for that item. Legal and Finance approve in either order. The director signs off last when the spend is at or above `DIRECTOR_APPROVAL_THRESHOLD_GBP` (default 50,000), is in another currency, or can't be established from the reviewed price terms. Spend comes from the quote's **Terms for ranking**: the item total, or the unit price times a numeric item quantity. A return needs a note and sends the selection back to procurement, which records a new selection to restart the chain.

**Approvals** lists the selections waiting on the current persona, and the project **Overview** shows the budget, committed spend and each selection's approval trail. The procurement pack downloads once every current selection is approved, and it includes the approval trail.

## Import vendors

1. Share a Google Sheet or an XLSX file in Drive with the connected Google account and allow downloads. For account setup, use the OAuth client, `GOOGLE_DEMO_EMAIL`, and sign-in steps in the [Gmail and Drive demo](#gmail-and-drive-demo).
2. Put the headings `name`, `company name`, `contact email`, and `category` on the first nonblank row of the first worksheet. Include any additional columns you want to keep. The importer accepts common heading variations and can ask the configured OpenAI model to map unfamiliar headings.
3. Paste the file link into the rolodex and select **Import**. Check the counts and any row errors. Each imported contact links back to the file and shows its worksheet, row, and additional fields.

Contacts use a case-insensitive email key. The first valid entry for an email supplies the saved values. Re-import a file to append new contacts or finish pending suggestions. The importer sends the source category and recognized product, service, and capability fields to OpenAI for a separate suggested category. A standard set of headings lets imports run when suggestions are unavailable.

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

The project worker can reply as one demo vendor after Gmail confirms an RFQ, specification revision, or clarification sent from the app. It picks a quote, partial quote, clarification request, or decline and uses the configured OpenAI model to write the email. The reply appears in the original Gmail conversation and under **Correspondence** for reply review.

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
