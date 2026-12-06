from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import get_settings
from app.core.database import close_pool
from app.routers import auth, health, items, landlord, projects, quotes

settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    close_pool()


app = FastAPI(title="DDI Backend", version="0.1.0", lifespan=lifespan)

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
