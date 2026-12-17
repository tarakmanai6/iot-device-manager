import { clock } from '../api.js'

export default function EventsView({ events, devices, onOpen }) {
  return (
    <section className="panel">
      <ul className="list events">
        {events.map((e) => (
          <li key={e.id} onClick={() => onOpen(e.device_id)}>
            <span className="muted mono">{clock(e.ts)}</span>
            <span className={`badge ${e.level === 'info' ? '' : e.level}`}>{e.level}</span>
            <span className="strong">{devices[e.device_id]?.name || e.device_id}</span>
            <span className="grow">{e.message}</span>
          </li>
        ))}
        {!events.length && <li className="empty">No events yet.</li>}
      </ul>
    </section>
  )
}
