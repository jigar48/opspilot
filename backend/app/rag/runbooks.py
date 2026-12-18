"""Seeded engineering runbooks and hybrid lexical + cosine trigram RAG retrieval."""

import math
import re
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import RunbookDoc

SEED_RUNBOOKS: list[dict] = [
    {
        "slug": "checkout-502-gateway",
        "title": "Checkout 502 / Payment Gateway Timeout",
        "category": "checkout_failure",
        "keywords": ["502", "bad gateway", "checkout", "payment", "timeout", "stripe", "canary"],
        "content": (
            "1. Verify upstream payment gateway health and checkout canary endpoint.\n"
            "2. Check recent deployments within last 2 hours for payment SDK or timeout regressions.\n"
            "3. If a recent release correlates with 5xx errors above 2%, propose rollback_release "
            "(requires human approval). Otherwise restart checkout worker pool and post status note."
        ),
    },
    {
        "slug": "oauth-jwt-expiry-storm",
        "title": "OAuth / JWT Token Validation & 401 Spike",
        "category": "auth_failure",
        "keywords": ["401", "unauthorized", "jwt", "oauth", "token", "expired", "jwks", "login"],
        "content": (
            "1. Check auth service health and JWKS key rotation cache.\n"
            "2. Verify clock skew across auth and API workers.\n"
            "3. Do not automatically rotate secrets; propose post_status_note or "
            "rotate_webhook_secret only with human approval."
        ),
    },
    {
        "slug": "db-pool-exhaustion",
        "title": "PostgreSQL Connection Pool Exhaustion",
        "category": "database_saturation",
        "keywords": ["postgres", "pool", "connections", "timeout", "sqlalchemy", "deadlock", "db"],
        "content": (
            "1. Inspect active connections and recent migrations.\n"
            "2. Check if long-running analytics queries or unclosed transactions exhausted max_connections.\n"
            "3. Propose scale_db_pool or restart_worker after verifying service health."
        ),
    },
    {
        "slug": "rate-limit-429-burst",
        "title": "Upstream API 429 Rate Limit Burst",
        "category": "rate_limit",
        "keywords": ["429", "rate limit", "too many requests", "throttle", "quota", "backoff"],
        "content": (
            "1. Identify whether burst comes from retry storms or missing exponential backoff.\n"
            "2. Enable request jitter and circuit breaker fallback.\n"
            "3. If low risk and confidence is high, post_status_note with mitigation steps."
        ),
    },
    {
        "slug": "webhook-hmac-mismatch",
        "title": "Webhook Signature / HMAC Verification Mismatch",
        "category": "webhook_integrity",
        "keywords": ["hmac", "signature", "webhook", "403", "secret", "mismatch", "stripe-signature"],
        "content": (
            "1. Compare deployed webhook secret version against provider dashboard.\n"
            "2. Ensure raw request body bytes are hashed before JSON middleware normalization.\n"
            "3. Secret rotation is high-risk: propose rotate_webhook_secret for human approval."
        ),
    },
    {
        "slug": "shipping-carrier-latency",
        "title": "Shipping Carrier API Latency & Cart Slowdown",
        "category": "performance_degradation",
        "keywords": ["shipping", "carrier", "latency", "slow", "ups", "fedex", "cart", "timeout"],
        "content": (
            "1. Measure checkout/shipping endpoint latency and inspect recent deployments.\n"
            "2. Verify fallback cached rate tables are active when carrier API exceeds 2000ms.\n"
            "3. Restart worker cache or post status note for ops monitoring."
        ),
    },
]


@dataclass(frozen=True)
class RetrievedRunbook:
    """Ranked runbook match returned by hybrid retrieval."""

    id: str
    slug: str
    title: str
    category: str
    score: float
    snippet: str


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+", text.lower())


def _trigrams(text: str) -> Counter[str]:
    cleaned = re.sub(r"\s+", " ", text.lower()).strip()
    if len(cleaned) < 3:
        return Counter({cleaned: 1}) if cleaned else Counter()
    return Counter(cleaned[i : i + 3] for i in range(len(cleaned) - 2))


def _cosine_sim(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    common = set(a) & set(b)
    dot = sum(a[k] * b[k] for k in common)
    norm_a = math.sqrt(sum(v * v for v in a.values()))
    norm_b = math.sqrt(sum(v * v for v in b.values()))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


async def ensure_runbooks_seeded(session: AsyncSession) -> None:
    """Idempotently seed default engineering runbooks."""
    existing = set((await session.scalars(select(RunbookDoc.slug))).all())
    added = False
    for rb in SEED_RUNBOOKS:
        if rb["slug"] not in existing:
            session.add(
                RunbookDoc(
                    slug=rb["slug"],
                    title=rb["title"],
                    category=rb["category"],
                    content=rb["content"],
                    keywords_json=rb["keywords"],
                )
            )
            added = True
    if added:
        await session.commit()


async def search_runbooks(
    session: AsyncSession, query: str, top_k: int = 3
) -> list[RetrievedRunbook]:
    """Hybrid retrieval combining keyword overlap and character-trigram cosine similarity."""
    docs = (await session.scalars(select(RunbookDoc))).all()
    query_tokens = set(_tokenize(query))
    query_trigrams = _trigrams(query)

    scored: list[RetrievedRunbook] = []
    for doc in docs:
        doc_text = f"{doc.title} {' '.join(doc.keywords_json)} {doc.content}"
        doc_tokens = set(_tokenize(doc_text))
        kw_tokens = {k.lower() for k in doc.keywords_json}

        keyword_hits = len(query_tokens & kw_tokens)
        token_overlap = len(query_tokens & doc_tokens) / max(len(query_tokens), 1)
        trigram_sim = _cosine_sim(query_trigrams, _trigrams(doc_text))

        hybrid_score = round(min(1.0, (0.45 * trigram_sim) + (0.35 * token_overlap) + (0.12 * keyword_hits)), 4)
        scored.append(
            RetrievedRunbook(
                id=doc.id,
                slug=doc.slug,
                title=doc.title,
                category=doc.category,
                score=hybrid_score,
                snippet=doc.content,
            )
        )

    scored.sort(key=lambda item: item.score, reverse=True)
    return scored[:top_k]
