"""Thin clients for the free third-party APIs.

- Geocoding: Nominatim (OpenStreetMap)
- Routing:   OSRM public server (driving profile)
- Weather:   Open-Meteo hourly forecast (no API key)

All base URLs can be overridden with environment variables.
"""
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests

from . import geo

# MET Norway and Nominatim ask apps to identify themselves with a contact URL.
USER_AGENT = os.environ.get(
    "HTTP_USER_AGENT", "weather-aware-truck-routing/1.0 (+https://github.com/Harpreet1206/weather-aware-truck-routing)"
)
NOMINATIM_URL = os.environ.get("NOMINATIM_URL", "https://nominatim.openstreetmap.org/search")
PHOTON_URL = os.environ.get("PHOTON_URL", "https://photon.komoot.io/api/")
OSRM_URL = os.environ.get("OSRM_URL", "https://router.project-osrm.org")
OPEN_METEO_URL = os.environ.get("OPEN_METEO_URL", "https://api.open-meteo.com/v1/forecast")
OPEN_METEO_API_KEY = os.environ.get("OPEN_METEO_API_KEY", "")  # optional, for the paid customer API
TIMEOUT = 25
log = logging.getLogger(__name__)

_session = requests.Session()
_session.headers["User-Agent"] = USER_AGENT
_adapter = requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=32)
_session.mount("https://", _adapter)
_session.mount("http://", _adapter)


class ServiceError(Exception):
    """Raised with a message that is safe to show to the user."""


# ---------------------------------------------------------------- caching
class TTLCache:
    def __init__(self, ttl_s, max_items=5000):
        self.ttl, self.max = ttl_s, max_items
        self._d, self._lock = {}, threading.Lock()

    def get(self, key):
        with self._lock:
            hit = self._d.get(key)
            if hit and hit[0] > time.time():
                return hit[1]
            self._d.pop(key, None)
            return None

    def set(self, key, value):
        with self._lock:
            if len(self._d) >= self.max:
                self._d.clear()
            self._d[key] = (time.time() + self.ttl, value)


_geo_cache = TTLCache(24 * 3600)
_route_cache = TTLCache(3600)
_wx_cache = TTLCache(30 * 60)


# ---------------------------------------------------------------- geocoding
_LATLON = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


def geocode(query: str) -> dict:
    """Place name (or 'lat,lon') -> {lat, lon, label}."""
    query = (query or "").strip()
    if not query:
        raise ServiceError("Please enter both origin and destination.")
    m = _LATLON.match(query)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ServiceError(f"'{query}' is not a valid lat,lon.")
        return {"lat": lat, "lon": lon, "label": query}
    cached = _geo_cache.get(query.lower())
    if cached:
        return cached
    # Nominatim first; Photon as a fallback (Nominatim often blocks shared cloud IPs).
    out, reachable = None, False
    for lookup in (_nominatim, _photon):
        try:
            out = lookup(query)
            reachable = True
        except (requests.RequestException, ValueError, KeyError) as exc:
            log.warning("geocoder %s failed: %s", lookup.__name__, exc)
            continue
        if out:
            break
    if not reachable:
        raise ServiceError("Geocoding service is not responding. Please try again.")
    if not out:
        raise ServiceError(f"Could not find '{query}'. Try adding the state or country.")
    _geo_cache.set(query.lower(), out)
    return out


def _nominatim(query):
    r = _session.get(NOMINATIM_URL, params={"q": query, "format": "json", "limit": 1}, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    if not data:
        return None
    return {"lat": float(data[0]["lat"]), "lon": float(data[0]["lon"]), "label": data[0].get("display_name", query)}


def _photon(query):
    r = _session.get(PHOTON_URL, params={"q": query, "limit": 1}, timeout=TIMEOUT)
    r.raise_for_status()
    feats = r.json().get("features", [])
    if not feats:
        return None
    lon, lat = feats[0]["geometry"]["coordinates"]
    p = feats[0].get("properties", {})
    label = ", ".join(x for x in (p.get("name"), p.get("state"), p.get("country")) if x) or query
    return {"lat": float(lat), "lon": float(lon), "label": label}


# ---------------------------------------------------------------- routing
def _osrm(points):
    coord_str = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in points)
    alternatives = "3" if len(points) == 2 else "false"
    key = (coord_str, alternatives)
    cached = _route_cache.get(key)
    if cached is not None:
        return cached
    url = f"{OSRM_URL}/route/v1/driving/{coord_str}"
    params = {"alternatives": alternatives, "overview": "full", "geometries": "geojson",
              "annotations": "duration", "steps": "false", "continue_straight": "true"}
    try:
        r = _session.get(url, params=params, timeout=TIMEOUT)
        data = r.json()
    except (requests.RequestException, ValueError) as exc:
        raise ServiceError("Routing service is not responding. Please try again.") from exc
    if data.get("code") != "Ok":
        if len(points) == 2:
            raise ServiceError("No drivable route found between these places.")
        data = {"routes": []}
    routes = []
    for rt in data.get("routes", []):
        coords = [(c[1], c[0]) for c in rt["geometry"]["coordinates"]]
        seg_s = []
        for leg in rt["legs"]:
            seg_s.extend(leg.get("annotation", {}).get("duration", []))
        if len(seg_s) != len(coords) - 1:  # multi-leg routes repeat the via vertex
            seg_s = None
        routes.append({"coords": coords, "seg_s": seg_s, "distance_m": rt["distance"], "duration_s": rt["duration"]})
    _route_cache.set(key, routes)
    return routes


def _similar(a, b):
    """Two routes are 'the same' if they share most of their sampled points."""
    pa = {(round(lat, 2), round(lon, 2)) for lat, lon in a["coords"][:: max(1, len(a["coords"]) // 150)]}
    pb = {(round(lat, 2), round(lon, 2)) for lat, lon in b["coords"][:: max(1, len(b["coords"]) // 150)]}
    if not pa or not pb:
        return False
    overlap = len(pa & pb) / min(len(pa), len(pb))
    return overlap > 0.9 and abs(a["distance_m"] - b["distance_m"]) / max(a["distance_m"], 1) < 0.02


def get_routes(origin, dest, wanted=3):
    """Up to `wanted` distinct routes. OSRM alternatives first; if it returns fewer,
    add detour routes through a via point pushed sideways from the main route."""
    routes = _osrm([(origin["lat"], origin["lon"]), (dest["lat"], dest["lon"])])
    if not routes:
        raise ServiceError("No drivable route found between these places.")
    if len(routes) >= wanted:
        return routes[:wanted]

    main = routes[0]
    straight = geo.haversine_mi(origin["lat"], origin["lon"], dest["lat"], dest["lon"])
    miles, secs = geo.cumulative(main["coords"])
    total = miles[-1]

    def candidates(side, fracs):
        out = []
        for frac in fracs:
            (lat, lon), _ = geo.point_at(main["coords"], miles, secs, total * frac)
            (lat2, lon2), _ = geo.point_at(main["coords"], miles, secs, min(total, total * frac + 2))
            brg = geo.bearing(lat, lon, lat2, lon2)
            for turn in (90, -90):
                out.append(geo.offset_point(lat, lon, brg + turn, side))
        return out

    # Try small sideways detours first, then wider ones. Stop as soon as we have enough.
    # Tolerance grows with the detour so sparse road networks still get 3 options.
    rounds = [
        (max(12.0, min(80.0, straight * 0.12)), (0.5, 0.35, 0.65), 1.35),
        (max(25.0, min(150.0, straight * 0.25)), (0.5, 0.3, 0.7), 1.6),
        (max(40.0, min(220.0, straight * 0.4)), (0.5, 0.4, 0.6), 1.8),
    ]
    for side, fracs, max_ratio in rounds:
        pts = [[(origin["lat"], origin["lon"]), via, (dest["lat"], dest["lon"])] for via in candidates(side, fracs)]
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(_osrm, pts))
        options = sorted((rt for found in results for rt in found), key=lambda r: r["duration_s"])
        for rt in options:
            if len(routes) >= wanted:
                break
            if rt["duration_s"] > main["duration_s"] * max_ratio:
                continue
            if not any(_similar(rt, r) for r in routes):
                routes.append(rt)
        if len(routes) >= wanted:
            break
    return routes[:wanted]


# ---------------------------------------------------------------- weather
HOURLY_VARS = "wind_speed_10m,rain,showers,snowfall"
OM_BACKOFF_S = 600  # after a 429, use the fallback for 10 minutes
_om_blocked_until = [0.0]


def hour_floor(dt: datetime) -> datetime:
    return dt.replace(minute=0, second=0, microsecond=0)


def _fetch_chunk(points, start: datetime, end: datetime):
    params = {
        "latitude": ",".join(f"{lat:.3f}" for lat, _ in points),
        "longitude": ",".join(f"{lon:.3f}" for _, lon in points),
        "hourly": HOURLY_VARS,
        "wind_speed_unit": "mph",
        "precipitation_unit": "inch",
        "timezone": "GMT",
        "start_hour": start.strftime("%Y-%m-%dT%H:%M"),
        "end_hour": end.strftime("%Y-%m-%dT%H:%M"),
    }
    if OPEN_METEO_API_KEY:
        params["apikey"] = OPEN_METEO_API_KEY
    if time.time() < _om_blocked_until[0]:
        raise RateLimited("open-meteo recently rate limited")
    last_exc = None
    for attempt in range(2):
        try:
            r = _session.get(OPEN_METEO_URL, params=params, timeout=TIMEOUT)
            if r.status_code == 429:
                # Don't wait: switch to the fallback now and skip Open-Meteo for a while.
                _om_blocked_until[0] = time.time() + OM_BACKOFF_S
                raise RateLimited(r.text[:200])
            r.raise_for_status()
            data = r.json()
            return data if isinstance(data, list) else [data]
        except (requests.RequestException, ValueError) as exc:
            last_exc = exc
            time.sleep(0.5)
    # Network trouble: let the fallback try too.
    raise RateLimited(f"open-meteo unavailable: {last_exc}")


class RateLimited(Exception):
    pass


def _open_meteo_record(loc):
    h = loc.get("hourly", {})
    times = [datetime.fromisoformat(t).replace(tzinfo=timezone.utc) for t in h.get("time", [])]
    rain = [(a or 0) + (b or 0) for a, b in zip(h.get("rain", []), h.get("showers", []))]
    return {
        "times": times,
        "wind": [w or 0 for w in h.get("wind_speed_10m", [])],
        "rain": rain,
        "snow": [s or 0 for s in h.get("snowfall", [])],
        "source": "open-meteo",
    }


# ---- fallback: MET Norway (free, no key, one request per point) -------------
MET_URL = os.environ.get("MET_URL", "https://api.met.no/weatherapi/locationforecast/2.0/compact")
MS_TO_MPH = 2.23694
MM_TO_IN = 1 / 25.4
SNOW_RATIO = 10  # 1 in of melted precipitation ~ 10 in of snow


_met_slots = threading.BoundedSemaphore(16)  # at most 16 MET requests at once, process-wide


def _met_record(lat, lon, start, end):
    with _met_slots:
        r = _session.get(MET_URL, params={"lat": f"{lat:.2f}", "lon": f"{lon:.2f}"}, timeout=TIMEOUT)
    r.raise_for_status()
    series = r.json()["properties"]["timeseries"]
    rows = []
    for item in series:
        t = datetime.fromisoformat(item["time"].replace("Z", "+00:00"))
        d = item["data"]
        inst = d["instant"]["details"]
        if "next_1_hours" in d:
            precip_mm_hr = d["next_1_hours"]["details"].get("precipitation_amount", 0.0)
        elif "next_6_hours" in d:
            precip_mm_hr = d["next_6_hours"]["details"].get("precipitation_amount", 0.0) / 6
        else:
            precip_mm_hr = 0.0
        rows.append((t, inst.get("wind_speed", 0.0), inst.get("air_temperature", 10.0), precip_mm_hr))

    times, wind, rain, snow = [], [], [], []
    hour = start
    i = 0
    while hour <= end:
        while i + 1 < len(rows) and rows[i + 1][0] <= hour:  # forward-fill coarser steps
            i += 1
        _, ws, temp, p = rows[i] if rows else (hour, 0.0, 10.0, 0.0)
        liquid_in = p * MM_TO_IN
        times.append(hour)
        wind.append(ws * MS_TO_MPH)
        # MET gives total precipitation; split by temperature.
        rain.append(0.0 if temp <= 0.5 else liquid_in)
        snow.append(liquid_in * SNOW_RATIO if temp <= 0.5 else 0.0)
        hour += timedelta(hours=1)
    return {"times": times, "wind": wind, "rain": rain, "snow": snow, "source": "met-norway"}


def _fetch_met(points, start, end):
    def one(p):
        try:
            return _met_record(p[0], p[1], start, end)
        except (requests.RequestException, ValueError, KeyError) as exc:
            raise ServiceError("Weather services are busy right now. Please wait a minute and try again.") from exc
    with ThreadPoolExecutor(max_workers=16) as pool:
        return list(pool.map(one, points))


def grid_key(lat, lon, cell_deg):
    return (round(round(lat / cell_deg) * cell_deg, 4), round(round(lon / cell_deg) * cell_deg, 4))


def get_hourly_weather(points, start: datetime, end: datetime, cell_deg=0.1):
    """Hourly wind (mph), rain+showers (in/hr) and snowfall (in/hr) for each point,
    from `start` to `end` (UTC, whole hours).

    Points are snapped to a grid of `cell_deg` degrees so nearby points share one lookup
    (0.1 deg ~ 7 miles for checkpoints; the heatmap uses a coarser grid).
    Primary source is Open-Meteo (batched). If its free tier is rate-limited, the
    affected points are fetched from MET Norway instead.
    Returns {grid_key: {"times": [datetime], "wind": [...], "rain": [...], "snow": [...]}} and
    a function mapping (lat, lon) -> grid_key.
    """
    def key_of(lat, lon):
        return grid_key(lat, lon, cell_deg)

    start, end = hour_floor(start), hour_floor(end)
    wanted = {key_of(lat, lon) for lat, lon in points}
    out, missing = {}, []
    for k in wanted:
        hit = _wx_cache.get((k, start, end))
        if hit:
            out[k] = hit
        else:
            missing.append(k)

    def fetch(chunk):
        try:
            return chunk, [_open_meteo_record(loc) for loc in _fetch_chunk(chunk, start, end)]
        except RateLimited:
            log.warning("Open-Meteo rate limited; using MET Norway for %d points", len(chunk))
            return chunk, _fetch_met(chunk, start, end)

    chunks = [missing[i:i + 80] for i in range(0, len(missing), 80)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(fetch, chunks))
    for chunk, records in results:
        for k, rec in zip(chunk, records):
            _wx_cache.set((k, start, end), rec)
            out[k] = rec
    return out, key_of


def value_at(rec, when: datetime):
    """Weather values for the hour closest to `when`."""
    if not rec["times"]:
        return 0.0, 0.0, 0.0
    idx = round((when - rec["times"][0]).total_seconds() / 3600)
    idx = max(0, min(len(rec["times"]) - 1, idx))
    return rec["wind"][idx], rec["rain"][idx], rec["snow"][idx]


def utc_now():
    return datetime.now(timezone.utc)


MAX_FORECAST_DAYS = 14


def validate_departure(dt: datetime, trip_hours: float = 0.0):
    now = utc_now()
    if dt < now - timedelta(hours=1):
        raise ServiceError("Departure time is in the past. Please pick a time from now on.")
    if dt + timedelta(hours=max(trip_hours, 48)) > now + timedelta(days=MAX_FORECAST_DAYS + 1):
        raise ServiceError("Forecasts only go about 2 weeks ahead. Please choose an earlier departure.")
