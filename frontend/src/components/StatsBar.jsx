export default function StatsBar({ stats }) {
  const s = stats || {}
  const tiles = [
    { label: 'Devices', value: s.total ?? '—' },
    { label: 'Online', value: s.online ?? '—', tone: 'ok' },
    { label: 'Offline', value: s.offline ?? '—', tone: s.offline ? 'bad' : '' },
    { label: 'Critical alerts', value: s.alerts?.critical ?? '—', tone: s.alerts?.critical ? 'bad' : '' },
    { label: 'Warnings', value: s.alerts?.warning ?? '—', tone: s.alerts?.warning ? 'warn' : '' },
    { label: 'Readings / min', value: s.msgs_per_min ?? '—' },
  ]
  return (
    <section className="stats">
      {tiles.map((t) => (
        <div key={t.label} className={`stat ${t.tone || ''}`}>
          <div className="stat-value">{t.value}</div>
          <div className="stat-label">{t.label}</div>
        </div>
      ))}
    </section>
  )
}
