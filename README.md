# Weather-Aware Truck Routing

A React + Django web app that helps a truck driver pick the safest route between two places, using the
weather forecast **at the time the truck will actually reach each point**, the **load weight**, and **travel time**.

- **Live app:** https://weather-truck-routing-qb7h.onrender.com (free plan: the first load after idle can take ~50 s)
- **Walkthrough video (Loom):** https://www.loom.com/share/8c91bd784ffd4e238503067bfe63ee66

> **Hosted demo note:** Render's free plan sleeps when idle (first load ~50 s). Open-Meteo's free tier often
> rate-limits shared cloud servers, so the hosted app usually uses the MET Norway fallback. A new trip takes about
> 10–20 s there; repeating a trip is under 1 s thanks to caching. Running locally, plans take about 3–5 s.

## Features

- Enter origin, destination, departure date/time, load weight (lb) and checkpoint spacing (10 / 25 / 50 miles).
- Up to **3 route options** from a routing API (OSRM). If the API returns fewer alternatives, the backend builds
  detour routes through sideways "via" points and keeps only distinct, sensible ones.
- **Checkpoints** every 10, 25 or 50 miles along each route, plus the origin and destination. Each checkpoint has an
  **ETA** (departure + drive time to that point) and the forecast for **that hour**.
- **Risk level** per checkpoint (Low, Moderate, High, Severe, No Travel) from the wind, rain and snow thresholds and
  the load rules in the brief.
- **Recommendation** in the brief's order: fewest Severe miles → fewest High miles → lowest average risk →
  shortest travel time. Any No Travel miles rank below everything else.
- **Map:** all routes, colour-coded checkpoints with popups (ETA, wind, rain, snow, risk), route summaries, and a
  checkpoint table.
- **Weather heatmap** along the trip corridor, with a **0–48 hour slider** from departure. A 🚚 marker shows where the
  selected route's truck would be at that hour.

## Tech

| Part | Choice |
|---|---|
| Backend | Django 5.2 (JSON API, no database needed), `requests` |
| Frontend | React 19 + Vite, Leaflet / react-leaflet |
| Routing | [OSRM](https://project-osrm.org/) public server |
| Geocoding | [Nominatim](https://nominatim.org/) (OpenStreetMap), with [Photon](https://photon.komoot.io/) as fallback. You can also type `lat,lon` |
| Weather | [Open-Meteo](https://open-meteo.com/) hourly forecast; [MET Norway](https://api.met.no/) as an automatic fallback |
| Hosting | One Render web service: Django serves `/api/*` and the built React app at `/` (WhiteNoise) |

No API keys are needed.

## How the logic works

All the rules live in small pure modules that are unit-tested (`backend/routing/risk.py`, `backend/routing/geo.py`).

1. **Geocode** origin and destination (`services.geocode`).
2. **Routes**: OSRM with `alternatives=3`. If fewer come back, the backend tries detours 12% / 25% / 40% of the trip
   length to each side of the fastest route, at 30–70% of the way along it. A detour is kept only if it is not too
   slow compared with the fastest route (35% / 60% / 80% extra time, by round) and is really different (less than 90%
   shared road). The UI shows each route's extra time.
3. **Checkpoints** (`geo.sample_checkpoints`): walk the route geometry and interpolate a point every *N* miles. The ETA
   uses OSRM's per-segment durations × `TRUCK_TIME_FACTOR` (default **1.15**, because the car profile is faster than a
   loaded truck). Each checkpoint also "covers" half the distance to its neighbours, so covered miles add up exactly
   to the route length. These are what "Severe miles" and "High miles" are counted on.
4. **Weather**: one batched Open-Meteo request per ~80 points (wind in mph, rain + showers and snowfall in inches per
   hour). For each checkpoint the app uses the **forecast hour closest to its ETA**. Nearby points share a grid cell
   (~7 miles for checkpoints, coarser for the heatmap) to stay within the free tier. Results are cached for 30 minutes.
5. **Risk** (`risk.classify`): each condition is classified with the thresholds below, the load rules are applied to
   wind, and the checkpoint takes the **worst** level. The UI shows which condition caused it.
6. **Ranking** (`risk.ranking_key`): `(No Travel miles, Severe miles, High miles, average risk, travel time)`.
   Average risk is distance-weighted (Low = 0 … No Travel = 4).
7. **Heatmap**: points along every route and to both sides of it, each with 49 hourly values (risk level + intensity).
   The map draws each cell in its risk colour on a blurred canvas. Moving the slider only restyles the existing
   circles, so it stays smooth.

### Risk thresholds (from the brief)

| Condition | Low | Moderate | High | Severe | No Travel |
|---|---|---|---|---|---|
| Wind | < 25 mph | 25–34 | 35–44 | 45–54 | ≥ 55 mph |
| Rain | < 0.10 in/hr | 0.10–0.25 | 0.25–0.50 | 0.50–1.00 | > 1.00 |
| Snow | < 0.5 in/hr | 0.5–1.0 | 1.0–2.0 | 2.0–3.0 | > 3.0 |

Load rules: ≥ 55 mph → No Travel for any load; 45–54 mph and > 30,000 lb → No Travel; 35–44 mph and > 40,000 lb → Severe.

Boundaries: a value exactly on a boundary goes to the higher band for wind (e.g. 35 mph = High) and for rain/snow
lower bounds (0.25 in/hr = High). "> 1.00" and "> 3.0" are strict for No Travel, so 1.00 in/hr rain is Severe.

## Design choices and limitations

- **Ranking follows the brief literally.** A route with a little Moderate weather can lose to a slower route with
  none, because average risk is compared before travel time. A real product might treat small risk differences as a
  tie; that would be a one-line change in `ranking_key`.
- **Truck ETAs** are approximate: car drive time × 1.15. Driver breaks (hours-of-service) are not modelled.
- **Wind** uses the sustained 10 m wind speed (not gusts), as the brief gives one wind threshold.
- **MET Norway fallback** gives total precipitation, so it is split into rain or snow by temperature
  (≤ 0.5 °C → snow at a 10:1 snow-to-water ratio).
- **Free public APIs** (OSRM demo server, Nominatim, Open-Meteo free tier) have rate limits. The app caches
  results, groups nearby points and falls back to MET Norway. For production, use self-hosted OSRM or a paid key
  (`OPEN_METEO_API_KEY` is supported).
- Forecasts reach about 2 weeks ahead, so departures further out are rejected with a clear message.

## Run locally

Requirements: Python 3.12+, Node 20+.

```bash
# backend
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python manage.py runserver 8000
```

```bash
# frontend (dev server with hot reload; /api is proxied to :8000)
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. To serve everything from Django instead, run `npm run build` in `frontend` and open
http://localhost:8000.

### Tests

```bash
cd backend && python manage.py test routing
```

18 tests cover every threshold boundary, the load rules, the ranking order, checkpoint spacing, ETA interpolation,
and the `/api/plan` endpoint (with mocked APIs: a storm on one route makes the app recommend another).

## Deploy (Render, free)

1. Push this repository to GitHub.
2. In Render: **New → Blueprint**, select the repository. `render.yaml` creates one web service that runs `build.sh`
   (builds React, installs Python packages) and starts gunicorn.
3. Open the `.onrender.com` URL. The free plan sleeps when idle, so the first request can take ~30 seconds.

## API

`POST /api/plan`

```json
{ "origin": "Chicago, IL", "destination": "Denver, CO", "departure": "2026-12-01T14:00:00Z",
  "load_lb": 42000, "interval_mi": 25 }
```

Returns the routes (geometry, distance, duration, arrival, checkpoints with ETA/weather/risk, risk miles by level,
average risk, rank), `recommended_id`, `recommendation_reason`, `warnings`, and `heatmap`
(`points`, `levels[point][hour]`, `values[point][hour]` for hours 0–48).

`GET /api/health` → `{"ok": true}`

## Project layout

```
backend/
  config/            Django settings and URLs
  routing/
    risk.py          thresholds, load rules, ranking (pure)
    geo.py           distance, checkpoint sampling, corridor points (pure)
    services.py      Nominatim, OSRM, Open-Meteo / MET Norway clients + caching
    planner.py       builds the full plan
    views.py         /api endpoints
    tests.py         unit + endpoint tests
frontend/src/
  App.jsx            form, route cards, checkpoint table, slider
  MapView.jsx        Leaflet map, routes, checkpoints, heatmap, truck marker
  lib.js             API client and helpers
```
