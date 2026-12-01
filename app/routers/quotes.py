from fastapi import APIRouter, Depends, File, UploadFile

from app.controllers.quote_controller import QuoteController, get_quote_controller
from app.schemas.quote import QuoteSummaryResponse

router = APIRouter(prefix="/quotes", tags=["quotes"])


@router.post("/free-summary", response_model=QuoteSummaryResponse)
async def free_summary(
    files: list[UploadFile] = File(description="1–5 quotes: PDF, JPEG/PNG/WebP/GIF photo, or .eml email"),
    controller: QuoteController = Depends(get_quote_controller),
):
    """Drop in quotes and get a free plain-English comparison. Files are not stored."""
    return await controller.free_summary(files)
