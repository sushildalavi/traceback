import { describe, expect, it } from 'vitest'
import { fmtDuration, fmtMs, fmtPct, windowDuration } from './format'

describe('format', () => {
  it('formats durations in seconds then minutes', () => {
    expect(fmtDuration(42)).toBe('42s')
    expect(fmtDuration(125)).toBe('2m 5s')
  })
  it('renders missing values as an em dash instead of zero', () => {
    expect(fmtPct(null)).toBe('—')
    expect(fmtMs(undefined)).toBe('—')
    expect(fmtPct(0)).toBe('0.0%')
  })
  it('switches latency units at one second', () => {
    expect(fmtMs(850)).toBe('850 ms')
    expect(fmtMs(2500)).toBe('2.50 s')
  })
  it('measures an incident window', () => {
    expect(windowDuration({ start: '2026-01-01T00:00:00Z', end: '2026-01-01T00:03:00Z' })).toBe('3m 0s')
  })
})
