import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { EmptyState, ErrorState, Loading, Mono, PageHeader, Panel, StatusDot } from '@/components/bits'
import { api } from '@/lib/api'
import { fmtDateTime, fmtMs, fmtPct } from '@/lib/format'
import type { ServiceHealth } from '@/lib/types'

const tone = { healthy: 'ok', degraded: 'warn', down: 'bad', unknown: 'idle' } as const

const Service = ({ s }: { s: ServiceHealth }) => (
  <li className="grid grid-cols-[1fr_auto_auto_auto] items-center gap-4 px-3.5 py-2">
    <span className="flex items-center gap-2"><StatusDot tone={tone[s.health]} /> <Mono>{s.name}</Mono></span>
    <span className="tabular w-16 text-right text-muted-foreground">{s.requestsPerSecond == null ? '—' : `${s.requestsPerSecond.toFixed(1)}/s`}</span>
    <span className="tabular w-16 text-right">{fmtPct(s.errorRate)}</span>
    <span className="tabular w-16 text-right">{fmtMs(s.p95Ms)}</span>
  </li>
)

export function Overview() {
  const overview = useQuery({ queryKey: ['overview'], queryFn: api.overview, refetchInterval: 5000 })
  const incidents = useQuery({ queryKey: ['incidents', 'active'], queryFn: () => api.incidents({ limit: 5 }), refetchInterval: 5000 })
  const runs = useQuery({ queryKey: ['investigations', 'recent'], queryFn: () => api.investigations({ limit: 6 }), refetchInterval: 5000 })
  const o = overview.data

  return (
    <>
      <PageHeader title="Overview" subtitle="Live service health from Prometheus, Jaeger and Loki. Nothing here is synthetic placeholder data." />
      <div className="grid gap-4 p-6 xl:grid-cols-[1.4fr_1fr]">
        <Panel title="Monitored services" aside={o && <span className="text-[11px] text-muted-foreground">req rate · errors · p95</span>}>
          {overview.isLoading && <Loading />}
          {overview.error && <ErrorState error={overview.error} retry={() => overview.refetch()} />}
          {o && o.services.length === 0 && (
            <EmptyState title="No live telemetry" hint={o.telemetry.notes.join(' ') || 'Start the demo profile (`make demo`) to monitor the laboratory, or open a recorded incident.'} />
          )}
          {o && o.services.length > 0 && <ul className="divide-y">{o.services.map((s) => <Service key={s.name} s={s} />)}</ul>}
        </Panel>

        <div className="space-y-4">
          <Panel title="Telemetry availability">
            <ul className="divide-y">
              {(['metrics', 'traces', 'logs', 'changeEvents'] as const).map((k) => (
                <li key={k} className="flex items-center justify-between px-3.5 py-2">
                  <span className="capitalize">{k === 'changeEvents' ? 'Change events' : k}</span>
                  <span className="flex items-center gap-2 text-muted-foreground"><StatusDot tone={o?.telemetry[k] ? 'ok' : 'idle'} />{o?.telemetry[k] ? 'available' : 'unavailable'}</span>
                </li>
              ))}
            </ul>
          </Panel>
          <Panel title="Active incidents" aside={<Link to="/incidents" className="text-[11px] text-info hover:underline">All incidents</Link>}>
            {incidents.data?.items.length === 0 && <EmptyState title="No incidents" hint="Healthy so far." />}
            <ul className="divide-y">
              {incidents.data?.items.map((i) => (
                <li key={i.incidentId}>
                  <Link to={`/incidents/${i.incidentId}`} className="flex items-center justify-between gap-3 px-3.5 py-2 hover:bg-accent/60">
                    <span className="truncate">{i.title}</span>
                    <span className="shrink-0 text-muted-foreground capitalize">{i.status}</span>
                  </Link>
                </li>
              ))}
            </ul>
          </Panel>
        </div>

        <Panel title="Recent investigations" className="xl:col-span-2">
          {runs.data?.items.length === 0 && <EmptyState title="No investigations yet" hint="Open an incident and start one." />}
          <ul className="divide-y">
            {runs.data?.items.map((r) => (
              <li key={r.investigationId}>
                <Link to={`/incidents/${r.incidentId}/investigations/${r.investigationId}`} className="grid grid-cols-[1fr_auto_auto_auto] items-center gap-4 px-3.5 py-2 hover:bg-accent/60">
                  <Mono>{r.investigationId}</Mono>
                  <span className="capitalize text-muted-foreground">{r.stage}</span>
                  <span>{r.outcome === 'diagnosed' ? <>Root cause <Mono>{r.rootCauseService}</Mono></> : r.outcome === 'abstained' ? 'Abstained' : '—'}</span>
                  <span className="tabular text-muted-foreground">{fmtDateTime(r.startedAt)}</span>
                </Link>
              </li>
            ))}
          </ul>
        </Panel>
      </div>
    </>
  )
}
