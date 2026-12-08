from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from uuid import UUID

from fastapi import Depends
from psycopg import Connection
from psycopg.types.json import Jsonb

from app.core.database import get_connection
from app.schemas.business import CheckSettings, DocumentFields
from app.services.supplier_checks import Finding

_DOC_COLUMNS = """d.id, d.doc_type, d.status, d.source, d.file_name, d.mime_type, d.size_bytes,
    d.storage_key IS NOT NULL AS has_file, d.supplier_name, d.reference, d.related_reference, d.issue_date,
    d.due_date, d.net_pence, d.vat_pence, d.total_pence, d.confidence, d.corrections_count, d.uploaded_at,
    d.reviewed_at, d.exported_at, d.retain_until,
    (SELECT count(*) FROM supplier_exceptions e WHERE e.document_id = d.id AND e.status = 'open')::int AS open_exceptions"""

_EXCEPTION_SELECT = """SELECT e.id, e.document_id, d.doc_type, d.supplier_name, d.reference AS document_reference,
           e.related_document_id, r.reference AS related_reference, e.check_code, e.severity, e.title, e.explanation,
           e.amount_pence, e.status, e.outcome_note, e.helpful, coalesce(u.full_name, u.email) AS decided_by_name,
           e.decided_at, e.created_at
    FROM supplier_exceptions e
    JOIN supplier_documents d ON d.id = e.document_id
    LEFT JOIN supplier_documents r ON r.id = e.related_document_id
    LEFT JOIN users u ON u.id = e.decided_by"""

_SETTING_FIELDS = tuple(CheckSettings.model_fields)


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class BusinessRepository:
    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    # Workspaces and members
    def user(self, user_id: UUID):
        return self.conn.execute(
            "SELECT id, email, full_name, business_name, account_type FROM users WHERE id = %s", (user_id,)).fetchone()

    def link_invites(self, user_id: UUID, email: str) -> None:
        self.conn.execute(
            "UPDATE workspace_members SET user_id = %s, joined_at = now() WHERE user_id IS NULL AND lower(email) = lower(%s)",
            (user_id, email))

    def memberships(self, user_id: UUID):
        return self.conn.execute(
            """SELECT m.owner_id, m.role, coalesce(u.business_name, u.full_name, u.email) AS name
               FROM workspace_members m JOIN users u ON u.id = m.owner_id
               WHERE m.user_id = %s AND u.account_type = 'business' ORDER BY m.invited_at""",
            (user_id,)).fetchall()

    def members(self, owner_id: UUID):
        return self.conn.execute(
            """SELECT m.id, m.email, u.full_name, m.role, m.invited_at, m.joined_at
               FROM workspace_members m LEFT JOIN users u ON u.id = m.user_id
               WHERE m.owner_id = %s ORDER BY m.invited_at, m.id""",
            (owner_id,)).fetchall()

    def add_member(self, owner_id: UUID, email: str, role: str, invited_by: UUID) -> bool:
        row = self.conn.execute(
            """INSERT INTO workspace_members (owner_id, email, role, invited_by, user_id, joined_at)
               SELECT %s, %s, %s, %s, u.id, CASE WHEN u.id IS NULL THEN NULL ELSE now() END
               FROM (SELECT 1) one LEFT JOIN users u ON lower(u.email) = lower(%s)
               ON CONFLICT DO NOTHING RETURNING id""",
            (owner_id, email, role, invited_by, email)).fetchone()
        return row is not None

    def member_email(self, owner_id: UUID, member_id: UUID) -> str | None:
        row = self.conn.execute("SELECT email FROM workspace_members WHERE id = %s AND owner_id = %s",
                                (member_id, owner_id)).fetchone()
        return row["email"] if row else None

    def set_member_role(self, owner_id: UUID, member_id: UUID, role: str) -> None:
        self.conn.execute("UPDATE workspace_members SET role = %s WHERE id = %s AND owner_id = %s",
                          (role, member_id, owner_id))

    def remove_member(self, owner_id: UUID, member_id: UUID) -> None:
        self.conn.execute("DELETE FROM workspace_members WHERE id = %s AND owner_id = %s", (member_id, owner_id))

    # Settings
    def settings(self, owner_id: UUID):
        return self.conn.execute("SELECT * FROM business_settings WHERE owner_id = %s", (owner_id,)).fetchone()

    def save_settings(self, owner_id: UUID, data: CheckSettings) -> None:
        columns = ", ".join(_SETTING_FIELDS)
        placeholders = ", ".join(["%s"] * len(_SETTING_FIELDS))
        updates = ", ".join(f"{name} = EXCLUDED.{name}" for name in _SETTING_FIELDS)
        self.conn.execute(
            f"""INSERT INTO business_settings (owner_id, {columns}) VALUES (%s, {placeholders})
                ON CONFLICT (owner_id) DO UPDATE SET {updates}, updated_at = now()""",
            (owner_id, *(getattr(data, name) for name in _SETTING_FIELDS)))

    def accept_dpa(self, owner_id: UUID, user_id: UUID) -> None:
        self.conn.execute(
            """INSERT INTO business_settings (owner_id, dpa_accepted_at, dpa_accepted_by) VALUES (%s, now(), %s)
               ON CONFLICT (owner_id) DO UPDATE SET dpa_accepted_at = now(), dpa_accepted_by = EXCLUDED.dpa_accepted_by,
                                                    updated_at = now()""",
            (owner_id, user_id))

    def dpa(self, owner_id: UUID):
        return self.conn.execute(
            """SELECT s.dpa_accepted_at AS accepted_at, coalesce(u.full_name, u.email) AS accepted_by_name
               FROM business_settings s LEFT JOIN users u ON u.id = s.dpa_accepted_by WHERE s.owner_id = %s""",
            (owner_id,)).fetchone()

    # Documents
    def documents(self, owner_id: UUID, *, q: str | None = None, doc_type: str | None = None, status: str | None = None,
                  supplier: str | None = None, date_from: date | None = None, date_to: date | None = None,
                  min_total: int | None = None, max_total: int | None = None, limit: int = 200):
        where, params = ["d.owner_id = %s"], [owner_id]
        if q:
            where.append("(d.supplier_name ILIKE %s OR d.reference ILIKE %s OR d.related_reference ILIKE %s "
                         "OR d.file_name ILIKE %s)")
            params += [_like(q)] * 4
        if supplier:
            where.append("d.supplier_name ILIKE %s")
            params.append(_like(supplier))
        for clause, value in (("d.doc_type = %s", doc_type), ("d.status = %s", status),
                              ("d.issue_date >= %s", date_from), ("d.issue_date <= %s", date_to),
                              ("d.total_pence >= %s", min_total), ("d.total_pence <= %s", max_total)):
            if value is not None:
                where.append(clause)
                params.append(value)
        rows = self.conn.execute(
            f"""SELECT {_DOC_COLUMNS} FROM supplier_documents d WHERE {' AND '.join(where)}
                ORDER BY coalesce(d.issue_date, d.uploaded_at::date) DESC, d.uploaded_at DESC, d.id LIMIT %s""",
            (*params, limit)).fetchall()
        return self._with_lines(rows)

    def document(self, owner_id: UUID, document_id: UUID):
        row = self.conn.execute(f"SELECT {_DOC_COLUMNS}, d.extracted, d.storage_key FROM supplier_documents d "
                                "WHERE d.owner_id = %s AND d.id = %s", (owner_id, document_id)).fetchone()
        return self._with_lines([row])[0] if row else None

    def check_inputs(self, owner_id: UUID):
        rows = self.conn.execute(
            """SELECT id, doc_type, supplier_name, reference, related_reference, issue_date, net_pence, vat_pence,
                      total_pence, uploaded_at FROM supplier_documents WHERE owner_id = %s""", (owner_id,)).fetchall()
        return self._with_lines(rows)

    def _with_lines(self, rows: list[dict]) -> list[dict]:
        if not rows:
            return rows
        lines = self.conn.execute(
            """SELECT document_id, description, quantity, unit_price_pence, total_pence FROM supplier_document_lines
               WHERE document_id = ANY(%s::uuid[]) ORDER BY document_id, position""",
            ([row["id"] for row in rows],)).fetchall()
        by_doc: dict[UUID, list[dict]] = {}
        for line in lines:
            by_doc.setdefault(line.pop("document_id"), []).append(line)
        for row in rows:
            row["lines"] = by_doc.get(row["id"], [])
        return rows

    def add_document(self, owner_id: UUID, user_id: UUID | None, fields: DocumentFields, *, status: str, source: str,
                     retain_until: date, extracted: dict | None = None, confidence: dict | None = None,
                     file_name: str | None = None, mime_type: str | None = None, size_bytes: int | None = None,
                     storage_key: str | None = None, cost_pence: Decimal = Decimal(0)) -> UUID:
        row = self.conn.execute(
            """INSERT INTO supplier_documents (owner_id, doc_type, status, source, file_name, mime_type, size_bytes,
                   storage_key, supplier_name, reference, related_reference, issue_date, due_date, net_pence, vat_pence,
                   total_pence, extracted, confidence, processing_cost_pence, uploaded_by, uploaded_at, retain_until,
                   reviewed_by, reviewed_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                       clock_timestamp(), %s, %s, CASE WHEN %s = 'confirmed' THEN now() END)
               RETURNING id""",
            (owner_id, fields.doc_type, status, source, file_name, mime_type, size_bytes, storage_key,
             fields.supplier_name, fields.reference, fields.related_reference, fields.issue_date, fields.due_date,
             fields.net_pence, fields.vat_pence, fields.total_pence, Jsonb(extracted or {}), Jsonb(confidence or {}),
             cost_pence, user_id, retain_until, user_id if status == "confirmed" else None, status)).fetchone()
        assert row is not None
        self._replace_lines(row["id"], fields)
        return row["id"]

    def review_document(self, document_id: UUID, user_id: UUID, fields: DocumentFields, corrections: int) -> None:
        self.conn.execute(
            """UPDATE supplier_documents SET doc_type = %s, supplier_name = %s, reference = %s, related_reference = %s,
                   issue_date = %s, due_date = %s, net_pence = %s, vat_pence = %s, total_pence = %s, status = 'confirmed',
                   corrections_count = %s, reviewed_by = %s, reviewed_at = now()
               WHERE id = %s""",
            (fields.doc_type, fields.supplier_name, fields.reference, fields.related_reference, fields.issue_date,
             fields.due_date, fields.net_pence, fields.vat_pence, fields.total_pence, corrections, user_id, document_id))
        self._replace_lines(document_id, fields)

    def _replace_lines(self, document_id: UUID, fields: DocumentFields) -> None:
        self.conn.execute("DELETE FROM supplier_document_lines WHERE document_id = %s", (document_id,))
        with self.conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO supplier_document_lines (document_id, position, description, quantity, unit_price_pence,
                       total_pence) VALUES (%s, %s, %s, %s, %s, %s)""",
                [(document_id, index, line.description, line.quantity, line.unit_price_pence, line.total_pence)
                 for index, line in enumerate(fields.lines)])

    def delete_documents(self, owner_id: UUID, document_ids: Iterable[UUID]) -> list[str]:
        rows = self.conn.execute(
            "DELETE FROM supplier_documents WHERE owner_id = %s AND id = ANY(%s::uuid[]) RETURNING storage_key",
            (owner_id, list(document_ids))).fetchall()
        return [row["storage_key"] for row in rows if row["storage_key"]]

    def sample_ids(self, owner_id: UUID) -> list[UUID]:
        return [row["id"] for row in self.conn.execute(
            "SELECT id FROM supplier_documents WHERE owner_id = %s AND source = 'sample'", (owner_id,)).fetchall()]

    def purge_expired(self, owner_id: UUID, today: date) -> list[str]:
        rows = self.conn.execute(
            "DELETE FROM supplier_documents WHERE owner_id = %s AND retain_until < %s RETURNING storage_key",
            (owner_id, today)).fetchall()
        return [row["storage_key"] or "" for row in rows]

    def set_retention(self, owner_id: UUID, months: int) -> None:
        self.conn.execute(
            """UPDATE supplier_documents SET retain_until = (uploaded_at + %s::int * interval '1 month')::date
               WHERE owner_id = %s""", (months, owner_id))

    def documents_uploaded_since(self, owner_id: UUID, since) -> int:
        row = self.conn.execute(
            "SELECT count(*)::int AS n FROM supplier_documents WHERE owner_id = %s AND source <> 'sample' "
            "AND uploaded_at >= %s", (owner_id, since)).fetchone()
        return row["n"] if row else 0

    def mark_exported(self, owner_id: UUID) -> dict:
        exported = self.conn.execute(
            """UPDATE supplier_documents d SET exported_at = now()
               WHERE d.owner_id = %s AND d.exported_at IS NULL AND d.status = 'confirmed'
                 AND d.doc_type IN ('invoice', 'credit_note')
                 AND NOT EXISTS (SELECT 1 FROM supplier_exceptions e WHERE e.document_id = d.id
                                 AND e.status IN ('open', 'queried'))
               RETURNING d.id""", (owner_id,)).fetchall()
        waiting = self.conn.execute(
            """SELECT count(*) FILTER (WHERE d.status = 'confirmed')::int AS exceptions,
                      count(*) FILTER (WHERE d.status = 'needs_review')::int AS review
               FROM supplier_documents d
               WHERE d.owner_id = %s AND d.exported_at IS NULL AND d.doc_type IN ('invoice', 'credit_note')""",
            (owner_id,)).fetchone()
        return {"exported": len(exported), "waiting_on_exceptions": waiting["exceptions"],
                "waiting_on_review": waiting["review"]}

    # Exceptions
    def exceptions(self, owner_id: UUID, status: str | None = None, document_id: UUID | None = None, limit: int = 500):
        where, params = ["e.owner_id = %s"], [owner_id]
        if status:
            where.append("e.status = %s")
            params.append(status)
        if document_id:
            where.append("e.document_id = %s")
            params.append(document_id)
        return self.conn.execute(
            f"""{_EXCEPTION_SELECT} WHERE {' AND '.join(where)}
                ORDER BY (e.status = 'open') DESC, CASE e.severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                         e.created_at DESC, e.id LIMIT %s""",
            (*params, limit)).fetchall()

    def exception(self, owner_id: UUID, exception_id: UUID):
        return self.conn.execute(f"{_EXCEPTION_SELECT} WHERE e.owner_id = %s AND e.id = %s",
                                 (owner_id, exception_id)).fetchone()

    def decide_exception(self, exception_id: UUID, user_id: UUID, status: str, note: str | None,
                         helpful: bool | None) -> None:
        self.conn.execute(
            """UPDATE supplier_exceptions SET status = %s, outcome_note = %s, helpful = %s, decided_by = %s,
                   decided_at = now() WHERE id = %s""",
            (status, note, helpful, user_id, exception_id))

    def sync_exceptions(self, owner_id: UUID, findings: list[Finding]) -> None:
        existing = {(row["document_id"], row["fingerprint"]): row for row in self.conn.execute(
            "SELECT id, document_id, fingerprint, status FROM supplier_exceptions WHERE owner_id = %s",
            (owner_id,)).fetchall()}
        wanted = {(finding.document_id, finding.fingerprint): finding for finding in findings}
        stale = [row["id"] for key, row in existing.items() if key not in wanted and row["status"] == "open"]
        if stale:
            self.conn.execute("DELETE FROM supplier_exceptions WHERE id = ANY(%s::uuid[])", (stale,))
        with self.conn.cursor() as cur:
            for key, finding in wanted.items():
                row = existing.get(key)
                values = (finding.check_code, finding.severity, finding.title, finding.explanation,
                          finding.amount_pence, finding.related_document_id)
                if row is None:
                    cur.execute(
                        """INSERT INTO supplier_exceptions (owner_id, document_id, fingerprint, check_code, severity,
                               title, explanation, amount_pence, related_document_id)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (owner_id, finding.document_id, finding.fingerprint, *values))
                elif row["status"] == "open":
                    cur.execute(
                        """UPDATE supplier_exceptions SET check_code = %s, severity = %s, title = %s, explanation = %s,
                               amount_pence = %s, related_document_id = %s WHERE id = %s""",
                        (*values, row["id"]))

    # Dashboard and reporting
    def counts(self, owner_id: UUID, month_start: date) -> dict:
        return self.conn.execute(
            """SELECT
                 (SELECT count(*) FROM supplier_documents WHERE owner_id = %(o)s AND uploaded_at >= %(m)s)::int AS processed,
                 (SELECT count(*) FROM supplier_documents WHERE owner_id = %(o)s AND status = 'needs_review')::int AS review,
                 (SELECT count(*) FROM supplier_exceptions WHERE owner_id = %(o)s AND status = 'open')::int AS open,
                 (SELECT count(*) FROM supplier_documents WHERE owner_id = %(o)s AND exported_at IS NOT NULL)::int AS exported""",
            {"o": owner_id, "m": month_start}).fetchone()

    def volumes(self, owner_id: UUID, months: int):
        return self.conn.execute(
            """SELECT to_char(m, 'YYYY-MM') AS month,
                      (SELECT count(*) FROM supplier_documents d WHERE d.owner_id = %(o)s
                         AND d.uploaded_at >= m AND d.uploaded_at < m + interval '1 month')::int AS documents,
                      (SELECT count(*) FROM supplier_exceptions e WHERE e.owner_id = %(o)s
                         AND e.created_at >= m AND e.created_at < m + interval '1 month')::int AS exceptions
               FROM generate_series(date_trunc('month', now()) - (%(n)s - 1) * interval '1 month',
                                    date_trunc('month', now()), interval '1 month') AS m
               ORDER BY m""",
            {"o": owner_id, "n": months}).fetchall()

    def supplier_activity(self, owner_id: UUID, limit: int | None):
        return self.conn.execute(
            """SELECT coalesce(d.supplier_name, 'Unknown supplier') AS supplier, count(*)::int AS documents,
                      coalesce(sum(d.total_pence) FILTER (WHERE d.doc_type = 'invoice'), 0)::int AS invoiced_pence,
                      coalesce(sum(abs(d.total_pence)) FILTER (WHERE d.doc_type = 'credit_note'), 0)::int AS credited_pence,
                      coalesce(sum((SELECT count(*) FROM supplier_exceptions e
                                    WHERE e.document_id = d.id AND e.status = 'open')), 0)::int AS open_exceptions
               FROM supplier_documents d WHERE d.owner_id = %s AND d.uploaded_at >= now() - interval '12 months'
               GROUP BY 1 ORDER BY documents DESC, supplier LIMIT %s""",
            (owner_id, limit)).fetchall()

    def recurring_mismatches(self, owner_id: UUID):
        return self.conn.execute(
            """SELECT coalesce(d.supplier_name, 'Unknown supplier') AS supplier, e.check_code, min(e.title) AS title,
                      count(*)::int AS count
               FROM supplier_exceptions e JOIN supplier_documents d ON d.id = e.document_id
               WHERE e.owner_id = %s AND e.check_code <> 'missing_fields'
               GROUP BY 1, 2 HAVING count(*) >= 2 ORDER BY count DESC, supplier""",
            (owner_id,)).fetchall()

    def metrics(self, owner_id: UUID) -> dict:
        return self.conn.execute(
            """SELECT
                 (SELECT count(*) FROM supplier_documents WHERE owner_id = %(o)s AND source <> 'sample')::int AS processed,
                 (SELECT count(*) FROM supplier_documents WHERE owner_id = %(o)s AND source = 'upload'
                    AND reviewed_at IS NOT NULL)::int AS reviewed,
                 (SELECT avg(corrections_count) FROM supplier_documents WHERE owner_id = %(o)s AND source = 'upload'
                    AND reviewed_at IS NOT NULL)::float AS corrections,
                 (SELECT avg(processing_cost_pence) FROM supplier_documents WHERE owner_id = %(o)s
                    AND source = 'upload')::float AS cost,
                 (SELECT count(*) FROM supplier_exceptions WHERE owner_id = %(o)s)::int AS raised,
                 (SELECT count(*) FROM supplier_exceptions WHERE owner_id = %(o)s AND helpful IS NOT NULL)::int AS rated,
                 (SELECT count(*) FROM supplier_exceptions WHERE owner_id = %(o)s AND helpful)::int AS helpful,
                 (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM decided_at - created_at) / 3600)
                    FROM supplier_exceptions WHERE owner_id = %(o)s AND decided_at IS NOT NULL)::float AS median_hours""",
            {"o": owner_id}).fetchone()

    # Audit log
    def audit(self, owner_id: UUID, actor_id: UUID | None, action: str, detail: str | None = None) -> None:
        self.conn.execute("INSERT INTO business_audit_events (owner_id, actor_id, action, detail) VALUES (%s, %s, %s, %s)",
                          (owner_id, actor_id, action, detail))

    def audit_events(self, owner_id: UUID, limit: int = 200):
        return self.conn.execute(
            """SELECT a.action, a.detail, coalesce(u.full_name, u.email) AS actor_name, a.created_at
               FROM business_audit_events a LEFT JOIN users u ON u.id = a.actor_id
               WHERE a.owner_id = %s ORDER BY a.created_at DESC, a.id LIMIT %s""",
            (owner_id, limit)).fetchall()

    # Integrations (mock)
    def integrations(self, owner_id: UUID):
        return self.conn.execute(
            "SELECT provider, connected_at, last_sync_at, exported_count FROM integration_connections WHERE owner_id = %s",
            (owner_id,)).fetchall()

    def connect(self, owner_id: UUID, provider: str) -> None:
        self.conn.execute("INSERT INTO integration_connections (owner_id, provider) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                          (owner_id, provider))

    def disconnect(self, owner_id: UUID, provider: str) -> bool:
        return self.conn.execute("DELETE FROM integration_connections WHERE owner_id = %s AND provider = %s",
                                 (owner_id, provider)).rowcount > 0

    def record_sync(self, owner_id: UUID, provider: str, exported: int) -> bool:
        return self.conn.execute(
            """UPDATE integration_connections SET last_sync_at = now(), exported_count = exported_count + %s
               WHERE owner_id = %s AND provider = %s""", (exported, owner_id, provider)).rowcount > 0

    # Accountant partners
    def partner(self, user_id: UUID):
        return self.conn.execute("SELECT firm_name, code FROM referral_partners WHERE user_id = %s",
                                 (user_id,)).fetchone()

    def create_partner(self, user_id: UUID, firm_name: str, code: str) -> bool:
        return self.conn.execute(
            "INSERT INTO referral_partners (user_id, firm_name, code) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (user_id, firm_name, code)).rowcount > 0

    def partner_by_code(self, code: str):
        return self.conn.execute("SELECT user_id, firm_name FROM referral_partners WHERE code = %s",
                                 (code,)).fetchone()

    def partner_clients(self, partner_id: UUID):
        return self.conn.execute(
            """SELECT coalesce(u.business_name, u.full_name, 'Client') AS name, r.created_at AS joined_at,
                      s.plan, s.price_pence, s.billing_period,
                      EXISTS (SELECT 1 FROM workspace_members m WHERE m.owner_id = u.id AND m.user_id = %(p)s)
                          AS has_workspace_access
               FROM referrals r JOIN users u ON u.id = r.referred_user_id
               LEFT JOIN LATERAL (
                   SELECT plan, price_pence, billing_period FROM subscriptions
                   WHERE user_id = u.id AND status IN ('active', 'trialing') AND (ends_at IS NULL OR ends_at > now())
                   ORDER BY starts_at DESC, created_at DESC LIMIT 1) s ON true
               WHERE r.partner_user_id = %(p)s ORDER BY r.created_at DESC""",
            {"p": partner_id}).fetchall()

    def referral(self, user_id: UUID):
        return self.conn.execute(
            """SELECT p.firm_name, r.created_at AS applied_at FROM referrals r
               JOIN referral_partners p ON p.user_id = r.partner_user_id WHERE r.referred_user_id = %s""",
            (user_id,)).fetchone()

    def add_referral(self, user_id: UUID, partner_id: UUID) -> bool:
        return self.conn.execute(
            "INSERT INTO referrals (referred_user_id, partner_user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (user_id, partner_id)).rowcount > 0

    # Pilot programme
    def pilot(self, owner_id: UUID):
        return self.conn.execute(
            "SELECT joined_at, pilot_ends_at, discount_ends_at FROM pilot_participants WHERE owner_id = %s",
            (owner_id,)).fetchone()

    def pilot_count(self) -> int:
        row = self.conn.execute("SELECT count(*)::int AS n FROM pilot_participants").fetchone()
        return row["n"] if row else 0

    def join_pilot(self, owner_id: UUID, places: int, pilot_days: int, discount_days: int) -> bool:
        # Serialises enrolment so two businesses can't take the last place at once.
        self.conn.execute("LOCK TABLE pilot_participants IN SHARE ROW EXCLUSIVE MODE")
        if self.pilot_count() >= places:
            return False
        self.conn.execute(
            """INSERT INTO pilot_participants (owner_id, pilot_ends_at, discount_ends_at)
               VALUES (%s, now() + %s::int * interval '1 day', now() + (%s::int + %s::int) * interval '1 day')
               ON CONFLICT DO NOTHING""",
            (owner_id, pilot_days, pilot_days, discount_days))
        return True

    # Support (mock: requests are stored, nothing is sent)
    def add_support_request(self, owner_id: UUID, user_id: UUID, kind: str, subject: str, message: str | None,
                            priority: str, preferred_date: date | None) -> None:
        self.conn.execute(
            """INSERT INTO support_requests (owner_id, requested_by, kind, subject, message, priority, preferred_date)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (owner_id, user_id, kind, subject, message, priority, preferred_date))

    def support_requests(self, owner_id: UUID):
        return self.conn.execute(
            """SELECT id, kind, subject, priority, preferred_date, status, created_at FROM support_requests
               WHERE owner_id = %s ORDER BY created_at DESC, id""", (owner_id,)).fetchall()


def get_business_repository(conn: Connection = Depends(get_connection)) -> BusinessRepository:
    return BusinessRepository(conn)
