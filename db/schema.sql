-- =============================================================================
-- Quote & invoice checking for property work (homeowners & landlords)
-- Derived from the "Prototype v2" wireframes.
--
-- Conventions
--   * UUID primary keys (gen_random_uuid, built into PostgreSQL 13+)
--   * Money stored as integer pence (*_pence) to avoid float rounding
--   * Enumerations are TEXT + CHECK so the script stays re-runnable
--   * Safe to run repeatedly: CREATE ... IF NOT EXISTS / OR REPLACE throughout
-- =============================================================================

-- -----------------------------------------------------------------------------
-- Helpers
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- -----------------------------------------------------------------------------
-- Accounts & billing  (Pricing, sidebar plan card)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email         text NOT NULL UNIQUE,
    full_name     text,
    phone         text,
    account_type  text NOT NULL DEFAULT 'homeowner'
                  CHECK (account_type IN ('homeowner', 'landlord')),
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
-- Argon2 hash; never store or log plain passwords. Added after the first release,
-- so it is an ALTER to stay re-runnable on databases that already have `users`.
ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash text;
-- Emails are compared case-insensitively at login; stop "A@x.com" and "a@x.com" both registering.
CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower_idx ON users (lower(email));

CREATE TABLE IF NOT EXISTS subscriptions (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id        uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    plan           text NOT NULL
                   CHECK (plan IN ('free', 'quote_check', 'project_pass', 'landlord', 'landlord_pro')),
    status         text NOT NULL DEFAULT 'active'
                   CHECK (status IN ('trialing', 'active', 'cancelled', 'expired')),
    price_pence    integer NOT NULL DEFAULT 0 CHECK (price_pence >= 0),
    billing_period text NOT NULL DEFAULT 'one_off'
                   CHECK (billing_period IN ('one_off', 'monthly', 'yearly')),
    starts_at      timestamptz NOT NULL DEFAULT now(),
    trial_ends_at  timestamptz,
    ends_at        timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS subscriptions_user_idx ON subscriptions(user_id);

-- -----------------------------------------------------------------------------
-- Properties & tenancies  (Landlord dashboard, Property detail)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS properties (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id           uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    is_rental          boolean NOT NULL DEFAULT true,   -- false = homeowner's own home
    address_line1      text NOT NULL,
    address_line2      text,
    town               text,
    postcode           text,
    property_type      text,                            -- e.g. flat, terraced house
    bedrooms           smallint CHECK (bedrooms >= 0),
    monthly_rent_pence integer CHECK (monthly_rent_pence >= 0),
    let_since          date,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS properties_owner_idx ON properties(owner_id);

CREATE TABLE IF NOT EXISTS tenancies (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    property_id       uuid NOT NULL REFERENCES properties(id) ON DELETE CASCADE,
    tenant_name       text NOT NULL,
    tenant_email      text,
    tenant_phone      text,
    preferred_contact text CHECK (preferred_contact IN ('email', 'phone', 'sms')),
    access_notes      text,                             -- "weekday mornings"
    tenancy_type      text NOT NULL DEFAULT 'periodic'
                      CHECK (tenancy_type IN ('fixed', 'periodic')),
    started_on        date NOT NULL,
    ended_on          date,
    created_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS tenancies_property_idx ON tenancies(property_id);

-- -----------------------------------------------------------------------------
-- Traders  (Traders & scorecards, trader checks)
-- Each user keeps their own trader list; scorecard figures are derived from
-- quotes/invoices rather than stored.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS traders (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id               uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name                   text NOT NULL,
    trade                  text,                        -- "Plumbing & heating"
    email                  text,
    phone                  text,
    companies_house_number text,
    gas_safe_number        text,
    created_at             timestamptz NOT NULL DEFAULT now(),
    updated_at             timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS traders_owner_idx ON traders(owner_id);

CREATE TABLE IF NOT EXISTS trader_checks (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    trader_id   uuid NOT NULL REFERENCES traders(id) ON DELETE CASCADE,
    check_type  text NOT NULL
                CHECK (check_type IN ('gas_safe', 'companies_house', 'trade_scheme', 'insurance', 'reviews')),
    result      text NOT NULL CHECK (result IN ('passed', 'failed', 'not_found', 'missing_on_quote')),
    reference   text,
    details     text,
    checked_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS trader_checks_trader_idx ON trader_checks(trader_id);

-- -----------------------------------------------------------------------------
-- Tenant repair reports  (Tenant report phone flow, Compliance repair timers)
-- -----------------------------------------------------------------------------
CREATE SEQUENCE IF NOT EXISTS tenant_report_ref_seq START 1000;

CREATE TABLE IF NOT EXISTS tenant_reports (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    reference         text NOT NULL UNIQUE
                      DEFAULT ('R-' || nextval('tenant_report_ref_seq')),
    property_id       uuid NOT NULL REFERENCES properties(id) ON DELETE CASCADE,
    tenancy_id        uuid REFERENCES tenancies(id) ON DELETE SET NULL,
    category          text NOT NULL
                      CHECK (category IN ('damp_mould', 'leak', 'heating', 'electrical', 'pests', 'other')),
    description       text NOT NULL,
    urgency           text NOT NULL DEFAULT 'routine'
                      CHECK (urgency IN ('emergency', 'urgent', 'routine')),
    access_preference text,
    status            text NOT NULL DEFAULT 'reported'
                      CHECK (status IN ('reported', 'acknowledged', 'investigate', 'repair', 'closed')),
    reported_at       timestamptz NOT NULL DEFAULT now(),
    respond_by        timestamptz,
    closed_at         timestamptz,
    updated_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS tenant_reports_property_idx ON tenant_reports(property_id);

-- Dated timeline for the ombudsman evidence pack.
CREATE TABLE IF NOT EXISTS tenant_report_events (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    report_id  uuid NOT NULL REFERENCES tenant_reports(id) ON DELETE CASCADE,
    status     text NOT NULL
               CHECK (status IN ('reported', 'acknowledged', 'investigate', 'repair', 'closed')),
    note       text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS tenant_report_events_report_idx ON tenant_report_events(report_id);

-- Landlord's own response targets ("Set my response targets").
CREATE TABLE IF NOT EXISTS response_targets (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id             uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    category            text NOT NULL
                        CHECK (category IN ('damp_mould', 'leak', 'heating', 'electrical', 'pests', 'other')),
    urgency             text NOT NULL CHECK (urgency IN ('emergency', 'urgent', 'routine')),
    respond_within_days integer NOT NULL CHECK (respond_within_days >= 0),
    UNIQUE (user_id, category, urgency)
);

-- -----------------------------------------------------------------------------
-- Jobs / projects  (Property job, Homeowner project dashboard, Tax)
-- A job is one piece of work at a property: quotes -> agreed -> invoice check.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS jobs (
    id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id               uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    property_id            uuid REFERENCES properties(id) ON DELETE SET NULL,
    tenant_report_id       uuid REFERENCES tenant_reports(id) ON DELETE SET NULL,
    title                  text NOT NULL,                -- "Boiler replacement"
    description            text,
    status                 text NOT NULL DEFAULT 'requesting_quotes'
                           CHECK (status IN ('requesting_quotes', 'comparing', 'agreed', 'in_progress',
                                             'invoiced', 'paid', 'closed', 'cancelled')),
    payment_terms          text,                         -- "Deposit + balance on completion"
    started_on             date,
    completion_due_on      date,
    tax_category           text
                           CHECK (tax_category IN ('repairs_maintenance', 'safety_certificates',
                                                   'professional_fees', 'improvement', 'other')),
    tax_category_confirmed boolean NOT NULL DEFAULT false, -- "Repair or improvement?" review
    created_at             timestamptz NOT NULL DEFAULT now(),
    updated_at             timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS jobs_owner_idx ON jobs(owner_id);
CREATE INDEX IF NOT EXISTS jobs_property_idx ON jobs(property_id);

-- Checklist shown on the "Agreed & tracking" tab.
CREATE TABLE IF NOT EXISTS job_checklist_items (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id     uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    position   integer NOT NULL DEFAULT 0,
    label      text NOT NULL,
    done_at    timestamptz
);
CREATE INDEX IF NOT EXISTS job_checklist_items_job_idx ON job_checklist_items(job_id);

-- -----------------------------------------------------------------------------
-- Documents  (uploads: PDFs, photos, forwarded emails, certificates)
-- Files live in object storage; this table holds metadata + where to find them.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS documents (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id         uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    property_id      uuid REFERENCES properties(id) ON DELETE SET NULL,
    job_id           uuid REFERENCES jobs(id) ON DELETE SET NULL,
    tenant_report_id uuid REFERENCES tenant_reports(id) ON DELETE SET NULL,
    kind             text NOT NULL
                     CHECK (kind IN ('quote', 'invoice', 'receipt', 'certificate', 'photo',
                                     'tenancy_agreement', 'inventory', 'email', 'evidence_pack', 'other')),
    source           text NOT NULL DEFAULT 'upload'
                     CHECK (source IN ('upload', 'photo', 'email', 'generated')),
    file_name        text NOT NULL,
    mime_type        text,
    storage_path     text NOT NULL,
    size_bytes       bigint CHECK (size_bytes >= 0),
    uploaded_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS documents_owner_idx ON documents(owner_id);
CREATE INDEX IF NOT EXISTS documents_job_idx ON documents(job_id);
CREATE INDEX IF NOT EXISTS documents_property_idx ON documents(property_id);

-- -----------------------------------------------------------------------------
-- Quote requests  (Traders: "Request quotes")
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS quote_requests (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id     uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    trader_id  uuid NOT NULL REFERENCES traders(id) ON DELETE CASCADE,
    status     text NOT NULL DEFAULT 'sent'
               CHECK (status IN ('sent', 'received', 'declined', 'expired')),
    needed_by  date,
    nudge_at   timestamptz,
    sent_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (job_id, trader_id)
);

-- -----------------------------------------------------------------------------
-- Quotes & line items  (Quote check, Compare quotes)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS quotes (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id          uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    trader_id       uuid REFERENCES traders(id) ON DELETE SET NULL,
    document_id     uuid REFERENCES documents(id) ON DELETE SET NULL,
    reference       text,
    quoted_on       date,
    valid_until     date,
    total_pence     integer CHECK (total_pence >= 0),
    vat_included    boolean,
    deposit_pct     numeric(5,2) CHECK (deposit_pct BETWEEN 0 AND 100),
    warranty_months integer CHECK (warranty_months >= 0),
    status          text NOT NULL DEFAULT 'received'
                    CHECK (status IN ('received', 'shortlisted', 'accepted', 'rejected', 'superseded')),
    ai_summary      jsonb,                              -- free summary, flags, badges
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS quotes_job_idx ON quotes(job_id);
CREATE INDEX IF NOT EXISTS quotes_trader_idx ON quotes(trader_id);
-- At most one accepted quote per job.
CREATE UNIQUE INDEX IF NOT EXISTS quotes_one_accepted_per_job
    ON quotes(job_id) WHERE status = 'accepted';

CREATE TABLE IF NOT EXISTS quote_line_items (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    quote_id           uuid NOT NULL REFERENCES quotes(id) ON DELETE CASCADE,
    position           integer NOT NULL DEFAULT 0,
    description        text NOT NULL,
    category           text CHECK (category IN ('materials', 'labour', 'removal', 'parts',
                                                'certificate', 'fee', 'other')),
    quantity           numeric(10,2),
    unit_price_pence   integer,
    total_pence        integer,
    inclusion          text NOT NULL DEFAULT 'included'
                       CHECK (inclusion IN ('included', 'excluded', 'missing', 'extra')),
    typical_low_pence  integer,                         -- UK price check range
    typical_high_pence integer
);
CREATE INDEX IF NOT EXISTS quote_line_items_quote_idx ON quote_line_items(quote_id);

-- -----------------------------------------------------------------------------
-- Agreed changes / variations  (Agreed & tracking, project dashboard)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS job_changes (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id               uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    description          text NOT NULL,
    amount_pence         integer NOT NULL,              -- negative = reduction
    agreed_via           text NOT NULL CHECK (agreed_via IN ('email', 'text', 'call', 'in_app')),
    agreed_on            date NOT NULL DEFAULT current_date,
    evidence_document_id uuid REFERENCES documents(id) ON DELETE SET NULL,
    created_at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS job_changes_job_idx ON job_changes(job_id);

-- -----------------------------------------------------------------------------
-- Invoices & line items  (Check before you pay)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS invoices (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id         uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    trader_id      uuid REFERENCES traders(id) ON DELETE SET NULL,
    document_id    uuid REFERENCES documents(id) ON DELETE SET NULL,
    invoice_number text,
    issued_on      date,
    due_on         date,
    total_pence    integer CHECK (total_pence >= 0),
    status         text NOT NULL DEFAULT 'to_check'
                   CHECK (status IN ('to_check', 'discrepancies', 'query_sent', 'approved', 'paid')),
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS invoices_job_idx ON invoices(job_id);

CREATE TABLE IF NOT EXISTS invoice_line_items (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id            uuid NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    position              integer NOT NULL DEFAULT 0,
    description           text NOT NULL,
    total_pence           integer,
    matched_quote_line_id uuid REFERENCES quote_line_items(id) ON DELETE SET NULL,
    matched_change_id     uuid REFERENCES job_changes(id) ON DELETE SET NULL,
    result                text
                          CHECK (result IN ('matches', 'matches_change', 'not_agreed',
                                            'charged_twice', 'over', 'under'))
);
CREATE INDEX IF NOT EXISTS invoice_line_items_invoice_idx ON invoice_line_items(invoice_id);

CREATE TABLE IF NOT EXISTS payments (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id       uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    invoice_id   uuid REFERENCES invoices(id) ON DELETE SET NULL,
    kind         text NOT NULL CHECK (kind IN ('deposit', 'stage', 'final', 'other')),
    amount_pence integer NOT NULL CHECK (amount_pence > 0),
    paid_on      date NOT NULL DEFAULT current_date,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS payments_job_idx ON payments(job_id);

-- -----------------------------------------------------------------------------
-- Messages with traders  (negotiation emails, clarifying questions, replies)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS messages (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id       uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    trader_id    uuid REFERENCES traders(id) ON DELETE SET NULL,
    direction    text NOT NULL CHECK (direction IN ('outbound', 'inbound')),
    channel      text NOT NULL DEFAULT 'email' CHECK (channel IN ('email', 'sms', 'in_app')),
    purpose      text CHECK (purpose IN ('negotiation', 'clarification', 'quote_request',
                                         'payment_query', 'general')),
    body         text NOT NULL,
    ai_drafted   boolean NOT NULL DEFAULT false,
    sent_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_job_idx ON messages(job_id);

-- -----------------------------------------------------------------------------
-- Compliance  (Certificate vault, EPC planner)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS certificates (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    property_id          uuid NOT NULL REFERENCES properties(id) ON DELETE CASCADE,
    document_id          uuid REFERENCES documents(id) ON DELETE SET NULL,
    trader_id            uuid REFERENCES traders(id) ON DELETE SET NULL,
    cert_type            text NOT NULL
                         CHECK (cert_type IN ('gas_safety', 'eicr', 'epc', 'smoke_co_alarms', 'other')),
    issued_on            date,
    expires_on           date,
    epc_rating           char(1) CHECK (epc_rating IN ('A', 'B', 'C', 'D', 'E', 'F', 'G')),
    engineer_name        text,
    notes                text,
    remind_days_before   integer NOT NULL DEFAULT 30 CHECK (remind_days_before >= 0),
    created_at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS certificates_property_idx ON certificates(property_id);
CREATE INDEX IF NOT EXISTS certificates_expires_idx ON certificates(expires_on);

CREATE TABLE IF NOT EXISTS epc_upgrades (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    property_id          uuid NOT NULL REFERENCES properties(id) ON DELETE CASCADE,
    job_id               uuid REFERENCES jobs(id) ON DELETE SET NULL,
    title                text NOT NULL,                 -- "Loft insulation top-up"
    estimated_cost_pence integer CHECK (estimated_cost_pence >= 0),
    rating_points        integer,
    status               text NOT NULL DEFAULT 'planned'
                         CHECK (status IN ('planned', 'quoting', 'in_progress', 'done')),
    created_at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS epc_upgrades_property_idx ON epc_upgrades(property_id);

-- -----------------------------------------------------------------------------
-- Action Centre & reminders  (dashboards, "Coming up")
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS actions (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    property_id uuid REFERENCES properties(id) ON DELETE CASCADE,
    job_id      uuid REFERENCES jobs(id) ON DELETE CASCADE,
    kind        text NOT NULL
                CHECK (kind IN ('better_deal', 'check_invoice', 'clarify', 'compliance_due',
                                'repair_deadline', 'portfolio_deal')),
    title       text NOT NULL,
    reason      text,
    status      text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'dismissed')),
    due_at      timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS actions_user_open_idx ON actions(user_id) WHERE status = 'open';

CREATE TABLE IF NOT EXISTS reminders (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    property_id uuid REFERENCES properties(id) ON DELETE CASCADE,
    job_id      uuid REFERENCES jobs(id) ON DELETE CASCADE,
    title       text NOT NULL,                          -- "Register boiler warranty"
    due_on      date,
    done_at     timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS reminders_user_idx ON reminders(user_id);

-- -----------------------------------------------------------------------------
-- updated_at triggers
-- -----------------------------------------------------------------------------
DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['users', 'properties', 'traders', 'tenant_reports',
                             'jobs', 'quotes', 'invoices']
    LOOP
        EXECUTE format(
            'CREATE OR REPLACE TRIGGER %I_set_updated_at BEFORE UPDATE ON %I
             FOR EACH ROW EXECUTE FUNCTION set_updated_at()', t, t);
    END LOOP;
END;
$$;

-- -----------------------------------------------------------------------------
-- Row Level Security
-- Supabase exposes the public schema through its REST API. With RLS on and no
-- policies, the anon/authenticated API roles can read nothing, while this
-- backend (connecting as the table owner) is unaffected. Add policies later
-- if the frontend ever talks to Supabase directly.
-- -----------------------------------------------------------------------------
DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['users', 'subscriptions', 'properties', 'tenancies', 'traders',
                             'trader_checks', 'tenant_reports', 'tenant_report_events',
                             'response_targets', 'jobs', 'job_checklist_items', 'documents',
                             'quote_requests', 'quotes', 'quote_line_items', 'job_changes',
                             'invoices', 'invoice_line_items', 'payments', 'messages',
                             'certificates', 'epc_upgrades', 'actions', 'reminders']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    END LOOP;
END;
$$;
