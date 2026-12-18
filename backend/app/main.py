"""FastAPI application entrypoint with lifespan initialization, demo seeding, and SPA serving."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import get_orchestrator
from app.api.routes import router as api_router
from app.config import get_settings
from app.db import SessionLocal, init_db
from app.demo import seed_demo_if_empty
from app.rag.runbooks import ensure_runbooks_seeded


def _resolve_static_dir() -> Path | None:
    """Locate built frontend bundle for single-service production/demo deployments."""
    candidates = [
        Path("/app/static"),
        Path(__file__).resolve().parents[2] / "frontend" / "dist",
    ]
    for path in candidates:
        if (path / "index.html").is_file():
            return path
    return None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await init_db()
    async with SessionLocal() as session:
        await ensure_runbooks_seeded(session)
        if get_settings().seed_demo:
            await seed_demo_if_empty(session, get_orchestrator())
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


_STATIC_DIR = _resolve_static_dir()
if _STATIC_DIR is not None:
    _assets_dir = _STATIC_DIR / "assets"
    if _assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_assets_dir)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str) -> FileResponse:
        """Serve Vite-built React SPA for all non-API routes."""
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found")
        candidate = (_STATIC_DIR / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(_STATIC_DIR.resolve()):
            return FileResponse(candidate)
        return FileResponse(_STATIC_DIR / "index.html")
