from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from fastapi import Depends

from app.core.config import Settings, get_settings
from app.repositories.plan_repository import PlanRepository, get_plan_repository
from app.schemas.auth import User
from app.schemas.plan import BillingPeriod, CurrentPlan, Entitlements, PlanId

TRIAL_DAYS = 14
TRIAL_DOCUMENTS = 50
OVERAGE_PENCE_PER_DOCUMENT = 9
# Annual billing charges 10 months: two months free.
YEARLY_MONTHS_CHARGED = 10
PILOT_PLACES = 5
PILOT_DAYS = 42
PILOT_DISCOUNT_DAYS = 365
BUSINESS_PLANS = ("starter", "growth", "business")


class PlanNotAllowed(ValueError):
    pass


class PlanRequired(PermissionError):
    pass


def _entitlements(max_properties: int | None = 1, **flags: bool | int) -> Entitlements:
    base = dict.fromkeys(("quote_ai", "project_dashboard", "invoice_check", "certificate_reminders",
                          "expense_export", "compliance_hub"), False)
    return Entitlements(max_properties=max_properties, **{**base, **flags})


@dataclass(frozen=True)
class PlanDefinition:
    name: str
    accounts: tuple[str, ...]
    price_pence: int
    billing_period: str
    duration_days: int | None
    entitlements: Entitlements
    yearly: bool = False


_PROJECT = dict(quote_ai=True, project_dashboard=True, invoice_check=True)
_LANDLORD = dict(**_PROJECT, certificate_reminders=True, expense_export=True)
_STARTER: dict[str, bool | int] = dict(supplier_checks=True, documents_per_month=150, retention_months=12)
_GROWTH = {**_STARTER, "documents_per_month": 500, "retention_months": 24, "configurable_checks": True,
           "integrations": True, "exception_reporting": True}
_BUSINESS = {**_GROWTH, "documents_per_month": 1500, "retention_months": 72, "advanced_reporting": True,
             "admin_controls": True, "priority_support": True, "onboarding_assistance": True}

PLANS: dict[str, PlanDefinition] = {
    "free": PlanDefinition("Quote Check", ("homeowner", "landlord"), 0, "one_off", None, _entitlements()),
    # QuoteAI is a 7-day non-recurring plan.
    "quote_check": PlanDefinition("QuoteAI", ("homeowner", "landlord"), 899, "one_off", 7, _entitlements(quote_ai=True)),
    "project_pass": PlanDefinition("Project Pass", ("homeowner",), 1199, "monthly", None, _entitlements(**_PROJECT)),
    "landlord": PlanDefinition("Landlord", ("landlord",), 1499, "monthly", None, _entitlements(10, **_LANDLORD)),
    "landlord_pro": PlanDefinition("Landlord Pro", ("landlord",), 3499, "monthly", None,
                                   _entitlements(None, **_LANDLORD, compliance_hub=True)),
    "starter": PlanDefinition("Starter", ("business",), 3900, "monthly", None, _entitlements(0, **_STARTER), yearly=True),
    "growth": PlanDefinition("Growth", ("business",), 8900, "monthly", None, _entitlements(0, **_GROWTH), yearly=True),
    "business": PlanDefinition("Business", ("business",), 19900, "monthly", None, _entitlements(0, **_BUSINESS),
                               yearly=True),
}


# While prototype_full_access is on, an account without a subscription gets its top plan.
PROTOTYPE_DEFAULT_PLAN: dict[str, PlanId] = {"homeowner": "project_pass", "landlord": "landlord_pro",
                                             "business": "business"}


class PlanService:
    def __init__(self, repository: PlanRepository, prototype_full_access: bool = False) -> None:
        self.repository = repository
        self.prototype_full_access = prototype_full_access

    def current(self, user_id: UUID) -> CurrentPlan:
        row = self.repository.active(user_id)
        plan_id: PlanId = row["plan"] if row else self._default_plan(user_id)
        definition = PLANS[plan_id]
        if not row:
            return CurrentPlan(plan=plan_id, name=definition.name, ends_at=None, entitlements=definition.entitlements)
        return CurrentPlan(plan=plan_id, name=definition.name, status=row.get("status") or "active",
                           billing_period=row.get("billing_period"), price_pence=row.get("price_pence"),
                           starts_at=row.get("starts_at"), ends_at=row["ends_at"], entitlements=definition.entitlements)

    def _default_plan(self, user_id: UUID) -> PlanId:
        if not self.prototype_full_access:
            return "free"
        return PROTOTYPE_DEFAULT_PLAN.get(self.repository.account_type(user_id) or "", "free")

    def select(self, user: User, plan_id: PlanId, billing_period: BillingPeriod = "monthly") -> CurrentPlan:
        definition = PLANS[plan_id]
        if user.account_type not in definition.accounts:
            raise PlanNotAllowed(f"{definition.name} is not available for {user.account_type} accounts.")
        yearly = billing_period == "yearly"
        if yearly and not definition.yearly:
            raise PlanNotAllowed(f"{definition.name} has no annual option.")
        price = definition.price_pence * (YEARLY_MONTHS_CHARGED if yearly else 1)
        if plan_id in BUSINESS_PLANS:
            price = self._pilot_price(user.id, price)
        self.repository.cancel_active(user.id)
        if plan_id != "free":
            self.repository.create(user.id, plan_id, price, "yearly" if yearly else definition.billing_period,
                                   365 if yearly else definition.duration_days)
        return self.current(user.id)

    def _pilot_price(self, user_id: UUID, price: int) -> int:
        # Mock pricing: the price is fixed when the plan is chosen, as there are no renewals yet.
        pilot = self.repository.pilot(user_id)
        now = datetime.now(UTC)
        if pilot and now < pilot["pilot_ends_at"]:
            return 0
        if pilot and now < pilot["discount_ends_at"]:
            return price // 2
        return price

    def start_trial(self, user: User) -> CurrentPlan:
        if user.account_type != "business":
            raise PlanNotAllowed("The free trial is for business accounts.")
        if self.repository.had_business_plan(user.id):
            raise PlanNotAllowed("This account has already used its free trial or a business plan.")
        self.repository.cancel_active(user.id)
        self.repository.create_trial(user.id, "growth", TRIAL_DAYS)
        return self.current(user.id)

    def require(self, user_id: UUID, feature: str) -> Entitlements:
        plan = self.current(user_id)
        if not getattr(plan.entitlements, feature):
            raise PlanRequired("Your plan does not include this feature. Choose a higher plan to use it.")
        return plan.entitlements


def get_plan_service(repository: PlanRepository = Depends(get_plan_repository),
                     settings: Settings = Depends(get_settings)) -> PlanService:
    return PlanService(repository, prototype_full_access=settings.prototype_full_access)
