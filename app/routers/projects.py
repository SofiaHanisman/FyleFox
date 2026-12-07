from uuid import UUID

from fastapi import APIRouter, Depends, File, UploadFile

from app.controllers.auth_controller import get_current_user
from app.controllers.project_controller import ProjectController, get_project_controller
from app.schemas.auth import User
from app.schemas.project import ChangeCreate, InvoicePriceCheckRequest, PaymentCreate, Project, ProjectCreate
from app.services.plan_service import PlanService, get_plan_service

router = APIRouter(prefix="/projects", tags=["projects"])


@router.get("/current", response_model=Project | None)
def current(user: User = Depends(get_current_user), controller: ProjectController = Depends(get_project_controller)):
    return controller.current(user.id)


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


@router.post("/{project_id}/invoices/{invoice_id}/price-check", response_model=Project)
def check_invoice_price(project_id: UUID, invoice_id: UUID, data: InvoicePriceCheckRequest,
                        user: User = Depends(get_current_user),
                        controller: ProjectController = Depends(get_project_controller)):
    return controller.check_invoice_price(user.id, project_id, invoice_id, data)