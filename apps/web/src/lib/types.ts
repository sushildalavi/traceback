// Mirrors tracebackEngine/schemas.py and apps/api responses. Field names are identical on purpose.

export type Severity = 'low' | 'medium' | 'high' | 'critical'
export type IncidentStatus = 'open' | 'investigating' | 'diagnosed' | 'abstained' | 'closed'
export type HypothesisStatus = 'proposed' | 'investigating' | 'supported' | 'contradicted' | 'inconclusive' | 'selected'
export type SourceType = 'metric' | 'log' | 'trace' | 'deployment' | 'config' | 'source' | 'topology' | 'derived'

export interface Page<T> { items: T[]; total: number; limit: number; offset: number }
export interface TimeWindow { start: string; end: string }

export interface Incident {
  incidentId: string
  title: string
  window: TimeWindow
  affectedServices: string[]
  severity: Severity
  status: IncidentStatus
  detectedAt: string
  origin: 'lab' | 'recorded' | 'rcaeval'
  telemetryRef: string | null
  symptoms: string[]
}

export interface InvestigationSummary {
  investigationId: string
  incidentId: string
  stage: string
  cancelRequested: boolean
  startedAt: string
  completedAt: string | null
  outcome: 'diagnosed' | 'abstained' | null
  rootCauseService: string | null
  confidenceLevel: string | null
}

export interface SourceReference { system: string; locator: string; uri: string | null }
export interface Evidence {
  evidenceId: string
  incidentId: string
  service: string
  timestamp: string | null
  interval: TimeWindow | null
  sourceType: SourceType
  observation: string
  sourceRef: SourceReference
  attributes: Record<string, unknown>
  anomalyScore: number | null
  provenance: { collectedAt: string; collectedBy: string; derivedFrom: string[] }
}

export interface CandidateScore {
  service: string
  score: number
  rank: number
  featureContributions: Record<string, number>
  rationale: string[]
}

export interface Hypothesis {
  hypothesisId: string
  service: string
  mechanism: string
  supportingEvidenceIds: string[]
  contradictingEvidenceIds: string[]
  missingInformation: string[]
  proposedChecks: string[]
  score: number
  status: HypothesisStatus
}

export interface HypothesisUpdate {
  hypothesisId: string
  previousScore: number
  newScore: number
  previousStatus: HypothesisStatus
  newStatus: HypothesisStatus
  reason: string
  evidenceIds: string[]
  timestamp: string
}

export interface DiagnosticAction {
  actionId: string
  tool: string
  arguments: Record<string, unknown>
  status: 'pending' | 'succeeded' | 'failed' | 'rejected' | 'timedOut'
  justification: string
  resultSummary: string
  evidenceIds: string[]
  startedAt: string
  durationMs: number | null
  error: string | null
}

export interface Claim {
  text: string
  evidenceIds: string[]
  verdict: 'supported' | 'contradicted' | 'neutral' | 'insufficient' | 'invalidCitation'
  verificationNotes: string[]
  kind: 'observed' | 'inferred'
}

export interface Diagnosis {
  outcome: 'diagnosed' | 'abstained'
  rootCauseService: string | null
  mechanism: string | null
  claims: Claim[]
  ranking: CandidateScore[]
  selectedHypothesisId: string | null
  alternativeHypothesisIds: string[]
  confidenceLevel: 'none' | 'low' | 'medium' | 'high'
  calibratedProbability: number | null
  confidenceFactors: Record<string, number>
  abstentionReason: string | null
  missingInformation: string[]
  recommendedNextSteps: string[]
}

export interface BudgetUsage {
  toolCalls: number
  modelInvocations: number
  promptTokens: number
  generatedTokens: number
  elapsedSeconds: number
  exhaustedReason: string | null
}

export interface InvestigationState {
  investigationId: string
  incidentId: string
  stage: string
  ranking: CandidateScore[]
  hypotheses: Hypothesis[]
  updates: HypothesisUpdate[]
  actions: DiagnosticAction[]
  evidence: Record<string, Evidence>
  usage: BudgetUsage
  diagnosis: Diagnosis | null
  modelConfig: { provider: string; model: string; temperature: number; seed: number | null } | null
  startedAt: string
  completedAt: string | null
}

export interface InvestigationEvent {
  investigationId: string
  sequence: number
  kind: string
  summary: string
  data: Record<string, unknown>
  timestamp: string
}

export interface TopologyNode { id: string; kind: 'service' | 'database' | 'external'; requestCount: number; errorRate: number; p95Ms: number | null; anomalous: boolean }
export interface TopologyEdge { source: string; target: string; requestCount: number; errorRate: number; p95Ms: number | null; anomalousSpans: number; traceIds: string[] }
export interface Topology { nodes: TopologyNode[]; edges: TopologyEdge[]; window: TimeWindow | null; note: string | null }

export interface MetricPoint { service: string; metric: string; unit: string | null; timestamps: number[]; values: number[] }

export interface ServiceHealth { name: string; health: 'healthy' | 'degraded' | 'down' | 'unknown'; errorRate: number | null; p95Ms: number | null; requestsPerSecond: number | null }
export interface Overview {
  services: ServiceHealth[]
  telemetry: { metrics: boolean; traces: boolean; logs: boolean; changeEvents: boolean; notes: string[] }
  liveSource: boolean
  activeIncidents: number
}

export interface LabRun { runId: string; scenarioId: string; phase: 'resetting' | 'baseline' | 'fault' | 'recovery' | 'done' | 'failed' | 'cancelled'; error: string | null }
export interface LabScenario { id: string; title: string; description: string }
export interface LabStatus { enabled: boolean; reachable: boolean; scenarios: LabScenario[]; run: LabRun | null; note: string | null }

export interface RankerRun {
  kind: 'ranker' | 'agent'
  suite: string
  split: string
  variant: string
  cases: number
  top1: number
  top3?: number
  mrr?: number
  top1Interval?: [number, number] | null
  abstention?: number
  selectiveAccuracy?: number
  rankerTop1?: number
}

export interface EvaluationRun {
  runId: string
  suite: string
  modelId: string | null
  status: string
  startedAt: string
  finishedAt: string | null
  hardware: Record<string, unknown>
  config: Record<string, unknown>
  results: { method: string; metrics: Record<string, number | null>; denominators: Record<string, number> }[]
  note: string | null
}
