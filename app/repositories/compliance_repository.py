from datetime import date
from uuid import UUID

from fastapi import Depends
from psycopg import Connection

from app.core.database import get_connection
from app.schemas.compliance import CertificateCreate, RepairReportCreate


class ComplianceRepository:
    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    def property_owned(self, owner_id: UUID, property_id: UUID) -> bool:
        return self.conn.execute("SELECT 1 FROM properties WHERE id = %s AND owner_id = %s",
                                 (property_id, owner_id)).fetchone() is not None

    def certificates(self, owner_id: UUID):
        return self.conn.execute(
            """SELECT c.id, c.property_id, p.address_line1 AS address, c.cert_type, c.issued_on, c.expires_on,
                      c.epc_rating, c.engineer_name, c.notes, c.remind_days_before
               FROM certificates c JOIN properties p ON p.id = c.property_id
               WHERE p.owner_id = %s ORDER BY c.expires_on NULLS LAST, c.created_at DESC, c.id""",
            (owner_id,),
        ).fetchall()

    def add_certificate(self, data: CertificateCreate) -> None:
        self.conn.execute(
            """INSERT INTO certificates (property_id, cert_type, issued_on, expires_on, epc_rating, engineer_name,
                                         notes, remind_days_before)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (data.property_id, data.cert_type, data.issued_on, data.expires_on, data.epc_rating,
             data.engineer_name, data.notes, data.remind_days_before),
        )

    def delete_certificate(self, owner_id: UUID, certificate_id: UUID) -> bool:
        return self.conn.execute(
            "DELETE FROM certificates c USING properties p WHERE c.id = %s AND p.id = c.property_id AND p.owner_id = %s",
            (certificate_id, owner_id),
        ).rowcount > 0

    def repair_reports(self, owner_id: UUID):
        reports = self.conn.execute(
            """SELECT r.id, r.reference, r.property_id, p.address_line1 AS address, r.category, r.description,
                      r.urgency, r.access_preference, r.status, r.reported_at, r.respond_by, r.closed_at
               FROM tenant_reports r JOIN properties p ON p.id = r.property_id
               WHERE p.owner_id = %s ORDER BY (r.status = 'closed'), r.respond_by NULLS LAST, r.reported_at DESC, r.id""",
            (owner_id,),
        ).fetchall()
        events = self.conn.execute(
            "SELECT report_id, status, note, created_at FROM tenant_report_events WHERE report_id = ANY(%s::uuid[]) "
            "ORDER BY created_at, id",
            ([report["id"] for report in reports],),
        ).fetchall()
        return reports, events

    def report_owned(self, owner_id: UUID, report_id: UUID) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM tenant_reports r JOIN properties p ON p.id = r.property_id WHERE r.id = %s AND p.owner_id = %s",
            (report_id, owner_id),
        ).fetchone() is not None

    def add_repair_report(self, data: RepairReportCreate, respond_within_days: int) -> None:
        row = self.conn.execute(
            """INSERT INTO tenant_reports (property_id, category, description, urgency, access_preference, respond_by)
               VALUES (%s, %s, %s, %s, %s, now() + %s::int * interval '1 day') RETURNING id""",
            (data.property_id, data.category, data.description, data.urgency, data.access_preference,
             respond_within_days),
        ).fetchone()
        assert row is not None
        self.add_event(row["id"], "reported", "Reported by the landlord.")

    def add_event(self, report_id: UUID, status: str, note: str | None) -> None:
        self.conn.execute("INSERT INTO tenant_report_events (report_id, status, note, created_at) "
                          "VALUES (%s, %s, %s, clock_timestamp())", (report_id, status, note))

    def set_report_status(self, report_id: UUID, status: str) -> None:
        self.conn.execute(
            "UPDATE tenant_reports SET status = %s, closed_at = CASE WHEN %s::text = 'closed' THEN now() ELSE NULL END "
            "WHERE id = %s",
            (status, status, report_id),
        )

    def expenses(self, owner_id: UUID, starts_on: date, ends_on: date):
        return self.conn.execute(
            """SELECT pay.id AS payment_id, j.id AS job_id, pay.paid_on, p.address_line1 AS property, j.title AS job_title,
                      t.name AS trader_name, pay.kind, pay.amount_pence, j.tax_category,
                      j.tax_category_confirmed AS category_confirmed
               FROM payments pay JOIN jobs j ON j.id = pay.job_id
               LEFT JOIN properties p ON p.id = j.property_id AND p.owner_id = j.owner_id
               LEFT JOIN quotes q ON q.job_id = j.id AND q.status = 'accepted'
               LEFT JOIN traders t ON t.id = q.trader_id AND t.owner_id = j.owner_id
               WHERE j.owner_id = %s AND pay.paid_on BETWEEN %s AND %s
               ORDER BY pay.paid_on, pay.id""",
            (owner_id, starts_on, ends_on),
        ).fetchall()

    def set_job_category(self, owner_id: UUID, job_id: UUID, category: str) -> bool:
        return self.conn.execute(
            "UPDATE jobs SET tax_category = %s, tax_category_confirmed = true WHERE id = %s AND owner_id = %s",
            (category, job_id, owner_id),
        ).rowcount > 0

    def scorecards(self, owner_id: UUID):
        return self.conn.execute(
            """SELECT t.id, t.name, t.trade,
                      (SELECT count(DISTINCT q.job_id) FROM quotes q JOIN jobs j ON j.id = q.job_id
                       WHERE q.trader_id = t.id AND j.owner_id = t.owner_id) AS jobs,
                      COALESCE((SELECT SUM(q.total_pence) FROM quotes q JOIN jobs j ON j.id = q.job_id
                                WHERE q.trader_id = t.id AND j.owner_id = t.owner_id AND q.status = 'accepted'), 0) AS accepted_pence,
                      COALESCE((SELECT SUM(pay.amount_pence) FROM payments pay JOIN jobs j ON j.id = pay.job_id
                                JOIN quotes q ON q.job_id = j.id AND q.status = 'accepted'
                                WHERE q.trader_id = t.id AND j.owner_id = t.owner_id), 0) AS paid_pence,
                      (SELECT count(*) FROM job_changes c JOIN jobs j ON j.id = c.job_id
                       JOIN quotes q ON q.job_id = j.id AND q.status = 'accepted'
                       WHERE q.trader_id = t.id AND j.owner_id = t.owner_id) AS changes_count,
                      COALESCE((SELECT SUM(c.amount_pence) FROM job_changes c JOIN jobs j ON j.id = c.job_id
                                JOIN quotes q ON q.job_id = j.id AND q.status = 'accepted'
                                WHERE q.trader_id = t.id AND j.owner_id = t.owner_id), 0) AS changes_pence,
                      (SELECT count(*) FROM invoices i JOIN jobs j ON j.id = i.job_id
                       WHERE i.trader_id = t.id AND j.owner_id = t.owner_id AND i.ai_review IS NOT NULL) AS invoices_checked,
                      (SELECT count(*) FROM invoices i JOIN jobs j ON j.id = i.job_id
                       WHERE i.trader_id = t.id AND j.owner_id = t.owner_id AND i.ai_review IS NOT NULL
                       AND i.status = 'discrepancies') AS invoices_with_issues
               FROM traders t WHERE t.owner_id = %s ORDER BY t.name, t.id""",
            (owner_id,),
        ).fetchall()


def get_compliance_repository(conn: Connection = Depends(get_connection)) -> ComplianceRepository:
    return ComplianceRepository(conn)
