import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api.js'
import { useLive } from './useLive.js'
import StatsBar from './components/StatsBar.jsx'
import DeviceTable from './components/DeviceTable.jsx'
import DeviceDetail from './components/DeviceDetail.jsx'
import AlertsView from './components/AlertsView.jsx'
import EventsView from './components/EventsView.jsx'
import AddDeviceModal from './components/AddDeviceModal.jsx'

export default function App() {
  const [types, setTypes] = useState({})
  const [devices, setDevices] = useState({})
  const [stats, setStats] = useState(null)
  const [alerts, setAlerts] = useState([])
  const [events, setEvents] = useState([])
  const [selected, setSelected] = useState(null)
  const [tab, setTab] = useState('fleet')
  const [adding, setAdding] = useState(false)
  const [toast, setToast] = useState(null)
  // live streams the open device panel subscribes to
  const listeners = useRef(new Set())
  const refreshTimer = useRef(null)

  const loadDevices = useCallback(async () => {
    const list = await api.devices()
    setDevices(Object.fromEntries(list.map((d) => [d.id, d])))
  }, [])
  const loadAlerts = useCallback(async () => setAlerts(await api.alerts(true)), [])
  const loadStats = useCallback(async () => setStats(await api.stats()), [])

  // debounce: many alert events can arrive at once
  const scheduleRefresh = useCallback(() => {
    clearTimeout(refreshTimer.current)
    refreshTimer.current = setTimeout(() => { loadDevices(); loadAlerts(); loadStats() }, 400)
  }, [loadDevices, loadAlerts, loadStats])

  useEffect(() => {
    api.types().then(setTypes)
    loadDevices(); loadAlerts(); loadStats()
    api.events().then(setEvents)
    const t = setInterval(loadStats, 5000)
    return () => clearInterval(t)
  }, [loadDevices, loadAlerts, loadStats])

  const connected = useLive((msg) => {
    const { kind, data } = msg
    if (kind === 'telemetry') {
      setDevices((prev) => prev[data.device_id]
        ? { ...prev, [data.device_id]: { ...prev[data.device_id], last_telemetry: data.data, online: true, last_seen: new Date(data.data.ts * 1000).toISOString() } }
        : prev)
    } else if (kind === 'device') {
      setDevices((prev) => ({ ...prev, [data.id]: { ...prev[data.id], ...data } }))
      if (!devices[data.id]) scheduleRefresh()
    } else if (kind === 'device_removed') {
      setDevices((prev) => { const n = { ...prev }; delete n[data.id]; return n })
      setSelected((s) => (s === data.id ? null : s))
    } else if (kind === 'alert') {
      scheduleRefresh()
    } else if (kind === 'event') {
      setEvents((prev) => [data, ...prev].slice(0, 200))
    }
    listeners.current.forEach((fn) => fn(msg))
  })

  const subscribe = useCallback((fn) => {
    listeners.current.add(fn)
    return () => listeners.current.delete(fn)
  }, [])

  const notify = (text, error = false) => {
    setToast({ text, error })
    setTimeout(() => setToast(null), 3500)
  }

  const device = selected ? devices[selected] : null

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo" aria-hidden>◈</span>
          <div>
            <h1>IoT Device Manager</h1>
            <p>Virtual fleet · MQTT · FastAPI · PostgreSQL</p>
          </div>
        </div>
        <div className="topbar-right">
          <span className={`pill ${connected ? 'ok' : 'bad'}`}>{connected ? 'Live' : 'Reconnecting…'}</span>
          <span className={`pill ${stats?.mqtt_connected ? 'ok' : 'bad'}`}>MQTT {stats?.mqtt_connected ? 'up' : 'down'}</span>
          <button className="btn primary" onClick={() => setAdding(true)}>+ Add device</button>
        </div>
      </header>

      <StatsBar stats={stats} />

      <nav className="tabs">
        {[['fleet', 'Fleet'], ['alerts', `Alerts${alerts.length ? ` (${alerts.length})` : ''}`], ['events', 'Event log']].map(([k, label]) => (
          <button key={k} className={tab === k ? 'active' : ''} onClick={() => setTab(k)}>{label}</button>
        ))}
      </nav>

      <main className={`content ${tab === 'fleet' && device ? 'split' : ''}`}>
        {tab === 'fleet' && (
          <>
            <DeviceTable devices={Object.values(devices)} selected={selected} onSelect={setSelected} />
            {device && (
              <DeviceDetail
                key={device.id}
                device={device}
                typeInfo={types[device.type]}
                subscribe={subscribe}
                onClose={() => setSelected(null)}
                notify={notify}
              />
            )}
          </>
        )}
        {tab === 'alerts' && (
          <AlertsView alerts={alerts} onAck={async (id) => { await api.ackAlert(id); loadAlerts() }}
            onOpen={(id) => { setSelected(id); setTab('fleet') }} />
        )}
        {tab === 'events' && <EventsView events={events} devices={devices}
          onOpen={(id) => { if (devices[id]) { setSelected(id); setTab('fleet') } }} />}
      </main>

      {adding && (
        <AddDeviceModal types={types} onClose={() => setAdding(false)}
          onCreate={async (type, name) => {
            try {
              const r = await api.provision(type, name)
              notify(`Provisioning ${name} (${r.id})…`)
              setAdding(false)
            } catch (e) { notify(e.message, true) }
          }} />
      )}
      {toast && <div className={`toast ${toast.error ? 'error' : ''}`} role="status">{toast.text}</div>}
    </div>
  )
}
