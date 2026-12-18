"""SQLAlchemy ORM models for incident runs, trace steps, approvals, and runbooks."""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


class IncidentRun(Base):
    """Represents a single ingested incident/ticket workflow execution."""

    __tablename__ = "incident_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: _new_id("run"))
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True, index=True)
    source: Mapped[str] = mapped_column(String(32), default="webhook")
    title: Mapped[str] = mapped_column(String(256))
    service_name: Mapped[str] = mapped_column(String(128), default="checkout-api")
    raw_payload_redacted: Mapped[str] = mapped_column(Text)
    pii_findings_json: Mapped[dict] = mapped_column(JSON, default=dict)
    injection_flagged: Mapped[bool] = mapped_column(Boolean, default=False)
    injection_reasons_json: Mapped[list] = mapped_column(JSON, default=list)

    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    severity: Mapped[str] = mapped_column(String(16), default="medium")
    category: Mapped[str] = mapped_column(String(64), default="unknown")
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    proposed_action_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    cited_runbooks_json: Mapped[list] = mapped_column(JSON, default=list)
    resolution_summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    model_used: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fallback_triggered: Mapped[bool] = mapped_column(Boolean, default=False)
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    simulate_fault: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    trace_steps: Mapped[list["TraceStep"]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        order_by="TraceStep.started_at",
    )
    approvals: Mapped[list["ApprovalDecision"]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        order_by="ApprovalDecision.created_at",
    )


class TraceStep(Base):
    """Granular execution span recorded during an incident run (AWI/OTel compatible)."""

    __tablename__ = "trace_steps"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: _new_id("op"))
    run_id: Mapped[str] = mapped_column(ForeignKey("incident_runs.id", ondelete="CASCADE"), index=True)
    parent_step_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    step_type: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default="ok")
    input_summary: Mapped[str] = mapped_column(Text, default="")
    output_summary: Mapped[str] = mapped_column(Text, default="")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    run: Mapped["IncidentRun"] = relationship(back_populates="trace_steps")


class ApprovalDecision(Base):
    """Human-in-the-loop audit record for sensitive or low-confidence actions."""

    __tablename__ = "approval_decisions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: _new_id("apr"))
    run_id: Mapped[str] = mapped_column(ForeignKey("incident_runs.id", ondelete="CASCADE"), index=True)
    decision: Mapped[str] = mapped_column(String(16))
    reviewer: Mapped[str] = mapped_column(String(64), default="oncall-engineer")
    comment: Mapped[str] = mapped_column(Text, default="")
    edited_action_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    run: Mapped["IncidentRun"] = relationship(back_populates="approvals")


class RunbookDoc(Base):
    """Knowledge base runbook indexed for hybrid RAG retrieval."""

    __tablename__ = "runbook_docs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: _new_id("rb"))
    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(64))
    content: Mapped[str] = mapped_column(Text)
    keywords_json: Mapped[list] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
