import { clock, timeAgo, TYPE_LABEL } from '../api.js'

export default function AlertsView({ alerts, onAck, onOpen }) {
  return (
    <section className="panel">
      <div className="table-wrap">
        <table>
          <thead><tr><th>Severity</th><th>Device</th><th>Alert</th><th>Since</th><th></th></tr></thead>
          <tbody>
            {alerts.map((a) => (
              <tr key={a.id} onClick={() => onOpen(a.device_id)} className={a.acknowledged ? 'dim' : ''}>
                <td><span className={`badge ${a.severity}`}>{a.severity}</span></td>
                <td><div className="strong">{a.device_name || a.device_id}</div><div className="muted">{TYPE_LABEL[a.device_type]}</div></td>
                <td>{a.message}<div className="muted mono small">{a.rule}</div></td>
                <td title={clock(a.started_at)}>{timeAgo(a.started_at)}</td>
                <td>
                  {a.acknowledged ? <span className="muted">acknowledged</span> : (
                    <button className="btn small" onClick={(e) => { e.stopPropagation(); onAck(a.id) }}>Acknowledge</button>
                  )}
                </td>
              </tr>
            ))}
            {!alerts.length && <tr><td colSpan={5} className="empty">No active alerts. The fleet is healthy.</td></tr>}
          </tbody>
        </table>
      </div>
    </section>
  )
}
