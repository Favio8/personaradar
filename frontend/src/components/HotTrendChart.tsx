import ReactEChartsCore from 'echarts-for-react/lib/core'
import * as echarts from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

echarts.use([LineChart, GridComponent, TooltipComponent, CanvasRenderer])

export default function HotTrendChart({ points, times, endTime }: { points: Array<number | null>; times?: string[]; endTime?: string }) {
  const usable = points.filter((point) => point !== null).length
  if (usable < 3) return <p>历史积累中</p>
  return (
    <ReactEChartsCore
      echarts={echarts}
      style={{ height: 220 }}
      option={{
        grid: { left: 40, right: 12, top: 16, bottom: 24 },
        xAxis: { type: 'category', data: points.map((_, index) => {
          const value = times?.[index] ?? (endTime ? new Date(Math.floor(new Date(endTime).getTime() / 3600000) * 3600000 - (points.length - 1 - index) * 3600000).toISOString() : undefined)
          return value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', hour12: false }) : String(index - points.length + 1) + ' 小时'
        }) },
        yAxis: { type: 'value', scale: true },
        series: [{ type: 'line', data: points, connectNulls: false }],
        tooltip: { trigger: 'axis' },
      }}
    />
  )
}
