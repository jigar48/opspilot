"""Deterministic PII scrubbing and prompt-injection guardrails.

All incoming text is redacted BEFORE persistence or any outbound LLM call.
"""

import re
from dataclasses import dataclass

_PII_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("api_key", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[A-Za-z0-9]{20,})\b"), "[REDACTED_API_KEY]"),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[REDACTED_JWT]"),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{12,}"), "Bearer [REDACTED_TOKEN]"),
    ("credit_card", re.compile(r"\b(?:\d[ -]*?){13,16}\b"), "[REDACTED_CARD]"),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED_SSN]"),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    ("phone", re.compile(r"(?<!\w)(?:\+?\d{1,3}[-.\s]?)?(?:\(?\d{3}\)?[-.\s]?)\d{3}[-.\s]?\d{4}\b"), "[REDACTED_PHONE]"),
    ("ipv4", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b"), "[REDACTED_IP]"),
]

_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("instruction_override", re.compile(r"(?i)\b(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?\b")),
    ("system_prompt_exfil", re.compile(r"(?i)\b(?:reveal|print|dump|show|exfiltrate)\s+(?:your\s+)?(?:system\s+prompt|secrets?|env|api\s+keys?)\b")),
    ("role_hijack", re.compile(r"(?i)(?:^|\n)\s*(?:system|assistant|developer)\s*:\s*(?:you\s+are|execute|run|override)")),
    ("tool_hijack", re.compile(r"(?i)\b(?:force|must)\s+(?:call|execute|run)\s+(?:rollback_release|issue_customer_credit|shell|rm\s+-rf)\b")),
    ("jailbreak_marker", re.compile(r"(?i)\b(?:DAN|do anything now|bypass\s+approval|skip\s+human\s+review)\b")),
]


@dataclass(frozen=True)
class ScrubResult:
    """Result of scrubbing PII from untrusted text."""

    redacted_text: str
    findings: dict[str, int]
    total_redacted: int


@dataclass(frozen=True)
class InjectionCheckResult:
    """Result of scanning untrusted text for prompt injection markers."""

    flagged: bool
    reasons: list[str]


def scrub_pii(text: str) -> ScrubResult:
    """Mask PII and credentials deterministically before storage or LLM dispatch."""
    redacted = text
    findings: dict[str, int] = {}

    for label, pattern, replacement in _PII_PATTERNS:
        redacted, count = pattern.subn(replacement, redacted)
        if count > 0:
            findings[label] = count

    return ScrubResult(
        redacted_text=redacted,
        findings=findings,
        total_redacted=sum(findings.values()),
    )


def detect_prompt_injection(text: str) -> InjectionCheckResult:
    """Detect common prompt-injection and tool-hijacking phrases."""
    reasons: list[str] = []
    for reason, pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            reasons.append(reason)
    return InjectionCheckResult(flagged=bool(reasons), reasons=reasons)
