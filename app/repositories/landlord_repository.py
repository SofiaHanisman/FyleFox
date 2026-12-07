from datetime import date
from uuid import UUID

from fastapi import Depends
from psycopg import Connection

from app.core.database import get_connection
from app.schemas.landlord import PropertyCreate


class LandlordRepository:
    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    def properties(self, owner_id: UUID, tax_start: date, today: date):
        return self.conn.execute(
            """SELECT p.id, p.address_line1, p.address_line2, p.town, p.postcode, p.property_type, p.bedrooms,
                      (SELECT count(*) FROM jobs j WHERE j.property_id = p.id AND j.owner_id = p.owner_id
                       AND j.status NOT IN ('paid', 'closed', 'cancelled')) AS open_jobs,
                      COALESCE((SELECT SUM(pay.amount_pence) FROM payments pay JOIN jobs j ON j.id = pay.job_id
                                WHERE j.property_id = p.id AND j.owner_id = p.owner_id
                                AND pay.paid_on BETWEEN %s AND %s), 0) AS spend_pence,
                      COALESCE((SELECT SUM(pay.amount_pence) FROM payments pay JOIN jobs j ON j.id = pay.job_id
                                WHERE j.property_id = p.id AND j.owner_id = p.owner_id
                                AND j.tax_category = 'repairs_maintenance' AND j.tax_category_confirmed
                                AND pay.paid_on BETWEEN %s AND %s), 0) AS repair_spend_pence
               FROM properties p WHERE p.owner_id = %s ORDER BY p.created_at, p.id""",
            (tax_start, today, tax_start, today, owner_id),
        ).fetchall()

    def project_ids(self, owner_id: UUID):
        return self.conn.execute(
            "SELECT id FROM jobs WHERE owner_id = %s ORDER BY created_at DESC, id DESC", (owner_id,),
        ).fetchall()

    def payment_totals(self, owner_id: UUID, tax_start: date, today: date):
        return self.conn.execute(
            """SELECT COALESCE(SUM(pay.amount_pence), 0) AS paid_pence,
                      COALESCE(SUM(pay.amount_pence) FILTER (WHERE j.tax_category = 'repairs_maintenance'
                               AND j.tax_category_confirmed), 0) AS repair_spend_pence
               FROM payments pay JOIN jobs j ON j.id = pay.job_id
               WHERE j.owner_id = %s AND pay.paid_on BETWEEN %s AND %s""",
            (owner_id, tax_start, today),
        ).fetchone()

    def traders(self, owner_id: UUID):
        return self.conn.execute(
            """SELECT t.id, t.name, t.trade,
                      (SELECT count(DISTINCT q.job_id) FROM quotes q JOIN jobs j ON j.id = q.job_id
                       WHERE q.trader_id = t.id AND j.owner_id = t.owner_id) AS jobs,
                      (SELECT count(*) FROM invoices i JOIN jobs j ON j.id = i.job_id
                       WHERE i.trader_id = t.id AND j.owner_id = t.owner_id
                       AND j.status NOT IN ('paid', 'closed', 'cancelled')
                       AND i.status IN ('to_check', 'discrepancies', 'query_sent')) AS invoices_to_review
               FROM traders t WHERE t.owner_id = %s ORDER BY t.name, t.id""", (owner_id,),
        ).fetchall()

    def certificates(self, owner_id: UUID):
        return self.conn.execute(
            """SELECT DISTINCT ON (c.property_id, c.cert_type) c.id, c.property_id, p.address_line1 AS address,
                      c.cert_type, c.expires_on, c.epc_rating
               FROM certificates c JOIN properties p ON p.id = c.property_id
               WHERE p.owner_id = %s
               ORDER BY c.property_id, c.cert_type, c.issued_on DESC NULLS LAST, c.created_at DESC, c.id DESC""",
            (owner_id,),
        ).fetchall()

    def repair_reports(self, owner_id: UUID):
        return self.conn.execute(
            """SELECT r.id, r.description, r.respond_by, p.address_line1 AS address
               FROM tenant_reports r JOIN properties p ON p.id = r.property_id
               WHERE p.owner_id = %s AND r.status != 'closed' AND r.respond_by IS NOT NULL
               ORDER BY r.respond_by, r.id""", (owner_id,),
        ).fetchall()

    def reminders(self, owner_id: UUID):
        return self.conn.execute(
            """SELECT r.id, r.title, r.due_on, p.address_line1 AS address, r.job_id
               FROM reminders r LEFT JOIN properties p ON p.id = r.property_id AND p.owner_id = r.user_id
               WHERE r.user_id = %s AND r.done_at IS NULL ORDER BY r.due_on NULLS LAST, r.id""",
            (owner_id,),
        ).fetchall()

    def actions(self, owner_id: UUID):
        return self.conn.execute(
            "SELECT id, title, reason AS detail, job_id AS project_id FROM actions "
            "WHERE user_id = %s AND status = 'open' ORDER BY due_at NULLS LAST, created_at, id",
            (owner_id,),
        ).fetchall()

    def property_count(self, owner_id: UUID) -> int:
        row = self.conn.execute("SELECT count(*) AS count FROM properties WHERE owner_id = %s", (owner_id,)).fetchone()
        assert row is not None
        return row["count"]

    def create_property(self, owner_id: UUID, data: PropertyCreate) -> UUID:
        row = self.conn.execute(
            """INSERT INTO properties (owner_id, is_rental, address_line1, town, postcode, property_type, bedrooms)
               VALUES (%s, true, %s, %s, %s, %s, %s) RETURNING id""",
            (owner_id, data.address_line1, data.town, data.postcode, data.property_type, data.bedrooms),
        ).fetchone()
        assert row is not None
        return row["id"]


def get_landlord_repository(conn: Connection = Depends(get_connection)) -> LandlordRepository:
    return LandlordRepository(conn)