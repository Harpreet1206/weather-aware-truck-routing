import { useMemo, useState } from 'react'
import MapView from './MapView'
import { LEVELS, LEVEL_COLORS, ROUTE_COLORS, fmtDuration, fmtTime, planTrip, toLocalInput } from './lib'
import './App.css'

const EXAMPLES = [
  { origin: 'Chicago, IL', destination: 'Denver, CO' },
  { origin: 'Dallas, TX', destination: 'Atlanta, GA' },
  { origin: 'Seattle, WA', destination: 'Salt Lake City, UT' },
]

function defaultDeparture() {
  const d = new Date(Date.now() + 60 * 60 * 1000)
  d.setMinutes(0, 0, 0)
  return toLocalInput(d)
}

function TripForm({ onSubmit, loading }) {
  const [form, setForm] = useState({
    origin: 'Chicago, IL',
    destination: 'Denver, CO',
    departure: defaultDeparture(),
    load_lb: 42000,
    interval_mi: 25,
  })
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value })

  const submit = (e) => {
    e.preventDefault()
    onSubmit({
      ...form,
      load_lb: Number(form.load_lb),
      interval_mi: Number(form.interval_mi),
      departure: new Date(form.departure).toISOString(), // local time -> UTC
    })
  }

  return (
    <form className="card form" onSubmit={submit}>
      <label>
        Origin
        <input value={form.origin} onChange={set('origin')} placeholder="City, state or lat,lon" required />
      </label>
      <label>
        Destination
        <input value={form.destination} onChange={set('destination')} placeholder="City, state or lat,lon" required />
      </label>
      <div className="row">
        <label>
          Departure
          <input type="datetime-local" value={form.departure} onChange={set('departure')} required />
        </label>
      </div>
      <div className="row">
        <label>
          Load weight (lb)
          <input type="number" min="0" max="200000" step="500" value={form.load_lb} onChange={set('load_lb')} required />
        </label>
        <label>
          Weather every
          <select value={form.interval_mi} onChange={set('interval_mi')}>
            <option value={10}>10 miles</option>
            <option value={25}>25 miles</option>
            <option value={50}>50 miles</option>
          </select>
        </label>
      </div>
      <div className="examples">
        Try:{' '}
        {EXAMPLES.map((ex) => (
          <button type="button" key={ex.origin} className="link" onClick={() => setForm({ ...form, ...ex })}>
            {ex.origin.split(',')[0]} → {ex.destination.split(',')[0]}
          </button>
        ))}
      </div>
      <button className="primary" disabled={loading}>
        {loading ? 'Checking routes and weather…' : 'Find safest route'}
      </button>
    </form>
  )
}

function RiskBar({ miles }) {
  const total = miles.reduce((a, b) => a + b, 0) || 1
  return (
    <div className="riskbar" aria-label="Miles by risk level">
      {miles.map((m, i) =>
        m > 0 ? (
          <span key={i} style={{ width: `${(100 * m) / total}%`, background: LEVEL_COLORS[i] }} title={`${LEVELS[i]}: ${m.toFixed(0)} mi`} />
        ) : null
      )}
    </div>
  )
}

function RouteCard({ route, selected, onSelect }) {
  const m = route.risk.miles_by_level
  return (
    <button className={`card route ${selected ? 'selected' : ''}`} onClick={() => onSelect(route.id)}>
      <div className="route-head">
        <span className="swatch" style={{ background: ROUTE_COLORS[route.id] }} />
        <strong>{route.name}</strong>
        {route.recommended && <span className="badge">Recommended</span>}
        <span className="rank">#{route.rank}</span>
      </div>
      <div className="route-stats">
        <span>{route.distance_mi.toLocaleString()} mi</span>
        <span>{fmtDuration(route.duration_s)}{route.extra_time_pct > 0 && <span className="muted"> (+{route.extra_time_pct}%)</span>}</span>
        <span>Arrive {fmtTime(route.arrival)}</span>
      </div>
      <RiskBar miles={m} />
      <div className="route-risk">
        {m[4] > 0 && <span style={{ color: LEVEL_COLORS[4] }}>No Travel {m[4].toFixed(0)} mi · </span>}
        <span>Severe {m[3].toFixed(0)} mi</span> · <span>High {m[2].toFixed(0)} mi</span> ·{' '}
        <span>Avg risk {route.risk.average.toFixed(2)}</span>
      </div>
    </button>
  )
}

function CheckpointTable({ route }) {
  return (
    <div className="card table-wrap">
      <div className="table-title">{route.name} checkpoints ({route.checkpoints.length})</div>
      <table>
        <thead>
          <tr><th>Mile</th><th>ETA</th><th>Wind</th><th>Rain</th><th>Snow</th><th>Risk</th></tr>
        </thead>
        <tbody>
          {route.checkpoints.map((c, i) => (
            <tr key={i}>
              <td>{Math.round(c.mile)}</td>
              <td>{fmtTime(c.eta)}</td>
              <td>{c.wind_mph}</td>
              <td>{c.rain_in_hr}</td>
              <td>{c.snow_in_hr}</td>
              <td><span className="pill" style={{ background: LEVEL_COLORS[c.level] }}>{c.level_name}</span></td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="muted small">Wind in mph, rain and snow in inches per hour, at the truck's ETA.</div>
    </div>
  )
}

function Legend() {
  return (
    <div className="legend">
      {LEVELS.map((l, i) => (
        <span key={l}><i style={{ background: LEVEL_COLORS[i] }} />{l}</span>
      ))}
    </div>
  )
}

export default function App() {
  const [plan, setPlan] = useState(null)
  const [selectedId, setSelectedId] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [hour, setHour] = useState(0)
  const [showHeat, setShowHeat] = useState(true)
  const [showAll, setShowAll] = useState(false)

  const onSubmit = async (body) => {
    setLoading(true)
    setError('')
    try {
      const data = await planTrip(body)
      setPlan(data)
      setSelectedId(data.recommended_id)
      setHour(0)
    } catch (e) {
      setError(e.message)
    } finally {
      setLoading(false)
    }
  }

  const selected = plan?.routes.find((r) => r.id === selectedId)
  const sliderLabel = useMemo(() => {
    if (!plan) return ''
    return fmtTime(new Date(new Date(plan.heatmap.start).getTime() + hour * 3600e3).toISOString())
  }, [plan, hour])

  return (
    <div className="app">
      <aside className="panel">
        <header>
          <h1>Weather-Aware Truck Routing</h1>
          <p className="muted">Compare 3 routes by weather risk at the time the truck will actually be there.</p>
        </header>

        <TripForm onSubmit={onSubmit} loading={loading} />
        {error && <div className="card error">{error}</div>}

        {plan && (
          <>
            <div className="card summary">
              <div><strong>Recommended: Route {plan.recommended_id}</strong></div>
              <div className="muted">{plan.recommendation_reason}</div>
              {plan.warnings.map((w) => <div key={w} className="warn">⚠ {w}</div>)}
            </div>
            {[...plan.routes].sort((a, b) => a.rank - b.rank).map((r) => (
              <RouteCard key={r.id} route={r} selected={r.id === selectedId} onSelect={setSelectedId} />
            ))}
            {selected && <CheckpointTable route={selected} />}
            <p className="muted small">
              ETAs use the routing API's drive time × {plan.truck_time_factor} for truck speeds. Weather:{' '}
              {plan.weather_sources.map((s) => (s === 'met-norway' ? 'MET Norway' : 'Open-Meteo')).join(' + ')} hourly forecast.
            </p>
          </>
        )}
      </aside>

      <main className="map-wrap">
        <MapView plan={plan} selectedId={selectedId} onSelect={setSelectedId} hour={hour} showHeat={showHeat} showAllCheckpoints={showAll} />
        <Legend />
        {plan && (
          <div className="slider card">
            <div className="slider-top">
              <strong>Forecast +{hour} h</strong>
              <span>{sliderLabel}</span>
              <label className="check"><input type="checkbox" checked={showHeat} onChange={(e) => setShowHeat(e.target.checked)} /> Heatmap</label>
              <label className="check"><input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} /> All checkpoints</label>
            </div>
            <input type="range" min="0" max={plan.heatmap.hours} value={hour} onChange={(e) => setHour(Number(e.target.value))} aria-label="Forecast hour" />
            <div className="muted small">Heatmap shows weather risk along the corridor at this hour. 🚚 shows where the selected route's truck would be.</div>
          </div>
        )}
        {loading && <div className="overlay">Checking routes and weather…</div>}
      </main>
    </div>
  )
}
