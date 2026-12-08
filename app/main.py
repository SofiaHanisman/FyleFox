from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import get_settings
from app.core.database import close_pool
from app.routers import auth, business, compliance, health, items, landlord, plans, projects, quotes
from app.services.business_service import InvalidDocument, WorkspaceConflict, WorkspaceForbidden, WorkspaceNotFound
from app.services.plan_service import PlanRequired

settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    close_pool()


app = FastAPI(title="DDI Backend", version="0.1.0", lifespan=lifespan)


@app.exception_handler(PlanRequired)
def plan_required_handler(_: Request, exc: PlanRequired) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": str(exc)})


_BUSINESS_ERRORS = {WorkspaceNotFound: 404, WorkspaceForbidden: 403, WorkspaceConflict: 409, InvalidDocument: 422}


def business_error_handler(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=_BUSINESS_ERRORS[type(exc)], content={"detail": str(exc)})


for _error in _BUSINESS_ERRORS:
    app.add_exception_handler(_error, business_error_handler)

# Allowed origins come from CORS_ORIGINS in .env.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(auth.router, prefix="/api")
app.include_router(items.router, prefix="/api")
app.include_router(quotes.router, prefix="/api")
app.include_router(projects.router, prefix="/api")
app.include_router(landlord.router, prefix="/api")
app.include_router(compliance.router, prefix="/api")
app.include_router(plans.router, prefix="/api")
app.include_router(business.router, prefix="/api")
