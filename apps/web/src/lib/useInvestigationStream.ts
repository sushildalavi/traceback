import { useEffect, useRef, useState } from 'react'
import type { InvestigationEvent } from './types'

export type StreamStatus = 'connecting' | 'live' | 'reconnecting' | 'ended'

/**
 * Subscribes to the persisted event log. EventSource resends Last-Event-ID on reconnect and the server
 * replays everything after it, so a refreshed page or dropped connection never loses history.
 */
export function useInvestigationStream(investigationId: string | undefined, onEvent?: (e: InvestigationEvent) => void) {
  // Events are tagged with their investigation so switching investigations never shows stale rows.
  const [stored, setStored] = useState<{ id?: string; events: InvestigationEvent[] }>({ events: [] })
  const [status, setStatus] = useState<StreamStatus>('connecting')
  const seen = useRef(new Set<number>())
  const handler = useRef(onEvent)
  useEffect(() => {
    handler.current = onEvent
  })

  useEffect(() => {
    if (!investigationId) return
    seen.current = new Set()
    const source = new EventSource(`/api/v1/investigations/${investigationId}/events`)
    const push = (raw: MessageEvent) => {
      const event = JSON.parse(raw.data) as InvestigationEvent
      if (seen.current.has(event.sequence)) return
      seen.current.add(event.sequence)
      setStored((prev) => ({ id: investigationId, events: [...(prev.id === investigationId ? prev.events : []), event] }))
      handler.current?.(event)
    }
    const kinds = ['stage', 'ranking', 'hypothesis', 'hypothesisUpdate', 'action', 'evidence', 'verification', 'diagnosis', 'warning', 'error', 'cancelled', 'completed']
    kinds.forEach((k) => source.addEventListener(k, push as EventListener))
    source.onopen = () => setStatus('live')
    source.onerror = () => setStatus((s) => (s === 'ended' ? s : 'reconnecting'))
    source.addEventListener('end', () => {
      setStatus('ended')
      source.close()
    })
    return () => source.close()
  }, [investigationId])

  return { events: stored.id === investigationId ? stored.events : [], status }
}
