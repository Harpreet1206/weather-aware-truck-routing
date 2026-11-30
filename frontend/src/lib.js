// Shared constants and small helpers for the UI.

export const LEVELS = ['Low', 'Moderate', 'High', 'Severe', 'No Travel']
export const LEVEL_COLORS = ['#22a35a', '#e3b505', '#f08a24', '#d62f2f', '#7b1fa2']
export const ROUTE_COLORS = { A: '#2563eb', B: '#0891b2', C: '#9333ea' }

const API_BASE = import.meta.env.VITE_API_BASE || ''

export async function planTrip(body) {
  const res = await fetch(`${API_BASE}/api/plan`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  let data
  try {
    data = await res.json()
  } catch {
    throw new Error('The server returned an unexpected response.')
  }
  if (!res.ok) throw new Error(data.error || 'Planning failed.')
  return data
}

export function fmtDuration(seconds) {
  const h = Math.floor(seconds / 3600)
  const m = Math.round((seconds % 3600) / 60)
  return h ? `${h} h ${m} min` : `${m} min`
}

export function fmtTime(iso, withDay = true) {
  const d = new Date(iso)
  return d.toLocaleString(undefined, {
    weekday: withDay ? 'short' : undefined,
    hour: 'numeric',
    minute: '2-digit',
  })
}

// <input type="datetime-local"> wants "YYYY-MM-DDTHH:mm" in local time.
export function toLocalInput(date) {
  const pad = (n) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

// Where is the truck at a given time? Linear between checkpoint ETAs.
export function positionAt(checkpoints, when) {
  const t = when.getTime()
  const times = checkpoints.map((c) => new Date(c.eta).getTime())
  if (t <= times[0]) return { lat: checkpoints[0].lat, lon: checkpoints[0].lon, state: 'not started' }
  const last = checkpoints.length - 1
  if (t >= times[last]) return { lat: checkpoints[last].lat, lon: checkpoints[last].lon, state: 'arrived' }
  let i = 1
  while (times[i] < t) i++
  const f = (t - times[i - 1]) / (times[i] - times[i - 1] || 1)
  const a = checkpoints[i - 1]
  const b = checkpoints[i]
  return { lat: a.lat + (b.lat - a.lat) * f, lon: a.lon + (b.lon - a.lon) * f, state: 'driving', mile: a.mile + (b.mile - a.mile) * f }
}
