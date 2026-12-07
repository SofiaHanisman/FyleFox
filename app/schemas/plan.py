from datetime import datetime
from typing import Literal

from app.schemas.project import ProjectModel

PlanId = Literal["free", "quote_check", "project_pass", "landlord", "landlord_pro"]


class Entitlements(ProjectModel):
    max_properties: int | None  # None = unlimited
    quote_ai: bool
    project_dashboard: bool
    invoice_check: bool
    certificate_reminders: bool
    expense_export: bool
    compliance_hub: bool


class CurrentPlan(ProjectModel):
    plan: PlanId
    name: str
    ends_at: datetime | None
    entitlements: Entitlements


class PlanSelect(ProjectModel):
    plan: PlanId
