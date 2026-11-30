"""Builds the full trip plan: routes -> checkpoints -> weather at ETA -> risk -> ranking -> heatmap."""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import geo, risk, services

# OSRM uses a car profile. Trucks are slower (speed governors, grades, stops),
# so ETAs are stretched by this factor. Configurable for the reviewer.
TRUCK_TIME_FACTOR = float(os.environ.get("TRUCK_TIME_FACTOR", "1.15"))
HEATMAP_HOURS = 48
WEATHER_WINDOW_H = 88
ALLOWED_INTERVALS = (10, 25, 50)
MAX_LOAD_LB = 200_000
ROUTE_LABELS = "ABC"


def parse_request(body: dict) -> dict:
    try:
        interval = int(body.get("interval_mi", 25))
    except (TypeError, ValueError):
        interval = 0
    if interval not in ALLOWED_INTERVALS:
        raise services.ServiceError("Checkpoint interval must be 10, 25 or 50 miles.")
    try:
        load = float(body.get("load_lb"))
    except (TypeError, ValueError):
        raise services.ServiceError("Please enter the load weight in pounds.")
    if not 0 <= load <= MAX_LOAD_LB:
        raise services.ServiceError(f"Load weight must be between 0 and {MAX_LOAD_LB:,} lb.")
    raw = body.get("departure")
    try:
        dep = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise services.ServiceError("Please enter a valid departure date and time.")
    if dep.tzinfo is None:
        dep = dep.replace(tzinfo=timezone.utc)
    return {
        "origin": str(body.get("origin", "")),
        "destination": str(body.get("destination", "")),
        "departure": dep.astimezone(timezone.utc),
        "load_lb": load,
        "interval_mi": interval,
    }


def _seg_seconds(route):
    """Per-segment seconds; if the API didn't give them, spread total time by distance."""
    if route["seg_s"]:
        return route["seg_s"]
    coords = route["coords"]
    seg_mi = [geo.haversine_mi(*coords[i - 1], *coords[i]) for i in range(1, len(coords))]
    total_mi = sum(seg_mi) or 1.0
    return [route["duration_s"] * d / total_mi for d in seg_mi]


def plan_trip(req: dict) -> dict:
    origin = services.geocode(req["origin"])
    dest = services.geocode(req["destination"])
    if geo.haversine_mi(origin["lat"], origin["lon"], dest["lat"], dest["lon"]) < 1:
        raise services.ServiceError("Origin and destination are the same place.")

    raw_routes = services.get_routes(origin, dest)
    dep = req["departure"].replace(second=0, microsecond=0)
    load = req["load_lb"]

    # 1) checkpoints + ETAs for every route
    built = []
    for i, rt in enumerate(raw_routes):
        cps, total_mi, total_s = geo.sample_checkpoints(rt["coords"], _seg_seconds(rt), req["interval_mi"], TRUCK_TIME_FACTOR)
        for cp in cps:
            cp["eta"] = (dep + timedelta(seconds=round(cp.pop("elapsed_s")))).replace(microsecond=0)
        built.append({"label": ROUTE_LABELS[i], "raw": rt, "checkpoints": cps, "miles": total_mi, "seconds": total_s})

    longest_h = max(b["seconds"] for b in built) / 3600
    services.validate_departure(dep, longest_h)

    # 2) corridor points for the heatmap (all routes, both sides)
    # The free weather API counts every location, so the heatmap uses a coarser
    # grid (cells roughly `step` miles apart) than the checkpoints (~5 km).
    longest_mi = max(b["miles"] for b in built)
    step = max(12.0, longest_mi / 30)
    width = max(12.0, min(40.0, step))
    heat_cell_deg = min(0.5, max(0.1, round(step / 69.0 * 0.9, 2)))
    corridor = []
    for b in built:
        corridor.extend(geo.corridor_points(b["raw"]["coords"], step, width))

    # 3) batched weather downloads: exact-ish for checkpoints, coarse for the heatmap
    # Fixed window so plans with the same departure hour reuse cached forecasts.
    if longest_h > WEATHER_WINDOW_H - 2:
        raise services.ServiceError("This trip is too long to forecast (over 3.5 days of driving).")
    start = services.hour_floor(dep)
    end = start + timedelta(hours=WEATHER_WINDOW_H)
    cp_points = [(cp["lat"], cp["lon"]) for b in built for cp in b["checkpoints"]]
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_cp = pool.submit(services.get_hourly_weather, cp_points, start, end)
        f_heat = pool.submit(services.get_hourly_weather, corridor, start, end, heat_cell_deg)
        weather, key_of = f_cp.result()
        heat_weather, heat_key_of = f_heat.result()

    # 4) classify each checkpoint at its ETA, total the risk miles per route
    routes_out = []
    for b in built:
        rr = risk.RouteRisk()
        cps_out = []
        for cp in b["checkpoints"]:
            wind, rain, snow = services.value_at(weather[key_of(cp["lat"], cp["lon"])], cp["eta"])
            c = risk.classify(wind, rain, snow, load)
            rr.add(c["level"], cp["covers_mi"])
            cps_out.append({
                "lat": cp["lat"], "lon": cp["lon"], "mile": cp["mile"],
                "eta": cp["eta"].isoformat(),
                "wind_mph": round(wind, 1), "rain_in_hr": round(rain, 3), "snow_in_hr": round(snow, 3),
                "level": c["level"], "level_name": c["level_name"], "drivers": c["drivers"],
            })
        arrival = dep + timedelta(seconds=b["seconds"])
        routes_out.append({
            "id": b["label"],
            "name": f"Route {b['label']}",
            "distance_mi": round(b["miles"], 1),
            "duration_s": round(b["seconds"]),
            "arrival": arrival.isoformat(),
            "geometry": [[round(lat, 5), round(lon, 5)] for lat, lon in geo.simplify(b["raw"]["coords"])],
            "checkpoints": cps_out,
            "risk": {
                "miles_by_level": [round(m, 1) for m in rr.miles_by_level],
                "average": round(rr.average, 3),
                "max_level": max(c["level"] for c in cps_out),
            },
        })

    # 5) recommendation
    ranked = sorted(routes_out, key=risk.ranking_key)
    best = ranked[0]
    for r in routes_out:
        r["rank"] = ranked.index(r) + 1
        r["recommended"] = r is best
    reason = risk.recommendation_reason(best, [r for r in routes_out if r is not best])
    fastest_s = min(r["duration_s"] for r in routes_out)
    for r in routes_out:
        r["extra_time_pct"] = round(100 * (r["duration_s"] - fastest_s) / fastest_s) if fastest_s else 0
    warnings = []
    if len(routes_out) < 3:
        warnings.append(f"Only {len(routes_out)} distinct route(s) exist without a very long detour for this trip.")
    if best["risk"]["miles_by_level"][risk.NO_TRAVEL] > 0:
        warnings.append("Every route currently crosses No Travel conditions. Consider delaying departure.")

    # 6) heatmap: corridor points x 49 hours -> risk level (0..4) and intensity (0..100)
    seen, heat_points, heat_levels, heat_values = set(), [], [], []
    for lat, lon in corridor:
        k = heat_key_of(lat, lon)
        if k in seen:
            continue
        seen.add(k)
        rec = heat_weather[k]
        lv_row, val_row = [], []
        for h in range(HEATMAP_HOURS + 1):
            wind, rain, snow = services.value_at(rec, start + timedelta(hours=h))
            lv_row.append(risk.classify(wind, rain, snow, load)["level"])
            val_row.append(round(100 * risk.intensity(wind, rain, snow, load)))
        heat_points.append([round(k[0], 3), round(k[1], 3)])
        heat_levels.append(lv_row)
        heat_values.append(val_row)

    return {
        "origin": origin,
        "destination": dest,
        "departure": dep.isoformat(),
        "load_lb": load,
        "interval_mi": req["interval_mi"],
        "truck_time_factor": TRUCK_TIME_FACTOR,
        "weather_sources": sorted({rec.get("source", "open-meteo") for rec in list(weather.values()) + list(heat_weather.values())}),
        "recommended_id": best["id"],
        "recommendation_reason": reason,
        "warnings": warnings,
        "routes": routes_out,
        "heatmap": {
            "start": start.isoformat(),
            "hours": HEATMAP_HOURS,
            "cell_mi": round(step, 1),
            "points": heat_points,
            "levels": heat_levels,
            "values": heat_values,
        },
    }
