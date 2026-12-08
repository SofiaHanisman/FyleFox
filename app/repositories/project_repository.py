from uuid import UUID

from fastapi import Depends
from psycopg import Connection
from psycopg.types.json import Jsonb

from app.core.database import get_connection
from app.schemas.project import ChangeCreate, InvoiceAnalysis, PaymentCreate, ProjectCreate, QuoteLineInput

# Comparison status of an invoice line's matched item -> invoice_line_items.result
_LINE_RESULTS = {"matches": "matches", "over": "over", "under": "under", "not_agreed": "not_agreed"}


class ProjectRepository:
    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    def current(self, owner_id: UUID):
        return self.conn.execute(
            "SELECT id FROM jobs WHERE owner_id = %s AND status NOT IN ('closed', 'cancelled') "
            "ORDER BY created_at DESC, id DESC LIMIT 1", (owner_id,),
        ).fetchone()

    def get(self, owner_id: UUID, project_id: UUID, *, lock: bool = False):
        return self.conn.execute(
            "SELECT * FROM jobs WHERE owner_id = %s AND id = %s" + (" FOR UPDATE" if lock else ""),
            (owner_id, project_id),
        ).fetchone()

    def list_for_owner(self, owner_id: UUID):
        return self.conn.execute(
            """SELECT j.id, j.title, j.status, j.created_at, j.started_on, j.completion_due_on,
                      p.address_line1 AS location, t.name AS trader_name,
                      q.total_pence + COALESCE((SELECT SUM(amount_pence) FROM job_changes WHERE job_id = j.id), 0)
                          AS final_quote_pence,
                      COALESCE((SELECT SUM(amount_pence) FROM payments WHERE job_id = j.id), 0) AS paid_pence,
                      (SELECT COUNT(*) FROM invoices WHERE job_id = j.id AND ai_review IS NOT NULL) AS invoice_count,
                      (SELECT COUNT(*) FROM invoices WHERE job_id = j.id AND ai_review IS NOT NULL
                          AND status = 'discrepancies') AS flagged_invoice_count
               FROM jobs j LEFT JOIN properties p ON p.id = j.property_id AND p.owner_id = j.owner_id
               LEFT JOIN quotes q ON q.job_id = j.id AND q.status = 'accepted'
               LEFT JOIN traders t ON t.id = q.trader_id AND t.owner_id = j.owner_id
               WHERE j.owner_id = %s ORDER BY j.created_at DESC, j.id DESC LIMIT 200""",
            (owner_id,),
        ).fetchall()

    def details(self, owner_id: UUID, project_id: UUID):
        row = self.conn.execute(
            """SELECT j.*, p.address_line1 AS location, t.name AS trader_name,
                      q.id AS quote_id, q.total_pence AS accepted_quote_pence, q.trader_id,
                      COALESCE((SELECT SUM(amount_pence) FROM payments WHERE job_id = j.id), 0) AS paid_pence,
                      EXISTS(SELECT 1 FROM payments WHERE job_id = j.id AND kind = 'deposit') AS deposit_paid
               FROM jobs j LEFT JOIN properties p ON p.id = j.property_id AND p.owner_id = j.owner_id
               LEFT JOIN quotes q ON q.job_id = j.id AND q.status = 'accepted'
               LEFT JOIN traders t ON t.id = q.trader_id AND t.owner_id = j.owner_id
               WHERE j.owner_id = %s AND j.id = %s""", (owner_id, project_id),
        ).fetchone()
        if row is None:
            return None
        row["changes"] = self.conn.execute(
            "SELECT id, description, amount_pence, agreed_via, agreed_on FROM job_changes "
            "WHERE job_id = %s ORDER BY agreed_on, created_at, id", (project_id,),
        ).fetchall()
        row["reminders"] = self.conn.execute(
            "SELECT id, title, due_on FROM reminders WHERE user_id = %s AND job_id = %s "
            "AND done_at IS NULL ORDER BY due_on NULLS LAST, created_at", (owner_id, project_id),
        ).fetchall()
        row["quote_lines"] = self.conn.execute(
            "SELECT id, description, quantity, unit_price_pence, total_pence, inclusion FROM quote_line_items "
            "WHERE quote_id = %s ORDER BY position, id", (row["quote_id"],),
        ).fetchall()
        row["invoices"] = self.conn.execute(
            "SELECT id, file_name, created_at, status, ai_review FROM invoices "
            "WHERE job_id = %s AND ai_review IS NOT NULL ORDER BY created_at DESC, id DESC",
            (project_id,),
        ).fetchall()
        return row

    def get_property(self, owner_id: UUID, property_id: UUID):
        return self.conn.execute(
            "SELECT id, address_line1 FROM properties WHERE owner_id = %s AND id = %s",
            (owner_id, property_id),
        ).fetchone()

    def create(self, owner_id: UUID, data: ProjectCreate) -> UUID:
        with self.conn.transaction():
            property_row = self.get_property(owner_id, data.property_id) if data.property_id else self.conn.execute(
                "INSERT INTO properties (owner_id, is_rental, address_line1) "
                "SELECT id, account_type = 'landlord', %s FROM users WHERE id = %s RETURNING id",
                (data.location, owner_id),
            ).fetchone()
            trader = self.conn.execute(
                "INSERT INTO traders (owner_id, name) VALUES (%s, %s) RETURNING id", (owner_id, data.trader_name),
            ).fetchone()
            assert property_row and trader
            job = self.conn.execute(
                """INSERT INTO jobs (owner_id, property_id, title, description, status, started_on, completion_due_on)
                   VALUES (%s, %s, %s, %s, 'agreed', %s, %s) RETURNING id""",
                (owner_id, property_row["id"], data.title, data.quote_scope, data.started_on, data.completion_due_on),
            ).fetchone()
            assert job
            quote = self.conn.execute(
                "INSERT INTO quotes (job_id, trader_id, total_pence, status) VALUES (%s, %s, %s, 'accepted') RETURNING id",
                (job["id"], trader["id"], data.accepted_quote_pence),
            ).fetchone()
            assert quote
            self.conn.execute(
                "INSERT INTO quote_line_items (quote_id, description, total_pence) VALUES (%s, %s, %s)",
                (quote["id"], data.quote_scope, data.accepted_quote_pence),
            )
            return job["id"]

    def add_change(self, project_id: UUID, data: ChangeCreate) -> None:
        self.conn.execute(
            "INSERT INTO job_changes (job_id, description, amount_pence, agreed_via, agreed_on) "
            "VALUES (%s, %s, %s, %s, %s)",
            (project_id, data.description, data.amount_pence, data.agreed_via, data.agreed_on),
        )

    def add_payment(self, project_id: UUID, data: PaymentCreate) -> None:
        self.conn.execute(
            "INSERT INTO payments (job_id, kind, amount_pence, paid_on) VALUES (%s, %s, %s, %s)",
            (project_id, data.kind, data.amount_pence, data.paid_on),
        )

    def set_status(self, project_id: UUID, status: str) -> None:
        self.conn.execute(
            "UPDATE jobs SET status = %s, started_on = CASE WHEN %s = 'in_progress' "
            "THEN COALESCE(started_on, current_date) ELSE started_on END WHERE id = %s",
            (status, status, project_id),
        )

    def replace_quote_lines(self, quote_id: UUID, lines: list[QuoteLineInput]) -> None:
        with self.conn.transaction():
            self.conn.execute("DELETE FROM quote_line_items WHERE quote_id = %s", (quote_id,))
            for position, line in enumerate(lines):
                self.conn.execute(
                    "INSERT INTO quote_line_items (quote_id, position, description, total_pence) VALUES (%s, %s, %s, %s)",
                    (quote_id, position, line.description, line.total_pence),
                )
            self.conn.execute(
                "UPDATE quotes SET total_pence = %s, updated_at = now() WHERE id = %s",
                (sum(line.total_pence for line in lines), quote_id),
            )

    def get_invoice(self, project_id: UUID, invoice_id: UUID):
        return self.conn.execute(
            "SELECT ai_review FROM invoices WHERE job_id = %s AND id = %s AND ai_review IS NOT NULL",
            (project_id, invoice_id),
        ).fetchone()

    def update_invoice_review(self, invoice_id: UUID, analysis: InvoiceAnalysis, model: str) -> None:
        self.conn.execute(
            "UPDATE invoices SET ai_review = %s WHERE id = %s",
            (Jsonb({"analysis": analysis.model_dump(mode="json"), "model": model}), invoice_id),
        )

    @staticmethod
    def _needs_review(analysis: InvoiceAnalysis) -> bool:
        return bool(analysis.findings) or bool(analysis.comparison and any(
            row.status in ("over", "not_agreed") for row in analysis.comparison.rows)) or bool(
            analysis.read_check and analysis.read_check.status == "inconsistent")

    def _insert_lines(self, invoice_id: UUID, analysis: InvoiceAnalysis, refs: dict[str, tuple[str, UUID]]) -> None:
        """refs maps final-quote refs (Q1, C1 ...) to ("quote" | "change", saved id) for line matching."""
        rows = {row.ref: row for row in analysis.comparison.rows if row.ref} if analysis.comparison else {}
        for position, line in enumerate(analysis.line_items):
            ref = (line.matches_ref or "").strip().upper() if line.match == "item" else ""
            kind, saved_id = refs.get(ref, (None, None))
            result = _LINE_RESULTS.get(rows[ref].status) if ref in rows else (
                "not_agreed" if line.match == "not_in_quote" else None)
            if result == "matches" and kind == "change":
                result = "matches_change"
            self.conn.execute(
                "INSERT INTO invoice_line_items (invoice_id, position, description, total_pence, "
                "matched_quote_line_id, matched_change_id, result) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (invoice_id, position, line.description, line.total_pence,
                 saved_id if kind == "quote" else None, saved_id if kind == "change" else None, result),
            )

    def save_invoice(self, project_id: UUID, trader_id: UUID | None, file_name: str,
                     analysis: InvoiceAnalysis, model: str, refs: dict[str, tuple[str, UUID]] | None = None) -> None:
        with self.conn.transaction():
            invoice = self.conn.execute(
                """INSERT INTO invoices (job_id, trader_id, file_name, invoice_number, issued_on, due_on,
                                         total_pence, status, ai_review)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                (project_id, trader_id, file_name, analysis.invoice_number, analysis.issued_on, analysis.due_on,
                 analysis.total_pence, "discrepancies" if self._needs_review(analysis) else "to_check",
                 Jsonb({"analysis": analysis.model_dump(mode="json"), "model": model})),
            ).fetchone()
            assert invoice
            self._insert_lines(invoice["id"], analysis, refs or {})
            if analysis.invoice_kind == "final":
                self.conn.execute(
                    "UPDATE jobs SET status = 'invoiced' WHERE id = %s AND status NOT IN ('paid', 'closed', 'cancelled')",
                    (project_id,),
                )

    def save_checked_invoice(self, invoice_id: UUID, analysis: InvoiceAnalysis, model: str,
                             refs: dict[str, tuple[str, UUID]]) -> None:
        """Stores the homeowner-checked version of an invoice review."""
        with self.conn.transaction():
            self.conn.execute(
                "UPDATE invoices SET total_pence = %s, status = %s, ai_review = %s WHERE id = %s",
                (analysis.total_pence, "discrepancies" if self._needs_review(analysis) else "to_check",
                 Jsonb({"analysis": analysis.model_dump(mode="json"), "model": model}), invoice_id),
            )
            self.conn.execute("DELETE FROM invoice_line_items WHERE invoice_id = %s", (invoice_id,))
            self._insert_lines(invoice_id, analysis, refs)


def get_project_repository(conn: Connection = Depends(get_connection)) -> ProjectRepository:
    return ProjectRepository(conn)