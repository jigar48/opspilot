"""Canonical Agent Workflow Inspector (AWI) v1 JSON trace exporter."""

from datetime import UTC, datetime
from typing import Any

from app.models import IncidentRun


def _iso_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def to_awi_trace(run: IncidentRun) -> dict[str, Any]:
    """Convert an IncidentRun and its TraceSteps into canonical AWI v1 trace JSON."""
    operations: list[dict[str, Any]] = []
    for step in run.trace_steps:
        op_type = "llm" if step.step_type == "llm_call" else "tool"
        op_status = "error" if step.status in ("error", "blocked") else "ok"

        op: dict[str, Any] = {
            "id": step.id,
            "type": op_type,
            "name": step.name,
            "arguments": {"summary": step.input_summary},
            "status": op_status,
            "startTime": _iso_utc(step.started_at),
            "endTime": _iso_utc(step.ended_at),
            "usage": {
                "inputTokens": step.input_tokens,
                "outputTokens": step.output_tokens,
            },
            "cost": {
                "currency": "USD",
                "amount": round(step.cost_usd, 6),
            },
        }
        if step.parent_step_id:
            op["parentId"] = step.parent_step_id
        if op_status == "error":
            op["error"] = {
                "code": step.error_code or "STEP_ERROR",
                "message": step.error_message or step.output_summary or "Operation failed",
            }
        operations.append(op)

    return {
        "version": 1,
        "traceId": run.id,
        "operations": operations,
    }
