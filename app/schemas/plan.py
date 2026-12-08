from datetime import datetime
from typing import Literal

from app.schemas.project import ProjectModel

PlanId = Literal["free", "quote_check", "project_pass", "landlord", "landlord_pro", "starter", "growth", "business"]
BillingPeriod = Literal["monthly", "yearly"]


class Entitlements(ProjectModel):
    max_properties: int | None  # None = unlimited
    quote_ai: bool
    project_dashboard: bool
    invoice_check: bool
    certificate_reminders: bool
    expense_export: bool
    compliance_hub: bool
    supplier_checks: bool = False
    documents_per_month: int = 0
    retention_months: int = 0
    configurable_checks: bool = False
    integrations: bool = False
    exception_reporting: bool = False
    advanced_reporting: bool = False
    admin_controls: bool = False
    priority_support: bool = False
    onboarding_assistance: bool = False


class CurrentPlan(ProjectModel):
    plan: PlanId
    name: str
    status: Literal["active", "trialing"] = "active"
    billing_period: str | None = None
    price_pence: int | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None
    entitlements: Entitlements


class PlanSelect(ProjectModel):
    plan: PlanId
    billing_period: BillingPeriod = "monthly"
