"""Pydantic v2 request and response schemas."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class IngestWebhookRequest(BaseModel):
    """Incoming operational alert, support ticket, or canary failure."""

    source: Literal["webhook", "zendesk", "github", "canary", "manual"] = "webhook"
    title: str = Field(..., min_length=3, max_length=256)
    service_name: str = Field(default="checkout-api", min_length=2, max_length=128)
    payload: str = Field(..., min_length=5, max_length=20000)
    target_url: str | None = Field(default=None, max_length=512)
    simulate_fault: Literal["primary_429", "worker_crash"] | None = None
    process_async: bool = False


class ProposedAction(BaseModel):
    """Structured action recommended by the triage agent."""

    action_type: Literal[
        "post_status_note",
        "restart_worker",
        "rollback_release",
        "rotate_webhook_secret",
        "scale_db_pool",
        "issue_customer_credit",
        "block_and_escalate",
    ]
    risk_level: Literal["read_only", "low", "high"]
    target: str
    rationale: str
    parameters: dict[str, Any] = Field(default_factory=dict)


class TraceStepOut(BaseModel):
    """Serialized trace operation step."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    parent_step_id: str | None
    step_type: str
    name: str
    status: str
    input_summary: str
    output_summary: str
    error_code: str | None
    error_message: str | None
    model: str | None
    input_tokens: int
    output_tokens: int
    cost_usd: float
    duration_ms: int
    started_at: datetime
    ended_at: datetime


class ApprovalDecisionOut(BaseModel):
    """Serialized human approval decision."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    decision: str
    reviewer: str
    comment: str
    edited_action_json: dict[str, Any] | None
    created_at: datetime


class IncidentRunSummary(BaseModel):
    """Compact run representation for list views."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    idempotency_key: str | None
    source: str
    title: str
    service_name: str
    status: str
    severity: str
    category: str
    confidence: float
    pii_findings_json: dict[str, Any]
    injection_flagged: bool
    model_used: str | None
    fallback_triggered: bool
    cache_hit: bool
    total_tokens: int
    total_cost_usd: float
    latency_ms: int
    retry_count: int
    created_at: datetime
    updated_at: datetime


class IncidentRunDetail(IncidentRunSummary):
    """Full run details including redacted payload, actions, traces, and approvals."""

    raw_payload_redacted: str
    injection_reasons_json: list[str]
    proposed_action_json: dict[str, Any] | None
    cited_runbooks_json: list[dict[str, Any]]
    resolution_summary: str | None
    error_message: str | None
    trace_steps: list[TraceStepOut] = Field(default_factory=list)
    approvals: list[ApprovalDecisionOut] = Field(default_factory=list)


class IngestWebhookResponse(BaseModel):
    """Response returned from webhook ingestion (supports idempotency deduplication)."""

    deduplicated: bool
    run: IncidentRunDetail


class ApprovalRequest(BaseModel):
    """Human-in-the-loop approval or rejection payload."""

    reviewer: str = Field(default="oncall-engineer", min_length=2, max_length=64)
    comment: str = Field(default="", max_length=1000)
    edited_action: ProposedAction | None = None


class RunbookOut(BaseModel):
    """Serialized runbook document."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    slug: str
    title: str
    category: str
    content: str
    keywords_json: list[str]


class MetricsOverview(BaseModel):
    """Aggregated control plane KPIs."""

    total_runs: int
    completed_runs: int
    awaiting_approval_runs: int
    dlq_runs: int
    auto_resolved_rate: float
    fallback_count: int
    injection_blocked_count: int
    pii_masked_total: int
    total_cost_usd: float
    avg_latency_ms: float
    circuit_breakers: dict[str, Any]
