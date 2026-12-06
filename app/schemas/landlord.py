from datetime import date
from uuid import UUID

from pydantic import Field

from app.schemas.project import Project, ProjectModel, Reminder


class PropertyCreate(ProjectModel):
    address_line1: str = Field(min_length=1, max_length=300)
    town: str | None = Field(default=None, max_length=100)
    postcode: str | None = Field(default=None, max_length=20)
    property_type: str | None = Field(default=None, max_length=100)
    bedrooms: int | None = Field(default=None, ge=0, le=100)


class PropertySummary(ProjectModel):
    id: UUID
    address: str
    property_type: str | None
    bedrooms: int | None
    open_jobs: int
    spend_pence: int
    repair_spend_pence: int


class TraderSummary(ProjectModel):
    id: UUID
    name: str
    trade: str | None
    jobs: int
    invoices_to_review: int


class CertificateSummary(ProjectModel):
    id: UUID
    property_id: UUID
    address: str
    cert_type: str
    expires_on: date | None
    epc_rating: str | None


class LandlordAction(ProjectModel):
    id: str
    title: str
    detail: str | None
    project_id: UUID | None


class LandlordOverview(ProjectModel):
    properties: list[PropertySummary]
    projects: list[Project]
    traders: list[TraderSummary]
    certificates: list[CertificateSummary]
    events: list[Reminder]
    actions: list[LandlordAction]
    tax_year: str
    tax_year_starts_on: date
    paid_this_tax_year_pence: int
    repair_spend_pence: int
    open_jobs: int
    certificates_due: int
    repair_timers: int
    properties_below_epc_c: int