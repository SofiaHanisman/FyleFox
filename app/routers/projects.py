from uuid import UUID

from fastapi import APIRouter, Depends, File, UploadFile

from app.controllers.auth_controller import get_current_user
from app.controllers.project_controller import ProjectController, get_project_controller
from app.schemas.auth import User
from app.schemas.project import (
    ChangeCreate, ExtractedQuote, FinalQuoteUpdate, InvoiceCorrection, InvoicePriceCheckRequest, PaymentCreate, Project,
    ProjectCreate, ProjectSummary,
)
from app.services.plan_service import PlanService, get_plan_service



def require_project_access(user: User = Depends(get_current_user), plans: PlanService = Depends(get_plan_service)) -> User:
    """The homeowner project dashboard is a Project Pass feature; landlord plans are checked elsewhere."""
    if user.account_type == "homeowner":
        plans.require(user.id, "project_dashboard")
    return user


router = APIRouter(prefix="/projects", tags=["projects"], dependencies=[Depends(require_project_access)])


@router.get("/current", response_model=Project | None)
def current(user: User = Depends(get_current_user), controller: ProjectController = Depends(get_project_controller)):
    return controller.current(user.id)


@router.get("", response_model=list[ProjectSummary])
def list_projects(user: User = Depends(get_current_user), controller: ProjectController = Depends(get_project_controller)):
    """All of the user's jobs, newest first, including finished ones."""
    return controller.list(user.id)


@router.post("", response_model=Project, status_code=201)
def create(data: ProjectCreate, user: User = Depends(get_current_user),
           controller: ProjectController = Depends(get_project_controller)):
    return controller.create(user.id, data)


@router.get("/{project_id}", response_model=Project)
def get(project_id: UUID, user: User = Depends(get_current_user),
        controller: ProjectController = Depends(get_project_controller)):
    return controller.get(user.id, project_id)


@router.post("/{project_id}/changes", response_model=Project, status_code=201)
def add_change(project_id: UUID, data: ChangeCreate, user: User = Depends(get_current_user),
               controller: ProjectController = Depends(get_project_controller)):
    return controller.add_change(user.id, project_id, data)


@router.post("/{project_id}/payments", response_model=Project, status_code=201)
def add_payment(project_id: UUID, data: PaymentCreate, user: User = Depends(get_current_user),
                controller: ProjectController = Depends(get_project_controller)):
    return controller.add_payment(user.id, project_id, data)


@router.put("/{project_id}/final-quote", response_model=Project)
def update_final_quote(project_id: UUID, data: FinalQuoteUpdate, user: User = Depends(get_current_user),
                       controller: ProjectController = Depends(get_project_controller)):
    """Replace the accepted quote's line items; their sum becomes the accepted quote total."""
    return controller.update_final_quote(user.id, project_id, data)


@router.post("/{project_id}/final-quote/extract", response_model=ExtractedQuote)
async def extract_final_quote(project_id: UUID, file: UploadFile = File(...), user: User = Depends(get_current_user),
                              controller: ProjectController = Depends(get_project_controller)):
    """Read line items from an uploaded quote to prefill the final quote. Nothing is saved."""
    return await controller.extract_final_quote(user.id, project_id, file)


@router.post("/{project_id}/finish", response_model=Project)
def finish(project_id: UUID, user: User = Depends(get_current_user),
           controller: ProjectController = Depends(get_project_controller)):
    return controller.finish(user.id, project_id)


@router.post("/{project_id}/start", response_model=Project)
def start(project_id: UUID, user: User = Depends(get_current_user),
          controller: ProjectController = Depends(get_project_controller)):
    return controller.start(user.id, project_id)


@router.post("/{project_id}/invoices", response_model=Project, status_code=201)
async def invoice(project_id: UUID, file: UploadFile = File(...), user: User = Depends(get_current_user),
                  controller: ProjectController = Depends(get_project_controller),
                  plans: PlanService = Depends(get_plan_service)):
    plans.require(user.id, "invoice_check")
    return await controller.invoice(user.id, project_id, file)


@router.put("/{project_id}/invoices/{invoice_id}/checked", response_model=Project)
def correct_invoice(project_id: UUID, invoice_id: UUID, data: InvoiceCorrection, user: User = Depends(get_current_user),
                    controller: ProjectController = Depends(get_project_controller)):
    """Save the homeowner's checked lines, matches and totals; the comparison is recalculated without AI."""
    return controller.correct_invoice(user.id, project_id, invoice_id, data)


@router.post("/{project_id}/invoices/{invoice_id}/price-check", response_model=Project)
def check_invoice_price(project_id: UUID, invoice_id: UUID, data: InvoicePriceCheckRequest,
                        user: User = Depends(get_current_user),
                        controller: ProjectController = Depends(get_project_controller)):
    return controller.check_invoice_price(user.id, project_id, invoice_id, data)