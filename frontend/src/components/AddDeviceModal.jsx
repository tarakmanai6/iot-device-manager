import { useState } from 'react'

export default function AddDeviceModal({ types, onClose, onCreate }) {
  const keys = Object.keys(types)
  const [type, setType] = useState(keys[0] || 'temperature_sensor')
  const [name, setName] = useState('')

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <form className="modal" onClick={(e) => e.stopPropagation()}
        onSubmit={(e) => { e.preventDefault(); if (name.trim()) onCreate(type, name.trim()) }}>
        <h2>Provision a virtual device</h2>
        <p className="muted">The simulator spawns the device; it then registers itself over MQTT.</p>
        <label>
          <span>Type</span>
          <select value={type} onChange={(e) => setType(e.target.value)}>
            {keys.map((k) => <option key={k} value={k}>{types[k].label}</option>)}
          </select>
        </label>
        <label>
          <span>Name</span>
          <input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Boiler room sensor" maxLength={80} />
        </label>
        <div className="btn-row end">
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button className="btn primary" disabled={!name.trim()}>Provision</button>
        </div>
      </form>
    </div>
  )
}
