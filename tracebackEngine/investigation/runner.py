from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from tracebackEngine.confidence.features import (
    ConfidenceFeatures,
    anomalyStrength,
    assessConfidence,
    sourceDiversity,
)
from tracebackEngine.contracts import (
    CheckpointStore,
    EventSink,
    LlmError,
    LlmProvider,
    LlmResult,
)
from tracebackEngine.diagnosticTools import GRAPH_TOOLS, ToolRegistry, Workspace, defaultRegistry
from tracebackEngine.diagnosticTools.base import ToolResult
from tracebackEngine.evidence.verification import filterClaims, verifyClaims
from tracebackEngine.inference.errors import LlmOutputError, estimateTokens
from tracebackEngine.investigation import prompts
from tracebackEngine.investigation.budget import BudgetedLlm, BudgetExhausted, BudgetGuard
from tracebackEngine.investigation.config import EngineConfig
from tracebackEngine.investigation.context import Embedder, defaultEmbedder, selectContext
from tracebackEngine.investigation.hypotheses import (
    applyRelations,
    classifyEvidence,
    reassess,
    transition,
    transitionPath,
)
from tracebackEngine.investigation.learnedRanker import LearnedRanker, caseFeatures
from tracebackEngine.investigation.llmSchemas import (
    ConclusionResponse,
    HypothesesResponse,
    StepResponse,
)
from tracebackEngine.investigation.ranker import adjustForEvidence, rankCandidates
from tracebackEngine.investigation.signatureRanker import DEFAULT_MODEL, SignatureRanker, signatureFeatures
from tracebackEngine.logIntelligence.sanitize import sanitizeLogText
from tracebackEngine.schemas import (
    ActionStatus,
    CandidateScore,
    Claim,
    ConfidenceLevel,
    Diagnosis,
    DiagnosticAction,
    EvidenceRecord,
    Hypothesis,
    HypothesisStatus,
    HypothesisUpdate,
    IncidentRecord,
    InvestigationBudget,
    InvestigationStage,
    InvestigationState,
    VerificationVerdict,
    utcNow,
)
from tracebackEngine.telemetry import TelemetryError, TelemetrySource

MAX_RECOVERED_CITATIONS = 3


class _Cancelled(Exception):
    pass


class _ModelUnavailable(Exception):
    pass


def _clip(text: str, n: int) -> str:
    return sanitizeLogText(text, n)


async def investigate(
    investigationId: str,
    incident: IncidentRecord,
    source: TelemetrySource,
    llm: LlmProvider,
    sink: EventSink,
    checkpoints: CheckpointStore,
    budget: InvestigationBudget,
    config: EngineConfig | None = None,
) -> InvestigationState:
    run = _Investigation(investigationId, incident, source, llm, sink, checkpoints, budget, config or EngineConfig())
    return await run.execute()


class _Investigation:
    def __init__(
        self,
        investigationId: str,
        incident: IncidentRecord,
        source: TelemetrySource,
        llm: LlmProvider,
        sink: EventSink,
        checkpoints: CheckpointStore,
        budget: InvestigationBudget,
        config: EngineConfig,
    ):
        self.id, self.incident, self.source, self.llm = investigationId, incident, source, llm
        self.sink, self.checkpoints, self.budget, self.cfg = sink, checkpoints, budget, config
        self.state = InvestigationState(
            investigationId=investigationId, incidentId=incident.incidentId, modelConfig=llm.config
        )
        self.guard = BudgetGuard(budget, self.state)
        self.registry = self._buildRegistry()
        self.ws: Workspace | None = None
        self.baseRanking: list[CandidateScore] = []
        self.degraded = False
        self.feedback: str | None = None
        self.embedder: Embedder | None = defaultEmbedder() if config.semanticContext else None

    def _buildRegistry(self) -> ToolRegistry:
        drop: list[str] = []
        if not self.cfg.useGraph:
            drop += list(GRAPH_TOOLS)
        if not self.cfg.useLogTemplates:
            drop.append("searchLogTemplates")
        if self.cfg.repoRoot is None:
            drop.append("inspectSourceCode")
        return defaultRegistry().without(*drop)

    def _learned(self) -> bool:
        return self.cfg.ranker != "heuristic"  # model scores are unbounded and may be negative

    def _baseRank(self, ws: Workspace) -> list[CandidateScore]:
        if self.cfg.ranker == "signature":
            path = Path(self.cfg.signatureRankerPath) if self.cfg.signatureRankerPath else DEFAULT_MODEL
            ranked = SignatureRanker.load(path).rank(signatureFeatures(ws))
            if ranked:
                return ranked
            # No metric family the model knows (for example different metric names): use the heuristic.
            self.cfg = self.cfg.model_copy(update={"ranker": "heuristic"})
        if not self._learned():
            return rankCandidates(ws, self.cfg.weights, self.cfg.useGraph)
        assert self.cfg.learnedRankerPath is not None
        return LearnedRanker.load(Path(self.cfg.learnedRankerPath)).rank(caseFeatures(ws, self.cfg.useGraph))

    def _margin(self, top: float, rivals: list[float], everyScore: list[float]) -> float:
        """Relative lead of `top` over the best rival, in [0, 1]. Heuristic scores are positive so the lead is
        relative to the score itself; learned scores can be negative so it is relative to the score spread."""
        if not rivals:
            return 1.0
        if self._learned():
            spread = max(everyScore) - min(everyScore)
            return max(0.0, min(1.0, (top - max(rivals)) / spread)) if spread > 0 else 0.0
        return max(0.0, min(1.0, (top - max(rivals)) / top)) if top > 0 else 0.0

    # ------------------------------------------------------------------ plumbing

    async def _emit(self, kind: str, summary: str, data: dict[str, Any] | None = None) -> None:
        await self.sink.emit(kind, summary, data)

    async def _stage(self, stage: InvestigationStage) -> None:
        self.state.stage = stage
        await self._emit("stage", f"Stage: {stage.value}", {"stage": stage.value})
        await self._save()

    async def _save(self) -> None:
        self.guard.elapsed()
        await self.checkpoints.save(self.state)

    async def _checkCancelled(self) -> None:
        if await self.sink.isCancelled():
            raise _Cancelled

    # --------------------------------------------------------------------- model

    async def _ask(self, system: str, user: str, model: type[BaseModel], purpose: str) -> LlmResult:
        """One logical model request with bounded retries on invalid output."""
        hint = ""
        lastError: Exception | None = None
        for attempt in range(self.budget.maxRetries + 1):
            await self._checkCancelled()
            self.guard.checkModel()
            self.state.usage.modelInvocations += 1
            timeout = min(self.cfg.llmTimeoutSeconds, max(1.0, self.guard.remainingSeconds()))
            try:
                result = await self.llm.generateStructured(
                    system,
                    user + hint,
                    model,
                    maxGeneratedTokens=self.budget.maxGeneratedTokens,
                    timeoutSeconds=timeout,
                )
            except LlmOutputError as exc:
                self.guard.account(exc.usage)
                lastError = exc
                await self._emit("warning", f"Model output for {purpose} was invalid (attempt {attempt + 1}); retrying")
                hint = "\n\nYour previous reply was not valid JSON for the schema. Reply with only the JSON object."
                continue
            except LlmError as exc:
                await self._emit("warning", f"Language model unavailable during {purpose}: {_clip(str(exc), 160)}")
                raise _ModelUnavailable(str(exc)) from exc
            self.guard.account(result.usage)
            return result
        raise _ModelUnavailable(
            f"{purpose}: invalid model output after {self.budget.maxRetries + 1} attempts: {lastError}"
        )

    def _evidenceBudget(self, fixedText: str) -> int:
        return max(300, self.budget.maxPromptTokens - estimateTokens(prompts.SYSTEM + fixedText) - 200)

    def _contextEvidence(self, fixedText: str) -> list[EvidenceRecord]:
        return selectContext(
            self.state.evidence.values(), self.state.hypotheses, self._evidenceBudget(fixedText), self.embedder
        )

    # ------------------------------------------------------------------ top level

    async def execute(self) -> InvestigationState:
        try:
            saved = await self.checkpoints.load(self.id)
            if saved is not None:
                if saved.stage == InvestigationStage.completed and saved.diagnosis is not None:
                    return saved
                self.state = saved
                self.state.modelConfig = self.llm.config
                self.guard = BudgetGuard(self.budget, self.state)
                self.state.usage.exhaustedReason = None
                await self._emit("stage", "Resuming from checkpoint", {"stage": saved.stage.value})
            return await self._run()
        except _Cancelled:
            return await self._finish(
                self._abstain("Investigation was cancelled before a conclusion.", []), InvestigationStage.cancelled
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # the engine must degrade, never crash its host
            await self._emit("error", f"Investigation failed: {_clip(repr(exc), 200)}")
            return await self._finish(
                self._abstain(f"Internal error: {_clip(type(exc).__name__, 60)}", []), InvestigationStage.failed
            )

    async def _run(self) -> InvestigationState:
        try:
            await self._stage(InvestigationStage.collecting)
            try:
                self.ws = await Workspace.load(
                    self.source,
                    self.incident,
                    self.cfg.workspace.model_copy(
                        update={"useGraph": self.cfg.useGraph, "useLogTemplates": self.cfg.useLogTemplates}
                    ),
                    Path(self.cfg.repoRoot) if self.cfg.repoRoot else None,
                )
            except TelemetryError as exc:
                await self._emit("error", f"Telemetry unavailable: {_clip(str(exc), 160)}")
                return await self._finish(
                    self._abstain("Telemetry source was unavailable.", ["Restore access to telemetry and re-run."]),
                    InvestigationStage.completed,
                )

            if not self.state.actions:
                await self._seed()
            await self._checkCancelled()

            await self._stage(InvestigationStage.ranking)
            self.baseRanking = self._baseRank(self.ws)
            self.state.ranking = adjustForEvidence(self.baseRanking, self.state.hypotheses)
            await self._emit(
                "ranking",
                f"Ranked {len(self.state.ranking)} candidate service(s)",
                {"top": [c.service for c in self.state.ranking[:5]]},
            )
            if not self.state.ranking or (not self._learned() and self.state.ranking[0].score <= 0):
                return await self._finish(
                    self._abstain(
                        "No service shows an anomaly signal strong enough to investigate.", self._missingFromWorkspace()
                    ),
                    InvestigationStage.completed,
                )
            await self._save()

            conclusion: ConclusionResponse | None = None
            try:
                if not self.state.hypotheses:
                    await self._hypothesize()
                if self.cfg.iterative:
                    await self._loop()
                await self._checkCancelled()
                await self._stage(InvestigationStage.concluding)
                conclusion = await self._conclusion()
            except _ModelUnavailable as exc:
                self.degraded = True
                await self._emit("warning", f"Falling back to statistical ranking: {_clip(str(exc), 160)}")
            except BudgetExhausted as exc:
                await self._emit("warning", f"Budget exhausted ({exc.reason}); concluding with collected evidence")

            diagnosis = await self._verifyAndDecide(conclusion)
            return await self._finish(diagnosis, InvestigationStage.completed)
        except BudgetExhausted as exc:
            self.degraded = True
            await self._emit("warning", f"Budget exhausted ({exc.reason})")
            return await self._finish(await self._verifyAndDecide(None), InvestigationStage.completed)

    async def _finish(self, diagnosis: Diagnosis, stage: InvestigationStage) -> InvestigationState:
        self.state.diagnosis = diagnosis
        self.state.stage = stage
        self.state.completedAt = utcNow()
        await self._save()
        await self._emit(
            "diagnosis",
            f"Outcome: {diagnosis.outcome}",
            {
                "outcome": diagnosis.outcome,
                "rootCauseService": diagnosis.rootCauseService,
                "confidenceLevel": diagnosis.confidenceLevel.value,
            },
        )
        if stage == InvestigationStage.cancelled:
            await self._emit("cancelled", "Investigation cancelled")
        else:
            await self._emit("completed", "Investigation finished", {"usage": self.state.usage.model_dump()})
        return self.state

    def _missingFromWorkspace(self) -> list[str]:
        return list(self.ws.limitations) if self.ws else ["telemetry could not be loaded"]

    def _abstain(self, reason: str, nextSteps: list[str]) -> Diagnosis:
        return Diagnosis(
            outcome="abstained",
            ranking=self.state.ranking,
            confidenceLevel=ConfidenceLevel.none,
            abstentionReason=reason,
            missingInformation=self._missingFromWorkspace() if self.ws else [],
            recommendedNextSteps=nextSteps,
            alternativeHypothesisIds=[h.hypothesisId for h in self.state.hypotheses],
        )

    # ------------------------------------------------------------- evidence/tools

    def _addEvidence(self, records: list[EvidenceRecord]) -> list[str]:
        new = []
        for r in records:
            if r.evidenceId not in self.state.evidence:
                self.state.evidence[r.evidenceId] = r
                new.append(r.evidenceId)
        return new

    async def _record(self, result: ToolResult, justification: str) -> DiagnosticAction:
        ids = self._addEvidence(result.evidence)
        action = DiagnosticAction(
            actionId=f"act_{len(self.state.actions) + 1:03d}",
            tool=result.tool,
            arguments=result.arguments,
            status=result.status,
            justification=_clip(justification, 240),
            resultSummary=_clip(result.summary, 300),
            evidenceIds=[e.evidenceId for e in result.evidence],
            durationMs=result.durationMs,
            error=result.error,
        )
        self.state.actions.append(action)
        await self._emit(
            "action",
            f"{result.tool}: {action.resultSummary or action.error or result.status.value}",
            {"tool": result.tool, "status": result.status.value, "actionId": action.actionId},
        )
        if ids:
            await self._emit("evidence", f"Collected {len(ids)} new evidence record(s)", {"evidenceIds": ids})
        return action

    async def _seed(self) -> None:
        assert self.ws is not None
        calls: list[tuple[str, dict[str, Any]]] = [("getAnomalousMetrics", {"topK": 8})]
        if self.ws.availability.traces:
            calls.append(("getFailedTraces", {"limit": 5}))
        if self.ws.logAnalysis is not None:
            calls.append(("searchLogTemplates", {"topK": 6}))
        if self.ws.graph is not None:
            calls.append(("getDependencyGraph", {"topK": 6}))
        calls.append(("getDeploymentHistory", {}))
        for name, args in calls:
            if self.registry.get(name) is None:
                continue
            result = await self.registry.execute(self.ws, name, args, self.budget.maxResultBytes)
            await self._record(result, "Initial evidence collection")
            await self._save()

    async def _runTool(self, step: StepResponse) -> str:
        """Returns "executed", "duplicate" or "rejected"."""
        assert self.ws is not None
        arguments = {k: v for k, v in step.arguments.items()}
        parsed, problem = self.registry.validate(step.tool, arguments)
        if parsed is None:
            await self._reject(step, problem or "invalid request")
            return "rejected"
        canonical = json.dumps(parsed.model_dump(), sort_keys=True, default=str)
        if any(
            a.tool == step.tool
            and json.dumps(_canonicalArgs(self.registry, a), sort_keys=True, default=str) == canonical
            for a in self.state.actions
            if a.status == ActionStatus.succeeded or a.status == ActionStatus.failed
        ):
            await self._reject(step, f"duplicate call: {step.tool} was already executed with identical arguments")
            return "duplicate"
        self.guard.checkTool()
        self.state.usage.toolCalls += 1
        await self._emit("action", f"Calling {step.tool}: {_clip(step.justification, 160)}", {"tool": step.tool})
        result = await self.registry.execute(self.ws, step.tool, parsed.model_dump(), self.budget.maxResultBytes)
        result.arguments = parsed.model_dump()
        action = await self._record(result, step.justification)
        self.feedback = action.error if result.status != ActionStatus.succeeded else None
        await self._applyEvidence(action.evidenceIds, {})
        await self._save()
        return "executed"

    def _untriedCalls(self, limit: int = 8) -> list[str]:
        """Concrete calls not yet made, derived from the hypotheses' services and their anomalous metrics."""
        assert self.ws is not None
        done = set(self._executedCalls())
        out: list[str] = []
        ranked = sorted(self.state.hypotheses, key=lambda h: -h.score)
        for h in ranked:
            if h.status == HypothesisStatus.contradicted:
                continue
            candidates: list[tuple[str, dict[str, Any]]] = [("getServiceMetrics", {"service": h.service})]
            metrics = sorted(self.ws.assessmentsFor(h.service), key=lambda a: -a.score)
            if metrics:
                candidates.append(("compareTimeWindows", {"service": h.service, "metric": metrics[0].metric}))
            candidates += [
                ("getAnomalousMetrics", {"service": h.service}),
                ("getServiceDependencies", {"service": h.service}),
                ("searchLogTemplates", {"service": h.service}),
                ("getDeploymentHistory", {"service": h.service}),
                ("getServiceConfiguration", {"service": h.service}),
            ]
            for tool, args in candidates:
                parsed, _ = self.registry.validate(tool, args)
                if parsed is None:
                    continue
                text = f"{tool}({json.dumps(parsed.model_dump(), sort_keys=True, default=str)})"
                if text not in done and text not in out:
                    out.append(text)
        return out[:limit]

    async def _reject(self, step: StepResponse, reason: str) -> None:
        self.feedback = reason
        self.state.actions.append(
            DiagnosticAction(
                actionId=f"act_{len(self.state.actions) + 1:03d}",
                tool=step.tool or "(none)",
                arguments=step.arguments,
                status=ActionStatus.rejected,
                justification=_clip(step.justification, 240),
                error=_clip(reason, 300),
            )
        )
        await self._emit(
            "action",
            f"Rejected request for {step.tool or '(none)'}: {_clip(reason, 160)}",
            {"tool": step.tool, "status": "rejected"},
        )
        await self._save()

    # --------------------------------------------------------------- hypotheses

    async def _hypothesize(self) -> None:
        await self._stage(InvestigationStage.hypothesizing)
        fixed = prompts.hypothesisPrompt(self.incident, self.state.ranking, [], self.cfg.maxHypotheses)
        user = prompts.hypothesisPrompt(
            self.incident, self.state.ranking, self._contextEvidence(fixed), self.cfg.maxHypotheses
        )
        result = await self._ask(prompts.SYSTEM, user, HypothesesResponse, "hypothesis generation")
        known = {c.service for c in self.state.ranking}
        scores = {c.service: c.score for c in self.state.ranking}
        hyps: list[Hypothesis] = []
        seen: set[tuple[str, str]] = set()
        for p in result.parsed.hypotheses:
            key = (p.service, p.mechanism.lower()[:60])
            if p.service not in known or key in seen or len(hyps) >= self.cfg.maxHypotheses:
                continue
            seen.add(key)
            hyps.append(
                Hypothesis(
                    hypothesisId=f"h{len(hyps) + 1}",
                    service=p.service,
                    mechanism=_clip(p.mechanism, 400),
                    missingInformation=[_clip(m, 160) for m in p.missingInformation[:4]],
                    proposedChecks=[_clip(c, 160) for c in p.proposedChecks[:4]],
                    score=scores[p.service],
                )
            )
        top = self.state.ranking[0]
        if not any(h.service == top.service for h in hyps):
            hyps.append(self._rankingHypothesis(top, len(hyps) + 1))
            hyps = hyps[-self.cfg.maxHypotheses :] if len(hyps) > self.cfg.maxHypotheses else hyps
        self.state.hypotheses = hyps
        for h in hyps:
            await self._emit(
                "hypothesis",
                f"{h.hypothesisId}: {h.service} - {_clip(h.mechanism, 120)}",
                {"hypothesisId": h.hypothesisId, "service": h.service},
            )
        await self._applyEvidence(list(self.state.evidence), {})

    def _rankingHypothesis(self, c: CandidateScore, index: int) -> Hypothesis:
        features = ", ".join(c.rationale[:2]) or "highest statistical ranking score"
        return Hypothesis(
            hypothesisId=f"h{index}",
            service=c.service,
            score=c.score,
            mechanism=f"Mechanism not determined; {c.service} ranks highest statistically ({features}).",
        )

    async def _applyEvidence(self, evidenceIds: list[str], llmRelations: dict[str, dict[str, str]]) -> None:
        """Classify records against hypotheses, re-rank, and walk each hypothesis through legal states."""
        records = [self.state.evidence[i] for i in evidenceIds if i in self.state.evidence]
        updated: list[Hypothesis] = []
        for h in self.state.hypotheses:
            relations = {}
            for e in records:
                rel = classifyEvidence(h, e)
                if rel == "neutral":
                    rel = llmRelations.get(h.hypothesisId, {}).get(e.evidenceId, "neutral")
                if rel != "neutral":
                    relations[e.evidenceId] = rel
            updated.append(applyRelations(h, relations))
        self.state.ranking = adjustForEvidence(self.baseRanking, updated)
        scores = {c.service: c.score for c in self.state.ranking}
        final: list[Hypothesis] = []
        for h in updated:
            h2, updates = reassess(h, self.state.evidence, scores.get(h.service, h.score), "evidence reassessment")
            final.append(h2)
            for u in updates:
                self.state.updates.append(u)
                await self._emit(
                    "hypothesisUpdate",
                    f"{u.hypothesisId}: {u.previousStatus.value} -> {u.newStatus.value} (score {u.newScore:.2f})",
                    {"hypothesisId": u.hypothesisId, "newStatus": u.newStatus.value},
                )
        self.state.hypotheses = final
        await self._emit(
            "ranking",
            "Ranking updated with investigation evidence",
            {"top": [c.service for c in self.state.ranking[:3]]},
        )

    # --------------------------------------------------------------------- loop

    def _sufficient(self) -> bool:
        if self.state.usage.toolCalls < self.cfg.minToolCallsBeforeStop or len(self.state.ranking) < 1:
            return False
        live = [h for h in self.state.hypotheses if h.status != HypothesisStatus.contradicted]
        if not live:
            return False
        top = max(live, key=lambda h: h.score)
        if top.status != HypothesisStatus.supported or top.contradictingEvidenceIds:
            return False
        rivals = [c.score for c in self.state.ranking if c.service != top.service]
        everyScore = [c.score for c in self.state.ranking]
        margin = self._margin(top.score, rivals, everyScore) if rivals and (top.score > 0 or self._learned()) else 1.0
        return margin >= self.cfg.sufficiencyMargin

    async def _loop(self) -> None:
        await self._stage(InvestigationStage.investigating)
        rejections = sum(a.status == ActionStatus.rejected for a in self.state.actions)
        consecutiveDuplicates = 0
        untried: list[str] | None = None
        while True:
            await self._checkCancelled()
            if rejections >= self.cfg.maxRejections:
                await self._emit("warning", "Stopping: too many rejected tool requests")
                return
            if self._sufficient():
                await self._emit("stage", "Evidence is sufficient to conclude")
                return
            if self.state.usage.toolCalls >= self.budget.maxToolCalls:
                self.guard.exhaust("maxToolCalls")
                return
            if self.guard.modelCallsLeft() <= 1 + self.cfg.judgeReserve:
                self.guard.exhaust("maxModelInvocations")
                return
            fixed = prompts.stepPrompt(
                self.incident,
                self.state.ranking,
                self.state.hypotheses,
                [],
                self.registry.catalogForPrompt(),
                0,
                self.feedback,
                self._executedCalls(),
                untried,
            )
            user = prompts.stepPrompt(
                self.incident,
                self.state.ranking,
                self.state.hypotheses,
                self._contextEvidence(fixed),
                self.registry.catalogForPrompt(),
                self.budget.maxToolCalls - self.state.usage.toolCalls,
                self.feedback,
                self._executedCalls(),
                untried,
            )
            self.feedback = None
            untried = None
            result = await self._ask(prompts.SYSTEM, user, StepResponse, "next step")
            step: StepResponse = result.parsed
            await self._applyAssessments(step)
            if step.action == "conclude":
                return
            before = sum(a.status == ActionStatus.rejected for a in self.state.actions)
            outcome = await self._runTool(step)
            rejections += sum(a.status == ActionStatus.rejected for a in self.state.actions) - before
            if outcome != "duplicate":
                consecutiveDuplicates = 0
                continue
            consecutiveDuplicates += 1
            if consecutiveDuplicates >= 2:
                await self._emit("warning", "Stopping: the model repeated an already-executed call twice in a row")
                return
            # One corrective re-prompt that names what was already run and what is still untried.
            untried = self._untriedCalls()

    async def _applyAssessments(self, step: StepResponse) -> None:
        relations: dict[str, dict[str, str]] = {}
        unknown = 0
        byId = {h.hypothesisId for h in self.state.hypotheses}
        for a in step.assessments:
            if a.hypothesisId not in byId:
                continue
            for eid in a.evidenceIds:
                if eid in self.state.evidence:
                    relations.setdefault(a.hypothesisId, {})[eid] = a.relation
                else:
                    unknown += 1
        if unknown:
            await self._emit("warning", f"Ignored {unknown} assessment citation(s) of unknown evidence IDs")
        if relations:
            await self._applyEvidence([e for r in relations.values() for e in r], relations)

    # --------------------------------------------------------------- conclusion

    async def _conclusion(self) -> ConclusionResponse:
        fixed = prompts.conclusionPrompt(self.incident, self.state.ranking, self.state.hypotheses, [])
        records = {e.evidenceId: e for e in self._contextEvidence(fixed)}
        citable: dict[str, list[str]] = {}
        for h in self.state.hypotheses:
            own = [self.state.evidence[i] for i in h.supportingEvidenceIds if i in self.state.evidence]
            own.sort(key=lambda e: -(e.anomalyScore or 0.0))
            for e in own[:8]:
                records.setdefault(e.evidenceId, e)  # every citable ID must also be shown to the model
            citable[h.hypothesisId] = [e.evidenceId for e in own[:8]]
        user = prompts.conclusionPrompt(
            self.incident, self.state.ranking, self.state.hypotheses, list(records.values()), citable
        )
        ids = {h.hypothesisId for h in self.state.hypotheses}
        for _ in range(2):
            result = await self._ask(prompts.SYSTEM, user, ConclusionResponse, "conclusion")
            if result.parsed.selectedHypothesisId in ids:
                return result.parsed
            user += f"\n\nselectedHypothesisId must be one of: {', '.join(sorted(ids))}."
        raise _ModelUnavailable("conclusion selected an unknown hypothesis")

    def _executedCalls(self) -> list[str]:
        out = []
        for a in self.state.actions:
            if a.status in (ActionStatus.succeeded, ActionStatus.failed, ActionStatus.timedOut):
                args = json.dumps(_canonicalArgs(self.registry, a), sort_keys=True, default=str)
                out.append(f"{a.tool}({args})")
        return list(dict.fromkeys(out))

    def _recoverCitations(self, claim: Claim, selected: Hypothesis) -> Claim:
        """Propose citations for an uncited claim from the selected hypothesis's supporting evidence,
        keeping only records whose service or metric the claim names. This only nominates candidates;
        verification still decides whether they support the claim."""
        if claim.evidenceIds:
            return claim
        text = claim.text.lower()
        matches = []
        for i in selected.supportingEvidenceIds:
            e = self.state.evidence.get(i)
            if e is None:
                continue
            metric = str(e.attributes.get("metric", "")).lower()
            if re.search(rf"(?<![\w-]){re.escape(e.service.lower())}(?![\w-])", text) or (metric and metric in text):
                matches.append(e)
        matches.sort(key=lambda e: -(e.anomalyScore or 0.0))
        return claim.model_copy(update={"evidenceIds": [e.evidenceId for e in matches[:MAX_RECOVERED_CITATIONS]]})

    def _fallbackClaims(self, service: str) -> list[Claim]:
        records = sorted(
            (
                e
                for e in self.state.evidence.values()
                if e.service == service and e.attributes.get("finding") == "anomalous"
            ),
            key=lambda e: -(e.anomalyScore or 0.0),
        )
        picked: list[EvidenceRecord] = []
        for kind in dict.fromkeys(e.sourceType for e in records):
            picked.append(next(e for e in records if e.sourceType == kind))
        return [Claim(text=e.observation, evidenceIds=[e.evidenceId], kind="observed") for e in picked[:3]]

    async def _verifyAndDecide(self, conclusion: ConclusionResponse | None) -> Diagnosis:
        assert self.ws is not None
        await self._stage(InvestigationStage.verifying)
        if not self.state.hypotheses:
            self.state.hypotheses = [self._rankingHypothesis(c, i) for i, c in enumerate(self.state.ranking[:3], 1)]
        if conclusion is not None:
            selected = next(h for h in self.state.hypotheses if h.hypothesisId == conclusion.selectedHypothesisId)
            claims = [
                self._recoverCitations(Claim(text=_clip(c.text, 400), evidenceIds=c.evidenceIds, kind=c.kind), selected)
                for c in conclusion.claims
            ]
            recoveredTexts = {
                c.text for c, o in zip(claims, conclusion.claims, strict=True) if c.evidenceIds and not o.evidenceIds
            }
            mechanism: str | None = _clip(conclusion.mechanism, 500)
            missing = [_clip(m, 200) for m in conclusion.missingInformation[:6]]
            steps = [_clip(s, 240) for s in conclusion.recommendedNextSteps[:5]]
        else:
            recoveredTexts = set()
            top = self.state.ranking[0]
            selected = next((h for h in self.state.hypotheses if h.service == top.service), self.state.hypotheses[0])
            claims = self._fallbackClaims(selected.service)
            mechanism, missing, steps = None, [], []

        total = len(claims)
        if self.cfg.verifyEvidence:
            judge = (
                BudgetedLlm(self.llm, self.guard, self.cfg.llmTimeoutSeconds, self.cfg.judgeReserve)
                if (conclusion and not self.degraded)
                else None
            )
            claims = await verifyClaims(
                claims, self.state.evidence, self.incident.incidentId, self.ws.knownServices(), judge
            )
            claims = [
                c.model_copy(
                    update={"verificationNotes": [*c.verificationNotes, "citations proposed deterministically"]}
                )
                if c.text in recoveredTexts
                else c
                for c in claims
            ]
            claims, removed = filterClaims(claims)
        else:
            removed = [
                c for c in claims if any(i not in self.state.evidence for i in c.evidenceIds) or not c.evidenceIds
            ]
            claims = [
                c.model_copy(
                    update={"verdict": VerificationVerdict.supported, "verificationNotes": ["verification disabled"]}
                )
                for c in claims
                if c not in removed
            ]
        for c in claims + removed:
            await self._emit("verification", f"{c.verdict.value}: {_clip(c.text, 100)}", {"verdict": c.verdict.value})
        supported = [c for c in claims if c.verdict == VerificationVerdict.supported]

        features = self._confidenceFeatures(selected, supported, total)
        assessment = assessConfidence(features, self.cfg.calibrator)
        reasons = list(assessment.caps)

        abstain = False
        if self.cfg.allowAbstain:
            if assessment.level == ConfidenceLevel.none:
                abstain = True
                reasons = reasons or ["combined evidence strength is too low"]
            elif self.degraded and (features.rankingMargin < self.cfg.fallbackMargin):
                abstain = True
                reasons.append("ranking margin too small to diagnose without the language model")
            elif selected.status == HypothesisStatus.contradicted:
                abstain = True
                reasons.append("the selected hypothesis is contradicted by collected evidence")

        collectedMissing = list(dict.fromkeys([*missing, *self.ws.limitations]))
        if abstain:
            diag = Diagnosis(
                outcome="abstained",
                claims=claims,
                ranking=self.state.ranking,
                confidenceLevel=ConfidenceLevel.none,
                confidenceFactors=assessment.factors,
                abstentionReason="; ".join(reasons),
                alternativeHypothesisIds=[h.hypothesisId for h in self.state.hypotheses],
                missingInformation=collectedMissing,
                recommendedNextSteps=steps or ["Collect additional telemetry for the leading candidate services."],
                calibratedProbability=assessment.calibratedProbability,
            )
            await self._markInconclusive()
            return diag

        await self._select(selected)
        return Diagnosis(
            outcome="diagnosed",
            rootCauseService=selected.service,
            mechanism=mechanism or selected.mechanism,
            claims=claims,
            ranking=self.state.ranking,
            selectedHypothesisId=selected.hypothesisId,
            alternativeHypothesisIds=[
                h.hypothesisId for h in self.state.hypotheses if h.hypothesisId != selected.hypothesisId
            ],
            confidenceLevel=assessment.level,
            calibratedProbability=assessment.calibratedProbability,
            confidenceFactors={**assessment.factors, "compositeScore": assessment.composite},
            missingInformation=collectedMissing,
            recommendedNextSteps=steps,
            abstentionReason=None,
        )

    def _confidenceFeatures(self, selected: Hypothesis, supported: list[Claim], totalClaims: int) -> ConfidenceFeatures:
        assert self.ws is not None
        store = self.state.evidence
        ids = list(dict.fromkeys([*selected.supportingEvidenceIds, *(i for c in supported for i in c.evidenceIds)]))
        records = [store[i] for i in ids if i in store]
        scores = [c.score for c in self.state.ranking]
        mine = next((c for c in self.state.ranking if c.service == selected.service), None)
        others = [c.score for c in self.state.ranking if c.service != selected.service]
        margin = 0.0
        if mine and (mine.score > 0 or self._learned()):
            margin = self._margin(mine.score, others, scores) if others else 1.0
        onsets = self.ws.serviceOnsets()
        if selected.service in onsets:
            gap = onsets[selected.service] - min(onsets.values())
            temporal = 1.0 if gap <= 30.0 else max(0.0, 1.0 - gap / 300.0)
        else:
            temporal = 0.3
        s, c = len(selected.supportingEvidenceIds), len(selected.contradictingEvidenceIds)
        availability = self.ws.availability
        missingTypes = sum(not x for x in (availability.metrics, availability.traces, availability.logs)) / 3.0
        best = max((e.anomalyScore or 0.0 for e in store.values() if e.service == selected.service), default=0.0)
        return ConfidenceFeatures(
            independentSources=sourceDiversity(records),
            verifiedFraction=len(supported) / totalClaims if totalClaims else 0.0,
            rankingMargin=margin if scores else 0.0,
            anomalyStrength=anomalyStrength(best),
            temporalConsistency=temporal,
            contradictionLoad=c / (s + c) if s + c else 0.0,
            missingTelemetry=missingTypes,
            completeness=mine.featureContributions.get("dataCompleteness", 0.0)
            / max(self.cfg.weights.get("dataCompleteness", 0.2), 1e-9)
            if mine and "dataCompleteness" in mine.featureContributions
            else 1.0 - missingTypes,
            supportedClaims=len(supported),
            degraded=self.degraded,
        )

    async def _select(self, selected: Hypothesis) -> None:
        path = transitionPath(selected.status, HypothesisStatus.selected) or []
        current = selected
        for step in path:
            nxt = transition(current, step)
            u = HypothesisUpdate(
                hypothesisId=selected.hypothesisId,
                previousScore=current.score,
                newScore=current.score,
                previousStatus=current.status,
                newStatus=step,
                reason="selected as the diagnosis",
                evidenceIds=selected.supportingEvidenceIds[-6:],
            )
            self.state.updates.append(u)
            current = nxt
        self.state.hypotheses = [
            current if h.hypothesisId == selected.hypothesisId else h for h in self.state.hypotheses
        ]

    async def _markInconclusive(self) -> None:
        out = []
        for h in self.state.hypotheses:
            if h.status in (HypothesisStatus.proposed, HypothesisStatus.investigating, HypothesisStatus.supported):
                u = HypothesisUpdate(
                    hypothesisId=h.hypothesisId,
                    previousScore=h.score,
                    newScore=h.score,
                    previousStatus=h.status,
                    newStatus=HypothesisStatus.inconclusive,
                    reason="investigation ended without a confident diagnosis",
                )
                self.state.updates.append(u)
                h = transition(h, HypothesisStatus.inconclusive)
            out.append(h)
        self.state.hypotheses = out


def _canonicalArgs(registry: ToolRegistry, action: DiagnosticAction) -> dict[str, Any]:
    parsed, _ = registry.validate(action.tool, action.arguments)
    return parsed.model_dump() if parsed is not None else action.arguments


_ = datetime, UTC
