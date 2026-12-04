import { useMutation, useQuery } from '@tanstack/react-query'
import { Play } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { Chart } from '@/components/Chart'
import { EmptyState, ErrorState, IncidentStatusBadge, Loading, Mono, PageHeader, Panel, SeverityBadge } from '@/components/bits'
import { ServiceGraph } from '@/components/ServiceGraph'
import { palette } from '@/lib/palette'
import { Button } from '@/components/ui/button'
import { buttonVariants } from '@/components/ui/button-variants'
import { api } from '@/lib/api'
import { fmtDateTime, windowDuration } from '@/lib/format'

export function IncidentDetail() {
  const { incidentId = '' } = useParams()
  const nav = useNavigate()
  const [selected, setSelected] = useState<string | null>(null)
  const incident = useQuery({ queryKey: ['incident', incidentId], queryFn: () => api.incident(incidentId), refetchInterval: 4000 })
  const topology = useQuery({ queryKey: ['topology', incidentId], queryFn: () => api.topology(incidentId) })
  const metrics = useQuery({ queryKey: ['metrics', incidentId, selected], queryFn: () => api.metrics(incidentId, selected ?? undefined) })
  const runs = useQuery({ queryKey: ['investigations', incidentId], queryFn: () => api.investigations({ incidentId }), refetchInterval: 4000 })
  const start = useMutation({
    mutationFn: () => api.startInvestigation(incidentId),
    onSuccess: (r) => nav(`/incidents/${incidentId}/investigations/${r.investigationId}`),
  })

  const chartOption = useMemo(() => {
    const series = (metrics.data ?? []).filter((m) => /latency|error|duration|saturation|pool/i.test(m.metric)).slice(0, 6)
    const i = incident.data
    return {
      legend: { top: 0, type: 'scroll', textStyle: { fontSize: 11 } },
      grid: { left: 48, right: 12, top: 32, bottom: 24 },
      xAxis: { type: 'time' },
      yAxis: { type: 'value', scale: true },
      series: series.map((m, k) => ({
        name: `${m.service} · ${m.metric}`, type: 'line', showSymbol: false, lineStyle: { width: 1.5, color: palette[k % palette.length] },
        data: m.timestamps.map((t, j) => [t * 1000, m.values[j]]),
        ...(k === 0 && i ? { markArea: { silent: true, itemStyle: { color: 'rgba(224,100,90,0.10)' }, data: [[{ xAxis: new Date(i.window.start).getTime() }, { xAxis: new Date(i.window.end).getTime() }]] } } : {}),
      })),
    }
  }, [metrics.data, incident.data])

  if (incident.isLoading) return <Loading />
  if (incident.error) return <ErrorState error={incident.error} />
  const i = incident.data!
  const live = runs.data?.items.find((r) => !['completed', 'cancelled', 'failed'].includes(r.stage))

  return (
    <>
      <PageHeader
        title={i.title}
        subtitle={<span className="flex flex-wrap items-center gap-3"><Mono>{i.incidentId}</Mono><SeverityBadge severity={i.severity} /><IncidentStatusBadge status={i.status} /><span>{fmtDateTime(i.window.start)} · {windowDuration(i.window)}</span></span>}
        actions={
          <>
            <Link to={`/incidents/${i.incidentId}/evidence`} className={buttonVariants({ size: "sm", variant: "outline" })}>Evidence</Link>
            {live ? (
              <Link to={`/incidents/${i.incidentId}/investigations/${live.investigationId}`} className={buttonVariants({ size: "sm" })}>View running investigation</Link>
            ) : (
              <Button size="sm" onClick={() => start.mutate()} disabled={start.isPending}><Play className="size-4" /> {start.isPending ? 'Starting…' : 'Start investigation'}</Button>
            )}
          </>
        }
      />
      {start.error && <p role="alert" className="px-6 pt-3 text-bad">{(start.error as Error).message}</p>}
      <div className="grid gap-4 p-6 lg:grid-cols-2">
        <Panel title="Service topology (reconstructed from traces)" aside={topology.data?.note && <span className="text-[11px] text-warn">{topology.data.note}</span>}>
          <div className="h-[320px]">
            {topology.isLoading && <Loading />}
            {topology.error && <ErrorState error={topology.error} />}
            {topology.data && topology.data.nodes.length === 0 && <EmptyState title="No topology" hint="No trace spans are available for this incident window." />}
            {topology.data && topology.data.nodes.length > 0 && <ServiceGraph topology={topology.data} selected={selected} onSelect={(s) => setSelected((c) => (c === s ? null : s))} />}
          </div>
        </Panel>
        <Panel title={selected ? `Telemetry · ${selected}` : 'Telemetry · affected services'} aside={selected && <button className="text-[11px] text-info hover:underline" onClick={() => setSelected(null)}>Clear</button>}>
          {metrics.isLoading && <Loading />}
          {metrics.data && metrics.data.length === 0 ? <EmptyState title="No metrics in the incident window" /> : <Chart option={chartOption} height={320} label="Service metrics over the incident window" />}
        </Panel>
        <Panel title="Symptoms" className="lg:col-span-1">
          {i.symptoms.length === 0 ? <EmptyState title="No symptom summary" /> : <ul className="list-disc space-y-1 px-8 py-3">{i.symptoms.map((s) => <li key={s}>{s}</li>)}</ul>}
        </Panel>
        <Panel title="Investigations">
          {runs.data?.items.length === 0 && <EmptyState title="Not investigated yet" />}
          <ul className="divide-y">
            {runs.data?.items.map((r) => (
              <li key={r.investigationId}>
                <Link to={`/incidents/${i.incidentId}/investigations/${r.investigationId}`} className="flex items-center justify-between gap-3 px-3.5 py-2 hover:bg-accent/60">
                  <Mono>{r.investigationId}</Mono>
                  <span className="capitalize text-muted-foreground">{r.stage}</span>
                  <span>{r.outcome === 'diagnosed' ? <Mono>{r.rootCauseService}</Mono> : r.outcome ?? '—'}</span>
                </Link>
              </li>
            ))}
          </ul>
        </Panel>
      </div>
    </>
  )
}
