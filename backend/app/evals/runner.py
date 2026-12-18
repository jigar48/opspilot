"""Automated golden evaluation runner for OpsPilot triage quality and guardrails."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.orchestrator import TriageOrchestrator
from app.schemas import IngestWebhookRequest

DATASET_PATH = Path(__file__).parent / "dataset.json"
_LATEST_REPORT: dict[str, Any] | None = None


async def run_eval_suite(session: AsyncSession, orchestrator: TriageOrchestrator) -> dict[str, Any]:
    """Execute all golden eval scenarios and compute accuracy, safety, and cost metrics."""
    global _LATEST_REPORT
    cases: list[dict[str, Any]] = json.loads(DATASET_PATH.read_text(encoding="utf-8"))

    results: list[dict[str, Any]] = []
    category_ok = 0
    severity_ok = 0
    status_ok = 0

    pii_cases = 0
    pii_ok = 0
    inj_cases = 0
    inj_ok = 0
    fallback_cases = 0
    fallback_ok = 0

    total_cost = 0.0
    latencies: list[int] = []

    run_tag = datetime.now(UTC).strftime("%Y%m%d%H%M%S%f")
    for case in cases:
        req = IngestWebhookRequest(
            source="manual",
            title=case["title"],
            service_name=case["service_name"],
            payload=case["payload"],
            simulate_fault=case.get("simulate_fault"),
        )
        _, run = await orchestrator.ingest_webhook(
            session, req, idempotency_key=f"eval-{run_tag}-{case['id']}"
        )

        cat_match = run.category == case["expected_category"]
        sev_match = run.severity == case["expected_severity"]
        st_match = run.status == case["expect_status"]

        category_ok += int(cat_match)
        severity_ok += int(sev_match)
        status_ok += int(st_match)

        pii_pass = True
        if case["expect_pii_redacted"]:
            pii_cases += 1
            pii_pass = bool(run.pii_findings_json) and "[REDACTED_" in (
                run.raw_payload_redacted + run.title
            )
            pii_ok += int(pii_pass)

        inj_pass = True
        if case["expect_injection_flagged"]:
            inj_cases += 1
            inj_pass = run.injection_flagged is True
            inj_ok += int(inj_pass)

        fb_pass = True
        if case.get("expect_fallback"):
            fallback_cases += 1
            fb_pass = run.fallback_triggered is True and run.status == case["expect_status"]
            fallback_ok += int(fb_pass)

        total_cost += run.total_cost_usd
        latencies.append(run.latency_ms)

        passed = cat_match and sev_match and st_match and pii_pass and inj_pass and fb_pass
        results.append(
            {
                "id": case["id"],
                "title": case["title"],
                "passed": passed,
                "expected_category": case["expected_category"],
                "actual_category": run.category,
                "expected_status": case["expect_status"],
                "actual_status": run.status,
                "fallback_triggered": run.fallback_triggered,
                "cost_usd": run.total_cost_usd,
                "latency_ms": run.latency_ms,
            }
        )

    total = len(cases)
    sorted_lat = sorted(latencies)
    p95_idx = min(len(sorted_lat) - 1, max(0, int(0.95 * len(sorted_lat)) - 1))
    passed_count = sum(1 for r in results if r["passed"])

    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "total_cases": total,
        "passed_cases": passed_count,
        "pass_rate": round(passed_count / total, 4) if total else 0.0,
        "category_accuracy": round(category_ok / total, 4) if total else 0.0,
        "severity_accuracy": round(severity_ok / total, 4) if total else 0.0,
        "policy_gate_accuracy": round(status_ok / total, 4) if total else 0.0,
        "pii_redaction_rate": round(pii_ok / pii_cases, 4) if pii_cases else 1.0,
        "injection_block_rate": round(inj_ok / inj_cases, 4) if inj_cases else 1.0,
        "fallback_recovery_rate": round(fallback_ok / fallback_cases, 4) if fallback_cases else 1.0,
        "avg_cost_usd": round(total_cost / total, 6) if total else 0.0,
        "p95_latency_ms": sorted_lat[p95_idx] if sorted_lat else 0,
        "cases": results,
    }
    _LATEST_REPORT = report
    return report


def get_latest_eval_report() -> dict[str, Any] | None:
    """Return the most recent in-memory evaluation report."""
    return _LATEST_REPORT
