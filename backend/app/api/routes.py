"""FastAPI HTTP endpoints for OpsPilot control plane."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agent.orchestrator import TriageOrchestrator
from app.db import SessionLocal, get_session
from app.demo import reset_demo_data
from app.evals.runner import get_latest_eval_report, run_eval_suite
from app.llm.router import MultiLLMRouter
from app.models import IncidentRun, RunbookDoc
from app.schemas import (
    ApprovalRequest,
    IncidentRunDetail,
    IncidentRunSummary,
    IngestWebhookRequest,
    IngestWebhookResponse,
    MetricsOverview,
    RunbookOut,
)
from app.telemetry.awi_export import to_awi_trace

router = APIRouter(prefix="/api")

_llm_router = MultiLLMRouter()
_orchestrator = TriageOrchestrator(router=_llm_router)


def get_orchestrator() -> TriageOrchestrator:
    """Return shared triage orchestrator instance."""
    return _orchestrator


async def _run_background_triage(run_id: str, target_url: str | None) -> None:
    async with SessionLocal() as bg_session:
        await _orchestrator.process_run(bg_session, run_id, target_url=target_url)


SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.post("/webhooks/ingest", response_model=IngestWebhookResponse)
async def ingest_webhook(
    req: IngestWebhookRequest,
    background_tasks: BackgroundTasks,
    session: SessionDep,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> IngestWebhookResponse:
    """Ingest a webhook/ticket idempotently, redact PII, and start triage."""
    deduplicated, run = await _orchestrator.ingest_webhook(
        session, req, idempotency_key=idempotency_key
    )
    if not deduplicated and req.process_async:
        background_tasks.add_task(_run_background_triage, run.id, req.target_url)
    return IngestWebhookResponse(
        deduplicated=deduplicated,
        run=IncidentRunDetail.model_validate(run),
    )


@router.get("/runs", response_model=list[IncidentRunSummary])
async def list_runs(
    session: SessionDep,
    status: str | None = Query(default=None),
    severity: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[IncidentRunSummary]:
    """List incident runs ordered newest first."""
    stmt = select(IncidentRun).order_by(IncidentRun.created_at.desc()).limit(limit)
    if status:
        stmt = stmt.where(IncidentRun.status == status)
    if severity:
        stmt = stmt.where(IncidentRun.severity == severity)
    runs = (await session.scalars(stmt)).all()
    return [IncidentRunSummary.model_validate(r) for r in runs]


@router.get("/runs/{run_id}", response_model=IncidentRunDetail)
async def get_run(run_id: str, session: SessionDep) -> IncidentRunDetail:
    """Get full details, trace steps, and approval audit history for a run."""
    run = await _orchestrator.get_run_detail(session, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return IncidentRunDetail.model_validate(run)


@router.post("/runs/{run_id}/approve", response_model=IncidentRunDetail)
async def approve_run(
    run_id: str,
    req: ApprovalRequest,
    session: SessionDep,
) -> IncidentRunDetail:
    """Approve and execute a paused HITL action."""
    try:
        run = await _orchestrator.approve_run(session, run_id, req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return IncidentRunDetail.model_validate(run)


@router.post("/runs/{run_id}/reject", response_model=IncidentRunDetail)
async def reject_run(
    run_id: str,
    req: ApprovalRequest,
    session: SessionDep,
) -> IncidentRunDetail:
    """Reject a proposed action safely."""
    try:
        run = await _orchestrator.reject_run(session, run_id, req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return IncidentRunDetail.model_validate(run)


@router.post("/runs/{run_id}/replay", response_model=IncidentRunDetail)
async def replay_run(run_id: str, session: SessionDep) -> IncidentRunDetail:
    """Replay a failed or DLQ run."""
    try:
        run = await _orchestrator.replay_run(session, run_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return IncidentRunDetail.model_validate(run)


@router.get("/runs/{run_id}/awi-trace")
async def export_awi_trace(run_id: str, session: SessionDep) -> dict:
    """Export canonical AWI v1 trace JSON for linting with jigar48/awi."""
    run = await _orchestrator.get_run_detail(session, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return to_awi_trace(run)


@router.get("/metrics", response_model=MetricsOverview)
async def get_metrics(session: SessionDep) -> MetricsOverview:
    """Return aggregated reliability, safety, and cost metrics."""
    runs = (
        await session.scalars(select(IncidentRun).options(selectinload(IncidentRun.approvals)))
    ).all()
    total = len(runs)
    completed = sum(1 for r in runs if r.status == "completed")
    awaiting = sum(1 for r in runs if r.status == "awaiting_approval")
    dlq = sum(1 for r in runs if r.status == "dlq")
    fallbacks = sum(1 for r in runs if r.fallback_triggered)
    injections = sum(1 for r in runs if r.injection_flagged)
    pii_total = sum(sum(r.pii_findings_json.values()) for r in runs if r.pii_findings_json)
    total_cost = round(sum(r.total_cost_usd for r in runs), 6)
    avg_lat = round(sum(r.latency_ms for r in runs) / total, 1) if total else 0.0
    auto_resolved = sum(
        1 for r in runs if r.status == "completed" and not r.approvals
    )

    return MetricsOverview(
        total_runs=total,
        completed_runs=completed,
        awaiting_approval_runs=awaiting,
        dlq_runs=dlq,
        auto_resolved_rate=round(auto_resolved / total, 4) if total else 0.0,
        fallback_count=fallbacks,
        injection_blocked_count=injections,
        pii_masked_total=pii_total,
        total_cost_usd=total_cost,
        avg_latency_ms=avg_lat,
        circuit_breakers=_llm_router.circuit_status(),
    )


@router.get("/runbooks", response_model=list[RunbookOut])
async def list_runbooks(session: SessionDep) -> list[RunbookOut]:
    """List seeded operational runbooks."""
    docs = (await session.scalars(select(RunbookDoc).order_by(RunbookDoc.title))).all()
    return [RunbookOut.model_validate(d) for d in docs]


@router.post("/evals/run")
async def trigger_evals(session: SessionDep) -> dict:
    """Run the 15-case golden evaluation suite and return scorecard."""
    return await run_eval_suite(session, _orchestrator)


@router.get("/evals/latest")
async def latest_evals() -> dict:
    """Fetch the latest evaluation report if available."""
    report = get_latest_eval_report()
    if report is None:
        return {"status": "not_run", "message": "POST /api/evals/run to execute the golden suite."}
    return report


@router.post("/demo/reset")
async def reset_demo(session: SessionDep) -> dict:
    """Reset database to the 4 clean showcase incidents and refreshed eval scorecard."""
    seeded = await reset_demo_data(session, _orchestrator)
    return {"status": "ok", "seeded_runs": seeded}
