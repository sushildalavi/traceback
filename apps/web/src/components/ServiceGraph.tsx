import cytoscape from 'cytoscape'
import { useEffect, useRef } from 'react'
import type { CandidateScore, Topology } from '@/lib/types'

interface Props {
  topology: Topology
  ranking?: CandidateScore[]
  selected?: string | null
  onSelect?: (service: string) => void
}

/** Read a theme colour as rgb(): Cytoscape cannot parse the oklch() values the theme defines. */
const css = (name: string) => {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  const ctx = document.createElement('canvas').getContext('2d', { willReadFrequently: true })
  if (!value || !ctx) return value
  ctx.fillStyle = value
  ctx.fillRect(0, 0, 1, 1)
  const [r, g, b, a] = ctx.getImageData(0, 0, 1, 1).data
  return a === 255 ? `rgb(${r}, ${g}, ${b})` : `rgba(${r}, ${g}, ${b}, ${(a / 255).toFixed(3)})`
}

/** Service dependency graph. Edge width follows traffic, colour follows error rate; ranked
 *  candidates get a ring whose weight tracks their rank (a ranking, not a probability). */
export function ServiceGraph({ topology, ranking = [], selected, onSelect }: Props) {
  const host = useRef<HTMLDivElement>(null)
  const cy = useRef<cytoscape.Core | null>(null)
  const onSelectRef = useRef(onSelect)
  useEffect(() => {
    onSelectRef.current = onSelect
  })

  useEffect(() => {
    if (!host.current) return
    const fg = css('--foreground'), muted = css('--muted-foreground'), card = css('--card'), border = css('--border')
    const bad = css('--bad'), ok = css('--ok'), warn = css('--warn'), accent = css('--accent-line')
    const maxReq = Math.max(1, ...topology.edges.map((e) => e.requestCount))
    const rankOf = new Map(ranking.map((r) => [r.service, r.rank]))

    cy.current?.destroy()
    cy.current = cytoscape({
      container: host.current,
      elements: [
        ...topology.nodes.map((n) => ({
          data: { id: n.id, label: n.id, kind: n.kind, errorRate: n.errorRate, anomalous: n.anomalous, rank: rankOf.get(n.id) ?? 0 },
        })),
        ...topology.edges.map((e) => ({
          data: { id: `${e.source}>${e.target}`, source: e.source, target: e.target, weight: 1 + 4 * (e.requestCount / maxReq), errorRate: e.errorRate },
        })),
      ],
      layout: { name: 'breadthfirst', directed: true, spacingFactor: 1.15, padding: 16 },
      minZoom: 0.4,
      maxZoom: 2.5,
      style: [
        {
          selector: 'node',
          style: {
            label: 'data(label)', 'font-size': 11, 'font-family': 'Geist Variable, sans-serif', color: fg,
            'text-valign': 'bottom', 'text-margin-y': 5, 'background-color': card, 'border-width': 1.5, 'border-color': border,
            width: 30, height: 30,
          },
        },
        { selector: 'node[kind = "database"]', style: { shape: 'barrel' } },
        { selector: 'node[kind = "external"]', style: { shape: 'diamond' } },
        { selector: 'node[?anomalous]', style: { 'border-color': warn, 'border-width': 2.5 } },
        { selector: 'node[errorRate > 0.05]', style: { 'border-color': bad } },
        { selector: 'node[rank = 1]', style: { 'border-color': bad, 'border-width': 4, width: 38, height: 38 } },
        { selector: 'node[rank = 2], node[rank = 3]', style: { 'border-width': 3 } },
        { selector: 'node:selected', style: { 'underlay-color': accent, 'underlay-opacity': 0.25, 'underlay-padding': 7 } },
        {
          selector: 'edge',
          style: {
            width: 'data(weight)', 'curve-style': 'bezier', 'target-arrow-shape': 'triangle', 'line-color': muted,
            'target-arrow-color': muted, opacity: 0.55, 'arrow-scale': 0.9,
          },
        },
        { selector: 'edge[errorRate > 0.05]', style: { 'line-color': bad, 'target-arrow-color': bad, opacity: 0.9 } },
        { selector: 'edge[errorRate = 0]', style: { 'line-color': ok, 'target-arrow-color': ok, opacity: 0.4 } },
      ],
    })
    cy.current.on('tap', 'node', (evt) => onSelectRef.current?.(evt.target.id()))
    return () => cy.current?.destroy()
  }, [topology, ranking])

  useEffect(() => {
    cy.current?.nodes().unselect()
    if (selected) cy.current?.getElementById(selected).select()
  }, [selected])

  return (
    <div
      ref={host}
      role="img"
      aria-label={`Service dependency graph with ${topology.nodes.length} nodes and ${topology.edges.length} edges`}
      className="h-full min-h-[280px] w-full"
    />
  )
}
