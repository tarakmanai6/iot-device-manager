import { useEffect, useState } from 'react'
import { api, clock, timeAgo, TYPE_LABEL } from '../api.js'
import TelemetryChart from './TelemetryChart.jsx'
import CommandPanel from './CommandPanel.jsx'

const STATUS_CLASS = { ok: 'ok', failed: 'bad', timeout: 'warn', sent: '' }

export default function DeviceDetail({ device, typeInfo, subscribe, onClose, notify }) {
  const [history, setHistory] = useState([])
  const [commands, setCommands] = useState([])
  const [alerts, setAlerts] = useState([])
  const [rejected, setRejected] = useState([])
  const [minutes, setMinutes] = useState(15)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [lastHeartbeat, setLastHeartbeat] = useState(device.last_heartbeat)

  const refreshSide = () => {
    api.commands(device.id).then(setCommands)
    fetch(`/api/alerts?active=false&device_id=${device.id}&limit=10`).then((r) => r.json()).then(setAlerts)
    api.rejected(device.id).then(setRejected)
  }

  useEffect(() => { api.telemetry(device.id, minutes).then(setHistory) }, [device.id, minutes])
  useEffect(refreshSide, [device.id])

  useEffect(() => subscribe(({ kind, data }) => {
    if (kind === 'telemetry' && data.device_id === device.id) {
      setHistory((h) => [...h, data.data].slice(-2000))
    } else if (kind === 'command' && data.device_id === device.id) {
      setCommands((c) => [data, ...c.filter((x) => x.cmd_id !== data.cmd_id)].slice(0, 20))
      if (data.status === 'failed') notify(`${data.command}: ${data.message}`, true)
      if (data.status === 'timeout') notify(`${data.command}: no response from device`, true)
    } else if (kind === 'alert' && data.device_id === device.id) {
      refreshSide()
    } else if (kind === 'heartbeat' && data.device_id === device.id) {
      setLastHeartbeat(data.ts)
    }
  }), [device.id, subscribe])

  const t = device.last_telemetry || {}
  const metrics = typeInfo?.metrics || []

  const send = async (command, params) => {
    try {
      await api.sendCommand(device.id, command, params)
    } catch (e) { notify(e.message, true) }
  }

  const remove = async () => {
    try {
      await api.decommission(device.id)
      notify(`${device.name} decommissioned`)
      onClose()
    } catch (e) { notify(e.message, true) }
  }

  return (
    <aside className="panel detail">
      <div className="detail-head">
        <div>
          <h2>{device.name}</h2>
          <div className="muted mono">{device.id} · {TYPE_LABEL[device.type]} · fw {device.fw}</div>
        </div>
        <button className="icon-btn" onClick={onClose} aria-label="Close">✕</button>
      </div>

      <div className="meta">
        <span className={`pill ${device.online ? 'ok' : 'bad'}`}>{device.online ? 'Online' : 'Offline'}</span>
        <span className="muted">Last seen {timeAgo(device.last_seen)}</span>
        {device.type === 'industrial_controller' && <span className="muted">Heartbeat {timeAgo(lastHeartbeat)}</span>}
        <span className="muted">Every {device.interval_s}s</span>
      </div>

      <div className="metric-grid">
        {metrics.map((m) => (
          <div className="metric" key={m.key}>
            <div className="metric-value">{t[m.key] ?? '—'}<span className="unit"> {m.unit}</span></div>
            <div className="metric-label">{m.key.replace(/_/g, ' ')}</div>
          </div>
        ))}
        {'state' in t && (
          <div className={`metric ${t.state === 'FAULT' ? 'bad' : ''}`}>
            <div className="metric-value">{t.state}</div>
            <div className="metric-label">state{t.error_code ? ` · ${t.error_code}` : ''}</div>
          </div>
        )}
        {'relay_closed' in t && (
          <div className="metric"><div className="metric-value">{t.relay_closed ? 'ON' : 'OFF'}</div><div className="metric-label">supply</div></div>
        )}
      </div>

      <div className="section-head">
        <h3>Telemetry</h3>
        <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} aria-label="Time range">
          <option value={5}>5 min</option><option value={15}>15 min</option>
          <option value={60}>1 hour</option><option value={360}>6 hours</option>
        </select>
      </div>
      <TelemetryChart data={history} metrics={metrics} />

      <h3>Remote commands</h3>
      <CommandPanel commands={typeInfo?.commands || []} disabled={!device.online} onSend={send} />

      <h3>Command history</h3>
      <ul className="list">
        {commands.map((c) => (
          <li key={c.cmd_id}>
            <span className={`badge ${STATUS_CLASS[c.status]}`}>{c.status}</span>
            <span className="mono">{c.command}{Object.keys(c.params || {}).length ? ` ${JSON.stringify(c.params)}` : ''}</span>
            <span className="muted grow">{c.message}</span>
            <span className="muted">{clock(c.sent_at)}</span>
          </li>
        ))}
        {!commands.length && <li className="muted">No commands sent yet.</li>}
      </ul>

      <h3>Alerts</h3>
      <ul className="list">
        {alerts.map((a) => (
          <li key={a.id}>
            <span className={`badge ${a.resolved_at ? '' : a.severity}`}>{a.resolved_at ? 'resolved' : a.severity}</span>
            <span className="grow">{a.message}</span>
            <span className="muted">{clock(a.started_at)}</span>
          </li>
        ))}
        {!alerts.length && <li className="muted">No alerts.</li>}
      </ul>

      {rejected.length > 0 && (
        <>
          <h3>Rejected messages</h3>
          <ul className="list">
            {rejected.map((r) => (
              <li key={r.id} className="col">
                <span className="bad-text">{r.error}</span>
                <code className="muted">{r.payload}</code>
              </li>
            ))}
          </ul>
        </>
      )}

      <div className="danger-zone">
        {confirmDelete ? (
          <>
            <span>Remove this device and its history?</span>
            <button className="btn danger" onClick={remove}>Yes, decommission</button>
            <button className="btn" onClick={() => setConfirmDelete(false)}>Cancel</button>
          </>
        ) : (
          <button className="btn ghost-danger" onClick={() => setConfirmDelete(true)}>Decommission device</button>
        )}
      </div>
    </aside>
  )
}
