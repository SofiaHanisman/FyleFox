from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.schemas.project import ProjectModel

CertType = Literal["gas_safety", "eicr", "epc", "smoke_co_alarms", "other"]
RepairCategory = Literal["damp_mould", "leak", "heating", "electrical", "pests", "other"]
RepairUrgency = Literal["emergency", "urgent", "routine"]
RepairStatus = Literal["reported", "acknowledged", "investigate", "repair", "closed"]
TaxCategory = Literal["repairs_maintenance", "safety_certificates", "professional_fees", "improvement", "other"]


class CertificateCreate(ProjectModel):
    property_id: UUID
    cert_type: CertType
    issued_on: date | None = None
    expires_on: date | None = None
    epc_rating: Literal["A", "B", "C", "D", "E", "F", "G"] | None = None
    engineer_name: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)
    remind_days_before: int = Field(default=30, ge=0, le=365)

    @model_validator(mode="after")
    def validate_certificate(self):
        if self.issued_on and self.expires_on and self.expires_on < self.issued_on:
            raise ValueError("Expiry cannot be before the issue date.")
        if self.epc_rating and self.cert_type != "epc":
            raise ValueError("An EPC rating can only be set on an EPC.")
        return self


class Certificate(ProjectModel):
    id: UUID
    property_id: UUID
    address: str
    cert_type: CertType
    issued_on: date | None
    expires_on: date | None
    epc_rating: str | None
    engineer_name: str | None
    notes: str | None
    remind_days_before: int
    status: Literal["valid", "due_soon", "expired", "no_expiry"]


class RepairReportCreate(ProjectModel):
    property_id: UUID
    category: RepairCategory
    description: str = Field(min_length=1, max_length=4000)
    urgency: RepairUrgency = "routine"
    access_preference: str | None = Field(default=None, max_length=300)


class RepairStatusUpdate(ProjectModel):
    status: RepairStatus
    note: str | None = Field(default=None, max_length=2000)


class RepairEvent(ProjectModel):
    status: RepairStatus
    note: str | None
    created_at: datetime


class RepairReport(ProjectModel):
    id: UUID
    reference: str
    property_id: UUID
    address: str
    category: RepairCategory
    description: str
    urgency: RepairUrgency
    access_preference: str | None
    status: RepairStatus
    reported_at: datetime
    respond_by: datetime | None
    closed_at: datetime | None
    overdue: bool
    events: list[RepairEvent]


class ExpenseLine(ProjectModel):
    payment_id: UUID
    job_id: UUID
    paid_on: date
    property: str | None
    job_title: str
    trader_name: str | None
    kind: str
    amount_pence: int
    tax_category: TaxCategory | None
    category_confirmed: bool


class ExpenseReport(ProjectModel):
    tax_year: str
    starts_on: date
    ends_on: date
    total_pence: int
    confirmed_by_category: dict[str, int]
    unconfirmed_pence: int
    lines: list[ExpenseLine]


class JobCategoryUpdate(ProjectModel):
    tax_category: TaxCategory


class TraderScorecard(ProjectModel):
    id: UUID
    name: str
    trade: str | None
    jobs: int
    accepted_pence: int
    paid_pence: int
    changes_count: int
    changes_pence: int
    invoices_checked: int
    invoices_with_issues: int
