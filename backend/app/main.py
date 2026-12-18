"""FastAPI application entrypoint with lifespan database initialization and CORS."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router as api_router
from app.config import get_settings
from app.db import SessionLocal, init_db
from app.rag.runbooks import ensure_runbooks_seeded


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db()
    async with SessionLocal() as session:
        await ensure_runbooks_seeded(session)
    yield


settings = get_settings()

app = FastAPI(
    title="OpsPilot Control Plane",
    description="Event-driven AI incident triage & automation service with multi-LLM routing, PII redaction, HITL approvals, and AWI traces.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness probe."""
    return {"status": "ok", "service": "opspilot", "llm_mode": settings.llm_mode}
