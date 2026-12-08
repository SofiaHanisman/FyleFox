from fastapi import APIRouter, Depends, File, UploadFile

from app.controllers.quote_controller import QuoteController, get_quote_controller
from app.schemas.quote import QuoteRecheckRequest, QuoteSummaryResponse

router = APIRouter(prefix="/quotes", tags=["quotes"])


@router.post("/free-summary", response_model=QuoteSummaryResponse)
async def free_summary(
    files: list[UploadFile] = File(description="1–5 quotes: PDF, JPEG/PNG/WebP/GIF photo, or .eml email"),
    controller: QuoteController = Depends(get_quote_controller),
):
    """Drop in quotes and get a free plain-English comparison. Files are not stored."""
    return await controller.free_summary(files)


@router.post("/free-summary/recheck", response_model=QuoteSummaryResponse)
async def recheck_free_summary(
    request: QuoteRecheckRequest,
    controller: QuoteController = Depends(get_quote_controller),
):
    """Re-check a summary after the user corrected details the AI couldn't read clearly.

    Takes the corrected summary (no files) and rewrites its price check, questions, findings and notes.
    """
    return await controller.recheck(request)
