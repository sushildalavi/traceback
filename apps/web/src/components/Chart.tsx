import { BarChart, LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, MarkAreaComponent, MarkLineComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { useEffect, useRef } from 'react'

echarts.use([LineChart, BarChart, GridComponent, TooltipComponent, LegendComponent, MarkAreaComponent, MarkLineComponent, CanvasRenderer])

export const palette = ['#5b8def', '#e0a43a', '#4fb286', '#c96f9f', '#8f7be0', '#d9665a']

const css = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim()

/** Thin ECharts wrapper: theme-aware axis colours, resize with container, dispose on unmount. */
export function Chart({ option, height = 220, label }: { option: echarts.EChartsCoreOption; height?: number; label: string }) {
  const ref = useRef<HTMLDivElement>(null)
  const chart = useRef<echarts.ECharts | null>(null)

  useEffect(() => {
    if (!ref.current) return
    chart.current = echarts.init(ref.current)
    const observer = new ResizeObserver(() => chart.current?.resize())
    observer.observe(ref.current)
    return () => {
      observer.disconnect()
      chart.current?.dispose()
    }
  }, [])

  useEffect(() => {
    const muted = css('--muted-foreground') || '#888'
    const line = css('--border') || '#ddd'
    chart.current?.setOption(
      {
        color: palette,
        animation: false,
        textStyle: { fontFamily: 'Geist Variable, sans-serif', color: muted },
        grid: { left: 44, right: 12, top: 24, bottom: 24 },
        tooltip: { trigger: 'axis', confine: true },
        xAxis: { axisLine: { lineStyle: { color: line } }, axisLabel: { color: muted } },
        yAxis: { splitLine: { lineStyle: { color: line, opacity: 0.6 } }, axisLabel: { color: muted } },
        ...option,
      },
      true,
    )
  }, [option])

  return <div ref={ref} role="img" aria-label={label} style={{ height }} />
}
