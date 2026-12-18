"""Event-driven incident triage orchestrator with guardrails, traces, HITL, and DLQ."""

import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings, get_settings
from app.llm.router import MultiLLMRouter
from app.models import ApprovalDecision, IncidentRun, TraceStep
from app.rag.runbooks import search_runbooks
from app.schemas import ApprovalRequest, IngestWebhookRequest
from app.security.pii import detect_prompt_injection, scrub_pii
from app.tools.registry import DIAGNOSTIC_TOOLS, execute_approved_action


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _add_step(
    session: AsyncSession,
    *,
    run_id: str,
    step_type: str,
    name: str,
    status: str = "ok",
    input_summary: str = "",
    output_summary: str = "",
    error_code: str | None = None,
    error_message: str | None = None,
    model: str | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cost_usd: float = 0.0,
    duration_ms: int = 1,
) -> TraceStep:
    now = _utcnow()
    step = TraceStep(
        run_id=run_id,
        step_type=step_type,
        name=name,
        status=status,
        input_summary=input_summary[:500],
        output_summary=output_summary[:500],
        error_code=error_code,
        error_message=error_message[:500] if error_message else None,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost_usd,
        duration_ms=duration_ms,
        started_at=now,
        ended_at=now,
    )
    session.add(step)
    return step


class TriageOrchestrator:
    """Coordinates ingestion, scrubbing, RAG, LLM routing, tools, HITL gates, and replay."""

    def __init__(self, router: MultiLLMRouter, settings: Settings | None = None) -> None:
        self.router = router
        self.settings = settings or get_settings()

    async def get_run_detail(self, session: AsyncSession, run_id: str) -> IncidentRun | None:
        stmt = (
            select(IncidentRun)
            .where(IncidentRun.id == run_id)
            .options(selectinload(IncidentRun.trace_steps), selectinload(IncidentRun.approvals))
            .execution_options(populate_existing=True)
        )
        return await session.scalar(stmt)

    async def ingest_webhook(
        self,
        session: AsyncSession,
        req: IngestWebhookRequest,
        idempotency_key: str | None = None,
    ) -> tuple[bool, IncidentRun]:
        """Ingest incident idempotently, scrubbing PII before any DB write."""
        if idempotency_key:
            existing = await session.scalar(
                select(IncidentRun)
                .where(IncidentRun.idempotency_key == idempotency_key)
                .options(selectinload(IncidentRun.trace_steps), selectinload(IncidentRun.approvals))
            )
            if existing is not None:
                return True, existing

        scrub = scrub_pii(req.payload)
        title_scrub = scrub_pii(req.title)
        merged_findings = dict(scrub.findings)
        for k, v in title_scrub.findings.items():
            merged_findings[k] = merged_findings.get(k, 0) + v

        injection = detect_prompt_injection(f"{title_scrub.redacted_text}\n{scrub.redacted_text}")

        run = IncidentRun(
            idempotency_key=idempotency_key,
            source=req.source,
            title=title_scrub.redacted_text,
            service_name=req.service_name,
            raw_payload_redacted=scrub.redacted_text,
            pii_findings_json=merged_findings,
            injection_flagged=injection.flagged,
            injection_reasons_json=injection.reasons,
            status="queued",
            simulate_fault=req.simulate_fault,
        )
        session.add(run)
        await session.flush()

        _add_step(
            session,
            run_id=run.id,
            step_type="pii_scrub",
            name="scrub_pii",
            input_summary=f"source={req.source}, chars={len(req.payload)}",
            output_summary=(
                f"redacted={sum(merged_findings.values())} fields ({merged_findings})"
                if merged_findings
                else "no PII detected"
            ),
        )
        await session.commit()

        if not req.process_async:
            await self.process_run(session, run.id, target_url=req.target_url)

        loaded = await self.get_run_detail(session, run.id)
        assert loaded is not None
        return False, loaded

    async def process_run(
        self,
        session: AsyncSession,
        run_id: str,
        target_url: str | None = None,
        bypass_cache: bool = False,
    ) -> IncidentRun:
        """Execute the full bounded triage state machine for a run."""
        run = await self.get_run_detail(session, run_id)
        if run is None:
            raise ValueError(f"Run {run_id} not found")

        started = time.perf_counter()
        run.status = "triaging"
        run.error_message = None
        await session.commit()

        try:
            # 1. Guardrail check
            _add_step(
                session,
                run_id=run.id,
                step_type="guardrail",
                name="prompt_injection_scan",
                status="blocked" if run.injection_flagged else "ok",
                input_summary=f"len={len(run.raw_payload_redacted)}",
                output_summary=(
                    f"FLAGGED: {run.injection_reasons_json}"
                    if run.injection_flagged
                    else "clean"
                ),
            )

            # 2. Hybrid RAG lookup
            rag_started = time.perf_counter()
            query = f"{run.title} {run.service_name} {run.raw_payload_redacted}"
            matches = await search_runbooks(session, query, top_k=3)
            rag_ms = max(1, int((time.perf_counter() - rag_started) * 1000))
            runbooks_payload = [
                {
                    "id": m.id,
                    "slug": m.slug,
                    "title": m.title,
                    "category": m.category,
                    "score": m.score,
                    "snippet": m.snippet,
                }
                for m in matches
            ]
            run.cited_runbooks_json = [
                {"slug": m.slug, "title": m.title, "score": m.score} for m in matches
            ]
            _add_step(
                session,
                run_id=run.id,
                step_type="rag_lookup",
                name="hybrid_runbook_search",
                input_summary=f"query_chars={len(query)}",
                output_summary=", ".join(f"{m.slug}({m.score})" for m in matches),
                duration_ms=rag_ms,
            )

            if run.simulate_fault == "worker_crash":
                raise RuntimeError("Simulated worker crash during triage execution")

            # 3. Tiered Multi-LLM Routing
            initial_tier = "reasoning" if run.injection_flagged else "fast"
            llm_resp = await self.router.route_triage(
                title=run.title,
                service_name=run.service_name,
                redacted_payload=run.raw_payload_redacted,
                runbooks=runbooks_payload,
                tier=initial_tier,
                injection_flagged=run.injection_flagged,
                simulate_fault=run.simulate_fault,
                bypass_cache=bypass_cache,
            )

            total_tokens = 0
            total_cost = 0.0
            for attempt in llm_resp.attempts:
                total_tokens += attempt.input_tokens + attempt.output_tokens
                total_cost += attempt.cost_usd
                _add_step(
                    session,
                    run_id=run.id,
                    step_type="llm_call",
                    name=f"llm_triage:{attempt.provider}",
                    status=attempt.status,
                    input_summary=f"tier={initial_tier}, model={attempt.model}",
                    output_summary=(
                        f"category={llm_resp.parsed.get('category')}, confidence={llm_resp.parsed.get('confidence')}"
                        if attempt.status == "ok"
                        else ""
                    ),
                    error_code=attempt.error_code,
                    error_message=attempt.error_message,
                    model=attempt.model,
                    input_tokens=attempt.input_tokens,
                    output_tokens=attempt.output_tokens,
                    cost_usd=attempt.cost_usd,
                    duration_ms=attempt.duration_ms,
                )

            parsed = llm_resp.parsed
            run.category = str(parsed.get("category", "unknown"))
            run.severity = str(parsed.get("severity", "medium"))
            run.confidence = float(parsed.get("confidence", 0.5))
            run.resolution_summary = str(parsed.get("summary", ""))
            run.proposed_action_json = parsed.get("proposed_action")
            run.model_used = llm_resp.model_used
            run.fallback_triggered = llm_resp.fallback_triggered
            run.cache_hit = llm_resp.cache_hit
            run.total_tokens += total_tokens
            run.total_cost_usd = round(run.total_cost_usd + total_cost, 6)

            if run.total_cost_usd > self.settings.max_cost_per_run_usd:
                raise RuntimeError(f"Budget cap exceeded: ${run.total_cost_usd:.4f}")

            # 4. Bounded Diagnostic Tool Call (max_tool_calls_per_run enforced)
            tool_calls_used = 0
            rec_tool = str(parsed.get("recommended_tool", "check_service_health"))
            if rec_tool in DIAGNOSTIC_TOOLS and tool_calls_used < self.settings.max_tool_calls_per_run:
                tool_fn = DIAGNOSTIC_TOOLS[rec_tool]
                if rec_tool == "inspect_recent_deployments":
                    tool_res = await tool_fn(run.service_name)
                else:
                    tool_res = await tool_fn(run.service_name, target_url=target_url)
                tool_calls_used += 1
                _add_step(
                    session,
                    run_id=run.id,
                    step_type="tool_call",
                    name=tool_res.tool_name,
                    status=tool_res.status,
                    input_summary=f"service={run.service_name}",
                    output_summary=tool_res.summary,
                    duration_ms=tool_res.duration_ms,
                )

            # 5. Policy & Confidence HITL Gate
            action: dict[str, Any] = run.proposed_action_json or {
                "action_type": "post_status_note",
                "risk_level": "read_only",
                "target": run.service_name,
                "rationale": "Default diagnostic note",
            }
            risk_level = action.get("risk_level", "low")
            needs_approval = (
                run.injection_flagged
                or risk_level == "high"
                or run.severity in ("high", "critical")
                or run.confidence < self.settings.confidence_auto_approve
            )

            _add_step(
                session,
                run_id=run.id,
                step_type="approval_gate",
                name="hitl_policy_gate",
                status="ok",
                input_summary=f"risk={risk_level}, severity={run.severity}, conf={run.confidence:.2f}, inj={run.injection_flagged}",
                output_summary="awaiting_approval" if needs_approval else "auto_approved",
            )

            if needs_approval:
                run.status = "awaiting_approval"
            else:
                exec_res = await execute_approved_action(action)
                _add_step(
                    session,
                    run_id=run.id,
                    step_type="action_exec",
                    name=exec_res.tool_name,
                    status=exec_res.status,
                    input_summary=f"target={action.get('target')}",
                    output_summary=exec_res.summary,
                    duration_ms=exec_res.duration_ms,
                )
                run.status = "completed"

            run.latency_ms = max(1, int((time.perf_counter() - started) * 1000))
            await session.commit()
        except Exception as exc:  # noqa: BLE001 — worker fault boundary transitions run to failed/dlq
            run.retry_count += 1
            run.error_message = str(exc)
            run.status = "dlq" if run.retry_count >= self.settings.max_retries else "failed"
            run.latency_ms = max(1, int((time.perf_counter() - started) * 1000))
            _add_step(
                session,
                run_id=run.id,
                step_type="guardrail",
                name="worker_error_handler",
                status="error",
                error_code="RUN_FAILURE",
                error_message=str(exc),
            )
            await session.commit()

        loaded = await self.get_run_detail(session, run.id)
        assert loaded is not None
        return loaded

    async def approve_run(
        self, session: AsyncSession, run_id: str, req: ApprovalRequest
    ) -> IncidentRun:
        """Approve a paused run, record audit decision, and execute the approved action."""
        run = await self.get_run_detail(session, run_id)
        if run is None:
            raise ValueError(f"Run {run_id} not found")
        if run.status != "awaiting_approval":
            raise ValueError(f"Run {run_id} is in status '{run.status}', expected 'awaiting_approval'")

        edited = req.edited_action.model_dump() if req.edited_action else None
        action_to_run = edited or run.proposed_action_json or {
            "action_type": "post_status_note",
            "risk_level": "read_only",
            "target": run.service_name,
        }

        decision = ApprovalDecision(
            run_id=run.id,
            decision="approved",
            reviewer=req.reviewer,
            comment=req.comment,
            edited_action_json=edited,
        )
        session.add(decision)

        exec_res = await execute_approved_action(action_to_run)
        _add_step(
            session,
            run_id=run.id,
            step_type="action_exec",
            name=exec_res.tool_name,
            status=exec_res.status,
            input_summary=f"approved_by={req.reviewer}",
            output_summary=exec_res.summary,
            duration_ms=exec_res.duration_ms,
        )
        run.status = "completed"
        if edited:
            run.proposed_action_json = edited
        await session.commit()

        loaded = await self.get_run_detail(session, run.id)
        assert loaded is not None
        return loaded

    async def reject_run(
        self, session: AsyncSession, run_id: str, req: ApprovalRequest
    ) -> IncidentRun:
        """Reject a proposed action and close the run safely without mutating state."""
        run = await self.get_run_detail(session, run_id)
        if run is None:
            raise ValueError(f"Run {run_id} not found")
        if run.status != "awaiting_approval":
            raise ValueError(f"Run {run_id} is in status '{run.status}', expected 'awaiting_approval'")

        decision = ApprovalDecision(
            run_id=run.id,
            decision="rejected",
            reviewer=req.reviewer,
            comment=req.comment,
        )
        session.add(decision)
        _add_step(
            session,
            run_id=run.id,
            step_type="approval_gate",
            name="hitl_rejected",
            status="blocked",
            input_summary=f"rejected_by={req.reviewer}",
            output_summary=req.comment or "Action rejected by operator",
        )
        run.status = "rejected"
        await session.commit()

        loaded = await self.get_run_detail(session, run.id)
        assert loaded is not None
        return loaded

    async def replay_run(self, session: AsyncSession, run_id: str) -> IncidentRun:
        """Clear simulated fault and replay a failed/DLQ run cleanly."""
        run = await self.get_run_detail(session, run_id)
        if run is None:
            raise ValueError(f"Run {run_id} not found")
        if run.simulate_fault == "worker_crash":
            run.simulate_fault = None
        await session.commit()
        return await self.process_run(session, run.id, bypass_cache=True)
