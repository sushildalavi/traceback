import { useQuery } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { Chart } from '@/components/Chart'
import { EmptyState, ErrorState, Loading, Mono, PageHeader, Panel } from '@/components/bits'
import { EvidenceBody } from '@/components/EvidenceView'
import { Badge } from '@/components/ui/badge'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { api } from '@/lib/api'
import { fmtTime } from '@/lib/format'
import type { Evidence } from '@/lib/types'
import { cn } from '@/lib/utils'

interface SpanRow { spanId: string; parentSpanId: string | null; service: string; operation: string; startTime: number; durationMs: number; isError: boolean }

function TraceWaterfall({ incidentId, traceId }: { incidentId: string; traceId: string }) {
  const q = useQuery({ queryKey: ['trace', incidentId, traceId], queryFn: () => api.trace(incidentId, traceId) })
  if (q.isLoading) return <Loading label="Loading trace" />
  if (q.error) return <p className="text-muted-foreground">Trace not available: {(q.error as Error).message}</p>
  const spans = (q.data as SpanRow[]).slice().sort((a, b) => a.startTime - b.startTime)
  if (spans.length === 0) return <p className="text-muted-foreground">No spans recorded for this trace.</p>
  const t0 = spans[0].startTime
  const total = Math.max(...spans.map((s) => s.startTime - t0 + s.durationMs / 1000)) || 1
  return (
    <ul className="space-y-1" aria-label="Trace spans">
      {spans.map((s) => (
        <li key={s.spanId} className="grid grid-cols-[170px_1fr_60px] items-center gap-2 text-[11px]">
          <span className="truncate"><Mono>{s.service}</Mono> <span className="text-muted-foreground">{s.operation}</span></span>
          <span className="relative h-3 rounded bg-muted">
            <span className={cn('absolute h-3 rounded', s.isError ? 'bg-bad' : 'bg-[var(--accent-line)]')} style={{ left: `${(100 * (s.startTime - t0)) / total}%`, width: `${Math.max(0.8, (100 * s.durationMs) / 1000 / total)}%` }} />
          </span>
          <span className="tabular text-right">{s.durationMs.toFixed(0)} ms</span>
        </li>
      ))}
    </ul>
  )
}

function EvidenceChart({ incidentId, e }: { incidentId: string; e: Evidence }) {
  const metric = typeof e.attributes.metric === 'string' ? e.attributes.metric : null
  const q = useQuery({ queryKey: ['metrics', incidentId, e.service], queryFn: () => api.metrics(incidentId, e.service), enabled: e.sourceType === 'metric' })
  const series = q.data?.find((m) => m.metric === metric)
  const option = useMemo(() => {
    if (!series) return null
    const at = e.timestamp ? new Date(e.timestamp).getTime() : null
    return {
      grid: { left: 48, right: 12, top: 12, bottom: 24 }, xAxis: { type: 'time' }, yAxis: { type: 'value', scale: true },
      series: [{ type: 'line', showSymbol: false, data: series.timestamps.map((t, i) => [t * 1000, series.values[i]]), markLine: at ? { silent: true, symbol: 'none', data: [{ xAxis: at }] } : undefined }],
    }
  }, [series, e.timestamp])
  if (e.sourceType !== 'metric' || !option) return null
  return <Chart option={option} height={170} label={`${series?.metric} for ${e.service}`} />
}

export function EvidenceExplorer() {
  const { incidentId = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const [service, setService] = useState('all')
  const [type, setType] = useState('all')
  const list = useQuery({ queryKey: ['evidenceList', incidentId, service, type], queryFn: () => api.evidenceList(incidentId, { service: service === 'all' ? undefined : service, sourceType: type === 'all' ? undefined : type, limit: 200 }) })
  const selectedId = params.get('e')
  const selected = list.data?.items.find((e) => e.evidenceId === selectedId) ?? null
  const fetched = useQuery({ queryKey: ['evidence', selectedId], queryFn: () => api.evidence(selectedId!), enabled: !!selectedId && !selected })
  const current = selected ?? fetched.data ?? null
  const traceId = current && typeof current.attributes.traceId === 'string' ? current.attributes.traceId : null
  const services = useMemo(() => [...new Set(list.data?.items.map((e) => e.service))], [list.data])

  return (
    <>
      <PageHeader title="Evidence explorer" subtitle={<Link to={`/incidents/${incidentId}`} className="hover:underline"><Mono>{incidentId}</Mono></Link>} />
      <div className="grid gap-4 p-6 lg:grid-cols-[minmax(0,420px)_1fr]">
        <Panel title={`Evidence${list.data ? ` (${list.data.total})` : ''}`}>
          <div className="flex gap-2 border-b p-2.5">
            <Select value={service} onValueChange={(v) => setService(v ?? "all")}><SelectTrigger size="sm" className="flex-1" aria-label="Service filter"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="all">All services</SelectItem>{services.map((s) => <SelectItem key={s} value={s}>{s}</SelectItem>)}</SelectContent></Select>
            <Select value={type} onValueChange={(v) => setType(v ?? "all")}><SelectTrigger size="sm" className="w-32" aria-label="Source filter"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="all">All sources</SelectItem>{['metric', 'log', 'trace', 'deployment', 'config', 'source', 'topology', 'derived'].map((s) => <SelectItem key={s} value={s}>{s}</SelectItem>)}</SelectContent></Select>
          </div>
          {list.isLoading && <Loading />}
          {list.error && <ErrorState error={list.error} />}
          {list.data?.items.length === 0 && <EmptyState title="No evidence collected" hint="Evidence is created as an investigation runs its diagnostic tools." />}
          <ul className="max-h-[70vh] divide-y overflow-auto">
            {list.data?.items.map((e) => (
              <li key={e.evidenceId}>
                <button type="button" onClick={() => setParams({ e: e.evidenceId })} aria-current={e.evidenceId === selectedId} className={cn('w-full space-y-1 px-3.5 py-2 text-left hover:bg-accent/50 focus-visible:outline-2', e.evidenceId === selectedId && 'bg-accent')}>
                  <div className="flex items-center justify-between gap-2"><Mono className="font-semibold">{e.service}</Mono><Badge variant="outline">{e.sourceType}</Badge></div>
                  <p className="line-clamp-2">{e.observation}</p>
                  <span className="tabular text-[11px] text-muted-foreground">{e.timestamp ? fmtTime(e.timestamp) : 'no timestamp'}{e.anomalyScore != null && ` · anomaly ${e.anomalyScore.toFixed(1)}`}</span>
                </button>
              </li>
            ))}
          </ul>
        </Panel>
        <Panel title="Detail" className="self-start">
          <div className="space-y-4 p-3.5">
            {!current && <EmptyState title="Select an evidence record" hint="Citations in a diagnosis open here with their original source reference." />}
            {current && <><EvidenceBody evidence={current} /><EvidenceChart incidentId={incidentId} e={current} />{traceId && <TraceWaterfall incidentId={incidentId} traceId={traceId} />}</>}
          </div>
        </Panel>
      </div>
    </>
  )
}
