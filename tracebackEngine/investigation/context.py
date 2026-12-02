"""Choose which evidence goes into a prompt: relevant, deduplicated, contradiction-preserving, budgeted."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

import numpy as np

from tracebackEngine.inference.errors import estimateTokens
from tracebackEngine.logIntelligence.embeddings import embeddingsAvailable
from tracebackEngine.logIntelligence.sanitize import sanitizeLogText
from tracebackEngine.schemas import EvidenceRecord, Hypothesis

Embedder = Callable[[list[str]], np.ndarray]
_DIGITS = re.compile(r"\d+(\.\d+)?")
_TOKEN = re.compile(r"[a-z][a-z0-9]{2,}")


def defaultEmbedder(modelName: str = "all-MiniLM-L6-v2") -> Embedder | None:
    """Sentence-transformers embedder, or None when the optional extra is not installed."""
    if not embeddingsAvailable():
        return None
    try:
        from sentence_transformers import SentenceTransformer

        model = SentenceTransformer(modelName)
    except Exception:
        return None
    return lambda texts: np.asarray(model.encode(texts, normalize_embeddings=True))


def renderEvidenceLine(e: EvidenceRecord) -> str:
    finding = e.attributes.get("finding", "info")
    return (
        f"[{e.evidenceId}] {e.service} | {e.sourceType.value} | {finding}: "
        f"{sanitizeLogText(e.observation, 420)} (source: {e.sourceRef.system} {e.sourceRef.locator})"
    )


def _fingerprint(e: EvidenceRecord) -> str:
    return f"{e.service}|{e.sourceType.value}|{_DIGITS.sub('#', e.observation.lower())}"


def _lexical(a: str, b: str) -> float:
    ta, tb = set(_TOKEN.findall(a.lower())), set(_TOKEN.findall(b.lower()))
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def selectContext(
    evidence: Iterable[EvidenceRecord],
    hypotheses: list[Hypothesis],
    tokenBudget: int,
    embedder: Embedder | None = None,
) -> list[EvidenceRecord]:
    records = list(evidence)
    contradicting = {i for h in hypotheses for i in h.contradictingEvidenceIds}
    supporting = {i for h in hypotheses for i in h.supportingEvidenceIds}
    services = {h.service for h in hypotheses}
    queries = [h.mechanism for h in hypotheses]

    semantic: dict[str, float] = {}
    if embedder is not None and records and queries:
        docs = embedder([e.observation for e in records])
        qs = embedder(queries)
        sims = docs @ qs.T
        semantic = {e.evidenceId: float(sims[i].max()) for i, e in enumerate(records)}

    def relevance(e: EvidenceRecord) -> float:
        rel = 3.0 if e.service in services else 0.0
        rel += 1.0 if e.evidenceId in supporting else 0.0
        rel += min(2.0, (e.anomalyScore or 0.0) / 10.0)
        rel += 2.0 * (
            semantic[e.evidenceId]
            if e.evidenceId in semantic
            else max((_lexical(e.observation, q) for q in queries), default=0.0)
        )
        return rel

    chosen: dict[str, EvidenceRecord] = {}
    used = 0
    for e in records:  # contradicting evidence is never dropped, by dedupe or budget
        if e.evidenceId in contradicting:
            chosen[e.evidenceId] = e
            used += estimateTokens(renderEvidenceLine(e))
    seen = {_fingerprint(e) for e in chosen.values()}
    for e in sorted(records, key=lambda r: (-relevance(r), r.evidenceId)):
        if e.evidenceId in chosen or _fingerprint(e) in seen:
            continue
        cost = estimateTokens(renderEvidenceLine(e))
        if used + cost > tokenBudget:
            continue
        chosen[e.evidenceId] = e
        seen.add(_fingerprint(e))
        used += cost
    return list(chosen.values())
