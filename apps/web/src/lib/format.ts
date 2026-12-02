export const fmtTime = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleTimeString([], { hour12: false }) : '—'

export const fmtDateTime = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleString([], { hour12: false, month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—'

export const fmtDuration = (seconds: number) =>
  seconds < 90 ? `${seconds.toFixed(0)}s` : `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`

export const fmtPct = (v: number | null | undefined, digits = 1) => (v == null ? '—' : `${(v * 100).toFixed(digits)}%`)

export const fmtMs = (v: number | null | undefined) => (v == null ? '—' : v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${v.toFixed(0)} ms`)

export const shortId = (id: string) => (id.length > 12 ? `${id.slice(0, 10)}…` : id)

export function windowDuration(w: { start: string; end: string }) {
  return fmtDuration((new Date(w.end).getTime() - new Date(w.start).getTime()) / 1000)
}
