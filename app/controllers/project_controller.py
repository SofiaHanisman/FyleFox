from collections.abc import Callable
from typing import TypeVar
from uuid import UUID

from fastapi import Depends, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.schemas.project import ChangeCreate, InvoicePriceCheckRequest, PaymentCreate, Project, ProjectCreate
from app.services.project_service import ProjectNotFound, ProjectService, get_project_service
from app.services.quote_summary_service import (
    MAX_TOTAL_BYTES, QuoteAnalysisRateLimited, QuoteAnalysisRefused, QuoteAnalysisUnavailable,
    QuoteFileError, UploadedQuote,
)

Result = TypeVar("Result")


class ProjectController:
    def __init__(self, service: ProjectService) -> None:
        self.service = service

    def _call(self, action: Callable[[], Result]) -> Result:
        try:
            return action()
        except ProjectNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (QuoteFileError, QuoteAnalysisRefused) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except QuoteAnalysisRateLimited as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except QuoteAnalysisUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    def current(self, owner_id: UUID) -> Project | None:
        return self._call(lambda: self.service.current(owner_id))

    def get(self, owner_id: UUID, project_id: UUID) -> Project:
        return self._call(lambda: self.service.get(owner_id, project_id))

    def create(self, owner_id: UUID, data: ProjectCreate) -> Project:
        return self._call(lambda: self.service.create(owner_id, data))

    def add_change(self, owner_id: UUID, project_id: UUID, data: ChangeCreate) -> Project:
        return self._call(lambda: self.service.add_change(owner_id, project_id, data))

    def add_payment(self, owner_id: UUID, project_id: UUID, data: PaymentCreate) -> Project:
        return self._call(lambda: self.service.add_payment(owner_id, project_id, data))

    def start(self, owner_id: UUID, project_id: UUID) -> Project:
        return self._call(lambda: self.service.start(owner_id, project_id))

    def check_invoice_price(self, owner_id: UUID, project_id: UUID, invoice_id: UUID,
                            data: InvoicePriceCheckRequest) -> Project:
        return self._call(lambda: self.service.check_invoice_price(owner_id, project_id, invoice_id, data))

    async def invoice(self, owner_id: UUID, project_id: UUID, file: UploadFile) -> Project:
        try:
            data = await file.read(MAX_TOTAL_BYTES + 1)
        finally:
            await file.close()
        upload = UploadedQuote(file.filename or "invoice", file.content_type, data)
        return await run_in_threadpool(self._call, lambda: self.service.review_invoice(owner_id, project_id, upload))


def get_project_controller(service: ProjectService = Depends(get_project_service)) -> ProjectController:
    return ProjectController(service)