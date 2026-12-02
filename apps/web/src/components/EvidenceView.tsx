import { useQuery } from '@tanstack/react-query'
import { ExternalLink } from 'lucide-react'
import { Link } from 'react-router-dom'
import { Loading, Mono } from '@/components/bits'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { api } from '@/lib/api'
import { fmtDateTime } from '@/lib/format'
import type { Evidence } from '@/lib/types'

export function EvidenceBody({ evidence }: { evidence: Evidence }) {
  const rows: [string, React.ReactNode][] = [
    ['Service', <Mono key="s">{evidence.service}</Mono>],
    ['Source', `${evidence.sourceType} · ${evidence.sourceRef.system}`],
    ['Observed', evidence.timestamp ? fmtDateTime(evidence.timestamp) : evidence.interval ? `${fmtDateTime(evidence.interval.start)} → ${fmtDateTime(evidence.interval.end)}` : 'No timestamp in source'],
    ['Reference', <Mono key="r" className="break-all">{evidence.sourceRef.locator}</Mono>],
    ['Anomaly score', evidence.anomalyScore == null ? '—' : evidence.anomalyScore.toFixed(2)],
    ['Collected by', <Mono key="c">{evidence.provenance.collectedBy}</Mono>],
    ['Collected at', fmtDateTime(evidence.provenance.collectedAt)],
  ]
  return (
    <div className="space-y-3">
      <p className="text-[13px] leading-relaxed">{evidence.observation}</p>
      <dl className="grid grid-cols-[110px_1fr] gap-x-3 gap-y-1.5 text-[12px]">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-muted-foreground">{k}</dt>
            <dd className="min-w-0">{v}</dd>
          </div>
        ))}
      </dl>
      {evidence.provenance.derivedFrom.length > 0 && (
        <p className="text-[12px] text-muted-foreground">Derived from {evidence.provenance.derivedFrom.length} other record(s).</p>
      )}
      {Object.keys(evidence.attributes).length > 0 && (
        <pre className="max-h-48 overflow-auto rounded-md border bg-muted/50 p-2.5 font-mono text-[11px]">{JSON.stringify(evidence.attributes, null, 2)}</pre>
      )}
    </div>
  )
}

/** Opens when a citation is clicked anywhere in the workspace. */
export function EvidenceDialog({ evidenceId, onClose }: { evidenceId: string | null; onClose: () => void }) {
  const q = useQuery({ queryKey: ['evidence', evidenceId], queryFn: () => api.evidence(evidenceId!), enabled: !!evidenceId })
  return (
    <Dialog open={!!evidenceId} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">Evidence <Mono className="text-muted-foreground">{evidenceId}</Mono></DialogTitle>
          <DialogDescription>Stored record, reproducible without the original telemetry backend.</DialogDescription>
        </DialogHeader>
        {q.isLoading && <Loading />}
        {q.error && <p className="text-bad">This evidence ID does not exist in the evidence store.</p>}
        {q.data && (
          <>
            <EvidenceBody evidence={q.data} />
            <Link to={`/incidents/${q.data.incidentId}/evidence?e=${q.data.evidenceId}`} className="inline-flex items-center gap-1 text-info hover:underline">
              Open in evidence explorer <ExternalLink className="size-3" />
            </Link>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}

export const Citation = ({ id, onOpen }: { id: string; onOpen: (id: string) => void }) => (
  <button type="button" onClick={() => onOpen(id)} className="rounded focus-visible:outline-2" aria-label={`Open evidence ${id}`}>
    <Badge variant="secondary" className="font-mono text-[10.5px] hover:bg-accent">{id.replace('ev_', '')}</Badge>
  </button>
)
