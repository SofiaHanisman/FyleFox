# Backend (FastAPI)

## Run

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env   # first time only; edit as needed
uvicorn app.main:app --reload
```

- API docs: http://localhost:8000/docs
- Health: `GET /health`
- Example: `GET /api/items`, `GET /api/items/{id}`, `POST /api/items`

## Auth

JWT access tokens, delivered in an **httpOnly, Secure, SameSite=Lax cookie** (never in the
response body), so frontend JavaScript cannot read the token. Set `JWT_SECRET` in `.env`.

| Method | Path                 | Body                                             | Result                           |
| ------ | -------------------- | ------------------------------------------------ | -------------------------------- |
| POST   | `/api/auth/register` | `full_name`, `email`, `password`, `account_type`; optional `phone`, location, and landlord business/portfolio fields | 201 + user, sets cookie; 409 if email taken |
| POST   | `/api/auth/login`    | `email`, `password`                              | 200 + user, sets cookie; 401     |
| POST   | `/api/auth/logout`   | –                                                | 204, clears cookie               |
| GET    | `/api/auth/me`       | –                                                | 200 + user; 401 if not logged in |

Protect any route with `user: User = Depends(get_current_user)` from
`app.controllers.auth_controller`. Passwords are hashed with Argon2.

## Free quote summary (Gemini)

`POST /api/quotes/free-summary` — multipart form with 1–5 `files` (PDF, JPEG/PNG/WebP/GIF photo up to 5 MB,
or `.eml` email whose PDF/image attachments are included). The combined upload limit is 14 MB.
Files are read in memory and sent to Gemini;
nothing is stored. Returns job type, a per-quote row (trader, total, price check, scope items, warranty,
deposit, questions to ask), an AI-extracted line-item count when extraction appears complete, and audit findings.
Arithmetic is checked against extracted figures; incomplete or illegible extractions can still miss errors.
The UK price check and price range are Gemini's own estimates, not verified benchmarks (prototype only). Findings about missing
information and terms need human review and are not legal advice.

Set `GEMINI_API_KEY` in `.env` using a key from https://aistudio.google.com/apikey.

Prototype access: while `PROTOTYPE_FULL_ACCESS=true` (the default), any account without a subscription
is treated as Project Pass (homeowners) or Landlord Pro (landlords). A plan chosen on the Plans page still
takes priority. Set it to `false` to go back to the free plan by default.
Optionally set `GEMINI_MODEL` (default: `gemini-3.5-flash-lite`). Remove the old `ANTHROPIC_*` settings.
Errors: 422 unsupported/oversized file or not a quote, 429 rate limited, 503 AI service unavailable.

```powershell
curl.exe -F "files=@quote-a.pdf" -F "files=@quote-b.jpg" http://localhost:8000/api/quotes/free-summary
```

`POST /api/quotes/free-summary/recheck` — JSON `{ "summary": <a free-summary response>, "corrections": [{ "label": "B",
"field": "quoted_total" }] }`. Used after the user corrects details the AI read wrongly (`field` is `trader_name`,
`quoted_total`, `vat_included`, `deposit_percent`, `warranty`, or `scope` with `item`). No files are sent; the corrected
values are kept as entered and Gemini rewrites only the price check, questions, AI findings, price range and overall
note. Arithmetic findings from the printed figures are kept. Same error codes as above.

## Homeowner projects and invoice review

All `/api/projects` endpoints require the auth cookie and only access the current user's jobs.
`GET /api/projects/current` returns the newest non-closed/non-cancelled project, or JSON `null` for an empty account.
`GET /api/projects/{id}` retrieves a specific owned project. Responses use camelCase project fields.

- `POST /api/projects`: `title`, `location`, `traderName`, `quoteScope`, `acceptedQuotePence`, optional `startedOn` and `completionDueOn`.
  Creates a property, trader, job and accepted quote from the user's entered agreement, not AI assumptions.
- `POST /api/projects/{id}/changes`: `description`, signed `amountPence`, `agreedVia` (`email`, `text`, `call`, `in_app`), `agreedOn`.
- `POST /api/projects/{id}/payments`: positive `amountPence`, `kind` (`deposit`, `stage`, `final`, `other`), `paidOn`.
- `GET /api/projects`: all of the user's jobs, newest first, with `isCurrent`, final quote, paid and invoice counts.
- `POST /api/projects/{id}/finish`: marks a job finished (`closed`) so it moves to past jobs; it stays readable by id.
- `POST /api/projects/{id}/start`: records work in progress and sets the start date if missing.
- `PUT /api/projects/{id}/final-quote`: `lines` of `{description, totalPence}` (1–100). Replaces the accepted quote's
  line items and sets the accepted total to their sum. The final quote is these lines plus agreed changes.
- `POST /api/projects/{id}/final-quote/extract`: multipart `file` (same formats and limits as invoices). Gemini reads
  the quote's priced items and returns `lines`, `totalPence` and `note` to prefill the editor. Nothing is saved.
- `POST /api/projects/{id}/invoices`: multipart `file`, using the free-summary PDF/image/email formats and limits.
- `PUT /api/projects/{id}/invoices/{invoice_id}/checked`: the homeowner's checked `lines` (`description`, `totalPence`,
  `match`, `matchesRef`), `totalPence` and `amountDuePence`. Recalculates the comparison and checks without AI and
  marks changed lines as edited.
- `POST /api/projects/{id}/invoices/{invoice_id}/price-check`: `reference` and `scope_matches`; updates a saved invoice's UK guide comparison without re-uploading the original.

Invoice review uses `GEMINI_API_KEY` and `GEMINI_MODEL`, compares the uploaded invoice with saved scope,
accepted quote lines, changes and payments, and checks an explicitly final amount payable against the saved balance.
The extracted details, lines and review are persisted in PostgreSQL; original files are transient and not retained.
Each review also stores `analysis.comparison`: the AI matches every invoice line to a final-quote item (`Q1`… quote
lines, `C1`… agreed changes), then the server calculates per item whether the invoice matches, charges more or less,
leaves it off, or adds charges not in the final quote, plus final quote total vs invoice total. Matches are also saved
on `invoice_line_items` (`matched_quote_line_id`, `matched_change_id`, `result`).

Accuracy safeguards (all server-side, no AI):
- `read_check`: line amounts (+ separately added VAT) must equal the total, and total minus credited payments must
  equal the amount due.
- Text-layer check: for digital PDFs and emails, every amount printed in the document is extracted with `pypdf`
  (`document_amounts_pence`); each AI-read amount is marked `in_document`. Photos and scans can't be checked.
- Explanations: the AI gives a `match_reason` for each line; the server adds a `calculation` to each comparison row.

Review does not approve or pay invoices. Incomplete agreements or unclear payment credits need human review.
Chat and inbound email forwarding are not implemented.

UK invoice pricing uses curated Checkatrade guide figures checked on 6 December 2026:
- `gas_combi_replacement`: like-for-like replacement range GBP 2,500-4,000; the guide's gas combi supply/install average is GBP 3,000 (October 2026 table).
- `standard_bathroom_renovation`: low/medium-end complete renovation including materials, GBP 5,500-8,000; published guide average GBP 7,000 (March 2026 table).

Sources: https://www.checkatrade.com/blog/cost-guides/new-boiler-cost/ and
https://www.checkatrade.com/blog/cost-guides/new-bathroom-cost/.
These are guide estimates, not a measured national invoice average. VAT basis is not specified in the cited figures,
so the verdict stays `unclear`; any displayed percentage is an unadjusted numerical difference, not a fair-price assessment.
Only final, full GBP totals with confirmed matching scope are plotted, never the balance after deposits.
Gemini classifies scope, but cannot supply benchmark prices. Unsupported jobs have no invented reference.
Existing invoices can select a reference and confirm scope in the UI. Refresh the curated figures when the sources change.

Apply `db/migrations/002_add_invoice_reviews.sql` to an existing database before using these endpoints.
For a fresh database, apply the baseline schema and both migrations in order.

Tests: `.venv/bin/python -m unittest discover -s tests -v`.
Set `DDI_TEST_DATABASE=1` to also run HTTP/PostgreSQL integration tests using the configured database;
all test records are created in a transaction and rolled back.

## Landlord Overview

`GET /api/landlord/overview` returns the signed-in landlord's properties, full project records,
trader counts, latest certificates by property/type, open actions, and calendar events across all months.
`POST /api/landlord/properties` creates a rental property using `addressLine1` and optional
`town`, `postcode`, `propertyType`, and `bedrooms`. Both endpoints require a landlord account (403 otherwise).

Use optional `propertyId` on `POST /api/projects` to create another job for an existing owned property;
foreign properties return 404. Without it, a new property is created and marked rental for landlord accounts.
Existing project endpoints handle payments, changes, work start, AI invoices and UK price checks.

Payment totals use recorded payments within the UK tax year starting on 6 April, up to today in London.
Per-property totals exclude unassigned jobs; the portfolio total includes them. Repair-category totals include
only explicitly confirmed `repairs_maintenance` classifications and do not establish tax deductibility.
Compliance figures reflect stored certificates and repair reports, not a complete legal compliance assessment.
Chat remains disabled. No example properties, invented alerts or payment figures are returned.
No additional migration is needed beyond the existing baseline and invoice-review migration.

## Plans and entitlements

`GET /api/plans/me` returns the signed-in user's current plan and entitlements; `PUT /api/plans/me` with `{"plan": ...}`
switches plan. Plans use the existing `subscriptions` table: `free` (Quote Check, £0), `quote_check` (QuoteAI, £8.99, 7 days),
`project_pass` (£11.99/month), `landlord` (£14.99/month, 10 properties) and `landlord_pro` (£34.99/month, unlimited).
`PUT` is a **mock checkout**: it activates the plan without taking payment. Set `MOCK_PLAN_CHECKOUT=false` to return 501 until
a payment provider is added. Gated features return 403: invoice checks need Project Pass or higher, adding properties is limited
by plan (free landlords: 1), and the landlord endpoints below need the plan noted.

## Landlord compliance, expenses and scorecards

All endpoints are under `/api/landlord`, need a landlord account and are scoped to the owner.

| Endpoint | Plan |
| --- | --- |
| `GET/POST /certificates`, `DELETE /certificates/{id}` | Landlord or higher |
| `GET /expenses?tax_year=`, `GET /expenses.csv?tax_year=` | Landlord or higher |
| `GET/POST /repair-reports`, `POST /repair-reports/{id}/status` | Landlord Pro |
| `PUT /expenses/jobs/{job_id}` (confirm tax category) | Landlord Pro |
| `GET /trader-scorecards` | Landlord Pro |

Repair response deadlines use fixed defaults (emergency 1 day, urgent 3, routine 14). Not implemented: tenant-facing
submission, photo uploads, and extra users. Categories record the landlord's own classification and are not tax advice.

## Business workspace (supplier documents)

Apply `db/migrations/003_add_business_workspace.sql` first. It adds the `business` account type, the `starter`, `growth`
and `business` plans, and the workspace tables.

Plans (business accounts only): Starter £39 (150 documents/month, 12-month retention), Growth £89 (500, 24 months,
configurable checks, integrations, exception reporting) and Business £199 (1,500, 72 months, admin roles, audit log,
supplier report, priority support, onboarding). `PUT /api/plans/me` accepts `billingPeriod: "yearly"` for these plans
(10 months charged). `POST /api/plans/trial` starts a one-off 14-day Growth trial capped at 50 documents. Overage is
calculated at £0.09 per document; nothing is charged.

All endpoints are under `/api/business`. Workspace endpoints use the caller's own workspace, or the one in the
`X-Workspace-Id` header (the owner's user id) for invited members. Roles: owner > admin > reviewer > viewer.

| Area | Endpoints |
| --- | --- |
| Workspaces | `GET /workspaces` (invites are linked by email on first call) |
| Documents | `GET /documents` (search `q`, `doc_type`, `status`, `supplier`, `date_from`, `date_to`, `min_total`, `max_total`), `POST /documents` (multipart `files`, optional `doc_type`), `POST /documents/manual`, `POST /documents/samples`, `GET/PUT/DELETE /documents/{id}`, `GET /documents/{id}/file` |
| Exceptions | `GET /exceptions?status=&document_id=`, `PUT /exceptions/{id}` (`status`, `note`, `helpful`) |
| Dashboard and reports | `GET /dashboard`, `GET /usage`, `GET /metrics`, `GET /reports/exceptions.csv` (Growth), `GET /reports/suppliers.csv` (Business) |
| Settings | `GET/PUT /settings`, `GET /data-processing`, `POST /data-processing/accept`, `GET /audit-log` (Business) |
| Team | `GET/POST /members`, `PUT/DELETE /members/{id}` (roles other than reviewer need Business) |
| Integrations | `GET /integrations`, `POST/DELETE /integrations/{provider}`, `POST /integrations/{provider}/sync` |
| Support | `GET/POST /support` (`kind`: `support` or `onboarding`) |
| Partners and pilot | `GET/POST /partner`, `GET/POST /referral`, `GET/POST /pilot` |

Checks run without AI on every change: missing fields, line and total arithmetic, duplicate numbers and same-amount
invoices within a window, invoice vs purchase order (missing or unknown PO, other supplier, items not ordered, quantity
and unit price over the order, repeat billing over the order total), invoiced vs delivered quantities, credit notes to
apply, supplier statement lines with missing or different invoices, and an optional sign-off limit. Open exceptions are
recalculated; decided ones keep their outcome.

Mocks in this prototype:
- Extraction (`document_extraction.py`) reads the text layer of digital PDFs with patterns instead of AI. Photos and
  scans arrive empty for manual entry at the review step. Each upload records the plan's assumed £0.03 processing cost.
- Storage (`object_storage.py`) keeps originals in `OBJECT_STORAGE_DIR` (default `backend/var/object-storage`).
- Accounting integrations (Xero, QuickBooks, Sage, FreeAgent) only record a connection; sync marks checked invoices
  and credit notes with nothing open or queried as exported.
- Payments, support tickets and onboarding bookings are stored only; nothing is charged or sent.

Uploads need the data processing agreement to be accepted by an admin. Files must be PDF, JPG or PNG (checked by
content), up to 10 MB each and 20 per upload. Documents past the retention date are deleted with their files when the
workspace is next opened. Set `DATA_REGION` to the real hosting region; the sub-processor list is a draft to confirm.

The pilot has 5 places: free for 42 days, then plans chosen within the next 365 days are half price. Accountant partners
get a `FOX-` code and see 20% of their referred clients' monthly plan price; invited accountants switch between client
workspaces.

## Database Setup

The schema lives in `db/schema.sql` (PostgreSQL, re-runnable). Fill in the `DATABASE_*`
values in `.env`, then from `backend/`:

```powershell
python -m scripts.apply_schema --dry-run   # validate, then roll back
python -m scripts.apply_schema             # apply
```

Apply `db/migrations/001_add_registration_profile_fields.sql` separately to add the
nullable registration profile columns to an existing database. Keep `db/schema.sql`
as the original baseline schema.

## Structure

Requests flow **router → controller → service → repository**, wired with FastAPI `Depends`:

```
app/
  main.py            # app, CORS, router registration
  core/config.py     # settings loaded from .env (CORS_ORIGINS, ...)
  routers/           # HTTP routes only; delegate to controllers
  controllers/       # map HTTP <-> service, translate domain errors to status codes
  services/          # business logic, no HTTP knowledge
  repositories/      # data access (in-memory for now)
  schemas/           # Pydantic models
```

To add a feature, create one file per layer (see `items`) and register the router in `main.py`.
