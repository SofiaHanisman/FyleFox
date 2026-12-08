from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import EmailStr, Field

from app.schemas.plan import Entitlements
from app.schemas.project import ProjectModel

DocType = Literal["invoice", "purchase_order", "credit_note", "delivery_note", "supplier_statement"]
Role = Literal["owner", "admin", "reviewer", "viewer"]
MemberRole = Literal["admin", "reviewer", "viewer"]
ExceptionStatus = Literal["open", "approved", "queried", "resolved"]
Provider = Literal["xero", "quickbooks", "sage", "freeagent"]
Pence = Annotated[int | None, Field(ge=-2_147_483_647, le=2_147_483_647)]


class Workspace(ProjectModel):
    owner_id: UUID
    name: str
    role: Role


class DocumentLine(ProjectModel):
    description: str = Field(min_length=1, max_length=500)
    quantity: Decimal | None = Field(default=None, ge=0, le=1_000_000_000, decimal_places=3)
    unit_price_pence: Pence = None
    total_pence: Pence = None


class DocumentFields(ProjectModel):
    doc_type: DocType
    supplier_name: str | None = Field(default=None, max_length=200)
    reference: str | None = Field(default=None, max_length=100)
    related_reference: str | None = Field(default=None, max_length=100)
    issue_date: date | None = None
    due_date: date | None = None
    net_pence: Pence = None
    vat_pence: Pence = None
    total_pence: Pence = None
    lines: list[DocumentLine] = Field(default_factory=list, max_length=200)


class SupplierDocument(DocumentFields):
    id: UUID
    status: Literal["needs_review", "confirmed"]
    source: Literal["upload", "sample", "manual"]
    file_name: str | None
    mime_type: str | None
    size_bytes: int | None
    has_file: bool
    confidence: dict[str, float]
    corrections_count: int
    uploaded_at: datetime
    reviewed_at: datetime | None
    exported_at: datetime | None
    retain_until: date
    open_exceptions: int


class SupplierException(ProjectModel):
    id: UUID
    document_id: UUID
    doc_type: DocType
    supplier_name: str | None
    document_reference: str | None
    related_document_id: UUID | None
    related_reference: str | None
    check_code: str
    severity: Literal["high", "medium", "low"]
    title: str
    explanation: str
    amount_pence: int | None
    status: ExceptionStatus
    outcome_note: str | None
    helpful: bool | None
    decided_by_name: str | None
    decided_at: datetime | None
    created_at: datetime


class ExceptionDecision(ProjectModel):
    status: Literal["approved", "queried", "resolved"]
    note: str | None = Field(default=None, max_length=2000)
    helpful: bool | None = None


class CheckSettings(ProjectModel):
    check_duplicates: bool = True
    check_purchase_orders: bool = True
    check_credit_notes: bool = True
    check_deliveries: bool = True
    check_statements: bool = True
    check_arithmetic: bool = True
    price_tolerance_percent: Decimal = Field(default=Decimal(0), ge=0, le=50, decimal_places=2)
    duplicate_window_days: int = Field(default=14, ge=0, le=365)
    approval_threshold_pence: int | None = Field(default=None, ge=0, le=2_147_483_647)
    retention_months: int | None = Field(default=None, ge=1, le=120)


class WorkspaceSettings(CheckSettings):
    configurable: bool
    max_retention_months: int
    dpa_accepted_at: datetime | None
    plan_name: str
    entitlements: Entitlements


class Member(ProjectModel):
    id: UUID
    email: str
    full_name: str | None
    role: MemberRole
    invited_at: datetime
    joined_at: datetime | None


class MemberInvite(ProjectModel):
    email: EmailStr
    role: MemberRole = "reviewer"


class MemberUpdate(ProjectModel):
    role: MemberRole


class Usage(ProjectModel):
    plan: str
    plan_name: str
    period_start: date
    period_end: date
    documents_used: int
    allowance: int
    overage_documents: int
    overage_pence: int
    trial: bool
    trial_limit: int | None
    trial_ends_at: datetime | None
    can_upload: bool


class MonthVolume(ProjectModel):
    month: str
    documents: int
    exceptions: int


class SupplierActivity(ProjectModel):
    supplier: str
    documents: int
    invoiced_pence: int
    credited_pence: int
    open_exceptions: int


class RecurringMismatch(ProjectModel):
    supplier: str
    check_code: str
    title: str
    count: int


class PilotMetrics(ProjectModel):
    documents_processed: int
    documents_reviewed: int
    corrections_per_document: float | None
    alerts_raised: int
    alerts_rated: int
    helpful_alerts: int
    useful_alert_rate: float | None
    median_hours_to_decision: float | None
    processing_cost_per_document_pence: float | None


class Dashboard(ProjectModel):
    processed_this_month: int
    awaiting_review: int
    open_exceptions: int
    exported: int
    recent_exceptions: list[SupplierException]
    volumes: list[MonthVolume]
    suppliers: list[SupplierActivity]
    recurring_mismatches: list[RecurringMismatch] | None
    usage: Usage
    metrics: PilotMetrics


class Integration(ProjectModel):
    provider: Provider
    name: str
    connected: bool
    connected_at: datetime | None
    last_sync_at: datetime | None
    exported_count: int


class SyncResult(ProjectModel):
    provider: Provider
    exported: int
    waiting_on_exceptions: int
    waiting_on_review: int


class PartnerClient(ProjectModel):
    name: str
    plan: str | None
    monthly_pence: int
    commission_pence: int
    joined_at: datetime
    has_workspace_access: bool


class Partner(ProjectModel):
    firm_name: str
    code: str
    commission_percent: int
    monthly_commission_pence: int
    clients: list[PartnerClient]


class PartnerCreate(ProjectModel):
    firm_name: str = Field(min_length=1, max_length=150)


class ReferralApply(ProjectModel):
    code: str = Field(min_length=4, max_length=20)


class Referral(ProjectModel):
    firm_name: str
    applied_at: datetime


class PilotStatus(ProjectModel):
    places: int
    places_left: int
    enrolled: bool
    joined_at: datetime | None
    pilot_ends_at: datetime | None
    discount_ends_at: datetime | None
    current_pricing: Literal["free", "half_price", "full_price"] | None


class SupportRequestCreate(ProjectModel):
    kind: Literal["support", "onboarding"]
    subject: str = Field(min_length=1, max_length=200)
    message: str | None = Field(default=None, max_length=4000)
    preferred_date: date | None = None


class SupportRequest(ProjectModel):
    id: UUID
    kind: Literal["support", "onboarding"]
    subject: str
    priority: Literal["standard", "priority"]
    preferred_date: date | None
    status: Literal["open", "closed"]
    response_target: str
    created_at: datetime


class AuditEvent(ProjectModel):
    action: str
    detail: str | None
    actor_name: str | None
    created_at: datetime


class SubProcessor(ProjectModel):
    name: str
    purpose: str
    location: str


class DataProcessing(ProjectModel):
    accepted_at: datetime | None
    accepted_by_name: str | None
    data_region: str
    retention_months: int
    sub_processors: list[SubProcessor]
