"""Geometry helpers: distances, sampling checkpoints along a route, corridor points."""
import math

EARTH_RADIUS_MI = 3958.7613
METERS_PER_MILE = 1609.344


def haversine_mi(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_MI * math.asin(math.sqrt(a))


def cumulative(coords, seg_seconds=None, time_factor=1.0):
    """Return cumulative miles and seconds for each vertex.

    coords: list of (lat, lon). seg_seconds: optional per-segment durations
    (len = len(coords) - 1) from the routing API. Without them, time is spread
    evenly by distance (caller passes total via time_factor scaling later).
    """
    miles = [0.0]
    secs = [0.0]
    for i in range(1, len(coords)):
        d = haversine_mi(*coords[i - 1], *coords[i])
        miles.append(miles[-1] + d)
        s = seg_seconds[i - 1] if seg_seconds else 0.0
        secs.append(secs[-1] + s * time_factor)
    return miles, secs


def _interp(a, b, t):
    return a + (b - a) * t


def point_at(coords, miles, secs, target_mi):
    """Position and elapsed seconds at `target_mi` along the line (linear interpolation)."""
    if target_mi <= 0:
        return coords[0], secs[0]
    if target_mi >= miles[-1]:
        return coords[-1], secs[-1]
    lo, hi = 0, len(miles) - 1
    while lo < hi - 1:  # binary search for the segment
        mid = (lo + hi) // 2
        if miles[mid] <= target_mi:
            lo = mid
        else:
            hi = mid
    seg = miles[hi] - miles[lo]
    t = 0.0 if seg == 0 else (target_mi - miles[lo]) / seg
    lat = _interp(coords[lo][0], coords[hi][0], t)
    lon = _interp(coords[lo][1], coords[hi][1], t)
    return (lat, lon), _interp(secs[lo], secs[hi], t)


def sample_checkpoints(coords, seg_seconds, interval_mi, time_factor=1.0):
    """Checkpoints at 0, interval, 2*interval, ... and the destination.

    Each checkpoint also gets `covers_mi`: the stretch of road it represents
    (half the gap to the previous and next checkpoint), so the covered miles
    add up exactly to the route length.
    """
    miles, secs = cumulative(coords, seg_seconds, time_factor)
    total = miles[-1]
    marks = [0.0]
    m = interval_mi
    while m < total - 1e-6:
        marks.append(m)
        m += interval_mi
    if total - marks[-1] > 1e-6:
        marks.append(total)

    out = []
    for i, mark in enumerate(marks):
        (lat, lon), elapsed = point_at(coords, miles, secs, mark)
        prev_gap = mark - marks[i - 1] if i > 0 else 0.0
        next_gap = marks[i + 1] - mark if i + 1 < len(marks) else 0.0
        out.append({
            "lat": round(lat, 5),
            "lon": round(lon, 5),
            "mile": round(mark, 2),
            "elapsed_s": elapsed,
            "covers_mi": (prev_gap + next_gap) / 2.0,
        })
    return out, total, secs[-1]


def offset_point(lat, lon, bearing_deg, dist_mi):
    """Point `dist_mi` away from (lat, lon) on a compass bearing."""
    br = math.radians(bearing_deg)
    d = dist_mi / EARTH_RADIUS_MI
    p1, l1 = math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(br))
    l2 = l1 + math.atan2(math.sin(br) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


def bearing(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def corridor_points(coords, step_mi, width_mi):
    """Points along the route plus points `width_mi` to each side, every `step_mi`."""
    miles, secs = cumulative(coords)
    total = miles[-1]
    pts = []
    m = 0.0
    while m <= total + 1e-6:
        (lat, lon), _ = point_at(coords, miles, secs, m)
        (lat2, lon2), _ = point_at(coords, miles, secs, min(total, m + 1.0))
        if (lat2, lon2) == (lat, lon):
            (lat2, lon2), _ = point_at(coords, miles, secs, max(0.0, m - 1.0))
            brg = bearing(lat2, lon2, lat, lon)
        else:
            brg = bearing(lat, lon, lat2, lon2)
        pts.append((lat, lon))
        for side in (-90, 90):
            pts.append(offset_point(lat, lon, brg + side, width_mi))
        m += step_mi
    return pts


def simplify(coords, max_points=1200):
    """Keep every n-th vertex (plus the last) so the map stays fast."""
    if len(coords) <= max_points:
        return coords
    step = math.ceil(len(coords) / max_points)
    out = coords[::step]
    if out[-1] != coords[-1]:
        out.append(coords[-1])
    return out
