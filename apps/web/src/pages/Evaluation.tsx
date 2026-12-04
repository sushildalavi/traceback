import { useQuery } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { Chart } from '@/components/Chart'
import { EmptyState, ErrorState, Loading, Mono, PageHeader, Panel } from '@/components/bits'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { api } from '@/lib/api'
import { fmtDateTime } from '@/lib/format'

const METRICS: { key: string; label: string; pct?: boolean }[] = [
  { key: 'top1', label: 'Top-1', pct: true }, { key: 'top3', label: 'Top-3', pct: true }, { key: 'mrr', label: 'MRR' },
  { key: 'evidencePrecision', label: 'Evid. precision', pct: true }, { key: 'abstentionRate', label: 'Abstained', pct: true },
  { key: 'selectiveAccuracy', label: 'Selective acc.', pct: true }, { key: 'brier', label: 'Brier' }, { key: 'ece', label: 'ECE' },
  { key: 'latencyP50Seconds', label: 'p50 s' }, { key: 'latencyP95Seconds', label: 'p95 s' }, { key: 'inputTokensPerCase', label: 'In tok/case' },
]

const cell = (v: number | null | undefined, pct?: boolean) => (v == null ? '—' : pct ? `${(v * 100).toFixed(1)}%` : v >= 100 ? v.toFixed(0) : v.toFixed(3))

const pct = (v?: number) => (v === undefined ? '—' : `${(v * 100).toFixed(1)}%`)

function RankerRuns() {
  const q = useQuery({ queryKey: ['rankerRuns'], queryFn: api.rankerRuns })
  if (!q.data?.length) return null
  return (
    <Panel title="Ranker and agent runs">
      <div className="overflow-x-auto">
        <Table>
          <TableHeader><TableRow><TableHead className="pl-3.5">Method</TableHead><TableHead>Suite</TableHead><TableHead>Setting</TableHead><TableHead className="text-right">n</TableHead><TableHead className="text-right">Top-1</TableHead><TableHead className="text-right">95% interval</TableHead><TableHead className="text-right">Top-3</TableHead><TableHead className="text-right">Abstained</TableHead></TableRow></TableHeader>
          <TableBody>
            {q.data.map((r) => (
              <TableRow key={`${r.kind}-${r.suite}-${r.split}-${r.variant}`}>
                <TableCell className="pl-3.5 font-medium">{r.kind === 'ranker' ? 'Signature ranker' : 'LangGraph agent'}</TableCell>
                <TableCell><Mono>{r.suite}</Mono> <span className="text-muted-foreground">{r.split}</span></TableCell>
                <TableCell>{r.variant}</TableCell>
                <TableCell className="tabular text-right">{r.cases}</TableCell>
                <TableCell className="tabular text-right">{pct(r.top1)}</TableCell>
                <TableCell className="tabular text-right">{r.top1Interval ? `${pct(r.top1Interval[0])} to ${pct(r.top1Interval[1])}` : '—'}</TableCell>
                <TableCell className="tabular text-right">{pct(r.top3)}</TableCell>
                <TableCell className="tabular text-right">{pct(r.abstention)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </Panel>
  )
}

export function Evaluation() {
  const runs = useQuery({ queryKey: ['evaluations'], queryFn: api.evaluations })
  const [runId, setRunId] = useState<string>()
  const run = runs.data?.find((r) => r.runId === (runId ?? runs.data?.[0]?.runId))
  const chart = useMemo(() => {
    if (!run) return null
    return {
      legend: { top: 0 }, grid: { left: 40, right: 8, top: 30, bottom: 24 }, xAxis: { type: 'category', data: run.results.map((r) => r.method), axisLabel: { interval: 0, rotate: 20, fontSize: 10 } },
      yAxis: { type: 'value', max: 1 },
      series: ['top1', 'top3'].map((k) => ({ name: k === 'top1' ? 'Top-1' : 'Top-3', type: 'bar', data: run.results.map((r) => r.metrics[k] ?? 0) })),
    }
  }, [run])

  return (
    <>
      <PageHeader title="Evaluation" subtitle="Measured results from experiments run on this machine. Denominators and limitations are shown with every run." />
      {runs.isLoading && <Loading />}
      {runs.error && <ErrorState error={runs.error} retry={() => runs.refetch()} />}
      {runs.data?.length === 0 && <EmptyState title="No benchmark runs yet" hint="Run `make benchmark-quick` to produce results. Nothing is shown until an experiment has actually completed." />}
      <div className="px-6 pt-6"><RankerRuns /></div>
      {run && (
        <div className="space-y-4 p-6">
          <div className="flex flex-wrap items-center gap-4">
            <Select value={run.runId} onValueChange={(v) => setRunId(v ?? undefined)}><SelectTrigger size="sm" className="w-72" aria-label="Benchmark run"><SelectValue /></SelectTrigger><SelectContent>{runs.data!.map((r) => <SelectItem key={r.runId} value={r.runId}>{r.suite} · {fmtDateTime(r.startedAt)}</SelectItem>)}</SelectContent></Select>
            <span className="text-muted-foreground">Model <Mono>{run.modelId ?? 'none (no LLM)'}</Mono> · status {run.status}</span>
          </div>
          {run.note && <p className="rounded-md border bg-muted/40 px-3 py-2 text-muted-foreground">{run.note}</p>}
          <Panel title="Methods and ablations">
            <div className="overflow-x-auto">
              <Table>
                <TableHeader><TableRow><TableHead className="pl-3.5">Method</TableHead><TableHead className="text-right">n</TableHead>{METRICS.map((m) => <TableHead key={m.key} className="text-right">{m.label}</TableHead>)}</TableRow></TableHeader>
                <TableBody>
                  {run.results.map((r) => (
                    <TableRow key={r.method}>
                      <TableCell className="pl-3.5 font-medium"><Mono>{r.method}</Mono></TableCell>
                      <TableCell className="tabular text-right">{r.denominators.cases ?? '—'}</TableCell>
                      {METRICS.map((m) => <TableCell key={m.key} className="tabular text-right">{cell(r.metrics[m.key], m.pct)}</TableCell>)}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          </Panel>
          {chart && <Panel title="Top-k accuracy by method"><div className="p-2"><Chart option={chart} height={260} label="Top-1 and Top-3 accuracy by method" /></div></Panel>}
          <Panel title="Configuration"><pre className="max-h-64 overflow-auto p-3.5 font-mono text-[11px]">{JSON.stringify({ hardware: run.hardware, config: run.config }, null, 2)}</pre></Panel>
        </div>
      )}
    </>
  )
}
