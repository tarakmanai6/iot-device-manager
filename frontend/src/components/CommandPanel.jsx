import { useState } from 'react'

const PRIMARY = new Set(['start', 'stop', 'connect', 'disconnect', 'reset_fault', 'ping', 'reboot', 'clear_fault', 'replace_battery'])

export default function CommandPanel({ commands, disabled, onSend }) {
  const withParams = commands.filter((c) => c.params.length)
  const simple = commands.filter((c) => !c.params.length && PRIMARY.has(c.name))
  const [name, setName] = useState(withParams[0]?.name)
  const cmd = withParams.find((c) => c.name === name)
  const [values, setValues] = useState({})

  const paramValue = (p) => values[`${name}.${p.name}`] ?? p.default
  const submit = (e) => {
    e.preventDefault()
    const params = Object.fromEntries(cmd.params.map((p) => [p.name, p.type === 'number' ? Number(paramValue(p)) : paramValue(p)]))
    onSend(cmd.name, params)
  }

  return (
    <div className="commands">
      {disabled && <div className="muted small">Device is offline: commands are disabled.</div>}
      <div className="btn-row">
        {simple.map((c) => (
          <button key={c.name} className="btn" disabled={disabled} onClick={() => onSend(c.name, {})}>
            {c.name.replace(/_/g, ' ')}
          </button>
        ))}
      </div>
      {cmd && (
        <form className="param-form" onSubmit={submit}>
          <select value={name} onChange={(e) => setName(e.target.value)} aria-label="Command">
            {withParams.map((c) => <option key={c.name} value={c.name}>{c.name.replace(/_/g, ' ')}</option>)}
          </select>
          {cmd.params.map((p) => (
            <label key={p.name}>
              <span>{p.name}</span>
              {p.type === 'select' ? (
                <select value={paramValue(p)} onChange={(e) => setValues({ ...values, [`${name}.${p.name}`]: e.target.value })}>
                  {p.options.map((o) => <option key={o}>{o}</option>)}
                </select>
              ) : (
                <input type="number" step="any" value={paramValue(p)}
                  onChange={(e) => setValues({ ...values, [`${name}.${p.name}`]: e.target.value })} />
              )}
            </label>
          ))}
          <button className="btn primary" disabled={disabled}>Send</button>
        </form>
      )}
    </div>
  )
}
