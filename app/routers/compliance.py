from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.routers.landlord import require_landlord
from app.schemas.auth import User
from app.schemas.compliance import (
    Certificate, CertificateCreate, ExpenseReport, JobCategoryUpdate, RepairReport, RepairReportCreate,
    RepairStatusUpdate, TraderScorecard,
)
from app.services.compliance_service import ComplianceService, RecordNotFound, get_compliance_service

router = APIRouter(prefix="/landlord", tags=["landlord compliance"])
TaxYear = Query(default=None, ge=2000, le=2100, description="Calendar year in which the tax year starts (6 April).")


def _missing(exc: RecordNotFound) -> HTTPException:
    return HTTPException(status_code=404, detail=str(exc))


@router.get("/certificates", response_model=list[Certificate])
def certificates(user: User = Depends(require_landlord), service: ComplianceService = Depends(get_compliance_service)):
    return service.certificates(user.id)


@router.post("/certificates", response_model=list[Certificate], status_code=201)
def add_certificate(data: CertificateCreate, user: User = Depends(require_landlord),
                    service: ComplianceService = Depends(get_compliance_service)):
    try:
        return service.add_certificate(user.id, data)
    except RecordNotFound as exc:
        raise _missing(exc) from exc


@router.delete("/certificates/{certificate_id}", response_model=list[Certificate])
def delete_certificate(certificate_id: UUID, user: User = Depends(require_landlord),
                       service: ComplianceService = Depends(get_compliance_service)):
    try:
        return service.delete_certificate(user.id, certificate_id)
    except RecordNotFound as exc:
        raise _missing(exc) from exc


@router.get("/repair-reports", response_model=list[RepairReport])
def repair_reports(user: User = Depends(require_landlord), service: ComplianceService = Depends(get_compliance_service)):
    return service.repair_reports(user.id)


@router.post("/repair-reports", response_model=list[RepairReport], status_code=201)
def add_repair_report(data: RepairReportCreate, user: User = Depends(require_landlord),
                      service: ComplianceService = Depends(get_compliance_service)):
    try:
        return service.add_repair_report(user.id, data)
    except RecordNotFound as exc:
        raise _missing(exc) from exc


@router.post("/repair-reports/{report_id}/status", response_model=list[RepairReport])
def update_repair_status(report_id: UUID, data: RepairStatusUpdate, user: User = Depends(require_landlord),
                         service: ComplianceService = Depends(get_compliance_service)):
    try:
        return service.update_repair_status(user.id, report_id, data)
    except RecordNotFound as exc:
        raise _missing(exc) from exc


@router.get("/expenses", response_model=ExpenseReport)
def expenses(tax_year: int | None = TaxYear, user: User = Depends(require_landlord),
             service: ComplianceService = Depends(get_compliance_service)):
    return service.expenses(user.id, tax_year)


@router.get("/expenses.csv")
def expenses_csv(tax_year: int | None = TaxYear, user: User = Depends(require_landlord),
                 service: ComplianceService = Depends(get_compliance_service)):
    return Response(service.expenses_csv(user.id, tax_year), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="expenses.csv"'})


@router.put("/expenses/jobs/{job_id}", response_model=ExpenseReport)
def set_job_category(job_id: UUID, data: JobCategoryUpdate, tax_year: int | None = TaxYear,
                     user: User = Depends(require_landlord), service: ComplianceService = Depends(get_compliance_service)):
    try:
        return service.set_job_category(user.id, job_id, data.tax_category, tax_year)
    except RecordNotFound as exc:
        raise _missing(exc) from exc


@router.get("/trader-scorecards", response_model=list[TraderScorecard])
def scorecards(user: User = Depends(require_landlord), service: ComplianceService = Depends(get_compliance_service)):
    return service.scorecards(user.id)
