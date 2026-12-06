from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel


class ProjectModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, str_strip_whitespace=True)


class ProjectCreate(ProjectModel):
    property_id: UUID | None = None
    title: str = Field(min_length=1, max_length=200)
    location: str = Field(min_length=1, max_length=300)
    trader_name: str = Field(min_length=1, max_length=200)
    quote_scope: str = Field(min_length=1, max_length=10000)
    accepted_quote_pence: int = Field(ge=0, le=2_147_483_647)
    started_on: date | None = None
    completion_due_on: date | None = None

    @model_validator(mode="after")
    def validate_dates(self):
        if self.started_on and self.completion_due_on and self.completion_due_on < self.started_on:
            raise ValueError("Completion cannot be before the start date.")
        return self


class ChangeCreate(ProjectModel):
    description: str = Field(min_length=1, max_length=2000)
    amount_pence: int = Field(ge=-2_147_483_647, le=2_147_483_647)
    agreed_via: Literal["email", "text", "call", "in_app"]
    agreed_on: date


class AgreedChange(ChangeCreate):
    id: UUID


class PaymentCreate(ProjectModel):
    amount_pence: int = Field(gt=0, le=2_147_483_647)
    kind: Literal["deposit", "stage", "final", "other"]
    paid_on: date


class Reminder(ProjectModel):
    id: str
    title: str
    due: str | None


class InvoiceLine(BaseModel):
    description: str = Field(min_length=1, max_length=2000)
    total_pence: int | None = Field(default=None, ge=0, le=2_147_483_647)


class InvoiceFinding(BaseModel):
    title: str
    detail: str
    evidence: str
    source: Literal["ai", "calculation"] = "ai"


InvoicePriceReference = Literal["gas_combi_replacement", "standard_bathroom_renovation", "unsupported"]


class InvoicePriceCheck(BaseModel):
    verdict: Literal["unclear"] = "unclear"
    note: str = "No matching UK cost reference is available."
    reference: InvoicePriceReference = "unsupported"
    scope: str | None = None
    low_pence: int | None = None
    high_pence: int | None = None
    average_pence: int | None = None
    comparison_total_pence: int | None = None
    difference_percent: float | None = None
    source_name: str | None = None
    source_url: str | None = None
    checked_on: date | None = None
    source_updated: str | None = None
    vat_basis: str | None = None


class InvoicePriceCheckRequest(BaseModel):
    reference: Literal["gas_combi_replacement", "standard_bathroom_renovation"]
    scope_matches: bool


class InvoiceAnalysis(BaseModel):
    is_invoice: bool
    currency: str | None = None
    invoice_kind: Literal["final", "interim", "unknown"] = "unknown"
    invoice_number: str | None = None
    issued_on: date | None = None
    due_on: date | None = None
    total_pence: int | None = Field(default=None, ge=0, le=2_147_483_647)
    amount_due_pence: int | None = Field(default=None, ge=0, le=2_147_483_647)
    line_items: list[InvoiceLine] = Field(default_factory=list, max_length=500)
    findings: list[InvoiceFinding] = Field(default_factory=list, max_length=100)
    price_reference: InvoicePriceReference = "unsupported"
    price_scope_matches: bool = False
    price_check: InvoicePriceCheck = Field(default_factory=InvoicePriceCheck)
    summary: str


class InvoiceReview(ProjectModel):
    id: UUID
    file_name: str
    created_at: datetime
    status: str
    analysis: InvoiceAnalysis
    model: str


class Project(ProjectModel):
    id: UUID
    property_id: UUID | None = None
    status: str = "agreed"
    title: str
    location: str | None
    trader_name: str | None
    started_on: date | None
    completion_due_on: date | None
    stage: Literal["quote_accepted", "deposit_paid", "in_progress", "final_invoice", "paid"] | None
    accepted_quote_pence: int | None
    paid_pence: int
    changes: list[AgreedChange]
    reminders: list[Reminder]
    invoices: list[InvoiceReview]