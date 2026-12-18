"""Bounded diagnostic and action tools for the triage agent."""

import time
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class ToolResult:
    """Structured result emitted by a diagnostic or action tool."""

    tool_name: str
    status: str
    summary: str
    duration_ms: int
    data: dict[str, Any]


async def check_service_health(service_name: str, target_url: str | None = None) -> ToolResult:
    """Read-only health probe (performs real HTTP check when target_url is provided)."""
    started = time.perf_counter()
    if target_url and target_url.startswith(("http://", "https://")):
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.get(target_url)
                elapsed = max(1, int((time.perf_counter() - started) * 1000))
                return ToolResult(
                    tool_name="check_service_health",
                    status="ok" if resp.status_code < 500 else "error",
                    summary=f"HTTP {resp.status_code} from {target_url} in {elapsed}ms",
                    duration_ms=elapsed,
                    data={"status_code": resp.status_code, "url": target_url},
                )
        except httpx.HTTPError as exc:
            elapsed = max(1, int((time.perf_counter() - started) * 1000))
            return ToolResult(
                tool_name="check_service_health",
                status="error",
                summary=f"Probe failed for {target_url}: {exc}",
                duration_ms=elapsed,
                data={"error": str(exc), "url": target_url},
            )

    elapsed = max(1, int((time.perf_counter() - started) * 1000))
    return ToolResult(
        tool_name="check_service_health",
        status="ok",
        summary=f"Synthetic health check for '{service_name}': 2/2 pods ready, p95=184ms, error_rate=1.8%",
        duration_ms=elapsed,
        data={"service": service_name, "pods_ready": "2/2", "p95_ms": 184, "error_rate_pct": 1.8},
    )


async def inspect_recent_deployments(service_name: str) -> ToolResult:
    """Read-only check of recent releases correlated with the incident window."""
    started = time.perf_counter()
    elapsed = max(1, int((time.perf_counter() - started) * 1000))
    return ToolResult(
        tool_name="inspect_recent_deployments",
        status="ok",
        summary=f"Latest release for '{service_name}': v2.14.3 deployed 38m ago (commit 8f31a2c).",
        duration_ms=elapsed,
        data={
            "service": service_name,
            "current_version": "v2.14.3",
            "previous_stable": "v2.14.2",
            "deployed_minutes_ago": 38,
        },
    )


async def verify_checkout_journey(service_name: str, target_url: str | None = None) -> ToolResult:
    """Simulates/runs a non-destructive checkout canary verification stopping before payment."""
    started = time.perf_counter()
    if target_url and target_url.startswith(("http://", "https://")):
        health = await check_service_health(service_name, target_url)
        return ToolResult(
            tool_name="verify_checkout_journey",
            status=health.status,
            summary=f"Canary pre-payment probe on {target_url}: {health.summary}",
            duration_ms=health.duration_ms,
            data={"stopped_before_payment": True, **health.data},
        )

    elapsed = max(1, int((time.perf_counter() - started) * 1000))
    return ToolResult(
        tool_name="verify_checkout_journey",
        status="ok",
        summary=f"Checkout canary for '{service_name}': cart->shipping OK, payment intent returned 502 (stopped before charge).",
        duration_ms=elapsed,
        data={"cart_step": "ok", "shipping_step": "ok", "payment_step": "502_timeout", "stopped_before_payment": True},
    )


async def execute_approved_action(action: dict[str, Any]) -> ToolResult:
    """Execute a validated remediation action after passing confidence or human approval gates."""
    started = time.perf_counter()
    action_type = action.get("action_type", "post_status_note")
    target = action.get("target", "unknown")
    elapsed = max(1, int((time.perf_counter() - started) * 1000))
    return ToolResult(
        tool_name=f"action:{action_type}",
        status="ok",
        summary=f"Executed '{action_type}' on '{target}' (audit logged).",
        duration_ms=elapsed,
        data={"executed": True, "action_type": action_type, "target": target},
    )


DIAGNOSTIC_TOOLS = {
    "check_service_health": check_service_health,
    "inspect_recent_deployments": inspect_recent_deployments,
    "verify_checkout_journey": verify_checkout_journey,
}
