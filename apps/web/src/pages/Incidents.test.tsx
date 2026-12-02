import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Incidents } from './Incidents'

const incident = {
  incidentId: 'inc_abc', title: 'Elevated checkout errors', window: { start: '2026-01-01T00:00:00Z', end: '2026-01-01T00:04:00Z' },
  affectedServices: ['checkout', 'gateway'], severity: 'high', status: 'open', detectedAt: '2026-01-01T00:05:00Z', origin: 'lab', telemetryRef: null, symptoms: [],
}

function mockFetch(body: unknown, status = 200) {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })))
}
const renderPage = () =>
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><Incidents /></MemoryRouter></QueryClientProvider>)

describe('Incidents page', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('lists incidents with severity and affected services', async () => {
    mockFetch({ items: [incident], total: 1, limit: 20, offset: 0 })
    renderPage()
    expect(await screen.findByText('Elevated checkout errors')).toBeInTheDocument()
    expect(screen.getByText('checkout, gateway')).toBeInTheDocument()
    expect(screen.getByText('high')).toBeInTheDocument()
  })

  it('shows an actionable empty state', async () => {
    mockFetch({ items: [], total: 0, limit: 20, offset: 0 })
    renderPage()
    expect(await screen.findByText('No incidents')).toBeInTheDocument()
  })

  it('surfaces API errors instead of an empty table', async () => {
    mockFetch({ error: { code: 'internalError', message: 'Unexpected server error' } }, 500)
    renderPage()
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Unexpected server error'))
  })
})
