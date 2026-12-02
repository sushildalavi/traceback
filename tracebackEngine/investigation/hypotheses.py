"""Hypothesis lifecycle: a small state machine plus evidence classification."""

from __future__ import annotations

from collections import deque

from tracebackEngine.schemas import EvidenceRecord, Hypothesis, HypothesisStatus, HypothesisUpdate

S = HypothesisStatus
LEGAL_TRANSITIONS: dict[HypothesisStatus, frozenset[HypothesisStatus]] = {
    S.proposed: frozenset({S.investigating, S.contradicted, S.inconclusive}),
    S.investigating: frozenset({S.supported, S.contradicted, S.inconclusive}),
    S.supported: frozenset({S.investigating, S.contradicted, S.inconclusive, S.selected}),
    S.inconclusive: frozenset({S.investigating, S.supported, S.contradicted}),
    S.contradicted: frozenset({S.investigating}),  # reopened only by new evidence
    S.selected: frozenset(),  # terminal: chosen as the diagnosis
}


class IllegalTransition(ValueError):
    pass


def canTransition(current: HypothesisStatus, target: HypothesisStatus) -> bool:
    return target in LEGAL_TRANSITIONS[current]


def transition(h: Hypothesis, target: HypothesisStatus) -> Hypothesis:
    if not canTransition(h.status, target):
        raise IllegalTransition(f"{h.status.value} -> {target.value} is not allowed")
    return h.model_copy(update={"status": target})


def transitionPath(current: HypothesisStatus, target: HypothesisStatus) -> list[HypothesisStatus] | None:
    """Shortest legal sequence of states from current to target (excluding current)."""
    if current == target:
        return []
    queue: deque[list[HypothesisStatus]] = deque([[current]])
    seen = {current}
    while queue:
        path = queue.popleft()
        for nxt in LEGAL_TRANSITIONS[path[-1]]:
            if nxt == target:
                return [*path[1:], nxt]
            if nxt not in seen:
                seen.add(nxt)
                queue.append([*path, nxt])
    return None


def classifyEvidence(h: Hypothesis, e: EvidenceRecord) -> str:
    """Deterministic relation of one record to one hypothesis. Only evidence about the
    hypothesised service is decisive; the language model cannot override it."""
    if e.service != h.service:
        return "neutral"
    finding = e.attributes.get("finding")
    if finding == "anomalous":
        return "supports"
    if finding == "normal":
        return "contradicts"
    return "neutral"


def applyRelations(h: Hypothesis, relations: dict[str, str]) -> Hypothesis:
    support = list(dict.fromkeys([*h.supportingEvidenceIds, *(i for i, r in relations.items() if r == "supports")]))
    contra = list(
        dict.fromkeys([*h.contradictingEvidenceIds, *(i for i, r in relations.items() if r == "contradicts")])
    )
    # A record cannot both support and contradict; the contradiction wins.
    support = [i for i in support if i not in contra]
    return h.model_copy(update={"supportingEvidenceIds": support, "contradictingEvidenceIds": contra})


def desiredStatus(h: Hypothesis, store: dict[str, EvidenceRecord]) -> HypothesisStatus:
    if h.status == S.selected:
        return S.selected
    s, c = len(h.supportingEvidenceIds), len(h.contradictingEvidenceIds)
    kinds = {store[i].sourceType for i in h.supportingEvidenceIds if i in store}
    if c and c >= s:
        return S.contradicted
    if s >= 2 and len(kinds) >= 2 and c == 0:
        return S.supported
    if s + c == 0:
        return S.proposed if h.status == S.proposed else S.investigating
    return S.investigating


def reassess(
    h: Hypothesis, store: dict[str, EvidenceRecord], newScore: float, reason: str
) -> tuple[Hypothesis, list[HypothesisUpdate]]:
    """Move the hypothesis toward the status its evidence warrants, one legal step at a time."""
    target = desiredStatus(h, store)
    path = transitionPath(h.status, target) or []
    updates: list[HypothesisUpdate] = []
    current = h
    previousScore = h.score
    for step in path:
        nxt = transition(current, step).model_copy(update={"score": newScore})
        updates.append(
            HypothesisUpdate(
                hypothesisId=h.hypothesisId,
                previousScore=previousScore,
                newScore=newScore,
                previousStatus=current.status,
                newStatus=step,
                reason=reason,
                evidenceIds=[*h.supportingEvidenceIds, *h.contradictingEvidenceIds][-6:],
            )
        )
        previousScore = newScore
        current = nxt
    if not path and h.score != newScore:
        updates.append(
            HypothesisUpdate(
                hypothesisId=h.hypothesisId,
                previousScore=h.score,
                newScore=newScore,
                previousStatus=h.status,
                newStatus=h.status,
                reason=reason,
                evidenceIds=[],
            )
        )
        current = h.model_copy(update={"score": newScore})
    return current, updates


def selectHypothesis(hypotheses: list[Hypothesis], hypothesisId: str) -> list[Hypothesis]:
    """Mark exactly one hypothesis selected (legal path), leaving others untouched."""
    out = []
    for h in hypotheses:
        if h.hypothesisId == hypothesisId and h.status != S.selected:
            path = transitionPath(h.status, S.selected)
            if path is None:
                raise IllegalTransition(f"{h.status.value} cannot become selected")
            for step in path:
                h = transition(h, step)
        out.append(h)
    return out
