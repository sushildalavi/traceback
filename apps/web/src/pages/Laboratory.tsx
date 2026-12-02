import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { FlaskConical, RotateCcw, Square } from 'lucide-react'
import { EmptyState, ErrorState, Loading, PageHeader, Panel, StatusDot } from '@/components/bits'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'

export function Laboratory() {
  const qc = useQueryClient()
  const status = useQuery({ queryKey: ['lab'], queryFn: api.lab.status, refetchInterval: 3000 })
  const refresh = () => qc.invalidateQueries({ queryKey: ['lab'] })
  const startFault = useMutation({ mutationFn: (id: string) => api.lab.start(id), onSuccess: refresh })
  const stopFault = useMutation({ mutationFn: api.lab.stop, onSuccess: refresh })
  const reset = useMutation({ mutationFn: api.lab.reset, onSuccess: refresh })
  const traffic = useMutation({ mutationFn: (a: 'start' | 'stop') => api.lab.traffic(a, 8), onSuccess: refresh })
  const lab = status.data
  const error = [startFault, stopFault, reset, traffic].map((m) => m.error).find(Boolean) as Error | undefined

  return (
    <>
      <PageHeader
        title="Laboratory"
        subtitle="An isolated e-commerce microservice sandbox with synthetic data. Faults are bounded, reversible and only ever applied here."
        actions={<Badge variant="outline" className="gap-1.5 border-warn/60 text-warn"><FlaskConical className="size-3.5" /> Isolated lab</Badge>}
      />
      {status.isLoading && <Loading />}
      {status.error && <ErrorState error={status.error} retry={() => status.refetch()} />}
      {lab && !lab.enabled && <EmptyState title="Laboratory controls are disabled" hint={lab.note ?? 'Set TRACEBACK_ENABLE_LAB_CONTROLS=true and start the demo profile (`make demo`).'} />}
      {lab?.enabled && !lab.reachable && <EmptyState title="Laboratory is not running" hint="Start it with `make demo`. The investigation engine can still analyse recorded incidents without it." />}
      {lab?.enabled && lab.reachable && (
        <div className="grid gap-4 p-6 lg:grid-cols-[1fr_320px]">
          <Panel title="Fault scenarios">
            <ul className="divide-y">
              {lab.scenarios.map((s) => (
                <li key={s.id} className="flex items-start justify-between gap-4 px-3.5 py-3">
                  <div>
                    <p className="flex items-center gap-2 font-medium">{s.title}{lab.activeScenario === s.id && <StatusDot tone="warn" pulse />}{s.kind !== 'fault' && <Badge variant="secondary">{s.kind === 'healthyLoad' ? 'not an incident' : 'telemetry gap'}</Badge>}</p>
                    <p className="mt-0.5 text-muted-foreground">{s.description}</p>
                    <p className="mt-0.5 text-[11px] text-muted-foreground">Auto-reverts after {s.maxDurationSeconds}s</p>
                  </div>
                  <Button size="sm" variant="outline" disabled={!!lab.activeScenario || startFault.isPending} onClick={() => startFault.mutate(s.id)}>Inject</Button>
                </li>
              ))}
            </ul>
          </Panel>
          <div className="space-y-4">
            <Panel title="Synthetic traffic">
              <div className="space-y-3 p-3.5">
                <p className="flex items-center gap-2"><StatusDot tone={lab.traffic?.running ? 'ok' : 'idle'} pulse={lab.traffic?.running} />{lab.traffic?.running ? `Running at ${lab.traffic.rps} req/s` : 'Stopped'}</p>
                <Button size="sm" onClick={() => traffic.mutate(lab.traffic?.running ? 'stop' : 'start')} disabled={traffic.isPending}>{lab.traffic?.running ? 'Stop traffic' : 'Start traffic'}</Button>
              </div>
            </Panel>
            <Panel title="Controls">
              <div className="flex flex-col gap-2 p-3.5">
                <Button size="sm" variant="outline" onClick={() => stopFault.mutate()} disabled={!lab.activeScenario}><Square className="size-4" /> Stop active fault</Button>
                <Button size="sm" variant="outline" onClick={() => reset.mutate()}><RotateCcw className="size-4" /> Reset environment</Button>
                <p className="text-[12px] text-muted-foreground">Reset restores baseline configuration and clears fault state so the next run starts clean.</p>
              </div>
            </Panel>
          </div>
        </div>
      )}
      {error && <p role="alert" className="px-6 text-bad">{error.message}</p>}
    </>
  )
}
