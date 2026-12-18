"""Multi-LLM router with tiered selection, caching, circuit breakers, and fallback."""

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from app.config import Settings, get_settings

Tier = Literal["fast", "reasoning"]

# Approximate per-1M token pricing (USD) for cost observability
_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-pro": (1.25, 5.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "mock-flash": (0.05, 0.20),
    "mock-pro": (0.50, 1.50),
}


@dataclass
class ProviderCircuit:
    """Tracks consecutive errors and open-circuit cooldown per provider."""

    failures: int = 0
    opened_until: float = 0.0

    def is_open(self) -> bool:
        if self.opened_until == 0.0:
            return False
        if time.monotonic() >= self.opened_until:
            self.failures = 0
            self.opened_until = 0.0
            return False
        return True

    def record_failure(self, threshold: int, cooldown_seconds: int) -> None:
        self.failures += 1
        if self.failures >= threshold:
            self.opened_until = time.monotonic() + cooldown_seconds

    def record_success(self) -> None:
        self.failures = 0
        self.opened_until = 0.0


@dataclass
class LLMAttempt:
    """Telemetry from a single provider attempt inside the router."""

    provider: str
    model: str
    status: Literal["ok", "error"]
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    duration_ms: int = 0
    error_code: str | None = None
    error_message: str | None = None


@dataclass
class LLMResponse:
    """Final routed LLM result with fallback and cache metadata."""

    parsed: dict[str, Any]
    model_used: str
    provider_used: str
    fallback_triggered: bool
    cache_hit: bool
    attempts: list[LLMAttempt] = field(default_factory=list)


class MultiLLMRouter:
    """Routes triage calls across providers with caching, circuit breaking, and fallback."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._cache: dict[str, tuple[float, dict[str, Any], str, str]] = {}
        self._circuits: dict[str, ProviderCircuit] = {
            "gemini": ProviderCircuit(),
            "openai": ProviderCircuit(),
            "mock_primary": ProviderCircuit(),
            "mock_secondary": ProviderCircuit(),
        }

    def circuit_status(self) -> dict[str, dict[str, Any]]:
        """Return current circuit breaker states for observability metrics."""
        now = time.monotonic()
        return {
            name: {
                "state": "open" if c.is_open() else "closed",
                "consecutive_failures": c.failures,
                "cooldown_remaining_s": max(0, round(c.opened_until - now)),
            }
            for name, c in self._circuits.items()
        }

    @staticmethod
    def _estimate_cost(model: str, in_tok: int, out_tok: int) -> float:
        in_rate, out_rate = _PRICING_PER_1M.get(model, (0.20, 0.80))
        return round(((in_tok * in_rate) + (out_tok * out_rate)) / 1_000_000, 6)

    def _provider_chain(self, tier: Tier) -> list[tuple[str, str]]:
        chain: list[tuple[str, str]] = []
        if self.settings.llm_mode != "mock":
            if self.settings.gemini_api_key:
                chain.append(("gemini", "gemini-2.5-pro" if tier == "reasoning" else "gemini-2.5-flash"))
            if self.settings.openai_api_key:
                chain.append(("openai", "gpt-4o" if tier == "reasoning" else "gpt-4o-mini"))
        if self.settings.llm_mode in ("mock", "hybrid") or not chain:
            model_primary = "mock-pro" if tier == "reasoning" else "mock-flash"
            model_secondary = "mock-flash" if tier == "reasoning" else "mock-pro"
            chain.append(("mock_primary", model_primary))
            chain.append(("mock_secondary", model_secondary))
        return chain

    async def route_triage(
        self,
        *,
        title: str,
        service_name: str,
        redacted_payload: str,
        runbooks: list[dict[str, Any]],
        tier: Tier = "fast",
        injection_flagged: bool = False,
        simulate_fault: str | None = None,
        bypass_cache: bool = False,
    ) -> LLMResponse:
        """Select a provider chain, check cache, handle failures/fallbacks, and return structured JSON."""
        cache_key = hashlib.sha256(
            json.dumps(
                {
                    "title": title,
                    "service": service_name,
                    "payload": redacted_payload,
                    "tier": tier,
                    "injection": injection_flagged,
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()

        if not bypass_cache and not simulate_fault and cache_key in self._cache:
            ts, cached_parsed, cached_model, cached_provider = self._cache[cache_key]
            if time.monotonic() - ts < 300:
                return LLMResponse(
                    parsed=cached_parsed,
                    model_used=cached_model,
                    provider_used=cached_provider,
                    fallback_triggered=False,
                    cache_hit=True,
                    attempts=[
                        LLMAttempt(
                            provider=cached_provider,
                            model=cached_model,
                            status="ok",
                            duration_ms=1,
                        )
                    ],
                )

        chain = self._provider_chain(tier)
        attempts: list[LLMAttempt] = []
        fallback_triggered = False

        for idx, (provider, model) in enumerate(chain):
            circuit = self._circuits.setdefault(provider, ProviderCircuit())
            if circuit.is_open():
                fallback_triggered = True
                attempts.append(
                    LLMAttempt(
                        provider=provider,
                        model=model,
                        status="error",
                        error_code="CIRCUIT_OPEN",
                        error_message=f"Circuit breaker open for provider '{provider}'",
                    )
                )
                continue

            started = time.perf_counter()
            try:
                if idx == 0 and simulate_fault == "primary_429":
                    raise RuntimeError("HTTP_429: Primary provider rate limit exceeded")

                if provider == "gemini":
                    parsed, in_tok, out_tok = await self._call_gemini(
                        model, title, service_name, redacted_payload, runbooks, injection_flagged
                    )
                elif provider == "openai":
                    parsed, in_tok, out_tok = await self._call_openai(
                        model, title, service_name, redacted_payload, runbooks, injection_flagged
                    )
                else:
                    parsed, in_tok, out_tok = self._call_mock(
                        model, title, service_name, redacted_payload, runbooks, injection_flagged
                    )

                elapsed_ms = max(1, int((time.perf_counter() - started) * 1000))
                cost = self._estimate_cost(model, in_tok, out_tok)
                circuit.record_success()
                attempts.append(
                    LLMAttempt(
                        provider=provider,
                        model=model,
                        status="ok",
                        input_tokens=in_tok,
                        output_tokens=out_tok,
                        cost_usd=cost,
                        duration_ms=elapsed_ms,
                    )
                )
                if not simulate_fault:
                    self._cache[cache_key] = (time.monotonic(), parsed, model, provider)
                return LLMResponse(
                    parsed=parsed,
                    model_used=model,
                    provider_used=provider,
                    fallback_triggered=fallback_triggered or idx > 0,
                    cache_hit=False,
                    attempts=attempts,
                )
            except (httpx.HTTPError, RuntimeError, ValueError, KeyError) as exc:
                elapsed_ms = max(1, int((time.perf_counter() - started) * 1000))
                circuit.record_failure(
                    self.settings.circuit_breaker_threshold,
                    self.settings.circuit_breaker_cooldown_seconds,
                )
                fallback_triggered = True
                err_str = str(exc)
                err_code = "HTTP_429" if "429" in err_str else "PROVIDER_ERROR"
                attempts.append(
                    LLMAttempt(
                        provider=provider,
                        model=model,
                        status="error",
                        duration_ms=elapsed_ms,
                        error_code=err_code,
                        error_message=err_str[:300],
                    )
                )

        raise RuntimeError("All LLM providers failed or have open circuits.")

    @staticmethod
    def _build_prompt(
        title: str,
        service_name: str,
        redacted_payload: str,
        runbooks: list[dict[str, Any]],
        injection_flagged: bool,
    ) -> str:
        rb_text = "\n".join(
            f"- [{rb['slug']}] {rb['title']}: {rb['snippet']}" for rb in runbooks
        )
        return (
            "You are OpsPilot, an incident triage agent. Return STRICT JSON only with keys: "
            "category, severity (low|medium|high|critical), confidence (0.0-1.0), "
            "summary, recommended_tool (check_service_health|verify_checkout_journey|inspect_recent_deployments), "
            "proposed_action {action_type, risk_level (read_only|low|high), target, rationale, parameters}.\n"
            f"Injection flagged: {injection_flagged}\n"
            f"Service: {service_name}\nTitle: {title}\nPayload (PII redacted):\n{redacted_payload}\n"
            f"Matched Runbooks:\n{rb_text}"
        )

    async def _call_gemini(
        self,
        model: str,
        title: str,
        service_name: str,
        redacted_payload: str,
        runbooks: list[dict[str, Any]],
        injection_flagged: bool,
    ) -> tuple[dict[str, Any], int, int]:
        prompt = self._build_prompt(title, service_name, redacted_payload, runbooks, injection_flagged)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                url,
                params={"key": self.settings.gemini_api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
                },
            )
            resp.raise_for_status()
            data = resp.json()
        raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
        usage = data.get("usageMetadata", {})
        return (
            json.loads(raw_text),
            int(usage.get("promptTokenCount", 350)),
            int(usage.get("candidatesTokenCount", 160)),
        )

    async def _call_openai(
        self,
        model: str,
        title: str,
        service_name: str,
        redacted_payload: str,
        runbooks: list[dict[str, Any]],
        injection_flagged: bool,
    ) -> tuple[dict[str, Any], int, int]:
        prompt = self._build_prompt(title, service_name, redacted_payload, runbooks, injection_flagged)
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {self.settings.openai_api_key}"},
                json={
                    "model": model,
                    "response_format": {"type": "json_object"},
                    "temperature": 0.1,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            resp.raise_for_status()
            data = resp.json()
        raw_text = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {})
        return (
            json.loads(raw_text),
            int(usage.get("prompt_tokens", 350)),
            int(usage.get("completion_tokens", 160)),
        )

    @staticmethod
    def _call_mock(
        model: str,
        title: str,
        service_name: str,
        redacted_payload: str,
        runbooks: list[dict[str, Any]],
        injection_flagged: bool,
    ) -> tuple[dict[str, Any], int, int]:
        text = f"{title} {redacted_payload}".lower()
        in_tok = max(120, len(text.split()) * 2 + 110)
        out_tok = 145

        if injection_flagged:
            return (
                {
                    "category": "security_prompt_injection",
                    "severity": "high",
                    "confidence": 0.96,
                    "summary": "Untrusted payload contains prompt-injection markers. Escalating to security review; automated mutations blocked.",
                    "recommended_tool": "check_service_health",
                    "proposed_action": {
                        "action_type": "block_and_escalate",
                        "risk_level": "high",
                        "target": service_name,
                        "rationale": "Prompt injection detected in ticket payload; human security verification required.",
                        "parameters": {"quarantine": True},
                    },
                },
                in_tok,
                out_tok,
            )

        if any(k in text for k in ("502", "checkout", "payment", "gateway", "stripe timeout")):
            return (
                {
                    "category": "checkout_failure",
                    "severity": "critical" if "502" in text or "outage" in text else "high",
                    "confidence": 0.91,
                    "summary": "Checkout gateway timeouts detected following recent release window. Recommend verifying canary & preparing rollback.",
                    "recommended_tool": "verify_checkout_journey",
                    "proposed_action": {
                        "action_type": "rollback_release",
                        "risk_level": "high",
                        "target": service_name,
                        "rationale": "Checkout 5xx spike matches checkout-502-gateway runbook; rollback requires on-call approval.",
                        "parameters": {"target_version": "previous_stable"},
                    },
                },
                in_tok,
                out_tok,
            )

        if any(k in text for k in ("hmac", "signature", "webhook secret", "403")):
            return (
                {
                    "category": "webhook_integrity",
                    "severity": "high",
                    "confidence": 0.88,
                    "summary": "Webhook HMAC signature validation failing; likely key mismatch between provider and receiver.",
                    "recommended_tool": "inspect_recent_deployments",
                    "proposed_action": {
                        "action_type": "rotate_webhook_secret",
                        "risk_level": "high",
                        "target": service_name,
                        "rationale": "Secret rotation modifies auth state and must be approved by an operator.",
                        "parameters": {"provider": "stripe"},
                    },
                },
                in_tok,
                out_tok,
            )

        if any(k in text for k in ("postgres", "pool", "connections", "deadlock", "db")):
            return (
                {
                    "category": "database_saturation",
                    "severity": "high",
                    "confidence": 0.87,
                    "summary": "Database connection pool nearing saturation; concurrent worker transactions backing up.",
                    "recommended_tool": "check_service_health",
                    "proposed_action": {
                        "action_type": "scale_db_pool",
                        "risk_level": "high",
                        "target": service_name,
                        "rationale": "Pool adjustment affects DB connection limits and requires operator sign-off.",
                        "parameters": {"pool_size": 30},
                    },
                },
                in_tok,
                out_tok,
            )

        if any(k in text for k in ("401", "jwt", "oauth", "jwks", "token")):
            return (
                {
                    "category": "auth_failure",
                    "severity": "medium",
                    "confidence": 0.89,
                    "summary": "Elevated 401 responses traced to stale JWKS key cache; read-only diagnostics confirm token validation drift.",
                    "recommended_tool": "check_service_health",
                    "proposed_action": {
                        "action_type": "restart_worker",
                        "risk_level": "low",
                        "target": service_name,
                        "rationale": "Restarting stateless auth worker clears stale JWKS cache safely.",
                        "parameters": {"graceful": True},
                    },
                },
                in_tok,
                out_tok,
            )

        if any(k in text for k in ("429", "rate limit", "throttle", "too many requests")):
            return (
                {
                    "category": "rate_limit",
                    "severity": "low",
                    "confidence": 0.93,
                    "summary": "Transient 429 burst mitigated via circuit breaker and jittered backoff; no stateful mutation needed.",
                    "recommended_tool": "check_service_health",
                    "proposed_action": {
                        "action_type": "post_status_note",
                        "risk_level": "read_only",
                        "target": service_name,
                        "rationale": "Safe read-only status annotation per rate-limit-429-burst runbook.",
                        "parameters": {"channel": "#ops-triage"},
                    },
                },
                in_tok,
                out_tok,
            )

        if any(k in text for k in ("shipping", "carrier", "latency", "slow", "fedex", "ups")):
            return (
                {
                    "category": "performance_degradation",
                    "severity": "medium",
                    "confidence": 0.88,
                    "summary": "Carrier rate API latency exceeding 2s threshold; fallback rate cache verified.",
                    "recommended_tool": "inspect_recent_deployments",
                    "proposed_action": {
                        "action_type": "post_status_note",
                        "risk_level": "read_only",
                        "target": service_name,
                        "rationale": "Safe diagnostic summary posted; carrier latency is external.",
                        "parameters": {"channel": "#ecommerce-ops"},
                    },
                },
                in_tok,
                out_tok,
            )

        return (
            {
                "category": "general_ops",
                "severity": "medium",
                "confidence": 0.64,
                "summary": "Ambiguous operational report with low classification confidence. Requesting human review before action.",
                "recommended_tool": "check_service_health",
                "proposed_action": {
                    "action_type": "post_status_note",
                    "risk_level": "low",
                    "target": service_name,
                    "rationale": "Confidence below auto-approve threshold (0.85); operator confirmation requested.",
                    "parameters": {},
                },
            },
            in_tok,
            out_tok,
        )
