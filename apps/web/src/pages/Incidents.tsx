import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Radar } from 'lucide-react'
import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { EmptyState, ErrorState, IncidentStatusBadge, Loading, Mono, PageHeader, SeverityBadge } from '@/components/bits'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { api } from '@/lib/api'
import { fmtDateTime, windowDuration } from '@/lib/format'

const PAGE = 20

export function Incidents() {
  const [q, setQ] = useState('')
  const [status, setStatus] = useState('all')
  const [severity, setSeverity] = useState('all')
  const [offset, setOffset] = useState(0)
  const qc = useQueryClient()
  const nav = useNavigate()
  const filters = { q: q || undefined, status: status === 'all' ? undefined : status, severity: severity === 'all' ? undefined : severity }
  const list = useQuery({ queryKey: ['incidents', filters, offset], queryFn: () => api.incidents({ ...filters, limit: PAGE, offset }), refetchInterval: 5000 })
  const detect = useMutation({ mutationFn: api.detect, onSuccess: () => qc.invalidateQueries({ queryKey: ['incidents'] }) })

  return (
    <>
      <PageHeader
        title="Incidents"
        subtitle="Detected from telemetry; downstream symptoms are grouped into one incident."
        actions={
          <Button size="sm" variant="outline" onClick={() => detect.mutate()} disabled={detect.isPending}>
            <Radar className="size-4" /> {detect.isPending ? 'Scanning…' : 'Scan live telemetry'}
          </Button>
        }
      />
      <div className="flex flex-wrap items-center gap-2 border-b px-6 py-3">
        <Input aria-label="Search incidents" placeholder="Search title…" value={q} onChange={(e) => { setQ(e.target.value); setOffset(0) }} className="h-8 w-56" />
        <Select value={status} onValueChange={(v) => { setStatus(v ?? "all"); setOffset(0) }}>
          <SelectTrigger size="sm" className="w-36" aria-label="Status filter"><SelectValue /></SelectTrigger>
          <SelectContent>{['all', 'open', 'investigating', 'diagnosed', 'abstained', 'closed'].map((s) => <SelectItem key={s} value={s} className="capitalize">{s === 'all' ? 'Any status' : s}</SelectItem>)}</SelectContent>
        </Select>
        <Select value={severity} onValueChange={(v) => { setSeverity(v ?? "all"); setOffset(0) }}>
          <SelectTrigger size="sm" className="w-36" aria-label="Severity filter"><SelectValue /></SelectTrigger>
          <SelectContent>{['all', 'low', 'medium', 'high', 'critical'].map((s) => <SelectItem key={s} value={s} className="capitalize">{s === 'all' ? 'Any severity' : s}</SelectItem>)}</SelectContent>
        </Select>
        {detect.error && <span className="text-bad">{(detect.error as Error).message}</span>}
        {detect.data && <span className="text-muted-foreground">{detect.data.incidents.length} incident(s) found</span>}
      </div>
      {list.isLoading && <Loading label="Loading incidents" />}
      {list.error && <ErrorState error={list.error} retry={() => list.refetch()} />}
      {list.data && list.data.items.length === 0 && (
        <EmptyState
          title="No incidents"
          hint="Start the laboratory and inject a fault, load a recorded incident with `make seed-recorded`, or adjust the filters."
          action={<Link to="/laboratory" className="text-info hover:underline">Open the laboratory</Link>}
        />
      )}
      {list.data && list.data.items.length > 0 && (
        <>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="pl-6">Incident</TableHead><TableHead>Severity</TableHead><TableHead>Status</TableHead>
                <TableHead>Affected services</TableHead><TableHead>Window</TableHead><TableHead>Detected</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {list.data.items.map((i) => (
                <TableRow key={i.incidentId} className="cursor-pointer" onClick={() => nav(`/incidents/${i.incidentId}`)}>
                  <TableCell className="max-w-[360px] pl-6">
                    <Link to={`/incidents/${i.incidentId}`} className="block truncate font-medium hover:underline">{i.title}</Link>
                    <Mono className="text-muted-foreground">{i.incidentId}</Mono>
                    {i.origin !== 'lab' && <span className="ml-2 rounded bg-muted px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-muted-foreground">{i.origin === 'recorded' ? 'recorded' : i.origin}</span>}
                  </TableCell>
                  <TableCell><SeverityBadge severity={i.severity} /></TableCell>
                  <TableCell><IncidentStatusBadge status={i.status} /></TableCell>
                  <TableCell className="max-w-[260px] truncate"><Mono>{i.affectedServices.join(', ')}</Mono></TableCell>
                  <TableCell className="tabular">{windowDuration(i.window)}</TableCell>
                  <TableCell className="tabular text-muted-foreground">{fmtDateTime(i.detectedAt)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          <div className="flex items-center justify-between px-6 py-3 text-muted-foreground">
            <span className="tabular">{offset + 1}–{Math.min(offset + PAGE, list.data.total)} of {list.data.total}</span>
            <div className="flex gap-2">
              <Button size="sm" variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</Button>
              <Button size="sm" variant="outline" disabled={offset + PAGE >= list.data.total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
            </div>
          </div>
        </>
      )}
    </>
  )
}
