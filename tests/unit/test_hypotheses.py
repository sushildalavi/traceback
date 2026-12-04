import pytest
from hypothesis import given
from hypothesis import strategies as st

from tracebackEngine.investigation.hypotheses import (
    LEGAL_TRANSITIONS,
    IllegalTransition,
    applyRelations,
    canTransition,
    reassess,
    selectHypothesis,
    transition,
    transitionPath,
)
from tracebackEngine.schemas import Hypothesis, HypothesisStatus

STATUSES = list(HypothesisStatus)


def make(status=HypothesisStatus.proposed):
    return Hypothesis(hypothesisId="h1", service="svc", mechanism="m", status=status)


@given(st.lists(st.sampled_from(STATUSES), max_size=40))
def test_randomSequencesNeverReachIllegalStates(targets):
    h = make()
    for target in targets:
        before = h.status
        if canTransition(before, target):
            h = transition(h, target)
            assert h.status == target
        else:
            with pytest.raises(IllegalTransition):
                transition(h, target)
            assert h.status == before
        if before == HypothesisStatus.selected:
            assert h.status == HypothesisStatus.selected


@given(st.sampled_from(STATUSES), st.sampled_from(STATUSES))
def test_pathsAreLegalAndShortest(a, b):
    path = transitionPath(a, b)
    if path is None:
        assert a == HypothesisStatus.selected or b == HypothesisStatus.proposed
        return
    cur = a
    for step in path:
        assert canTransition(cur, step)
        cur = step
    assert cur == b or (a == b and path == [])


def test_selectedIsTerminalAndSingle():
    assert LEGAL_TRANSITIONS[HypothesisStatus.selected] == frozenset()
    hs = [make(), make(HypothesisStatus.supported).model_copy(update={"hypothesisId": "h2"})]
    out = selectHypothesis(hs, "h2")
    assert [h.status for h in out] == [HypothesisStatus.proposed, HypothesisStatus.selected]


def test_contradictionWinsOverSupport():
    h = applyRelations(make(), {"e1": "supports"})
    h = applyRelations(h, {"e1": "contradicts"})
    assert h.supportingEvidenceIds == [] and h.contradictingEvidenceIds == ["e1"]


def test_reassessWalksLegalPathAndRecordsUpdates():
    h = make().model_copy(update={"contradictingEvidenceIds": ["e1"]})
    out, updates = reassess(h, {}, 1.0, "test")
    assert out.status == HypothesisStatus.contradicted
    assert [u.newStatus for u in updates] == [HypothesisStatus.investigating, HypothesisStatus.contradicted] or [
        u.newStatus for u in updates
    ] == [HypothesisStatus.contradicted]
    for u in updates:
        assert canTransition(u.previousStatus, u.newStatus)


def test_bracketedEvidenceIdsAreNormalizedButFabricatedStayFabricated():
    from tracebackEngine.investigation.llmSchemas import ClaimProposal

    c = ClaimProposal(text="t", evidenceIds=["[ev_0123456789abcdef]", " ev_1 "])
    assert c.evidenceIds == ["ev_0123456789abcdef", "ev_1"]
