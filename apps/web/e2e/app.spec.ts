import { expect, test } from '@playwright/test'
import { json, mockApi } from './fixtures'

test('overview shows live service health and telemetry availability', async ({ page }) => {
  await mockApi(page)
  await page.goto('/')
  await expect(page.getByText('payment').first()).toBeVisible()
  await expect(page.getByText('degraded').or(page.getByText('30.0%'))).toBeVisible()
  await expect(page.getByText('unavailable').first()).toBeVisible() // logs are unavailable in the fixture
})

test('incident navigation: list to detail', async ({ page }) => {
  await mockApi(page)
  await page.goto('/incidents')
  await page.getByRole('link', { name: /Degradation detected/ }).first().click()
  await expect(page).toHaveURL(/\/incidents\/inc_test01$/)
  await expect(page.getByRole('button', { name: /Start investigation/ })).toBeVisible()
})

test('starting an investigation navigates to the workspace', async ({ page }) => {
  let started = false
  await mockApi(page, {
    '**/api/v1/incidents/inc_test01/investigations': (r) => { started = true; return json(r, { investigationId: 'inv_test01', created: true }, 202) },
    '**/api/v1/investigations?*': (r) => json(r, { items: [], total: 0, limit: 25, offset: 0 }),
  })
  await page.goto('/incidents/inc_test01')
  await page.getByRole('button', { name: /Start investigation/ }).click()
  await expect(page).toHaveURL(/investigations\/inv_test01$/)
  expect(started).toBe(true)
})

test('workspace shows ranking, hypotheses, live events and the diagnosis', async ({ page }) => {
  await mockApi(page)
  await page.goto('/incidents/inc_test01/investigations/inv_test01')
  await expect(page.getByText('Probable root cause:')).toBeVisible()
  await expect(page.getByText('Competing hypotheses')).toBeVisible()
  await expect(page.getByText('Checkout is a propagation victim')).toBeVisible()
  await expect(page.getByText('not a calibrated probability')).toBeVisible()
  await page.getByRole('tab', { name: /Events/ }).click()
  await expect(page.getByText('getAnomalousMetrics: 3 anomalous metric(s)')).toBeVisible()
  await page.getByRole('button', { name: /^1 payment/ }).click() // expands "why this service ranks here"
  await expect(page.getByText('Why this service ranks here')).toBeVisible()
})

test('clicking a citation opens the evidence record', async ({ page }) => {
  await mockApi(page)
  await page.goto('/incidents/inc_test01/investigations/inv_test01')
  await page.getByRole('button', { name: 'Open evidence ev_aaaa1111bbbb2222' }).first().click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByText('payment latencyP95Ms rose from 49 ms to 2400 ms')).toBeVisible()
  await expect(dialog.getByText('getAnomalousMetrics')).toBeVisible()
})

test('markdown report export downloads a file', async ({ page }) => {
  await mockApi(page)
  await page.goto('/incidents/inc_test01/investigations/inv_test01')
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Markdown' }).click()
  expect((await download).suggestedFilename()).toBe('inv_test01.md')
})

test('evidence explorer deep link selects the record', async ({ page }) => {
  await mockApi(page)
  await page.goto('/incidents/inc_test01/evidence?e=ev_aaaa1111bbbb2222')
  await expect(page.getByText('latencyP95Ms/payment')).toBeVisible()
})

test('laboratory explains why controls are disabled', async ({ page }) => {
  await mockApi(page)
  await page.goto('/laboratory')
  await expect(page.getByRole('heading', { name: 'Laboratory' })).toBeVisible()
  await expect(page.getByText('Laboratory controls are disabled').first()).toBeVisible()
  await expect(page.getByText('Isolated lab')).toBeVisible()
})

test('laboratory runs a scenario when enabled', async ({ page }) => {
  let ran = ''
  await mockApi(page, {
    '**/api/v1/lab/status': (r) => json(r, { enabled: true, reachable: true, scenarios: [{ id: 'downstreamLatency', title: 'downstreamLatency', description: 'Payment becomes slow' }], run: null, note: null }),
    '**/api/v1/lab/scenarios/downstreamLatency/start': (r) => { ran = 'downstreamLatency'; return json(r, { runId: 'run_x', scenarioId: 'downstreamLatency', phase: 'resetting' }, 202) },
  })
  await page.goto('/laboratory')
  await page.getByRole('button', { name: 'Run', exact: true }).click()
  await expect.poll(() => ran).toBe('downstreamLatency')
})

test('empty states and API errors are explained', async ({ page }) => {
  await mockApi(page, { '**/api/v1/incidents?*': (r) => json(r, { items: [], total: 0, limit: 20, offset: 0 }), '**/api/v1/evaluations': (r) => json(r, []) })
  await page.goto('/incidents')
  await expect(page.getByText('No incidents')).toBeVisible()
  await page.goto('/evaluation')
  await expect(page.getByText('No benchmark runs yet')).toBeVisible()
  await mockApi(page, { '**/api/v1/incidents?*': (r) => json(r, { error: { code: 'internalError', message: 'Unexpected server error' } }, 500) })
  await page.goto('/incidents')
  await expect(page.getByRole('alert')).toContainText('Unexpected server error')
})

test('layout stays usable on a phone viewport', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 })
  await mockApi(page)
  await page.goto('/incidents/inc_test01/investigations/inv_test01')
  await expect(page.getByText('Probable root cause:')).toBeVisible()
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow).toBeLessThanOrEqual(1)
})
