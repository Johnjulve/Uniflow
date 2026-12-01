import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { formatCurrency } from '@/lib/utils'
import { fetchDashboardTrend, type TrendMetric } from '@/modules/reports/api'

export function DashboardTrend() {
  const [metric, setMetric] = useState<TrendMetric>('revenue')
  const [days, setDays] = useState(30)
  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['reports', 'trend', metric, days],
    queryFn: () => fetchDashboardTrend(metric, days),
    staleTime: 30000,
  })
  const values = data?.points.map(point => Number(point.value)) ?? []
  const max = Math.max(...values, 1)
  const path = values.map((value, index) => `${index === 0 ? 'M' : 'L'} ${40 + index * 740 / Math.max(values.length - 1, 1)} ${170 - value / max * 145}`).join(' ')
  const label = metric === 'revenue' ? 'Realized revenue' : 'Stock movement entries'
  const formatValue = (value: number) => metric === 'revenue' ? formatCurrency(value) : value.toLocaleString()

  return (
    <Card>
      <CardHeader className="gap-4 sm:flex-row sm:items-start sm:justify-between sm:space-y-0">
        <div className="space-y-1.5">
          <CardTitle className="text-base">Activity Trends</CardTitle>
          <CardDescription>Daily activity over the selected period.</CardDescription>
        </div>
        <div className="flex flex-wrap gap-3">
          <label className="text-xs text-slate-600">Metric
            <select value={metric} onChange={event => setMetric(event.target.value as TrendMetric)} className="ml-2 rounded-md border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700">
              <option value="revenue">Realized revenue</option>
              <option value="movements">Stock movement entries</option>
            </select>
          </label>
          <label className="text-xs text-slate-600">Period
            <select value={days} onChange={event => setDays(Number(event.target.value))} className="ml-2 rounded-md border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-700">
              <option value={30}>Last 30 days</option>
              <option value={90}>Last 90 days</option>
            </select>
          </label>
        </div>
      </CardHeader>
      <CardContent>
        <p className="mb-3 text-xs text-slate-500">{metric === 'revenue' ? 'Sales without a recorded unit sale price are excluded.' : 'Counts ledger entries; transfers create an outgoing and an incoming entry.'}</p>
        {isLoading ? <p className="py-16 text-center text-sm text-slate-500">Loading trend...</p> : isError ? (
          <div className="py-12 text-center text-sm text-rose-700" role="alert">
            <p>{error instanceof Error ? error.message : 'Failed to load dashboard trend'}</p>
            <Button variant="outline" size="sm" className="mt-3" onClick={() => refetch()}>Retry</Button>
          </div>
        ) : !data?.has_data ? <p className="py-16 text-center text-sm text-slate-500">No {metric === 'revenue' ? 'priced sales' : 'stock movements'} in this period.</p> : (
          <div>
            <div className="flex justify-between text-xs text-slate-500"><span>{label}</span><span>Peak: {formatValue(Math.max(...values))}</span></div>
            <svg className="mt-2 h-52 w-full" viewBox="0 0 800 190" preserveAspectRatio="none" role="img" aria-label={`${label} by day for the last ${days} days. Peak ${formatValue(Math.max(...values))}.`}>
              <line x1="40" x2="780" y1="170" y2="170" stroke="#cbd5e1" />
              <line x1="40" x2="780" y1="25" y2="25" stroke="#e2e8f0" strokeDasharray="4 4" />
              <path d={path} fill="none" stroke="#2563eb" strokeWidth="2.5" vectorEffect="non-scaling-stroke" />
              {data.points.map((point, index) => <circle key={point.date} cx={40 + index * 740 / Math.max(values.length - 1, 1)} cy={170 - values[index] / max * 145} r="4" fill="#2563eb"><title>{point.date}: {formatValue(values[index])}</title></circle>)}
            </svg>
            <div className="flex justify-between px-2 text-xs text-slate-500"><span>{data.points[0]?.date}</span><span>{data.points[data.points.length - 1]?.date}</span></div>
            <details className="mt-4 text-xs text-slate-600">
              <summary className="cursor-pointer">View daily values</summary>
              <div className="mt-2 max-h-48 overflow-auto">
                <table className="w-full text-left"><thead><tr><th>Date</th><th>{label}</th></tr></thead><tbody>
                  {data.points.map(point => <tr key={point.date}><td>{point.date}</td><td>{formatValue(Number(point.value))}</td></tr>)}
                </tbody></table>
              </div>
            </details>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
