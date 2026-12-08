from datetime import date
from typing import Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Header, Query, Response, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.controllers.auth_controller import get_current_user
from app.schemas.auth import User
from app.schemas.business import (
    AuditEvent, CheckSettings, Dashboard, DataProcessing, DocType, DocumentFields, ExceptionDecision, Integration,
    Member, MemberInvite, MemberUpdate, Partner, PartnerCreate, PilotMetrics, PilotStatus, Provider, Referral,
    ReferralApply, SupplierDocument, SupplierException, SupportRequest, SupportRequestCreate, SyncResult, Usage,
    Workspace, WorkspaceSettings,
)
from app.services.business_service import (
    MAX_UPLOAD_BYTES, BusinessService, UploadedFile, WorkspaceContext, get_business_service,
)

router = APIRouter(prefix="/business", tags=["business workspace"])


def workspace(x_workspace_id: UUID | None = Header(default=None, description="Workspace owner id; defaults to your own."),
              user: User = Depends(get_current_user),
              service: BusinessService = Depends(get_business_service)) -> WorkspaceContext:
    return service.context(user, x_workspace_id)


def _csv(content: str, name: str) -> Response:
    return Response(content, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/workspaces", response_model=list[Workspace])
def workspaces(user: User = Depends(get_current_user), service: BusinessService = Depends(get_business_service)):
    return service.workspaces(user)


@router.get("/dashboard", response_model=Dashboard)
def dashboard(ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return service.dashboard(ctx)


@router.get("/usage", response_model=Usage)
def usage(ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return service.usage(ctx)


@router.get("/metrics", response_model=PilotMetrics)
def metrics(ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return service.metrics(ctx)


@router.get("/documents", response_model=list[SupplierDocument])
def documents(q: str | None = Query(default=None, max_length=100), doc_type: DocType | None = None,
              status: Literal["needs_review", "confirmed"] | None = None,
              supplier: str | None = Query(default=None, max_length=200), date_from: date | None = None,
              date_to: date | None = None, min_total: int | None = Query(default=None, ge=0),
              max_total: int | None = Query(default=None, ge=0),
              ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return service.documents(ctx, q=q, doc_type=doc_type, status=status, supplier=supplier, date_from=date_from,
                             date_to=date_to, min_total=min_total, max_total=max_total)


@router.post("/documents", response_model=list[SupplierDocument], status_code=201)
async def upload(files: list[UploadFile] = File(description="Up to 20 PDF, JPG or PNG supplier documents"),
                 doc_type: DocType | None = Form(default=None),
                 ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    uploads = []
    for file in files:
        try:
            uploads.append(UploadedFile(file.filename or "document", await file.read(MAX_UPLOAD_BYTES + 1)))
        finally:
            await file.close()
    return await run_in_threadpool(service.upload, ctx, uploads, doc_type)


@router.post("/documents/manual", response_model=SupplierDocument, status_code=201)
def add_manual(data: DocumentFields, ctx: WorkspaceContext = Depends(workspace),
               service: BusinessService = Depends(get_business_service)):
    return service.add_manual(ctx, data)


@router.post("/documents/samples", response_model=list[SupplierDocument], status_code=201)
def load_samples(ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return service.load_samples(ctx)


@router.get("/documents/{document_id}", response_model=SupplierDocument)
def document(document_id: UUID, ctx: WorkspaceContext = Depends(workspace),
             service: BusinessService = Depends(get_business_service)):
    return service.document(ctx, document_id)


@router.put("/documents/{document_id}", response_model=SupplierDocument)
def review(document_id: UUID, data: DocumentFields, ctx: WorkspaceContext = Depends(workspace),
           service: BusinessService = Depends(get_business_service)):
    return service.review(ctx, document_id, data)


@router.delete("/documents/{document_id}", status_code=204)
def delete(document_id: UUID, ctx: WorkspaceContext = Depends(workspace),
           service: BusinessService = Depends(get_business_service)):
    service.delete(ctx, document_id)


@router.get("/documents/{document_id}/file")
def original_file(document_id: UUID, ctx: WorkspaceContext = Depends(workspace),
                  service: BusinessService = Depends(get_business_service)):
    name, mime_type, data = service.original_file(ctx, document_id)
    # Always a download, never rendered inline, and only types verified at upload are stored.
    return Response(data, media_type=mime_type, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}", "X-Content-Type-Options": "nosniff"})


@router.get("/exceptions", response_model=list[SupplierException])
def exceptions(status: Literal["open", "approved", "queried", "resolved"] | None = None,
               document_id: UUID | None = None, ctx: WorkspaceContext = Depends(workspace),
               service: BusinessService = Depends(get_business_service)):
    return service.exceptions(ctx, status, document_id)


@router.put("/exceptions/{exception_id}", response_model=SupplierException)
def decide(exception_id: UUID, data: ExceptionDecision, ctx: WorkspaceContext = Depends(workspace),
           service: BusinessService = Depends(get_business_service)):
    return service.decide(ctx, exception_id, data)


@router.get("/reports/exceptions.csv")
def exceptions_csv(ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return _csv(service.exceptions_csv(ctx), "exceptions.csv")


@router.get("/reports/suppliers.csv")
def suppliers_csv(ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return _csv(service.suppliers_csv(ctx), "suppliers.csv")


@router.get("/settings", response_model=WorkspaceSettings)
def settings(ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return service.workspace_settings(ctx)


@router.put("/settings", response_model=WorkspaceSettings)
def save_settings(data: CheckSettings, ctx: WorkspaceContext = Depends(workspace),
                  service: BusinessService = Depends(get_business_service)):
    return service.save_settings(ctx, data)


@router.get("/data-processing", response_model=DataProcessing)
def data_processing(ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return service.data_processing(ctx)


@router.post("/data-processing/accept", response_model=DataProcessing)
def accept_dpa(ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return service.accept_dpa(ctx)


@router.get("/members", response_model=list[Member])
def members(ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return service.members(ctx)


@router.post("/members", response_model=list[Member], status_code=201)
def invite(data: MemberInvite, ctx: WorkspaceContext = Depends(workspace),
           service: BusinessService = Depends(get_business_service)):
    return service.invite(ctx, data)


@router.put("/members/{member_id}", response_model=list[Member])
def set_member_role(member_id: UUID, data: MemberUpdate, ctx: WorkspaceContext = Depends(workspace),
                    service: BusinessService = Depends(get_business_service)):
    return service.set_member_role(ctx, member_id, data.role)


@router.delete("/members/{member_id}", response_model=list[Member])
def remove_member(member_id: UUID, ctx: WorkspaceContext = Depends(workspace),
                  service: BusinessService = Depends(get_business_service)):
    return service.remove_member(ctx, member_id)


@router.get("/audit-log", response_model=list[AuditEvent])
def audit_log(ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return service.audit_log(ctx)


@router.get("/integrations", response_model=list[Integration])
def integrations(ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return service.integrations(ctx)


@router.post("/integrations/{provider}", response_model=list[Integration])
def connect(provider: Provider, ctx: WorkspaceContext = Depends(workspace),
            service: BusinessService = Depends(get_business_service)):
    """Mock connection: no external account is contacted."""
    return service.connect(ctx, provider)


@router.delete("/integrations/{provider}", response_model=list[Integration])
def disconnect(provider: Provider, ctx: WorkspaceContext = Depends(workspace),
               service: BusinessService = Depends(get_business_service)):
    return service.disconnect(ctx, provider)


@router.post("/integrations/{provider}/sync", response_model=SyncResult)
def sync(provider: Provider, ctx: WorkspaceContext = Depends(workspace),
         service: BusinessService = Depends(get_business_service)):
    """Mock export: marks checked documents as exported; nothing is sent."""
    return service.sync(ctx, provider)


@router.get("/support", response_model=list[SupportRequest])
def support_requests(ctx: WorkspaceContext = Depends(workspace), service: BusinessService = Depends(get_business_service)):
    return service.support_requests(ctx)


@router.post("/support", response_model=list[SupportRequest], status_code=201)
def request_support(data: SupportRequestCreate, ctx: WorkspaceContext = Depends(workspace),
                    service: BusinessService = Depends(get_business_service)):
    """Mock: requests are stored for the team; no email or ticket is sent."""
    return service.request_support(ctx, data)


@router.get("/partner", response_model=Partner | None)
def partner(user: User = Depends(get_current_user), service: BusinessService = Depends(get_business_service)):
    return service.partner(user)


@router.post("/partner", response_model=Partner, status_code=201)
def join_partner(data: PartnerCreate, user: User = Depends(get_current_user),
                 service: BusinessService = Depends(get_business_service)):
    return service.join_partner(user, data)


@router.get("/referral", response_model=Referral | None)
def referral(user: User = Depends(get_current_user), service: BusinessService = Depends(get_business_service)):
    return service.referral(user)


@router.post("/referral", response_model=Referral, status_code=201)
def apply_referral(data: ReferralApply, user: User = Depends(get_current_user),
                   service: BusinessService = Depends(get_business_service)):
    return service.apply_referral(user, data.code)


@router.get("/pilot", response_model=PilotStatus)
def pilot(user: User = Depends(get_current_user), service: BusinessService = Depends(get_business_service)):
    return service.pilot(user)


@router.post("/pilot", response_model=PilotStatus)
def join_pilot(user: User = Depends(get_current_user), service: BusinessService = Depends(get_business_service)):
    return service.join_pilot(user)
