from uuid import UUID

from fastapi import Depends

from app.core.config import Settings, get_settings
from app.repositories.project_repository import ProjectRepository, get_project_repository
from app.schemas.project import ChangeCreate, InvoiceAnalysis, InvoicePriceCheckRequest, InvoiceReview, PaymentCreate, Project, ProjectCreate, Reminder
from app.services.invoice_service import InvoiceService, invoice_price_check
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
        agreement = {key: row[key] for key in (
            "title", "description", "accepted_quote_pence", "quote_lines", "changes", "paid_pence",
        )}
        analysis = self.invoice_service.review(upload, agreement)
        self.repository.save_invoice(project_id, row["trader_id"], upload.file_name, analysis,
                                     self.invoice_service.settings.gemini_model)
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


def get_project_service(repository: ProjectRepository = Depends(get_project_repository),
                        settings: Settings = Depends(get_settings)) -> ProjectService:
    return ProjectService(repository, InvoiceService(settings))