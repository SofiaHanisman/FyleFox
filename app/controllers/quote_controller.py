from fastapi import Depends, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool

from app.schemas.quote import QuoteRecheckRequest, QuoteSummaryResponse
from app.services.quote_summary_service import (
    QuoteAnalysisRateLimited,
    QuoteAnalysisRefused,
    QuoteAnalysisUnavailable,
    QuoteFileError,
    QuoteSummaryService,
    UploadedQuote,
    get_quote_summary_service,
)


class QuoteController:
    """Translates between HTTP and the quote summary service (errors -> status codes)."""

    def __init__(self, service: QuoteSummaryService) -> None:
        self.service = service

    async def free_summary(self, files: list[UploadFile]) -> QuoteSummaryResponse:
        uploads = [
            UploadedQuote(file_name=f.filename or "quote", content_type=f.content_type, data=await f.read())
            for f in files
        ]
        # The AI call blocks, so keep it off the event loop.
        return await self._run(self.service.summarise, uploads)

    async def recheck(self, request: QuoteRecheckRequest) -> QuoteSummaryResponse:
        return await self._run(self.service.recheck, request)

    async def _run(self, method, argument) -> QuoteSummaryResponse:
        try:
            return await run_in_threadpool(method, argument)
        except QuoteFileError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))
        except QuoteAnalysisRefused as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))
        except QuoteAnalysisRateLimited as exc:
            raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc))
        except QuoteAnalysisUnavailable as exc:
            print(exc)
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


def get_quote_controller(
    service: QuoteSummaryService = Depends(get_quote_summary_service),
) -> QuoteController:
    return QuoteController(service)
