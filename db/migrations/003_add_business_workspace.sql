-- Supplier document workspace for UK small businesses (FylFox business plan).
-- Safe to apply repeatedly.

ALTER TABLE users DROP CONSTRAINT IF EXISTS users_account_type_check;
ALTER TABLE users ADD CONSTRAINT users_account_type_check
    CHECK (account_type IN ('homeowner', 'landlord', 'business'));

ALTER TABLE subscriptions DROP CONSTRAINT IF EXISTS subscriptions_plan_check;
ALTER TABLE subscriptions ADD CONSTRAINT subscriptions_plan_check
    CHECK (plan IN ('free', 'quote_check', 'project_pass', 'landlord', 'landlord_pro',
                    'starter', 'growth', 'business'));

-- One row per workspace; the workspace is identified by its owner's user id.
CREATE TABLE IF NOT EXISTS business_settings (
    owner_id                 uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    check_duplicates         boolean NOT NULL DEFAULT true,
    check_purchase_orders    boolean NOT NULL DEFAULT true,
    check_credit_notes       boolean NOT NULL DEFAULT true,
    check_deliveries         boolean NOT NULL DEFAULT true,
    check_statements         boolean NOT NULL DEFAULT true,
    check_arithmetic         boolean NOT NULL DEFAULT true,
    price_tolerance_percent  numeric(5, 2) NOT NULL DEFAULT 0
                             CHECK (price_tolerance_percent BETWEEN 0 AND 50),
    duplicate_window_days    integer NOT NULL DEFAULT 14 CHECK (duplicate_window_days BETWEEN 0 AND 365),
    approval_threshold_pence integer CHECK (approval_threshold_pence >= 0),
    -- NULL keeps documents for the plan's maximum retention.
    retention_months         integer CHECK (retention_months BETWEEN 1 AND 120),
    dpa_accepted_at          timestamptz,
    dpa_accepted_by          uuid REFERENCES users(id) ON DELETE SET NULL,
    updated_at               timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS workspace_members (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id   uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    email      text NOT NULL,
    user_id    uuid REFERENCES users(id) ON DELETE CASCADE,
    role       text NOT NULL DEFAULT 'reviewer' CHECK (role IN ('admin', 'reviewer', 'viewer')),
    invited_by uuid REFERENCES users(id) ON DELETE SET NULL,
    invited_at timestamptz NOT NULL DEFAULT now(),
    joined_at  timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS workspace_members_owner_email_idx ON workspace_members (owner_id, lower(email));
CREATE INDEX IF NOT EXISTS workspace_members_email_idx ON workspace_members (lower(email));

CREATE TABLE IF NOT EXISTS supplier_documents (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id              uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    doc_type              text NOT NULL
                          CHECK (doc_type IN ('invoice', 'purchase_order', 'credit_note', 'delivery_note',
                                              'supplier_statement')),
    status                text NOT NULL DEFAULT 'needs_review' CHECK (status IN ('needs_review', 'confirmed')),
    source                text NOT NULL DEFAULT 'upload' CHECK (source IN ('upload', 'sample', 'manual')),
    file_name             text,
    mime_type             text,
    size_bytes            bigint CHECK (size_bytes >= 0),
    storage_key           text,
    supplier_name         text,
    reference             text,
    -- PO number on an invoice or delivery note; invoice number on a credit note.
    related_reference     text,
    issue_date            date,
    due_date              date,
    net_pence             integer,
    vat_pence             integer,
    total_pence           integer,
    extracted             jsonb NOT NULL DEFAULT '{}'::jsonb,
    confidence            jsonb NOT NULL DEFAULT '{}'::jsonb,
    corrections_count     integer NOT NULL DEFAULT 0 CHECK (corrections_count >= 0),
    processing_cost_pence numeric(8, 3) NOT NULL DEFAULT 0,
    uploaded_by           uuid REFERENCES users(id) ON DELETE SET NULL,
    uploaded_at           timestamptz NOT NULL DEFAULT now(),
    reviewed_by           uuid REFERENCES users(id) ON DELETE SET NULL,
    reviewed_at           timestamptz,
    exported_at           timestamptz,
    retain_until          date NOT NULL
);
CREATE INDEX IF NOT EXISTS supplier_documents_owner_idx ON supplier_documents (owner_id, uploaded_at DESC);
CREATE INDEX IF NOT EXISTS supplier_documents_supplier_idx ON supplier_documents (owner_id, lower(supplier_name));

CREATE TABLE IF NOT EXISTS supplier_document_lines (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id      uuid NOT NULL REFERENCES supplier_documents(id) ON DELETE CASCADE,
    position         integer NOT NULL,
    description      text NOT NULL,
    quantity         numeric(12, 3),
    unit_price_pence integer,
    total_pence      integer
);
CREATE INDEX IF NOT EXISTS supplier_document_lines_document_idx ON supplier_document_lines (document_id, position);

CREATE TABLE IF NOT EXISTS supplier_exceptions (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id            uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    document_id         uuid NOT NULL REFERENCES supplier_documents(id) ON DELETE CASCADE,
    related_document_id uuid REFERENCES supplier_documents(id) ON DELETE SET NULL,
    check_code          text NOT NULL,
    fingerprint         text NOT NULL,
    severity            text NOT NULL CHECK (severity IN ('high', 'medium', 'low')),
    title               text NOT NULL,
    explanation         text NOT NULL,
    amount_pence        integer,
    status              text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'approved', 'queried', 'resolved')),
    outcome_note        text,
    helpful             boolean,
    decided_by          uuid REFERENCES users(id) ON DELETE SET NULL,
    decided_at          timestamptz,
    created_at          timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (document_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS supplier_exceptions_owner_idx ON supplier_exceptions (owner_id, status, created_at DESC);

CREATE TABLE IF NOT EXISTS business_audit_events (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id   uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    actor_id   uuid REFERENCES users(id) ON DELETE SET NULL,
    action     text NOT NULL,
    detail     text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS business_audit_events_owner_idx ON business_audit_events (owner_id, created_at DESC);

CREATE TABLE IF NOT EXISTS integration_connections (
    owner_id       uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider       text NOT NULL CHECK (provider IN ('xero', 'quickbooks', 'sage', 'freeagent')),
    connected_at   timestamptz NOT NULL DEFAULT now(),
    last_sync_at   timestamptz,
    exported_count integer NOT NULL DEFAULT 0,
    PRIMARY KEY (owner_id, provider)
);

CREATE TABLE IF NOT EXISTS referral_partners (
    user_id    uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    firm_name  text NOT NULL,
    code       text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS referrals (
    referred_user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    partner_user_id  uuid NOT NULL REFERENCES referral_partners(user_id) ON DELETE CASCADE,
    created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS pilot_participants (
    owner_id         uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    joined_at        timestamptz NOT NULL DEFAULT now(),
    pilot_ends_at    timestamptz NOT NULL,
    discount_ends_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS support_requests (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id       uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    requested_by   uuid REFERENCES users(id) ON DELETE SET NULL,
    kind           text NOT NULL CHECK (kind IN ('support', 'onboarding')),
    subject        text NOT NULL,
    message        text,
    priority       text NOT NULL CHECK (priority IN ('standard', 'priority')),
    preferred_date date,
    status         text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    created_at     timestamptz NOT NULL DEFAULT now()
);

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['business_settings', 'workspace_members', 'supplier_documents',
                             'supplier_document_lines', 'supplier_exceptions', 'business_audit_events',
                             'integration_connections', 'referral_partners', 'referrals',
                             'pilot_participants', 'support_requests']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    END LOOP;
END;
$$;
