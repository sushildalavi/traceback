import type {
  EvaluationRun, Evidence, Hypothesis, Incident, InvestigationState, InvestigationSummary, LabStatus, MetricPoint,
  Overview, Page, Topology,
} from './types'

export class ApiError extends Error {
  status: number
  code: string
  constructor(status: number, code: string, message: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(path, { ...init, headers: { 'Content-Type': 'application/json', ...init?.headers } })
  } catch {
    throw new ApiError(0, 'unreachable', 'The Traceback API is not reachable. Is it running on port 8000?')
  }
  if (!res.ok) {
    const body = await res.json().catch(() => null)
    throw new ApiError(res.status, body?.error?.code ?? 'httpError', body?.error?.message ?? res.statusText)
  }
  if (res.status === 204) return undefined as T
  const type = res.headers.get('content-type') ?? ''
  return (type.includes('json') ? res.json() : res.text()) as Promise<T>
}

const qs = (params: Record<string, string | number | undefined | null>) => {
  const u = new URLSearchParams()
  Object.entries(params).forEach(([k, v]) => v !== undefined && v !== null && v !== '' && u.set(k, String(v)))
  const s = u.toString()
  return s ? `?${s}` : ''
}

const post = <T>(path: string, body?: unknown) => request<T>(path, { method: 'POST', body: body ? JSON.stringify(body) : '{}' })

export const api = {
  overview: () => request<Overview>('/api/v1/overview'),
  incidents: (p: { limit?: number; offset?: number; status?: string; severity?: string; q?: string }) =>
    request<Page<Incident>>(`/api/v1/incidents${qs(p)}`),
  incident: (id: string) => request<Incident>(`/api/v1/incidents/${id}`),
  topology: (id: string) => request<Topology>(`/api/v1/incidents/${id}/topology`),
  metrics: (id: string, service?: string) => request<MetricPoint[]>(`/api/v1/incidents/${id}/metrics${qs({ service })}`),
  evidenceList: (id: string, p: { service?: string; sourceType?: string; limit?: number; offset?: number }) =>
    request<Page<Evidence>>(`/api/v1/incidents/${id}/evidence${qs(p)}`),
  evidence: (id: string) => request<Evidence>(`/api/v1/evidence/${id}`),
  trace: (incidentId: string, traceId: string) => request<unknown[]>(`/api/v1/incidents/${incidentId}/traces/${traceId}`),
  detect: () => post<{ incidents: Incident[] }>('/api/v1/incidents/detect'),
  startInvestigation: (incidentId: string) =>
    post<{ investigationId: string; created: boolean }>(`/api/v1/incidents/${incidentId}/investigations`),
  investigations: (p: { incidentId?: string; limit?: number; offset?: number }) =>
    request<Page<InvestigationSummary>>(`/api/v1/investigations${qs(p)}`),
  investigation: (id: string) => request<InvestigationState>(`/api/v1/investigations/${id}`),
  hypotheses: (id: string) => request<Hypothesis[]>(`/api/v1/investigations/${id}/hypotheses`),
  cancel: (id: string) => post<unknown>(`/api/v1/investigations/${id}/cancel`),
  feedback: (id: string, verdict: string, comment?: string) => post<unknown>(`/api/v1/investigations/${id}/feedback`, { verdict, comment }),
  report: (id: string, format: 'json' | 'markdown') => request<unknown>(`/api/v1/investigations/${id}/report${qs({ format })}`),
  groundTruth: (incidentId: string) => request<{ available: boolean; rootCauseService?: string; faultType?: string; component?: string; matches?: boolean | null }>(`/api/v1/lab/groundTruth/${incidentId}`),
  lab: {
    status: () => request<LabStatus>('/api/v1/lab/status'),
    start: (scenarioId: string) => post<unknown>(`/api/v1/lab/scenarios/${scenarioId}/start`),
    stop: () => post<unknown>('/api/v1/lab/scenarios/stop'),
    reset: () => post<unknown>('/api/v1/lab/reset'),
    traffic: (action: 'start' | 'stop', rps?: number) => post<unknown>(`/api/v1/lab/traffic/${action}`, rps ? { rps } : undefined),
  },
  evaluations: () => request<EvaluationRun[]>('/api/v1/evaluations'),
}
