import { useMemo, useState } from 'react'
import { TYPE_LABEL, timeAgo } from '../api.js'

function summary(d) {
  const t = d.last_telemetry
  if (!t) return '—'
  switch (d.type) {
    case 'temperature_sensor': return `${t.temperature} °C · ${t.humidity}% · batt ${Math.round(t.battery)}%`
    case 'smart_meter': return `${t.power_kw} kW · ${t.voltage} V${t.relay_closed ? '' : ' · OFF'}`
    case 'industrial_controller': return `${t.state} · ${t.speed_rpm} rpm · ${t.motor_temp} °C`
    default: return ''
  }
}

export default function DeviceTable({ devices, selected, onSelect }) {
  const [q, setQ] = useState('')
  const [type, setType] = useState('')
  const [status, setStatus] = useState('')

  const rows = useMemo(() => devices
    .filter((d) => !type || d.type === type)
    .filter((d) => !status || (status === 'online' ? d.online : status === 'offline' ? !d.online : d.active_alerts > 0))
    .filter((d) => !q || `${d.name} ${d.id}`.toLowerCase().includes(q.toLowerCase()))
    .sort((a, b) => (b.active_alerts > 0) - (a.active_alerts > 0) || a.name.localeCompare(b.name)),
  [devices, q, type, status])

  return (
    <section className="panel table-panel">
      <div className="filters">
        <input placeholder="Search name or ID…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search devices" />
        <select value={type} onChange={(e) => setType(e.target.value)} aria-label="Filter by type">
          <option value="">All types</option>
          {Object.entries(TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Filter by status">
          <option value="">Any status</option>
          <option value="online">Online</option>
          <option value="offline">Offline</option>
          <option value="alerts">With alerts</option>
        </select>
        <span className="muted">{rows.length} / {devices.length}</span>
      </div>
      <div className="table-wrap">
        <table>
          <thead>
            <tr><th>Status</th><th>Device</th><th>Type</th><th>Latest reading</th><th>Last seen</th><th>Alerts</th></tr>
          </thead>
          <tbody>
            {rows.map((d) => (
              <tr key={d.id} className={selected === d.id ? 'selected' : ''} onClick={() => onSelect(d.id)}>
                <td><span className={`dot ${d.online ? 'ok' : 'bad'}`} /> {d.online ? 'Online' : 'Offline'}</td>
                <td><div className="strong">{d.name}</div><div className="muted mono">{d.id}</div></td>
                <td>{TYPE_LABEL[d.type] || d.type}</td>
                <td className="mono">{summary(d)}</td>
                <td className="muted">{timeAgo(d.last_seen)}</td>
                <td>{d.active_alerts ? <span className={`badge ${d.alert_level}`}>{d.active_alerts}</span> : <span className="muted">—</span>}</td>
              </tr>
            ))}
            {!rows.length && <tr><td colSpan={6} className="empty">No devices match. Start the simulator or add a device.</td></tr>}
          </tbody>
        </table>
      </div>
    </section>
  )
}
