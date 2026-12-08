import calendar
import csv
import io
import secrets
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Depends
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.repositories.business_repository import BusinessRepository, get_business_repository
from app.schemas.auth import User
from app.schemas.business import (
    AuditEvent, CheckSettings, Dashboard, DataProcessing, DocType, DocumentFields, DocumentLine, ExceptionDecision,
    Integration, Member, MemberInvite, MemberRole, MonthVolume, Partner, PartnerClient, PartnerCreate, PilotMetrics,
    PilotStatus, Provider, RecurringMismatch, Referral, Role, SubProcessor, SupplierActivity, SupplierDocument,
    SupplierException, SupportRequest, SupportRequestCreate, SyncResult, Usage, Workspace, WorkspaceSettings,
)
from app.schemas.plan import CurrentPlan
from app.services.compliance_service import _spreadsheet_safe
from app.services.document_extraction import MockDocumentExtractor, get_document_extractor
from app.services.object_storage import LocalObjectStorage, get_object_storage
from app.services.plan_service import (
    OVERAGE_PENCE_PER_DOCUMENT, PILOT_DAYS, PILOT_DISCOUNT_DAYS, PILOT_PLACES, TRIAL_DOCUMENTS, PlanRequired,
    PlanService, get_plan_service,
)
from app.services.supplier_checks import TYPE_LABEL, run_checks

LONDON = ZoneInfo("Europe/London")
ROLE_RANK: dict[str, int] = {"viewer": 0, "reviewer": 1, "admin": 2, "owner": 3}
UPLOAD_SIGNATURES = {"application/pdf": b"%PDF", "image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_UPLOAD_FILES = 20
COMMISSION_PERCENT = 20
PROVIDERS: dict[str, str] = {"xero": "Xero", "quickbooks": "QuickBooks", "sage": "Sage", "freeagent": "FreeAgent"}
_CHECK_FIELDS = tuple(name for name in CheckSettings.model_fields if name != "retention_months")
_DOCUMENT_FIELDS = tuple(name for name in DocumentFields.model_fields if name != "lines")


class WorkspaceNotFound(LookupError):
    pass


class WorkspaceForbidden(PermissionError):
    pass


class WorkspaceConflict(ValueError):
    pass


class InvalidDocument(ValueError):
    pass


@dataclass(frozen=True)
class WorkspaceContext:
    owner_id: UUID
    user: User
    role: Role
    name: str


@dataclass(frozen=True)
class UploadedFile:
    file_name: str
    data: bytes


def _add_months(day: date, months: int) -> date:
    index = day.month - 1 + months
    year, month = day.year + index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _today() -> date:
    return datetime.now(LONDON).date()


def _detect_type(upload: UploadedFile) -> str:
    for mime_type, signature in UPLOAD_SIGNATURES.items():
        if upload.data.startswith(signature):
            return mime_type
    raise InvalidDocument(f"{upload.file_name}: upload a PDF, JPG or PNG file.")


def _line_key(lines: list) -> list[tuple]:
    return [(line.get("description"), float(line["quantity"]) if line.get("quantity") is not None else None,
             line.get("unit_price_pence"), line.get("total_pence")) for line in lines]


def count_corrections(extracted: dict, fields: DocumentFields) -> int:
    """How many fields a reviewer changed from what was first read (all line changes count as one)."""
    submitted = fields.model_dump(mode="json")
    changed = sum(1 for name in _DOCUMENT_FIELDS if extracted.get(name) != submitted[name])
    return changed + (_line_key(extracted.get("lines") or []) != _line_key(submitted["lines"]))


def sample_documents(today: date) -> list[DocumentFields]:
    def day(offset: int) -> date:
        return today - timedelta(days=offset)

    def line(description: str, quantity: int | None = None, unit: int | None = None, total: int | None = None):
        if total is None and quantity is not None and unit is not None:
            total = quantity * unit
        return DocumentLine(description=description, quantity=quantity, unit_price_pence=unit, total_pence=total)

    timber, cleaning = "Treated timber 47x100 3.6m", "Monthly office clean"
    cartons, panels = "Double-wall cartons 450mm", "LED panel 600x600"
    return [
        DocumentFields(doc_type="purchase_order", supplier_name="Northside Timber Ltd", reference="PO-118",
                       issue_date=day(30), net_pence=45000, vat_pence=9000, total_pence=54000,
                       lines=[line(timber, 100, 450)]),
        DocumentFields(doc_type="delivery_note", supplier_name="Northside Timber Ltd", reference="DN-5531",
                       related_reference="PO-118", issue_date=day(20), lines=[line(timber, 90)]),
        DocumentFields(doc_type="invoice", supplier_name="Northside Timber Ltd", reference="INV-2041",
                       related_reference="PO-118", issue_date=day(18), due_date=day(-12), net_pence=45000,
                       vat_pence=9000, total_pence=54000, lines=[line(timber, 100, 450)]),
        DocumentFields(doc_type="supplier_statement", supplier_name="Northside Timber Ltd", reference="ST-1126",
                       issue_date=day(2), total_pence=75600,
                       lines=[line(f"INV-2041 {day(18):%d/%m/%Y}", total=54000),
                              line(f"INV-2017 {day(45):%d/%m/%Y}", total=21600)]),
        DocumentFields(doc_type="purchase_order", supplier_name="Brightline Cleaning Services", reference="PO-131",
                       issue_date=day(40), net_pence=120000, vat_pence=24000, total_pence=144000,
                       lines=[line(cleaning, 3, 40000)]),
        DocumentFields(doc_type="invoice", supplier_name="Brightline Cleaning Services", reference="INV-7729",
                       related_reference="PO-131", issue_date=day(12), due_date=day(-18), net_pence=40000,
                       vat_pence=8000, total_pence=48000, lines=[line(cleaning, 1, 40000)]),
        DocumentFields(doc_type="invoice", supplier_name="Brightline Cleaning Services", reference="INV-7730",
                       related_reference="PO-131", issue_date=day(10), due_date=day(-20), net_pence=40000,
                       vat_pence=8000, total_pence=48000, lines=[line(cleaning, 1, 40000)]),
        DocumentFields(doc_type="purchase_order", supplier_name="Calder Packaging Ltd", reference="PO-122",
                       issue_date=day(35), net_pence=60000, vat_pence=12000, total_pence=72000,
                       lines=[line(cartons, 500, 120)]),
        DocumentFields(doc_type="invoice", supplier_name="Calder Packaging Ltd", reference="INV-0912",
                       related_reference="PO-122", issue_date=day(25), due_date=day(5), net_pence=60000,
                       vat_pence=12000, total_pence=72000, lines=[line(cartons, 500, 120)]),
        DocumentFields(doc_type="credit_note", supplier_name="Calder Packaging Ltd", reference="CN-044",
                       related_reference="INV-0912", issue_date=day(8), net_pence=12000, vat_pence=2400,
                       total_pence=14400, lines=[line("Damaged cartons returned", 100, 120)]),
        DocumentFields(doc_type="purchase_order", supplier_name="Harbour Electrical", reference="PO-109",
                       issue_date=day(28), net_pence=105000, vat_pence=21000, total_pence=126000,
                       lines=[line("Emergency lighting test", 1, 105000)]),
        DocumentFields(doc_type="invoice", supplier_name="Harbour Electrical", reference="INV-5521",
                       related_reference="PO-109", issue_date=day(15), due_date=day(-15), net_pence=105000,
                       vat_pence=21000, total_pence=126000, lines=[line("Emergency lighting test", 1, 105000)]),
        DocumentFields(doc_type="purchase_order", supplier_name="Harbour Electrical", reference="PO-140",
                       issue_date=day(14), net_pence=76000, vat_pence=15200, total_pence=91200,
                       lines=[line(panels, 20, 3800)]),
        DocumentFields(doc_type="invoice", supplier_name="Harbour Electrical", reference="INV-5590",
                       related_reference="PO-140", issue_date=day(5), due_date=day(-25), net_pence=84000,
                       vat_pence=16800, total_pence=100800, lines=[line(panels, 20, 4200)]),
        DocumentFields(doc_type="invoice", supplier_name="Pennine Stationery", reference="INV-3310",
                       issue_date=day(6), due_date=day(-24), net_pence=17700, vat_pence=3540, total_pence=21420,
                       lines=[line("A4 copier paper (box)", 10, 1450), line("Toner cartridge", 2, 1600)]),
    ]


class BusinessService:
    def __init__(self, repository: BusinessRepository, plans: PlanService, storage: LocalObjectStorage,
                 extractor: MockDocumentExtractor, settings: Settings) -> None:
        self.repository = repository
        self.plans = plans
        self.storage = storage
        self.extractor = extractor
        self.settings = settings

    # Workspace access
    def workspaces(self, user: User) -> list[Workspace]:
        self.repository.link_invites(user.id, user.email)
        spaces = []
        if user.account_type == "business":
            me = self.repository.user(user.id)
            name = (me and (me["business_name"] or me["full_name"])) or user.email
            spaces.append(Workspace(owner_id=user.id, name=name, role="owner"))
        return spaces + [Workspace(**row) for row in self.repository.memberships(user.id)]

    def context(self, user: User, requested: UUID | None) -> WorkspaceContext:
        spaces = self.workspaces(user)
        if not spaces:
            raise WorkspaceForbidden("A business account or a workspace invitation is required.")
        space = spaces[0] if requested is None else next((s for s in spaces if s.owner_id == requested), None)
        if space is None:
            raise WorkspaceNotFound("Workspace not found.")
        return WorkspaceContext(space.owner_id, user, space.role, space.name)

    def _role(self, ctx: WorkspaceContext, minimum: Role) -> None:
        if ROLE_RANK[ctx.role] < ROLE_RANK[minimum]:
            raise WorkspaceForbidden(f"Your role ({ctx.role}) can't do this. Ask a workspace admin.")

    def _plan(self, ctx: WorkspaceContext, feature: str = "supplier_checks") -> CurrentPlan:
        self.plans.require(ctx.owner_id, feature)
        return self.plans.current(ctx.owner_id)

    def _audit(self, ctx: WorkspaceContext, action: str, detail: str | None = None) -> None:
        self.repository.audit(ctx.owner_id, ctx.user.id, action, detail)

    def _check_settings(self, owner_id: UUID, plan: CurrentPlan) -> CheckSettings:
        row = self.repository.settings(owner_id)
        if row is None:
            return CheckSettings()
        if not plan.entitlements.configurable_checks:
            return CheckSettings(retention_months=row["retention_months"])
        return CheckSettings(**{name: row[name] for name in CheckSettings.model_fields})

    def _retention_months(self, owner_id: UUID, plan: CurrentPlan) -> int:
        row = self.repository.settings(owner_id)
        chosen = row["retention_months"] if row else None
        return min(chosen or plan.entitlements.retention_months, plan.entitlements.retention_months)

    def _run_checks(self, owner_id: UUID, plan: CurrentPlan) -> None:
        documents = self.repository.check_inputs(owner_id)
        self.repository.sync_exceptions(owner_id, run_checks(documents, self._check_settings(owner_id, plan)))

    def _purge(self, ctx: WorkspaceContext, plan: CurrentPlan) -> None:
        keys = self.repository.purge_expired(ctx.owner_id, _today())
        for key in filter(None, keys):
            self.storage.delete(key)
        if keys:
            self.repository.audit(ctx.owner_id, None, "retention_purge",
                                  f"Removed {len(keys)} document{'s' if len(keys) != 1 else ''} past the retention date")
            self._run_checks(ctx.owner_id, plan)

    # Usage and plan limits
    def _usage(self, ctx: WorkspaceContext, plan: CurrentPlan) -> Usage:
        today = _today()
        start = today.replace(day=1)
        end = start.replace(day=calendar.monthrange(start.year, start.month)[1])
        if plan.status == "trialing":
            used = self.repository.documents_uploaded_since(ctx.owner_id, plan.starts_at)
            return Usage(plan=plan.plan, plan_name=f"{plan.name} trial", period_start=start, period_end=end,
                         documents_used=used, allowance=TRIAL_DOCUMENTS, overage_documents=0, overage_pence=0,
                         trial=True, trial_limit=TRIAL_DOCUMENTS, trial_ends_at=plan.ends_at,
                         can_upload=used < TRIAL_DOCUMENTS)
        used = self.repository.documents_uploaded_since(ctx.owner_id, datetime.combine(start, time(), LONDON))
        allowance = plan.entitlements.documents_per_month
        overage = max(0, used - allowance)
        return Usage(plan=plan.plan, plan_name=plan.name, period_start=start, period_end=end, documents_used=used,
                     allowance=allowance, overage_documents=overage, overage_pence=overage * OVERAGE_PENCE_PER_DOCUMENT,
                     trial=False, trial_limit=None, trial_ends_at=None, can_upload=True)

    def usage(self, ctx: WorkspaceContext) -> Usage:
        return self._usage(ctx, self._plan(ctx))

    # Documents
    def _document(self, ctx: WorkspaceContext, document_id: UUID) -> dict:
        row = self.repository.document(ctx.owner_id, document_id)
        if row is None:
            raise WorkspaceNotFound("Document not found.")
        return row

    def documents(self, ctx: WorkspaceContext, **filters) -> list[SupplierDocument]:
        self._purge(ctx, self._plan(ctx))
        return [SupplierDocument(**row) for row in self.repository.documents(ctx.owner_id, **filters)]

    def document(self, ctx: WorkspaceContext, document_id: UUID) -> SupplierDocument:
        self._plan(ctx)
        return SupplierDocument(**self._document(ctx, document_id))

    def upload(self, ctx: WorkspaceContext, files: list[UploadedFile], doc_type: DocType | None) -> list[SupplierDocument]:
        self._role(ctx, "reviewer")
        plan = self._plan(ctx)
        dpa = self.repository.dpa(ctx.owner_id)
        if not dpa or not dpa["accepted_at"]:
            raise WorkspaceConflict("A workspace admin needs to accept the data processing agreement before uploading.")
        if not 1 <= len(files) <= MAX_UPLOAD_FILES:
            raise InvalidDocument(f"Upload between 1 and {MAX_UPLOAD_FILES} files at a time.")
        usage = self._usage(ctx, plan)
        if usage.trial and usage.documents_used + len(files) > TRIAL_DOCUMENTS:
            raise PlanRequired(f"The free trial includes {TRIAL_DOCUMENTS} documents. Choose a plan to upload more.")
        checked = []
        for upload in files:
            if not upload.data:
                raise InvalidDocument(f"{upload.file_name}: the file is empty.")
            if len(upload.data) > MAX_UPLOAD_BYTES:
                raise InvalidDocument(f"{upload.file_name}: files must be 10 MB or smaller.")
            checked.append((upload, _detect_type(upload)))

        retain_until = _add_months(_today(), self._retention_months(ctx.owner_id, plan))
        created = []
        for upload, mime_type in checked:
            extraction = self.extractor.extract(upload.file_name, mime_type, upload.data, doc_type)
            try:
                fields = DocumentFields(doc_type=extraction.doc_type, **extraction.fields,
                                        lines=[DocumentLine(**line) for line in extraction.lines])
            except ValidationError:
                fields = DocumentFields(doc_type=extraction.doc_type)
            key = self.storage.put(upload.data)
            created.append(self.repository.add_document(
                ctx.owner_id, ctx.user.id, fields, status="needs_review", source="upload", retain_until=retain_until,
                extracted=fields.model_dump(mode="json"), confidence=extraction.confidence,
                file_name=upload.file_name[:255], mime_type=mime_type, size_bytes=len(upload.data), storage_key=key,
                cost_pence=extraction.cost_pence))
            self._audit(ctx, "document_uploaded", upload.file_name[:255])
        self._run_checks(ctx.owner_id, plan)
        return [SupplierDocument(**self._document(ctx, document_id)) for document_id in created]

    def add_manual(self, ctx: WorkspaceContext, fields: DocumentFields) -> SupplierDocument:
        self._role(ctx, "reviewer")
        plan = self._plan(ctx)
        document_id = self.repository.add_document(
            ctx.owner_id, ctx.user.id, fields, status="confirmed", source="manual",
            retain_until=_add_months(_today(), self._retention_months(ctx.owner_id, plan)),
            extracted=fields.model_dump(mode="json"))
        self._audit(ctx, "document_entered", f"{TYPE_LABEL[fields.doc_type]} {fields.reference or ''}".strip())
        self._run_checks(ctx.owner_id, plan)
        return SupplierDocument(**self._document(ctx, document_id))

    def review(self, ctx: WorkspaceContext, document_id: UUID, fields: DocumentFields) -> SupplierDocument:
        self._role(ctx, "reviewer")
        plan = self._plan(ctx)
        row = self._document(ctx, document_id)
        corrections = count_corrections(row["extracted"], fields)
        self.repository.review_document(document_id, ctx.user.id, fields, corrections)
        self._audit(ctx, "document_reviewed",
                    f"{TYPE_LABEL[fields.doc_type]} {fields.reference or ''}: {corrections} correction"
                    f"{'s' if corrections != 1 else ''}")
        self._run_checks(ctx.owner_id, plan)
        return SupplierDocument(**self._document(ctx, document_id))

    def delete(self, ctx: WorkspaceContext, document_id: UUID) -> None:
        self._role(ctx, "admin")
        plan = self._plan(ctx)
        row = self._document(ctx, document_id)
        for key in self.repository.delete_documents(ctx.owner_id, [document_id]):
            self.storage.delete(key)
        self._audit(ctx, "document_deleted", row["file_name"] or f"{TYPE_LABEL[row['doc_type']]} {row['reference'] or ''}")
        self._run_checks(ctx.owner_id, plan)

    def original_file(self, ctx: WorkspaceContext, document_id: UUID) -> tuple[str, str, bytes]:
        self._plan(ctx)
        row = self._document(ctx, document_id)
        data = self.storage.get(row["storage_key"]) if row["storage_key"] else None
        if data is None:
            raise WorkspaceNotFound("The original file isn't available for this document.")
        return row["file_name"] or "document", row["mime_type"] or "application/octet-stream", data

    def load_samples(self, ctx: WorkspaceContext) -> list[SupplierDocument]:
        self._role(ctx, "reviewer")
        plan = self._plan(ctx)
        self.repository.delete_documents(ctx.owner_id, self.repository.sample_ids(ctx.owner_id))
        retain_until = _add_months(_today(), self._retention_months(ctx.owner_id, plan))
        for fields in sample_documents(_today()):
            self.repository.add_document(ctx.owner_id, ctx.user.id, fields, status="confirmed", source="sample",
                                         retain_until=retain_until, extracted=fields.model_dump(mode="json"))
        self._audit(ctx, "samples_loaded", "Sample supplier documents added")
        self._run_checks(ctx.owner_id, plan)
        return self.documents(ctx)

    # Exceptions
    def exceptions(self, ctx: WorkspaceContext, status: str | None = None,
                   document_id: UUID | None = None) -> list[SupplierException]:
        self._plan(ctx)
        return [SupplierException(**row) for row in self.repository.exceptions(ctx.owner_id, status, document_id)]

    def decide(self, ctx: WorkspaceContext, exception_id: UUID, decision: ExceptionDecision) -> SupplierException:
        self._role(ctx, "reviewer")
        self._plan(ctx)
        row = self.repository.exception(ctx.owner_id, exception_id)
        if row is None:
            raise WorkspaceNotFound("Exception not found.")
        self.repository.decide_exception(exception_id, ctx.user.id, decision.status, decision.note, decision.helpful)
        self._audit(ctx, "exception_decided",
                    f"{row['title']} on {row['document_reference'] or TYPE_LABEL[row['doc_type']]}: {decision.status}")
        return SupplierException(**self.repository.exception(ctx.owner_id, exception_id))

    # Dashboard and reports
    def metrics(self, ctx: WorkspaceContext) -> PilotMetrics:
        self._plan(ctx)
        row = self.repository.metrics(ctx.owner_id)
        return PilotMetrics(
            documents_processed=row["processed"], documents_reviewed=row["reviewed"],
            corrections_per_document=round(row["corrections"], 2) if row["corrections"] is not None else None,
            alerts_raised=row["raised"], alerts_rated=row["rated"], helpful_alerts=row["helpful"],
            useful_alert_rate=round(row["helpful"] / row["rated"], 3) if row["rated"] else None,
            median_hours_to_decision=round(row["median_hours"], 1) if row["median_hours"] is not None else None,
            processing_cost_per_document_pence=round(row["cost"], 2) if row["cost"] is not None else None,
        )

    def dashboard(self, ctx: WorkspaceContext) -> Dashboard:
        plan = self._plan(ctx)
        self._purge(ctx, plan)
        counts = self.repository.counts(ctx.owner_id, _today().replace(day=1))
        recurring = None
        if plan.entitlements.exception_reporting:
            recurring = [RecurringMismatch(**row) for row in self.repository.recurring_mismatches(ctx.owner_id)]
        return Dashboard(
            processed_this_month=counts["processed"], awaiting_review=counts["review"],
            open_exceptions=counts["open"], exported=counts["exported"],
            recent_exceptions=[SupplierException(**row) for row in self.repository.exceptions(ctx.owner_id, "open", limit=5)],
            volumes=[MonthVolume(**row) for row in self.repository.volumes(ctx.owner_id, 6)],
            suppliers=[SupplierActivity(**row) for row in self.repository.supplier_activity(ctx.owner_id, 5)],
            recurring_mismatches=recurring, usage=self._usage(ctx, plan), metrics=self.metrics(ctx),
        )

    def exceptions_csv(self, ctx: WorkspaceContext) -> str:
        self._plan(ctx, "exception_reporting")
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["Raised", "Supplier", "Document", "Type", "Check", "Severity", "Explanation", "Amount (GBP)",
                         "Status", "Decided by", "Decided at", "Note", "Helpful"])
        for row in self.repository.exceptions(ctx.owner_id, limit=10000):
            writer.writerow([_spreadsheet_safe(value) for value in (
                row["created_at"].isoformat(timespec="minutes"), row["supplier_name"] or "", row["document_reference"] or "",
                TYPE_LABEL[row["doc_type"]], row["title"], row["severity"], row["explanation"],
                f"{row['amount_pence'] / 100:.2f}" if row["amount_pence"] is not None else "", row["status"],
                row["decided_by_name"] or "", row["decided_at"].isoformat(timespec="minutes") if row["decided_at"] else "",
                row["outcome_note"] or "", "" if row["helpful"] is None else "yes" if row["helpful"] else "no")])
        return out.getvalue()

    def suppliers_csv(self, ctx: WorkspaceContext) -> str:
        self._plan(ctx, "advanced_reporting")
        recurring: dict[str, list[str]] = {}
        for row in self.repository.recurring_mismatches(ctx.owner_id):
            recurring.setdefault(row["supplier"], []).append(f"{row['title']} ({row['count']})")
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["Supplier", "Documents (12 months)", "Invoiced (GBP)", "Credited (GBP)", "Open exceptions",
                         "Recurring mismatches"])
        for row in self.repository.supplier_activity(ctx.owner_id, None):
            writer.writerow([_spreadsheet_safe(value) for value in (
                row["supplier"], row["documents"], f"{row['invoiced_pence'] / 100:.2f}",
                f"{row['credited_pence'] / 100:.2f}", row["open_exceptions"], "; ".join(recurring.get(row["supplier"], [])))])
        return out.getvalue()

    # Settings, retention and data processing
    def workspace_settings(self, ctx: WorkspaceContext) -> WorkspaceSettings:
        plan = self._plan(ctx)
        current = self._check_settings(ctx.owner_id, plan)
        dpa = self.repository.dpa(ctx.owner_id)
        return WorkspaceSettings(**current.model_dump(), configurable=plan.entitlements.configurable_checks,
                                 max_retention_months=plan.entitlements.retention_months,
                                 dpa_accepted_at=dpa["accepted_at"] if dpa else None,
                                 plan_name=f"{plan.name} trial" if plan.status == "trialing" else plan.name,
                                 entitlements=plan.entitlements)

    def save_settings(self, ctx: WorkspaceContext, data: CheckSettings) -> WorkspaceSettings:
        self._role(ctx, "admin")
        plan = self._plan(ctx)
        defaults = CheckSettings()
        if not plan.entitlements.configurable_checks and any(
                getattr(data, name) != getattr(defaults, name) for name in _CHECK_FIELDS):
            raise PlanRequired("Configurable checks are part of the Growth plan and above.")
        if data.retention_months and data.retention_months > plan.entitlements.retention_months:
            raise InvalidDocument(f"Your plan keeps documents for up to {plan.entitlements.retention_months} months.")
        previous = self._retention_months(ctx.owner_id, plan)
        self.repository.save_settings(ctx.owner_id, data)
        retention = self._retention_months(ctx.owner_id, plan)
        if retention != previous:
            self.repository.set_retention(ctx.owner_id, retention)
            self._audit(ctx, "retention_changed", f"Documents kept for {retention} months")
            self._purge(ctx, plan)
        self._audit(ctx, "settings_changed", "Check settings updated")
        self._run_checks(ctx.owner_id, plan)
        return self.workspace_settings(ctx)

    def data_processing(self, ctx: WorkspaceContext) -> DataProcessing:
        plan = self._plan(ctx)
        dpa = self.repository.dpa(ctx.owner_id)
        return DataProcessing(
            accepted_at=dpa["accepted_at"] if dpa else None, accepted_by_name=dpa["accepted_by_name"] if dpa else None,
            data_region=self.settings.data_region, retention_months=self._retention_months(ctx.owner_id, plan),
            sub_processors=[
                SubProcessor(name="PostgreSQL database host", purpose="Stores workspace records and extracted fields",
                             location=self.settings.data_region),
                SubProcessor(name="Object storage (local mock in this prototype)", purpose="Keeps original documents "
                             "until their retention date", location=self.settings.data_region),
                SubProcessor(name="Google (Gemini API)", purpose="AI reading of homeowner and landlord quotes and "
                             "invoices. Supplier documents use local mock extraction in this prototype",
                             location="Google Cloud (region to confirm)"),
            ],
        )

    def accept_dpa(self, ctx: WorkspaceContext) -> DataProcessing:
        self._role(ctx, "admin")
        self._plan(ctx)
        self.repository.accept_dpa(ctx.owner_id, ctx.user.id)
        self._audit(ctx, "dpa_accepted", "Data processing agreement accepted")
        return self.data_processing(ctx)

    # Members and audit log
    def members(self, ctx: WorkspaceContext) -> list[Member]:
        self._role(ctx, "admin")
        self._plan(ctx)
        return [Member(**row) for row in self.repository.members(ctx.owner_id)]

    def invite(self, ctx: WorkspaceContext, data: MemberInvite) -> list[Member]:
        self._role(ctx, "admin")
        plan = self._plan(ctx)
        if data.role != "reviewer" and not plan.entitlements.admin_controls:
            raise PlanRequired("Admin and viewer roles are part of the Business plan's admin controls.")
        owner = self.repository.user(ctx.owner_id)
        if owner and owner["email"].lower() == data.email.lower():
            raise WorkspaceConflict("That is the workspace owner's email.")
        if not self.repository.add_member(ctx.owner_id, data.email, data.role, ctx.user.id):
            raise WorkspaceConflict("That person has already been invited.")
        self._audit(ctx, "member_invited", f"{data.email} as {data.role}")
        return self.members(ctx)

    def set_member_role(self, ctx: WorkspaceContext, member_id: UUID, role: MemberRole) -> list[Member]:
        self._role(ctx, "admin")
        self._plan(ctx, "admin_controls")
        email = self.repository.member_email(ctx.owner_id, member_id)
        if email is None:
            raise WorkspaceNotFound("Member not found.")
        self.repository.set_member_role(ctx.owner_id, member_id, role)
        self._audit(ctx, "member_role_changed", f"{email} is now {role}")
        return self.members(ctx)

    def remove_member(self, ctx: WorkspaceContext, member_id: UUID) -> list[Member]:
        self._role(ctx, "admin")
        self._plan(ctx)
        email = self.repository.member_email(ctx.owner_id, member_id)
        if email is None:
            raise WorkspaceNotFound("Member not found.")
        self.repository.remove_member(ctx.owner_id, member_id)
        self._audit(ctx, "member_removed", email)
        return self.members(ctx)

    def audit_log(self, ctx: WorkspaceContext) -> list[AuditEvent]:
        self._role(ctx, "admin")
        self._plan(ctx, "admin_controls")
        return [AuditEvent(**row) for row in self.repository.audit_events(ctx.owner_id)]

    # Accounting integrations (mock: connecting and syncing only mark records here)
    def integrations(self, ctx: WorkspaceContext) -> list[Integration]:
        self._plan(ctx, "integrations")
        connected = {row["provider"]: row for row in self.repository.integrations(ctx.owner_id)}
        return [Integration(provider=provider, name=name, connected=provider in connected,
                            connected_at=connected.get(provider, {}).get("connected_at"),
                            last_sync_at=connected.get(provider, {}).get("last_sync_at"),
                            exported_count=connected.get(provider, {}).get("exported_count", 0))
                for provider, name in PROVIDERS.items()]

    def connect(self, ctx: WorkspaceContext, provider: Provider) -> list[Integration]:
        self._role(ctx, "admin")
        self._plan(ctx, "integrations")
        self.repository.connect(ctx.owner_id, provider)
        self._audit(ctx, "integration_connected", f"{PROVIDERS[provider]} (mock connection)")
        return self.integrations(ctx)

    def disconnect(self, ctx: WorkspaceContext, provider: Provider) -> list[Integration]:
        self._role(ctx, "admin")
        self._plan(ctx, "integrations")
        if not self.repository.disconnect(ctx.owner_id, provider):
            raise WorkspaceNotFound(f"{PROVIDERS[provider]} isn't connected.")
        self._audit(ctx, "integration_disconnected", PROVIDERS[provider])
        return self.integrations(ctx)

    def sync(self, ctx: WorkspaceContext, provider: Provider) -> SyncResult:
        self._role(ctx, "reviewer")
        self._plan(ctx, "integrations")
        if provider not in {row["provider"] for row in self.repository.integrations(ctx.owner_id)}:
            raise WorkspaceNotFound(f"Connect {PROVIDERS[provider]} first.")
        result = self.repository.mark_exported(ctx.owner_id)
        self.repository.record_sync(ctx.owner_id, provider, result["exported"])
        self._audit(ctx, "integration_synced", f"Mock export to {PROVIDERS[provider]}: {result['exported']} documents")
        return SyncResult(provider=provider, **result)

    # Support and onboarding (mock: requests are stored, nothing is sent)
    def support_requests(self, ctx: WorkspaceContext) -> list[SupportRequest]:
        self._role(ctx, "admin")
        self._plan(ctx)
        return [SupportRequest(**row, response_target=self._response_target(row["kind"], row["priority"]))
                for row in self.repository.support_requests(ctx.owner_id)]

    @staticmethod
    def _response_target(kind: str, priority: str) -> str:
        if kind == "onboarding":
            return "We'll confirm the onboarding session time by email"
        return "First response within 4 working hours" if priority == "priority" else "First response within 2 working days"

    def request_support(self, ctx: WorkspaceContext, data: SupportRequestCreate) -> list[SupportRequest]:
        self._role(ctx, "admin")
        plan = self._plan(ctx, "onboarding_assistance" if data.kind == "onboarding" else "supplier_checks")
        priority = "priority" if plan.entitlements.priority_support else "standard"
        self.repository.add_support_request(ctx.owner_id, ctx.user.id, data.kind, data.subject, data.message, priority,
                                            data.preferred_date)
        self._audit(ctx, f"{data.kind}_requested", data.subject)
        return self.support_requests(ctx)

    # Accountant partners and referrals (per user, not per workspace)
    def partner(self, user: User) -> Partner | None:
        row = self.repository.partner(user.id)
        if row is None:
            return None
        clients = []
        for client in self.repository.partner_clients(user.id):
            price = client["price_pence"] or 0
            monthly = price // 12 if client["billing_period"] == "yearly" else price if client["billing_period"] == "monthly" else 0
            clients.append(PartnerClient(name=client["name"], plan=client["plan"], monthly_pence=monthly,
                                         commission_pence=monthly * COMMISSION_PERCENT // 100,
                                         joined_at=client["joined_at"], has_workspace_access=client["has_workspace_access"]))
        return Partner(firm_name=row["firm_name"], code=row["code"], commission_percent=COMMISSION_PERCENT,
                       monthly_commission_pence=sum(client.commission_pence for client in clients), clients=clients)

    def join_partner(self, user: User, data: PartnerCreate) -> Partner:
        if self.repository.partner(user.id) is None:
            while not self.repository.create_partner(user.id, data.firm_name, f"FOX-{secrets.token_hex(3).upper()}"):
                pass
        partner = self.partner(user)
        assert partner is not None
        return partner

    def referral(self, user: User) -> Referral | None:
        row = self.repository.referral(user.id)
        return Referral(**row) if row else None

    def apply_referral(self, user: User, code: str) -> Referral:
        partner = self.repository.partner_by_code(code.strip().upper())
        if partner is None:
            raise WorkspaceNotFound("That referral code wasn't found.")
        if partner["user_id"] == user.id:
            raise WorkspaceConflict("You can't use your own referral code.")
        if not self.repository.add_referral(user.id, partner["user_id"]):
            raise WorkspaceConflict("A referral code has already been applied to this account.")
        referral = self.referral(user)
        assert referral is not None
        return referral

    # Pilot programme
    def pilot(self, user: User) -> PilotStatus:
        row = self.repository.pilot(user.id)
        left = max(0, PILOT_PLACES - self.repository.pilot_count())
        if row is None:
            return PilotStatus(places=PILOT_PLACES, places_left=left, enrolled=False, joined_at=None,
                               pilot_ends_at=None, discount_ends_at=None, current_pricing=None)
        now = datetime.now(LONDON)
        pricing = ("free" if now < row["pilot_ends_at"] else "half_price" if now < row["discount_ends_at"]
                   else "full_price")
        return PilotStatus(places=PILOT_PLACES, places_left=left, enrolled=True, current_pricing=pricing, **row)

    def join_pilot(self, user: User) -> PilotStatus:
        if user.account_type != "business":
            raise WorkspaceForbidden("The pilot is for business accounts.")
        if self.repository.pilot(user.id) is None and not self.repository.join_pilot(
                user.id, PILOT_PLACES, PILOT_DAYS, PILOT_DISCOUNT_DAYS):
            raise WorkspaceConflict(f"All {PILOT_PLACES} pilot places have been taken.")
        return self.pilot(user)


def get_business_service(repository: BusinessRepository = Depends(get_business_repository),
                         plans: PlanService = Depends(get_plan_service),
                         storage: LocalObjectStorage = Depends(get_object_storage),
                         extractor: MockDocumentExtractor = Depends(get_document_extractor),
                         settings: Settings = Depends(get_settings)) -> BusinessService:
    return BusinessService(repository, plans, storage, extractor, settings)
