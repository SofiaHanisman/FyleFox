from fastapi import APIRouter, Depends, HTTPException

from app.controllers.auth_controller import get_current_user
from app.core.config import Settings, get_settings
from app.schemas.auth import User
from app.schemas.plan import CurrentPlan, PlanSelect
from app.services.plan_service import PlanNotAllowed, PlanService, get_plan_service

router = APIRouter(prefix="/plans", tags=["plans"])


@router.get("/me", response_model=CurrentPlan)
def current(user: User = Depends(get_current_user), service: PlanService = Depends(get_plan_service)):
    return service.current(user.id)


@router.put("/me", response_model=CurrentPlan)
def select(data: PlanSelect, user: User = Depends(get_current_user), service: PlanService = Depends(get_plan_service),
           settings: Settings = Depends(get_settings)):
    """Mock checkout: activates the plan without taking payment. Disable with MOCK_PLAN_CHECKOUT=false."""
    if not settings.mock_plan_checkout:
        raise HTTPException(status_code=501, detail="Payments are not set up yet.")
    try:
        return service.select(user, data.plan, data.billing_period)
    except PlanNotAllowed as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/trial", response_model=CurrentPlan)
def start_trial(user: User = Depends(get_current_user), service: PlanService = Depends(get_plan_service)):
    """14-day business trial with 50 documents; no card is taken."""
    try:
        return service.start_trial(user)
    except PlanNotAllowed as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
