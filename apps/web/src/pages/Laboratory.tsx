import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { FlaskConical, RotateCcw } from 'lucide-react'
import { EmptyState, ErrorState, Loading, Mono, PageHeader, Panel, StatusDot } from '@/components/bits'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'

const ACTIVE = ['resetting', 'baseline', 'fault', 'recovery']

export function Laboratory() {
  const qc = useQueryClient()
  const status = useQuery({ queryKey: ['lab'], queryFn: api.lab.status, refetchInterval: 3000 })
  const refresh = () => qc.invalidateQueries({ queryKey: ['lab'] })
  const start = useMutation({ mutationFn: (id: string) => api.lab.start(id), onSuccess: refresh })
  const reset = useMutation({ mutationFn: api.lab.reset, onSuccess: refresh })
  const lab = status.data
  const running = !!lab?.run && ACTIVE.includes(lab.run.phase)
  const error = (start.error ?? reset.error) as Error | null

  return (
    <>
      <PageHeader
        title="Laboratory"
        subtitle="An isolated e-commerce microservice sandbox with synthetic data. Faults are bounded, auto-revert, and are only ever applied here."
        actions={<Badge variant="outline" className="gap-1.5 border-warn/60 text-warn"><FlaskConical className="size-3.5" /> Isolated lab</Badge>}
      />
      {status.isLoading && <Loading />}
      {status.error && <ErrorState error={status.error} retry={() => status.refetch()} />}
      {lab && !lab.enabled && <EmptyState title="Laboratory controls are disabled" hint={lab.note ?? undefined} />}
      {lab?.enabled && !lab.reachable && <EmptyState title="Laboratory is not running" hint="Start it with `make demo`. Recorded incidents can still be investigated without it." />}
      {lab?.enabled && lab.reachable && (
        <div className="grid gap-4 p-6 lg:grid-cols-[1fr_320px]">
          <Panel title="Scenarios">
            <ul className="divide-y">
              {lab.scenarios.map((s) => (
                <li key={s.id} className="flex items-start justify-between gap-4 px-3.5 py-3">
                  <div>
                    <p className="flex items-center gap-2 font-medium"><Mono>{s.id}</Mono>{lab.run?.scenarioId === s.id && running && <StatusDot tone="warn" pulse />}</p>
                    <p className="mt-0.5 text-muted-foreground">{s.description}</p>
                  </div>
                  <Button size="sm" variant="outline" disabled={running || start.isPending} onClick={() => start.mutate(s.id)}>Run</Button>
                </li>
              ))}
            </ul>
          </Panel>
          <div className="space-y-4">
            <Panel title="Current run">
              <div className="space-y-2 p-3.5">
                {!lab.run && <p className="text-muted-foreground">No run yet.</p>}
                {lab.run && (
                  <>
                    <p className="flex items-center gap-2"><StatusDot tone={running ? 'info' : lab.run.phase === 'done' ? 'ok' : 'idle'} pulse={running} /><span className="capitalize">{lab.run.phase}</span></p>
                    <p className="text-muted-foreground"><Mono>{lab.run.scenarioId}</Mono></p>
                    {lab.run.error && <p className="text-bad">{lab.run.error}</p>}
                  </>
                )}
                <p className="text-[12px] text-muted-foreground">A run drives synthetic traffic through a healthy baseline, the injected fault, then recovery. The fault is not revealed here; investigate the detected incident, then compare.</p>
              </div>
            </Panel>
            <Panel title="Controls">
              <div className="space-y-2 p-3.5">
                <Button size="sm" variant="outline" onClick={() => reset.mutate()} disabled={reset.isPending}><RotateCcw className="size-4" /> Cancel run and reset</Button>
                <p className="text-[12px] text-muted-foreground">Reset cancels any run, drops every fault override and verifies each service is back at baseline.</p>
              </div>
            </Panel>
          </div>
        </div>
      )}
      {error && <p role="alert" className="px-6 text-bad">{error.message}</p>}
    </>
  )
}
