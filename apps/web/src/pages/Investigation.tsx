import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Ban, Download, ShieldAlert, ShieldCheck } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { Chart } from '@/components/Chart'
import { EmptyState, ErrorState, HypothesisStatusBadge, Loading, Mono, PageHeader, Panel, StatusDot } from '@/components/bits'
import { Citation, EvidenceDialog } from '@/components/EvidenceView'
import { ServiceGraph } from '@/components/ServiceGraph'
import { palette } from '@/lib/palette'
import { Button } from '@/components/ui/button'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { api } from '@/lib/api'
import { fmtDuration, fmtMs, fmtTime } from '@/lib/format'
import type { CandidateScore, Diagnosis, Hypothesis, HypothesisUpdate, InvestigationState } from '@/lib/types'
import { useInvestigationStream } from '@/lib/useInvestigationStream'
import { cn } from '@/lib/utils'

const TERMINAL = ['completed', 'cancelled', 'failed']

function download(name: string, content: string, type: string) {
  const url = URL.createObjectURL(new Blob([content], { type }))
  const a = Object.assign(document.createElement('a'), { href: url, download: name })
  a.click()
  URL.revokeObjectURL(url)
}

function Candidates({ ranking, selected, onSelect }: { ranking: CandidateScore[]; selected: string | null; onSelect: (s: string) => void }) {
  if (ranking.length === 0) return <EmptyState title="Ranking pending" hint="Scores appear once initial evidence has been collected." />
  const max = Math.max(...ranking.map((r) => r.score), 1e-9)
  return (
    <ol className="divide-y">
      {ranking.slice(0, 6).map((c) => {
        const open = selected === c.service
        const parts = Object.entries(c.featureContributions).filter(([, v]) => v !== 0).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))
        return (
          <li key={c.service}>
            <button type="button" onClick={() => onSelect(c.service)} aria-expanded={open} className="w-full px-3.5 py-2 text-left hover:bg-accent/50 focus-visible:outline-2">
              <div className="flex items-center justify-between gap-3">
                <span className="flex items-center gap-2"><span className="tabular w-4 text-muted-foreground">{c.rank}</span><Mono>{c.service}</Mono></span>
                <span className="tabular text-muted-foreground" title="Ranking score, not a probability">{c.score.toFixed(2)}</span>
              </div>
              <div className="mt-1.5 h-1 rounded bg-muted"><div className="h-1 rounded bg-[var(--accent-line)]" style={{ width: `${(100 * c.score) / max}%` }} /></div>
            </button>
            {open && (
              <div className="space-y-1.5 bg-muted/30 px-3.5 py-2.5 text-[12px]">
                <p className="font-medium text-muted-foreground">Why this service ranks here</p>
                {parts.map(([k, v]) => (
                  <div key={k} className="grid grid-cols-[130px_1fr_44px] items-center gap-2">
                    <span className="truncate text-muted-foreground">{k}</span>
                    <div className="h-1 rounded bg-muted"><div className={cn('h-1 rounded', v < 0 ? 'bg-bad' : 'bg-ok')} style={{ width: `${Math.min(100, (100 * Math.abs(v)) / max)}%` }} /></div>
                    <span className="tabular text-right">{v > 0 ? '+' : ''}{v.toFixed(2)}</span>
                  </div>
                ))}
                {c.rationale.map((r) => <p key={r} className="text-muted-foreground">· {r}</p>)}
              </div>
            )}
          </li>
        )
      })}
    </ol>
  )
}

function Hypotheses({ hypotheses, updates, onCite }: { hypotheses: Hypothesis[]; updates: HypothesisUpdate[]; onCite: (id: string) => void }) {
  if (hypotheses.length === 0) return <EmptyState title="No hypotheses yet" hint="The model proposes competing explanations after the first ranking." />
  const sorted = [...hypotheses].sort((a, b) => b.score - a.score)
  return (
    <ul className="divide-y">
      {sorted.map((h) => {
        const history = updates.filter((u) => u.hypothesisId === h.hypothesisId)
        const trail = [history[0]?.previousScore ?? h.score, ...history.map((u) => u.newScore)]
        return (
          <li key={h.hypothesisId} className="space-y-2 px-3.5 py-3">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <div className="flex items-center gap-2"><Mono className="font-semibold">{h.service}</Mono><HypothesisStatusBadge status={h.status} /></div>
                <p className="mt-1 text-[13px]">{h.mechanism}</p>
              </div>
              <div className="text-right">
                <div className="tabular text-[15px] font-semibold">{h.score.toFixed(2)}</div>
                {trail.length > 1 && (
                  <svg width="64" height="18" role="img" aria-label={`Score history: ${trail.map((t) => t.toFixed(2)).join(' to ')}`} className="mt-0.5">
                    <polyline fill="none" stroke="var(--accent-line)" strokeWidth="1.5"
                      points={trail.map((t, k) => `${(k * 62) / (trail.length - 1) + 1},${16 - Math.max(0, Math.min(1, t / Math.max(...trail, 1e-9))) * 14}`).join(' ')} />
                  </svg>
                )}
              </div>
            </div>
            <div className="grid gap-1 text-[12px] sm:grid-cols-2">
              <div><span className="text-ok">Supporting</span> {h.supportingEvidenceIds.length === 0 && <span className="text-muted-foreground">none</span>}<span className="ml-1 inline-flex flex-wrap gap-1">{h.supportingEvidenceIds.slice(0, 6).map((e) => <Citation key={e} id={e} onOpen={onCite} />)}</span></div>
              <div><span className="text-bad">Contradicting</span> {h.contradictingEvidenceIds.length === 0 && <span className="text-muted-foreground">none</span>}<span className="ml-1 inline-flex flex-wrap gap-1">{h.contradictingEvidenceIds.slice(0, 6).map((e) => <Citation key={e} id={e} onOpen={onCite} />)}</span></div>
            </div>
            {h.missingInformation.length > 0 && <p className="text-[12px] text-muted-foreground">Missing: {h.missingInformation.join('; ')}</p>}
            {history.length > 0 && <p className="text-[12px] text-muted-foreground">Latest update: {history[history.length - 1].reason}</p>}
          </li>
        )
      })}
    </ul>
  )
}

function DiagnosisPanel({ d, onCite }: { d: Diagnosis; onCite: (id: string) => void }) {
  const abstained = d.outcome === 'abstained'
  return (
    <Panel title="Diagnosis" className={abstained ? 'border-warn/50' : 'border-ok/50'}>
      <div className="space-y-3 p-3.5">
        <div className="flex items-start gap-3">
          {abstained ? <ShieldAlert className="mt-0.5 size-5 text-warn" /> : <ShieldCheck className="mt-0.5 size-5 text-ok" />}
          <div>
            <p className="text-[15px] font-semibold">{abstained ? 'Abstained: evidence is insufficient' : <>Probable root cause: <Mono className="text-[14px]">{d.rootCauseService}</Mono></>}</p>
            {d.mechanism && <p className="mt-0.5">{d.mechanism}</p>}
            {d.abstentionReason && <p className="mt-0.5 text-muted-foreground">{d.abstentionReason}</p>}
          </div>
        </div>
        <p className="text-[12px]">
          <span className="text-muted-foreground">Confidence </span><span className="font-medium capitalize">{d.confidenceLevel}</span>
          <span className="text-muted-foreground"> · {d.calibratedProbability == null ? 'qualitative level, not a calibrated probability' : `calibrated probability ${(d.calibratedProbability * 100).toFixed(0)}%`}</span>
        </p>
        {d.claims.length > 0 && (
          <ul className="space-y-2">
            {d.claims.map((c, k) => (
              <li key={k} className="rounded-md border p-2.5">
                <div className="flex items-start justify-between gap-2">
                  <p>{c.text}</p>
                  <span className={cn('shrink-0 text-[11px] font-medium uppercase tracking-wide', c.verdict === 'supported' ? 'text-ok' : c.verdict === 'contradicted' || c.verdict === 'invalidCitation' ? 'text-bad' : 'text-warn')}>{c.verdict}</span>
                </div>
                <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                  <span className="uppercase">{c.kind}</span>{c.evidenceIds.map((e) => <Citation key={e} id={e} onOpen={onCite} />)}
                </div>
                {c.verificationNotes.map((n) => <p key={n} className="mt-1 text-[12px] text-muted-foreground">{n}</p>)}
              </li>
            ))}
          </ul>
        )}
        {d.recommendedNextSteps.length > 0 && (
          <div>
            <p className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">Suggested next steps (advisory)</p>
            <ul className="mt-1 list-disc space-y-0.5 pl-5">{d.recommendedNextSteps.map((s) => <li key={s}>{s}</li>)}</ul>
          </div>
        )}
        {d.missingInformation.length > 0 && <p className="text-[12px] text-muted-foreground">Missing information: {d.missingInformation.join('; ')}</p>}
      </div>
    </Panel>
  )
}

function GroundTruth({ incidentId, rootCause }: { incidentId: string; rootCause: string | null }) {
  const [revealed, setRevealed] = useState(false)
  const q = useQuery({ queryKey: ['groundTruth', incidentId], queryFn: () => api.groundTruth(incidentId), enabled: revealed, retry: false })
  return (
    <Panel title="Ground truth (laboratory only)">
      <div className="p-3.5">
        {!revealed && <Button size="sm" variant="outline" onClick={() => setRevealed(true)}>Reveal injected fault</Button>}
        {q.isLoading && <Loading />}
        {q.error && <p className="text-muted-foreground">No ground truth is stored for this incident (only laboratory runs have it).</p>}
        {q.data && !q.data.available && <p className="text-muted-foreground">No ground truth is stored for this incident.</p>}
        {q.data?.available && (
          <p>
            Injected fault: <Mono>{q.data.faultType}</Mono> in <Mono>{q.data.rootCauseService}</Mono>{q.data.component && <> ({q.data.component})</>}.{' '}
            {rootCause === q.data.rootCauseService ? <span className="font-medium text-ok">Traceback identified the correct service.</span> : <span className="font-medium text-bad">Traceback's answer differs.</span>}
          </p>
        )}
      </div>
    </Panel>
  )
}

export function Investigation() {
  const { incidentId = '', investigationId = '' } = useParams()
  const qc = useQueryClient()
  const [openEvidence, setOpenEvidence] = useState<string | null>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const state = useQuery({ queryKey: ['investigation', investigationId], queryFn: () => api.investigation(investigationId), refetchInterval: (q) => (q.state.data && TERMINAL.includes(q.state.data.stage) ? false : 3000) })
  const topology = useQuery({ queryKey: ['topology', incidentId], queryFn: () => api.topology(incidentId) })
  const incident = useQuery({ queryKey: ['incident', incidentId], queryFn: () => api.incident(incidentId) })
  const { events, status } = useInvestigationStream(investigationId)

  // Every persisted event means the checkpoint changed; refetch rather than patching state client-side.
  useEffect(() => {
    if (events.length) qc.invalidateQueries({ queryKey: ['investigation', investigationId] })
  }, [events.length, investigationId, qc])

  const s: InvestigationState | undefined = state.data
  const running = s ? !TERMINAL.includes(s.stage) : false
  const ranking = s?.diagnosis?.ranking.length ? s.diagnosis.ranking : s?.ranking ?? []
  const scoreOption = useMemo(() => {
    const byH = new Map<string, number[]>()
    s?.updates.forEach((u) => byH.set(u.hypothesisId, [...(byH.get(u.hypothesisId) ?? [u.previousScore]), u.newScore]))
    const svc = new Map(s?.hypotheses.map((h) => [h.hypothesisId, h.service]))
    return {
      legend: { top: 0, textStyle: { fontSize: 11 } }, grid: { left: 36, right: 8, top: 28, bottom: 20 },
      xAxis: { type: 'category', name: 'update', data: [...Array(Math.max(0, ...[...byH.values()].map((v) => v.length))).keys()].map(String) },
      yAxis: { type: 'value' },
      series: [...byH].map(([id, v], k) => ({ name: svc.get(id) ?? id, type: 'line', data: v, lineStyle: { color: palette[k % palette.length] } })),
    }
  }, [s])

  if (state.isLoading) return <Loading label="Loading investigation" />
  if (state.error || !s) return <ErrorState error={(state.error as Error) ?? new Error('Not found')} />

  const cancel = async () => { await api.cancel(investigationId); state.refetch() }
  const exportReport = async (format: 'json' | 'markdown') => {
    const report = await api.report(investigationId, format)
    download(`${investigationId}.${format === 'json' ? 'json' : 'md'}`, format === 'json' ? JSON.stringify(report, null, 2) : String(report), format === 'json' ? 'application/json' : 'text/markdown')
  }

  return (
    <>
      <PageHeader
        title={incident.data?.title ?? 'Investigation'}
        subtitle={
          <span className="flex flex-wrap items-center gap-3">
            <Link to={`/incidents/${incidentId}`} className="hover:underline"><Mono>{incidentId}</Mono></Link>
            <span className="flex items-center gap-1.5"><StatusDot tone={running ? 'info' : s.stage === 'completed' ? 'ok' : 'idle'} pulse={running} /><span className="capitalize">{s.stage}</span></span>
            <span className="tabular text-muted-foreground">{s.usage.toolCalls} tool calls · {s.usage.modelInvocations} model calls · {fmtDuration(s.usage.elapsedSeconds)}</span>
            <span className="text-muted-foreground">stream: {status}</span>
            {s.modelConfig && <Mono className="text-muted-foreground">{s.modelConfig.model}</Mono>}
          </span>
        }
        actions={
          <>
            {running && <Button size="sm" variant="outline" onClick={cancel}><Ban className="size-4" /> Cancel</Button>}
            {s.diagnosis && (<><Button size="sm" variant="outline" onClick={() => exportReport('markdown')}><Download className="size-4" /> Markdown</Button><Button size="sm" variant="outline" onClick={() => exportReport('json')}><Download className="size-4" /> JSON</Button></>)}
          </>
        }
      />
      {s.usage.exhaustedReason && <p role="status" className="border-b bg-warn/10 px-6 py-2 text-warn">Budget exhausted: {s.usage.exhaustedReason}. The conclusion below uses the evidence collected so far.</p>}
      <div className="grid gap-4 p-6 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)_minmax(0,0.9fr)]">
        <div className="space-y-4">
          <Panel title="Dependency graph">
            <div className="h-[280px]">
              {topology.data && topology.data.nodes.length > 0 ? <ServiceGraph topology={topology.data} ranking={ranking} selected={selected} onSelect={(x) => setSelected((c) => (c === x ? null : x))} /> : <EmptyState title="No topology" />}
            </div>
          </Panel>
          <Panel title="Ranked candidates" aside={<span className="text-[11px] text-muted-foreground">ranking scores</span>}>
            <Candidates ranking={ranking} selected={selected} onSelect={(x) => setSelected((c) => (c === x ? null : x))} />
          </Panel>
        </div>

        <div className="space-y-4">
          {s.diagnosis && <DiagnosisPanel d={s.diagnosis} onCite={setOpenEvidence} />}
          <Panel title="Competing hypotheses"><Hypotheses hypotheses={s.hypotheses} updates={s.updates} onCite={setOpenEvidence} /></Panel>
          {s.updates.length > 0 && <Panel title="Hypothesis score changes"><Chart option={scoreOption} height={180} label="Hypothesis scores per update" /></Panel>}
          {s.diagnosis && incident.data?.origin === 'lab' && <GroundTruth incidentId={incidentId} rootCause={s.diagnosis.rootCauseService} />}
        </div>

        <Panel title="Investigation log" className="self-start">
          <Tabs defaultValue="actions">
            <TabsList className="m-2"><TabsTrigger value="actions">Actions ({s.actions.length})</TabsTrigger><TabsTrigger value="events">Events ({events.length})</TabsTrigger></TabsList>
            <TabsContent value="actions" className="m-0">
              {s.actions.length === 0 && <EmptyState title="No diagnostic actions yet" />}
              <ol className="divide-y">
                {s.actions.map((a) => (
                  <li key={a.actionId} className="space-y-1 px-3.5 py-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <Mono className="font-semibold">{a.tool}</Mono>
                      <span className={cn('text-[11px] font-medium uppercase', a.status === 'succeeded' ? 'text-ok' : a.status === 'pending' ? 'text-info' : 'text-bad')}>{a.status}</span>
                    </div>
                    <Mono className="block break-all text-muted-foreground">{JSON.stringify(a.arguments)}</Mono>
                    {a.justification && <p>{a.justification}</p>}
                    {a.resultSummary && <p className="text-muted-foreground">{a.resultSummary}</p>}
                    {a.error && <p className="text-bad">{a.error}</p>}
                    <div className="flex flex-wrap items-center gap-1.5">{a.evidenceIds.slice(0, 8).map((e) => <Citation key={e} id={e} onOpen={setOpenEvidence} />)}{a.durationMs != null && <span className="tabular text-[11px] text-muted-foreground">{fmtMs(a.durationMs)}</span>}</div>
                  </li>
                ))}
              </ol>
            </TabsContent>
            <TabsContent value="events" className="m-0 max-h-[640px] overflow-auto">
              <ol className="divide-y">
                {events.map((e) => (
                  <li key={e.sequence} className="grid grid-cols-[28px_58px_1fr] gap-2 px-3.5 py-1.5">
                    <span className="tabular text-muted-foreground">{e.sequence}</span><span className="tabular text-muted-foreground">{fmtTime(e.timestamp)}</span>
                    <span><span className="mr-1.5 rounded bg-muted px-1 py-0.5 text-[10px] uppercase text-muted-foreground">{e.kind}</span>{e.summary}</span>
                  </li>
                ))}
              </ol>
            </TabsContent>
          </Tabs>
        </Panel>
      </div>
      <EvidenceDialog evidenceId={openEvidence} onClose={() => setOpenEvidence(null)} />
    </>
  )
}
