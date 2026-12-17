import { useState } from 'react'
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { clock } from '../api.js'

export default function TelemetryChart({ data, metrics }) {
  const [metric, setMetric] = useState(metrics[0]?.key)
  const active = metrics.find((m) => m.key === metric) || metrics[0]
  if (!active) return null

  return (
    <div className="chart">
      <div className="chips" role="tablist">
        {metrics.map((m) => (
          <button key={m.key} role="tab" aria-selected={m.key === active.key}
            className={m.key === active.key ? 'chip active' : 'chip'} onClick={() => setMetric(m.key)}>
            {m.key.replace(/_/g, ' ')}
          </button>
        ))}
      </div>
      {data.length < 2 ? (
        <div className="empty chart-empty">Waiting for readings…</div>
      ) : (
        <ResponsiveContainer width="100%" height={220}>
          <LineChart data={data} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
            <CartesianGrid stroke="var(--grid)" vertical={false} />
            <XAxis dataKey="ts" type="number" domain={['dataMin', 'dataMax']} tickFormatter={clock}
              stroke="var(--muted)" fontSize={11} tickLine={false} minTickGap={40} />
            <YAxis domain={['auto', 'auto']} stroke="var(--muted)" fontSize={11} tickLine={false} axisLine={false} width={48}
              tickFormatter={(v) => (Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(1)}k` : v)} />
            <Tooltip
              contentStyle={{ background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: 8, fontSize: 12 }}
              labelFormatter={clock}
              formatter={(v) => [`${v} ${active.unit}`, active.key.replace(/_/g, ' ')]} />
            <Line type="monotone" dataKey={active.key} stroke="var(--accent)" strokeWidth={2} dot={false} isAnimationActive={false} />
          </LineChart>
        </ResponsiveContainer>
      )}
    </div>
  )
}
