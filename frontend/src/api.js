async function request(path, options = {}) {
  const res = await fetch(`/api${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
    body: options.body ? JSON.stringify(options.body) : undefined,
  })
  const data = await res.json().catch(() => null)
  if (!res.ok) throw new Error(data?.detail ? (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)) : res.statusText)
  return data
}

export const api = {
  types: () => request('/types'),
  stats: () => request('/stats'),
  devices: () => request('/devices'),
  telemetry: (id, minutes = 15) => request(`/devices/${id}/telemetry?minutes=${minutes}`),
  commands: (id) => request(`/devices/${id}/commands`),
  rejected: (id) => request(`/devices/${id}/rejected?limit=5`),
  sendCommand: (id, command, params) => request(`/devices/${id}/commands`, { method: 'POST', body: { command, params } }),
  provision: (type, name) => request('/devices', { method: 'POST', body: { type, name } }),
  decommission: (id) => request(`/devices/${id}`, { method: 'DELETE' }),
  alerts: (active = true) => request(`/alerts?active=${active}`),
  ackAlert: (id) => request(`/alerts/${id}/ack`, { method: 'POST' }),
  events: () => request('/events?limit=100'),
}

export const TYPE_LABEL = {
  temperature_sensor: 'Temperature sensor',
  smart_meter: 'Smart meter',
  industrial_controller: 'Industrial controller',
}

export function timeAgo(value) {
  if (!value) return '—'
  const t = typeof value === 'number' ? value * 1000 : Date.parse(value)
  const s = Math.max(0, Math.round((Date.now() - t) / 1000))
  if (s < 60) return `${s}s ago`
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}

export function clock(value) {
  const t = typeof value === 'number' ? value * 1000 : Date.parse(value)
  return new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}
