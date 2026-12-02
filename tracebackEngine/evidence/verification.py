from __future__ import annotations

from collections.abc import Collection, Mapping

from tracebackEngine.contracts import LlmProvider
from tracebackEngine.evidence.deterministic import verifyDeterministic
from tracebackEngine.evidence.semantic import EntailmentModel, semanticVerdict
from tracebackEngine.schemas import Claim, EvidenceRecord, VerificationVerdict

UNCERTAIN_NOTE = "uncertain: cited evidence does not establish this claim"


async def verifyClaim(
    claim: Claim,
    store: Mapping[str, EvidenceRecord],
    incidentId: str,
    knownServices: Collection[str],
    llm: LlmProvider | None = None,
    entailment: EntailmentModel | None = None,
) -> Claim:
    det = verifyDeterministic(claim, store, incidentId, knownServices)
    if det.verdict in (VerificationVerdict.invalidCitation, VerificationVerdict.insufficient):
        assert det.verdict is not None
        return claim.model_copy(update={"verdict": det.verdict, "verificationNotes": det.notes})
    verdict, notes = await semanticVerdict(claim, det.records, llm, entailment)
    return claim.model_copy(update={"verdict": verdict, "verificationNotes": notes})


async def verifyClaims(
    claims: list[Claim],
    store: Mapping[str, EvidenceRecord],
    incidentId: str,
    knownServices: Collection[str],
    llm: LlmProvider | None = None,
    entailment: EntailmentModel | None = None,
) -> list[Claim]:
    return [await verifyClaim(c, store, incidentId, knownServices, llm, entailment) for c in claims]


def filterClaims(claims: list[Claim]) -> tuple[list[Claim], list[Claim]]:
    """Keep supported claims; keep unestablished *inferred* claims explicitly marked uncertain;
    remove fabricated citations, contradicted claims and unestablished observed claims."""
    kept: list[Claim] = []
    removed: list[Claim] = []
    for c in claims:
        if c.verdict == VerificationVerdict.supported:
            kept.append(c)
        elif c.verdict in (VerificationVerdict.neutral, VerificationVerdict.insufficient) and c.kind == "inferred":
            kept.append(c.model_copy(update={"verificationNotes": [*c.verificationNotes, UNCERTAIN_NOTE]}))
        else:
            removed.append(c)
    return kept, removed
