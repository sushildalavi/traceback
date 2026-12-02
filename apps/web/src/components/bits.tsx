import { AlertTriangle, Loader2, SearchX } from 'lucide-react'
import type { ReactNode } from 'react'
import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'
import type { HypothesisStatus, IncidentStatus, Severity } from '@/lib/types'

const dot = {
  ok: 'bg-ok', warn: 'bg-warn', bad: 'bg-bad', info: 'bg-info', idle: 'bg-muted-foreground/50',
} as const

export function StatusDot({ tone, pulse }: { tone: keyof typeof dot; pulse?: boolean }) {
  return (
    <span className="relative inline-flex size-2 shrink-0">
      {pulse && <span className={cn('absolute inline-flex size-full animate-ping rounded-full opacity-60', dot[tone])} />}
      <span className={cn('relative inline-flex size-2 rounded-full', dot[tone])} />
    </span>
  )
}

const sevTone: Record<Severity, string> = {
  low: 'text-muted-foreground', medium: 'text-info', high: 'text-warn', critical: 'text-bad',
}
export const SeverityBadge = ({ severity }: { severity: Severity }) => (
  <Badge variant="outline" className={cn('gap-1.5 font-medium capitalize', sevTone[severity])}>
    <StatusDot tone={severity === 'critical' ? 'bad' : severity === 'high' ? 'warn' : severity === 'medium' ? 'info' : 'idle'} />
    {severity}
  </Badge>
)

const statusTone: Record<IncidentStatus, 'ok' | 'warn' | 'bad' | 'info' | 'idle'> = {
  open: 'warn', investigating: 'info', diagnosed: 'ok', abstained: 'idle', closed: 'idle',
}
export const IncidentStatusBadge = ({ status }: { status: IncidentStatus }) => (
  <Badge variant="outline" className="gap-1.5 font-medium capitalize">
    <StatusDot tone={statusTone[status]} pulse={status === 'investigating'} />
    {status}
  </Badge>
)

const hypTone: Record<HypothesisStatus, string> = {
  proposed: 'text-muted-foreground', investigating: 'text-info', supported: 'text-ok',
  contradicted: 'text-bad', inconclusive: 'text-warn', selected: 'text-ok',
}
export const HypothesisStatusBadge = ({ status }: { status: HypothesisStatus }) => (
  <Badge variant="outline" className={cn('font-medium capitalize', hypTone[status])}>{status}</Badge>
)

export const Mono = ({ children, className }: { children: ReactNode; className?: string }) => (
  <span className={cn('font-mono text-[12px]', className)}>{children}</span>
)

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <header className="flex items-end justify-between gap-4 border-b px-6 py-4">
      <div className="min-w-0">
        <h1 className="truncate text-[17px] font-semibold tracking-tight">{title}</h1>
        {subtitle && <p className="mt-0.5 text-muted-foreground">{subtitle}</p>}
      </div>
      {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
    </header>
  )
}

export function Panel({ title, aside, children, className }: { title?: string; aside?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={cn('rounded-lg border bg-card', className)}>
      {title && (
        <div className="flex items-center justify-between border-b px-3.5 py-2">
          <h2 className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">{title}</h2>
          {aside}
        </div>
      )}
      {children}
    </section>
  )
}

export const Loading = ({ label = 'Loading' }: { label?: string }) => (
  <div role="status" className="flex items-center gap-2 p-6 text-muted-foreground">
    <Loader2 className="size-4 animate-spin" /> {label}…
  </div>
)

export function ErrorState({ error, retry }: { error: Error; retry?: () => void }) {
  return (
    <div role="alert" className="m-6 flex items-start gap-3 rounded-lg border border-bad/40 bg-bad/5 p-4">
      <AlertTriangle className="mt-0.5 size-4 text-bad" />
      <div className="min-w-0">
        <p className="font-medium">Request failed</p>
        <p className="text-muted-foreground">{error.message}</p>
        {retry && <button onClick={retry} className="mt-2 text-info underline-offset-2 hover:underline">Retry</button>}
      </div>
    </div>
  )
}

export function EmptyState({ title, hint, action }: { title: string; hint?: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-2 px-6 py-12 text-center">
      <SearchX className="size-5 text-muted-foreground" />
      <p className="font-medium">{title}</p>
      {hint && <p className="max-w-md text-muted-foreground">{hint}</p>}
      {action}
    </div>
  )
}
