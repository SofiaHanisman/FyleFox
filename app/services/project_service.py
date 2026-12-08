from uuid import UUID

from fastapi import Depends

from app.core.config import Settings, get_settings
from app.repositories.project_repository import ProjectRepository, get_project_repository
from app.schemas.project import (
    ChangeCreate, ExtractedQuote, FinalQuoteUpdate, InvoiceAnalysis, InvoiceCorrection, InvoiceLine,
    InvoicePriceCheckRequest, InvoiceReview, PaymentCreate, Project, ProjectCreate, ProjectSummary, QuoteLine, Reminder,
)
from app.services.invoice_service import InvoiceService, final_quote_items, invoice_price_check, run_checks
from app.services.quote_summary_service import UploadedQuote


class ProjectNotFound(ValueError):
    pass


class ProjectService:
    def __init__(self, repository: ProjectRepository, invoice_service: InvoiceService) -> None:
        self.repository = repository
        self.invoice_service = invoice_service

    def current(self, owner_id: UUID) -> Project | None:
        row = self.repository.current(owner_id)
        return self.get(owner_id, row["id"]) if row else None

    def list(self, owner_id: UUID) -> list[ProjectSummary]:
        current = self.repository.current(owner_id)
        return [ProjectSummary(**row, is_current=current is not None and row["id"] == current["id"])
                for row in self.repository.list_for_owner(owner_id)]

    def finish(self, owner_id: UUID, project_id: UUID) -> Project:
        """Moves a job into past jobs. Its records stay available from the jobs list."""
        self._require_project(owner_id, project_id)
        self.repository.set_status(project_id, "closed")
        return self.get(owner_id, project_id)

    def get(self, owner_id: UUID, project_id: UUID) -> Project:
        row = self.repository.details(owner_id, project_id)
        if row is None:
            raise ProjectNotFound("Project not found.")
        stages = {"agreed": "quote_accepted", "in_progress": "in_progress", "invoiced": "final_invoice",
                  "paid": "paid"}
        stage = stages.get(row["status"])
        if stage == "quote_accepted" and row["deposit_paid"]:
            stage = "deposit_paid"
        reminders = [Reminder(id=str(item["id"]), title=item["title"],
                              due=item["due_on"].isoformat() if item["due_on"] else None)
                     for item in row["reminders"]]
        if row["completion_due_on"] and row["status"] not in ("paid", "closed", "cancelled"):
            reminders.append(Reminder(id="completion", title="Completion due", due=row["completion_due_on"].isoformat()))
        return Project(
            id=row["id"], property_id=row["property_id"], status=row["status"], title=row["title"], location=row["location"], trader_name=row["trader_name"],
            started_on=row["started_on"], completion_due_on=row["completion_due_on"], stage=stage,
            accepted_quote_pence=row["accepted_quote_pence"], paid_pence=row["paid_pence"],
            final_quote_pence=row["accepted_quote_pence"] + sum(change["amount_pence"] for change in row["changes"])
            if row["accepted_quote_pence"] is not None else None,
            quote_lines=[QuoteLine(id=line["id"], description=line["description"], total_pence=line["total_pence"])
                         for line in row["quote_lines"]],
            changes=row["changes"], reminders=reminders,
            invoices=[InvoiceReview(id=item["id"], file_name=item["file_name"] or "Invoice",
                                    created_at=item["created_at"], status=item["status"], **item["ai_review"])
                      for item in row["invoices"]],
        )

    def create(self, owner_id: UUID, data: ProjectCreate) -> Project:
        if data.property_id and self.repository.get_property(owner_id, data.property_id) is None:
            raise ProjectNotFound("Property not found.")
        return self.get(owner_id, self.repository.create(owner_id, data))

    def add_change(self, owner_id: UUID, project_id: UUID, data: ChangeCreate) -> Project:
        self._require_project(owner_id, project_id)
        self.repository.add_change(project_id, data)
        return self.get(owner_id, project_id)

    def add_payment(self, owner_id: UUID, project_id: UUID, data: PaymentCreate) -> Project:
        self._require_project(owner_id, project_id)
        self.repository.add_payment(project_id, data)
        project = self.get(owner_id, project_id)
        if data.kind == "final" and project.accepted_quote_pence is not None:
            expected = project.accepted_quote_pence + sum(change.amount_pence for change in project.changes)
            if project.paid_pence >= expected:
                self.repository.set_status(project_id, "paid")
        return self.get(owner_id, project_id)

    def start(self, owner_id: UUID, project_id: UUID) -> Project:
        self._require_project(owner_id, project_id)
        project = self.get(owner_id, project_id)
        if project.stage in ("quote_accepted", "deposit_paid"):
            self.repository.set_status(project_id, "in_progress")
        return self.get(owner_id, project_id)

    def review_invoice(self, owner_id: UUID, project_id: UUID, upload: UploadedQuote) -> Project:
        self._require_project(owner_id, project_id)
        row = self.repository.details(owner_id, project_id)
        if row is None:
            raise ProjectNotFound("Project not found.")
        agreement = _agreement(row)
        analysis = self.invoice_service.review(upload, agreement)
        self.repository.save_invoice(project_id, row["trader_id"], upload.file_name, analysis,
                                     self.invoice_service.settings.gemini_model, _refs(agreement))
        return self.get(owner_id, project_id)

    def update_final_quote(self, owner_id: UUID, project_id: UUID, data: FinalQuoteUpdate) -> Project:
        self._require_project(owner_id, project_id)
        row = self.repository.details(owner_id, project_id)
        if row is None or row["quote_id"] is None:
            raise ProjectNotFound("This project has no accepted quote.")
        self.repository.replace_quote_lines(row["quote_id"], data.lines)
        return self.get(owner_id, project_id)

    def extract_final_quote(self, owner_id: UUID, project_id: UUID, upload: UploadedQuote) -> ExtractedQuote:
        """Reads line items from an uploaded quote for the homeowner to check; nothing is saved."""
        if self.repository.get(owner_id, project_id) is None:
            raise ProjectNotFound("Project not found.")
        return self.invoice_service.extract_quote_lines(upload)

    def correct_invoice(self, owner_id: UUID, project_id: UUID, invoice_id: UUID, data: InvoiceCorrection) -> Project:
        """Applies the homeowner's checked lines and totals, then recalculates everything without AI."""
        self._require_project(owner_id, project_id)
        row = self.repository.details(owner_id, project_id)
        invoice = self.repository.get_invoice(project_id, invoice_id)
        if row is None or invoice is None:
            raise ProjectNotFound("Invoice not found.")
        analysis = InvoiceAnalysis.model_validate(invoice["ai_review"]["analysis"])
        analysis.line_items = [_corrected_line(line, analysis.line_items[index] if index < len(analysis.line_items) else None)
                               for index, line in enumerate(data.lines)]
        analysis.total_pence = data.total_pence
        analysis.amount_due_pence = data.amount_due_pence
        analysis.user_checked = True
        agreement = _agreement(row)
        run_checks(analysis, agreement)
        self.repository.save_checked_invoice(invoice_id, analysis, invoice["ai_review"]["model"], _refs(agreement))
        return self.get(owner_id, project_id)

    def _require_project(self, owner_id: UUID, project_id: UUID) -> None:
        if self.repository.get(owner_id, project_id, lock=True) is None:
            raise ProjectNotFound("Project not found.")

    def check_invoice_price(self, owner_id: UUID, project_id: UUID, invoice_id: UUID,
                            data: InvoicePriceCheckRequest) -> Project:
        self._require_project(owner_id, project_id)
        invoice = self.repository.get_invoice(project_id, invoice_id)
        if invoice is None:
            raise ProjectNotFound("Invoice not found.")
        analysis = InvoiceAnalysis.model_validate(invoice["ai_review"]["analysis"])
        analysis.price_reference = data.reference
        analysis.price_scope_matches = data.scope_matches
        analysis.price_check = invoice_price_check(analysis)
        self.repository.update_invoice_review(invoice_id, analysis, invoice["ai_review"]["model"])
        return self.get(owner_id, project_id)


def _agreement(row) -> dict:
    return {key: row[key] for key in ("title", "description", "accepted_quote_pence", "quote_lines", "changes", "paid_pence")}


def _refs(agreement: dict) -> dict:
    return {item["ref"]: (item["kind"], item["id"]) for item in final_quote_items(agreement)}


def _match_key(match: str, ref: str | None) -> str | None:
    return (ref or "").strip().upper() or None if match == "item" else None


def _corrected_line(line, previous: InvoiceLine | None) -> InvoiceLine:
    ref = _match_key(line.match, line.matches_ref)
    unchanged = previous is not None and (
        previous.description, previous.total_pence, previous.match, _match_key(previous.match, previous.matches_ref),
    ) == (line.description, line.total_pence, line.match, ref)
    return InvoiceLine(
        description=line.description, total_pence=line.total_pence, match=line.match, matches_ref=ref,
        match_reason=previous.match_reason if previous else None,
        edited=previous.edited if unchanged and previous else True,
    )


def get_project_service(repository: ProjectRepository = Depends(get_project_repository),
                        settings: Settings = Depends(get_settings)) -> ProjectService:
    return ProjectService(repository, InvoiceService(settings))