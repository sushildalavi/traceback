from __future__ import annotations

from tracebackEngine.schemas import (
    IncidentRecord,
    IncidentReport,
    InvestigationState,
    SourceReference,
    VerificationVerdict,
)


def buildReport(incident: IncidentRecord, state: InvestigationState) -> IncidentReport:
    """Assemble the report from a finished state. Only evidence cited by claims or hypotheses is included."""
    diagnosis = state.diagnosis
    if diagnosis is None:
        raise ValueError("investigation has no diagnosis yet")
    cited: list[str] = []
    for claim in diagnosis.claims:
        cited.extend(claim.evidenceIds)
    for h in state.hypotheses:
        cited.extend(h.supportingEvidenceIds)
        cited.extend(h.contradictingEvidenceIds)
    ids = [i for i in dict.fromkeys(cited) if i in state.evidence]
    evidence = [state.evidence[i] for i in ids]
    refs: dict[tuple[str, str], SourceReference] = {}
    for e in evidence:
        refs.setdefault((e.sourceRef.system, e.sourceRef.locator), e.sourceRef)
    propagation = [
        e.observation
        for e in state.evidence.values()
        if e.sourceType.value == "topology" and e.attributes.get("finding") == "anomalous"
    ][:6]
    end = state.completedAt or state.startedAt
    return IncidentReport(
        incidentId=incident.incidentId,
        investigationId=state.investigationId,
        window=incident.window,
        affectedServices=incident.affectedServices,
        severity=incident.severity,
        diagnosis=diagnosis,
        hypotheses=state.hypotheses,
        evidence=evidence,
        symptomPropagation=propagation,
        actionsPerformed=state.actions,
        investigationDurationSeconds=max(state.usage.elapsedSeconds, (end - state.startedAt).total_seconds()),
        usage=state.usage,
        modelConfig=state.modelConfig,
        sourceReferences=list(refs.values()),
    )


def _line(text: str) -> str:
    return " ".join(text.split())


def renderMarkdown(report: IncidentReport) -> str:
    d = report.diagnosis
    out = [f"# Incident report {report.incidentId}", ""]
    out.append(f"- Window: {report.window.start.isoformat()} to {report.window.end.isoformat()}")
    out.append(f"- Severity: {report.severity.value}")
    out.append(f"- Services with symptoms: {', '.join(report.affectedServices)}")
    out.append(f"- Outcome: **{d.outcome}**; confidence: {d.confidenceLevel.value} (qualitative, not a probability)")
    if d.calibratedProbability is not None:
        out.append(f"- Calibrated probability (held-out calibrator): {d.calibratedProbability:.2f}")
    out.append("")
    if d.outcome == "diagnosed":
        out += ["## Most likely root cause", "", f"**{d.rootCauseService}**: {_line(d.mechanism or '')}", ""]
    else:
        out += ["## No confident diagnosis", "", _line(d.abstentionReason or "Evidence was insufficient."), ""]

    observed = [c for c in d.claims if c.kind == "observed"]
    inferred = [c for c in d.claims if c.kind != "observed"]
    out += ["## Confirmed observations", ""]
    out += [f"- {_line(c.text)} [{', '.join(c.evidenceIds)}] ({c.verdict.value})" for c in observed] or ["- none"]
    out += ["", "## Inferred explanations (not directly observed)", ""]
    for c in inferred:
        flag = "" if c.verdict == VerificationVerdict.supported else " (uncertain)"
        out.append(f"- {_line(c.text)} [{', '.join(c.evidenceIds)}]{flag}")
    if not inferred:
        out.append("- none")

    out += ["", "## Candidate ranking (scores order candidates; they are not probabilities)", ""]
    out += [f"{c.rank}. {c.service} (score {c.score:.2f})" for c in d.ranking[:5]] or ["- none"]
    out += ["", "## Hypotheses", ""]
    for h in report.hypotheses:
        out.append(
            f"- {h.hypothesisId} {h.service} [{h.status.value}] supports={len(h.supportingEvidenceIds)} "
            f"contradicts={len(h.contradictingEvidenceIds)}: {_line(h.mechanism)}"
        )
    if d.missingInformation:
        out += ["", "## Missing information", ""] + [f"- {_line(m)}" for m in d.missingInformation]
    if report.symptomPropagation:
        out += ["", "## Symptom propagation", ""] + [f"- {_line(p)}" for p in report.symptomPropagation]
    out += ["", "## Recommended next steps (advisory)", ""]
    out += [f"- {_line(s)}" for s in d.recommendedNextSteps] or ["- none"]
    out += ["", "## Actions performed", ""]
    out += [f"- {a.tool} [{a.status.value}] {_line(a.resultSummary or a.error or '')}" for a in report.actionsPerformed]
    out += ["", "## Evidence", ""]
    out += [f"- `{e.evidenceId}` {e.service} ({e.sourceType.value}): {_line(e.observation)}" for e in report.evidence]
    u = report.usage
    out += [
        "",
        f"Usage: {u.toolCalls} tool calls, {u.modelInvocations} model calls, {u.promptTokens} prompt / "
        f"{u.generatedTokens} generated tokens, {report.investigationDurationSeconds:.1f}s.",
        "",
        f"_{report.advisoryNotice}_",
    ]
    return "\n".join(out) + "\n"


def exportJson(report: IncidentReport) -> str:
    return report.model_dump_json(indent=2)
