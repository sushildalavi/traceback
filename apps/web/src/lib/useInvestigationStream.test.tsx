import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useInvestigationStream } from './useInvestigationStream'

class FakeSource {
  static last: FakeSource
  listeners = new Map<string, ((e: MessageEvent) => void)[]>()
  onopen: (() => void) | null = null
  onerror: (() => void) | null = null
  closed = false
  url: string
  constructor(url: string) {
    this.url = url
    FakeSource.last = this
  }
  addEventListener(kind: string, fn: (e: MessageEvent) => void) {
    this.listeners.set(kind, [...(this.listeners.get(kind) ?? []), fn])
  }
  close() {
    this.closed = true
  }
  emit(kind: string, data: unknown) {
    this.listeners.get(kind)?.forEach((fn) => fn({ data: JSON.stringify(data) } as MessageEvent))
  }
}

const ev = (sequence: number) => ({ investigationId: 'inv_1', sequence, kind: 'action', summary: `s${sequence}`, data: {}, timestamp: '2026-01-01T00:00:00Z' })

describe('useInvestigationStream', () => {
  beforeEach(() => vi.stubGlobal('EventSource', FakeSource))
  afterEach(() => vi.unstubAllGlobals())

  it('ignores replayed events after a reconnect', () => {
    const { result } = renderHook(() => useInvestigationStream('inv_1'))
    act(() => { FakeSource.last.emit('action', ev(1)); FakeSource.last.emit('action', ev(2)) })
    act(() => { FakeSource.last.onerror?.() })
    expect(result.current.status).toBe('reconnecting')
    act(() => { FakeSource.last.onopen?.(); FakeSource.last.emit('action', ev(2)); FakeSource.last.emit('action', ev(3)) })
    expect(result.current.events.map((e) => e.sequence)).toEqual([1, 2, 3])
    expect(result.current.status).toBe('live')
  })

  it('closes the connection when the server ends the stream', () => {
    const { result } = renderHook(() => useInvestigationStream('inv_1'))
    act(() => FakeSource.last.emit('end', { stage: 'completed' }))
    expect(result.current.status).toBe('ended')
    expect(FakeSource.last.closed).toBe(true)
  })
})
