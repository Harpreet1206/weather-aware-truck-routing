import { useEffect, useMemo, useRef } from 'react'
import { CircleMarker, MapContainer, Marker, Pane, Polyline, Popup, TileLayer, Tooltip, useMap } from 'react-leaflet'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { LEVEL_COLORS, ROUTE_COLORS, fmtTime, positionAt } from './lib'

const METERS_PER_MILE = 1609.344

// Weather heatmap along the corridor.
// Each forecast cell is a circle (sized in miles, so it scales with zoom) drawn on
// its own canvas, coloured by that cell's risk level and blurred with CSS so the
// cells melt into a smooth heatmap. Unlike additive heatmap plugins, overlapping
// calm cells never "add up" to look dangerous: the colour is always the real level.
// Moving the slider only restyles existing circles (no layer rebuild), so it is smooth.
function HeatLayer({ heatmap, hour, visible }) {
  const map = useMap()
  const groupRef = useRef(null)
  const circlesRef = useRef([])

  useEffect(() => {
    if (!map.getPane('heat')) {
      const pane = map.createPane('heat')
      pane.style.zIndex = 350 // above tiles, below routes
      pane.style.filter = 'blur(10px)'
      pane.style.pointerEvents = 'none'
    }
    const renderer = L.canvas({ pane: 'heat', padding: 0.5 })
    const radius = Math.max(8, heatmap.cell_mi * 0.9) * METERS_PER_MILE
    const circles = heatmap.points.map(([lat, lon]) =>
      L.circle([lat, lon], { radius, renderer, stroke: false, interactive: false, fillOpacity: 0 })
    )
    const group = L.layerGroup(circles)
    groupRef.current = group
    circlesRef.current = circles
    return () => {
      group.remove()
      groupRef.current = null
      circlesRef.current = []
    }
  }, [map, heatmap])

  useEffect(() => {
    const group = groupRef.current
    if (!group) return
    if (visible) group.addTo(map)
    else group.remove()
  }, [map, visible, heatmap])

  useEffect(() => {
    circlesRef.current.forEach((c, i) => {
      const level = heatmap.levels[i][hour]
      const v = heatmap.values[i][hour] / 100
      // Calm cells stay faint so real risk stands out.
      const opacity = level === 0 ? 0.12 + 0.2 * v : 0.35 + 0.4 * v
      c.setStyle({ fillColor: LEVEL_COLORS[level], fillOpacity: opacity })
    })
  }, [heatmap, hour])

  return null
}

function FitBounds({ plan }) {
  const map = useMap()
  useEffect(() => {
    if (!plan) return
    const all = plan.routes.flatMap((r) => r.geometry)
    if (all.length) map.fitBounds(L.latLngBounds(all), { padding: [40, 40] })
  }, [map, plan])
  return null
}

const truckIcon = L.divIcon({ className: 'truck-icon', html: '🚚', iconSize: [28, 28], iconAnchor: [14, 14] })

export default function MapView({ plan, selectedId, onSelect, hour, showHeat, showAllCheckpoints }) {
  const sliderTime = useMemo(() => {
    if (!plan) return null
    return new Date(new Date(plan.heatmap.start).getTime() + hour * 3600 * 1000)
  }, [plan, hour])

  const selected = plan?.routes.find((r) => r.id === selectedId)
  const truck = selected && sliderTime ? positionAt(selected.checkpoints, sliderTime) : null
  // Draw the selected route last so it is on top.
  const ordered = plan ? [...plan.routes].sort((a, b) => (a.id === selectedId) - (b.id === selectedId)) : []

  return (
    <MapContainer center={[39.5, -98.35]} zoom={4} className="map" preferCanvas>
      <TileLayer
        attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; <a href="https://carto.com/attributions">CARTO</a>'
        url="https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png"
        subdomains="abcd"
        maxZoom={19}
      />
      {plan && <FitBounds plan={plan} />}
      {plan && <HeatLayer heatmap={plan.heatmap} hour={hour} visible={showHeat} />}

      <Pane name="routes" style={{ zIndex: 450 }}>
        {ordered.map((r) => {
          const isSel = r.id === selectedId
          return (
            <Polyline
              key={r.id}
              positions={r.geometry}
              pathOptions={{ color: ROUTE_COLORS[r.id], weight: isSel ? 7 : 4, opacity: isSel ? 0.95 : 0.45 }}
              eventHandlers={{ click: () => onSelect(r.id) }}
            >
              <Tooltip sticky>{r.name}{r.recommended ? ' (recommended)' : ''}</Tooltip>
            </Polyline>
          )
        })}
      </Pane>

      <Pane name="checkpoints" style={{ zIndex: 460 }}>
        {plan?.routes
          .filter((r) => showAllCheckpoints || r.id === selectedId)
          .flatMap((r) =>
            r.checkpoints.map((c, i) => (
              <CircleMarker
                key={`${r.id}-${i}`}
                center={[c.lat, c.lon]}
                radius={r.id === selectedId ? 6 : 4}
                pathOptions={{ color: '#fff', weight: 1.5, fillColor: LEVEL_COLORS[c.level], fillOpacity: 1 }}
              >
                <Popup>
                  <div className="cp-popup">
                    <strong>{r.name} · mile {Math.round(c.mile)}</strong>
                    <div>ETA {fmtTime(c.eta)}</div>
                    <div>
                      Risk: <span className="pill" style={{ background: LEVEL_COLORS[c.level] }}>{c.level_name}</span>
                      {c.drivers.length > 0 && <span className="muted"> ({c.drivers.join(', ')})</span>}
                    </div>
                    <div>Wind {c.wind_mph} mph · Rain {c.rain_in_hr} in/hr · Snow {c.snow_in_hr} in/hr</div>
                  </div>
                </Popup>
              </CircleMarker>
            ))
          )}
      </Pane>

      {truck && (
        <Marker position={[truck.lat, truck.lon]} icon={truckIcon}>
          <Tooltip direction="top" offset={[0, -10]}>
            {selected.name}: {truck.state === 'driving' ? `mile ${Math.round(truck.mile)}` : truck.state} at {fmtTime(sliderTime.toISOString())}
          </Tooltip>
        </Marker>
      )}
    </MapContainer>
  )
}
