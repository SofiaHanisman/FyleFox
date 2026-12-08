from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends

from app.core.config import Settings, get_settings
from app.repositories.plan_repository import PlanRepository, get_plan_repository
from app.schemas.auth import User
from app.schemas.plan import CurrentPlan, Entitlements, PlanId


class PlanNotAllowed(ValueError):
    pass


class PlanRequired(PermissionError):
    pass


def _entitlements(max_properties: int | None = 1, **flags: bool) -> Entitlements:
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


_PROJECT = dict(quote_ai=True, project_dashboard=True, invoice_check=True)
_LANDLORD = dict(**_PROJECT, certificate_reminders=True, expense_export=True)

PLANS: dict[str, PlanDefinition] = {
    "free": PlanDefinition("Quote Check", ("homeowner", "landlord"), 0, "one_off", None, _entitlements()),
    # QuoteAI is a 7-day non-recurring plan.
    "quote_check": PlanDefinition("QuoteAI", ("homeowner", "landlord"), 899, "one_off", 7, _entitlements(quote_ai=True)),
    "project_pass": PlanDefinition("Project Pass", ("homeowner",), 1199, "monthly", None, _entitlements(**_PROJECT)),
    "landlord": PlanDefinition("Landlord", ("landlord",), 1499, "monthly", None, _entitlements(10, **_LANDLORD)),
    "landlord_pro": PlanDefinition("Landlord Pro", ("landlord",), 3499, "monthly", None,
                                   _entitlements(None, **_LANDLORD, compliance_hub=True)),
}


# While prototype_full_access is on, an account without a subscription gets its top plan.
PROTOTYPE_DEFAULT_PLAN: dict[str, PlanId] = {"homeowner": "project_pass", "landlord": "landlord_pro"}


class PlanService:
    def __init__(self, repository: PlanRepository, prototype_full_access: bool = False) -> None:
        self.repository = repository
        self.prototype_full_access = prototype_full_access

    def current(self, user_id: UUID) -> CurrentPlan:
        row = self.repository.active(user_id)
        plan_id: PlanId = row["plan"] if row else self._default_plan(user_id)
        definition = PLANS[plan_id]
        return CurrentPlan(plan=plan_id, name=definition.name, ends_at=row["ends_at"] if row else None,
                           entitlements=definition.entitlements)

    def _default_plan(self, user_id: UUID) -> PlanId:
        if not self.prototype_full_access:
            return "free"
        return PROTOTYPE_DEFAULT_PLAN.get(self.repository.account_type(user_id) or "", "free")

    def select(self, user: User, plan_id: PlanId) -> CurrentPlan:
        definition = PLANS[plan_id]
        if user.account_type not in definition.accounts:
            raise PlanNotAllowed(f"{definition.name} is not available for {user.account_type} accounts.")
        self.repository.cancel_active(user.id)
        if plan_id != "free":
            self.repository.create(user.id, plan_id, definition.price_pence, definition.billing_period,
                                   definition.duration_days)
        return self.current(user.id)

    def require(self, user_id: UUID, feature: str) -> Entitlements:
        plan = self.current(user_id)
        if not getattr(plan.entitlements, feature):
            raise PlanRequired("Your plan does not include this feature. Choose a higher plan to use it.")
        return plan.entitlements


def get_plan_service(repository: PlanRepository = Depends(get_plan_repository),
                     settings: Settings = Depends(get_settings)) -> PlanService:
    return PlanService(repository, prototype_full_access=settings.prototype_full_access)
