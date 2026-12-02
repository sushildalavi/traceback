import type { Page, Route } from '@playwright/test'

// Shapes follow tracebackEngine/schemas.py. Values are test fixtures, not benchmark or production data.
export const incident = {
  incidentId: 'inc_test01', title: 'Degradation detected across 2 service(s): checkout, payment',
  window: { start: '2026-01-01T10:00:00Z', end: '2026-01-01T10:04:00Z' }, affectedServices: ['checkout', 'payment'],
  severity: 'high', status: 'diagnosed', detectedAt: '2026-01-01T10:05:00Z', origin: 'lab', telemetryRef: 'snapshot:x', symptoms: ['payment: latencyP95Ms 49 -> 2400'],
}
const ev = {
  evidenceId: 'ev_aaaa1111bbbb2222', incidentId: 'inc_test01', service: 'payment', timestamp: '2026-01-01T10:01:00Z', interval: null,
  sourceType: 'metric', observation: 'payment latencyP95Ms rose from 49 ms to 2400 ms', sourceRef: { system: 'recorded', locator: 'latencyP95Ms/payment', uri: null },
  attributes: { metric: 'latencyP95Ms' }, anomalyScore: 50, provenance: { collectedAt: '2026-01-01T10:06:00Z', collectedBy: 'getAnomalousMetrics', derivedFrom: [] },
}
export const evidence = ev
export const state = {
  investigationId: 'inv_test01', incidentId: 'inc_test01', stage: 'completed',
  ranking: [{ service: 'payment', score: 3.2, rank: 1, featureContributions: { anomalySeverity: 1.9, temporalPrecedence: 0.8, contradictions: -0.2 }, rationale: ['earliest anomaly'] },
            { service: 'checkout', score: 1.1, rank: 2, featureContributions: { anomalySeverity: 1.1 }, rationale: [] }],
  hypotheses: [{ hypothesisId: 'h1', service: 'payment', mechanism: 'Payment handler became slow', supportingEvidenceIds: [ev.evidenceId], contradictingEvidenceIds: [], missingInformation: [], proposedChecks: [], score: 3.2, status: 'selected' },
               { hypothesisId: 'h2', service: 'checkout', mechanism: 'Checkout is a propagation victim', supportingEvidenceIds: [], contradictingEvidenceIds: [], missingInformation: ['checkout logs'], proposedChecks: [], score: 1.1, status: 'contradicted' }],
  updates: [{ hypothesisId: 'h1', previousScore: 2.0, newScore: 3.2, previousStatus: 'investigating', newStatus: 'selected', reason: 'metrics confirm', evidenceIds: [ev.evidenceId], timestamp: '2026-01-01T10:07:00Z' }],
  actions: [{ actionId: 'a1', tool: 'getAnomalousMetrics', arguments: { service: 'payment' }, status: 'succeeded', justification: 'initial scan', resultSummary: '3 anomalous metrics', evidenceIds: [ev.evidenceId], startedAt: '2026-01-01T10:06:00Z', durationMs: 120, error: null }],
  evidence: { [ev.evidenceId]: ev }, usage: { toolCalls: 1, modelInvocations: 3, promptTokens: 4000, generatedTokens: 500, elapsedSeconds: 42, exhaustedReason: null },
  diagnosis: { outcome: 'diagnosed', rootCauseService: 'payment', mechanism: 'Payment handler latency', claims: [{ text: 'Payment p95 latency rose 49 to 2400 ms', evidenceIds: [ev.evidenceId], verdict: 'supported', verificationNotes: [], kind: 'observed' }],
    ranking: [], selectedHypothesisId: 'h1', alternativeHypothesisIds: ['h2'], confidenceLevel: 'medium', calibratedProbability: null, confidenceFactors: {}, abstentionReason: null, missingInformation: [], recommendedNextSteps: ['Inspect payment charge handler'] },
  modelConfig: { provider: 'ollama', model: 'qwen2.5:7b-instruct', temperature: 0, seed: 0 }, startedAt: '2026-01-01T10:06:00Z', completedAt: '2026-01-01T10:07:00Z',
}
const topology = { nodes: [{ id: 'checkout', kind: 'service', requestCount: 100, errorRate: 0.2, p95Ms: 3000, anomalous: true }, { id: 'payment', kind: 'service', requestCount: 100, errorRate: 0.3, p95Ms: 2400, anomalous: true }], edges: [{ source: 'checkout', target: 'payment', requestCount: 100, errorRate: 0.3, p95Ms: 2400, anomalousSpans: 40, traceIds: [] }], window: null, note: null }

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })

export async function mockApi(page: Page, overrides: Record<string, (route: Route) => unknown> = {}) {
  const handlers: Record<string, (route: Route) => unknown> = {
    '**/health': (r) => json(r, { status: 'ok' }),
    '**/api/v1/overview': (r) => json(r, { services: [{ name: 'payment', health: 'degraded', errorRate: 0.3, p95Ms: 2400, requestsPerSecond: 7.5 }], telemetry: { metrics: true, traces: true, logs: false, changeEvents: true, notes: [] }, liveSource: true, activeIncidents: 1 }),
    '**/api/v1/incidents?*': (r) => json(r, { items: [incident], total: 1, limit: 20, offset: 0 }),
    '**/api/v1/incidents/inc_test01': (r) => json(r, incident),
    '**/api/v1/incidents/inc_test01/topology': (r) => json(r, topology),
    '**/api/v1/incidents/inc_test01/metrics*': (r) => json(r, []),
    '**/api/v1/incidents/inc_test01/evidence*': (r) => json(r, { items: [evidence], total: 1, limit: 200, offset: 0 }),
    '**/api/v1/investigations?*': (r) => json(r, { items: [{ investigationId: 'inv_test01', incidentId: 'inc_test01', stage: 'completed', cancelRequested: false, startedAt: state.startedAt, completedAt: state.completedAt, outcome: 'diagnosed', rootCauseService: 'payment', confidenceLevel: 'medium' }], total: 1, limit: 25, offset: 0 }),
    '**/api/v1/investigations/inv_test01': (r) => json(r, state),
    '**/api/v1/investigations/inv_test01/events': (r) =>
      r.fulfill({ status: 200, contentType: 'text/event-stream', body: `id: 1\nevent: action\ndata: ${JSON.stringify({ investigationId: 'inv_test01', sequence: 1, kind: 'action', summary: 'getAnomalousMetrics: 3 anomalous metric(s)', data: {}, timestamp: '2026-01-01T10:06:00Z' })}\n\nevent: end\ndata: {"stage":"completed"}\n\n` }),
    '**/api/v1/investigations/inv_test01/report*': (r) => (r.request().url().includes('markdown') ? r.fulfill({ status: 200, contentType: 'text/markdown', body: '# Incident report inc_test01\n' }) : json(r, { incidentId: 'inc_test01' })),
    '**/api/v1/evidence/ev_aaaa1111bbbb2222': (r) => json(r, evidence),
    '**/api/v1/lab/status': (r) => json(r, { enabled: false, reachable: false, scenarios: [], run: null, note: 'Laboratory controls are disabled. Start the demo with `make demo`.' }),
    '**/api/v1/evaluations': (r) => json(r, []),
    ...overrides,
  }
  // Playwright matches the most recently registered route first, so register generic patterns first.
  for (const [pattern, handler] of Object.entries(handlers)) await page.route(pattern, handler as (route: Route) => void)
}
export { json }
