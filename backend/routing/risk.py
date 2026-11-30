"""Weather risk classification and route ranking.

Pure functions only (no network), so the rules from the brief are easy to test.

Levels (ordered): 0 Low, 1 Moderate, 2 High, 3 Severe, 4 No Travel.
"""
from dataclasses import dataclass, field

LOW, MODERATE, HIGH, SEVERE, NO_TRAVEL = range(5)
LEVEL_NAMES = ["Low", "Moderate", "High", "Severe", "No Travel"]


def wind_level(mph: float) -> int:
    """Wind: <25 Low, 25-34 Moderate, 35-44 High, 45-54 Severe, >=55 No Travel."""
    if mph >= 55:
        return NO_TRAVEL
    if mph >= 45:
        return SEVERE
    if mph >= 35:
        return HIGH
    if mph >= 25:
        return MODERATE
    return LOW


def rain_level(in_hr: float) -> int:
    """Rain: <0.10 Low, 0.10-0.25 Moderate, 0.25-0.50 High, 0.50-1.00 Severe, >1.00 No Travel."""
    if in_hr > 1.00:
        return NO_TRAVEL
    if in_hr >= 0.50:
        return SEVERE
    if in_hr >= 0.25:
        return HIGH
    if in_hr >= 0.10:
        return MODERATE
    return LOW


def snow_level(in_hr: float) -> int:
    """Snow: <0.5 Low, 0.5-1.0 Moderate, 1.0-2.0 High, 2.0-3.0 Severe, >3.0 No Travel."""
    if in_hr > 3.0:
        return NO_TRAVEL
    if in_hr >= 2.0:
        return SEVERE
    if in_hr >= 1.0:
        return HIGH
    if in_hr >= 0.5:
        return MODERATE
    return LOW


def load_adjusted_wind_level(mph: float, load_lb: float) -> int:
    """Apply the load rules on top of the plain wind level.

    - >=55 mph            -> No Travel for any load
    - 45-54 mph, >30,000 lb -> No Travel
    - 35-44 mph, >40,000 lb -> Severe
    """
    level = wind_level(mph)
    if 45 <= mph < 55 and load_lb > 30_000:
        return NO_TRAVEL
    if 35 <= mph < 45 and load_lb > 40_000:
        return max(level, SEVERE)
    return level


def classify(wind_mph: float, rain_in_hr: float, snow_in_hr: float, load_lb: float) -> dict:
    """Overall level is the worst of the three conditions (after load rules)."""
    parts = {
        "wind": load_adjusted_wind_level(wind_mph, load_lb),
        "rain": rain_level(rain_in_hr),
        "snow": snow_level(snow_in_hr),
    }
    level = max(parts.values())
    drivers = [k for k, v in parts.items() if v == level and level > LOW]
    return {"level": level, "level_name": LEVEL_NAMES[level], "parts": parts, "drivers": drivers}


def intensity(wind_mph: float, rain_in_hr: float, snow_in_hr: float, load_lb: float) -> float:
    """Continuous 0..1 score for the heatmap.

    Uses how close each value is to its No Travel threshold, and never shows
    less than the discrete level (so load rules are reflected too).
    """
    raw = max(wind_mph / 55.0, rain_in_hr / 1.0, snow_in_hr / 3.0)
    level = classify(wind_mph, rain_in_hr, snow_in_hr, load_lb)["level"]
    return round(min(1.0, max(raw, level / 4.0)), 3)


@dataclass
class RouteRisk:
    miles_by_level: list = field(default_factory=lambda: [0.0] * 5)
    weighted_sum: float = 0.0
    total_miles: float = 0.0

    def add(self, level: int, miles: float) -> None:
        self.miles_by_level[level] += miles
        self.weighted_sum += level * miles
        self.total_miles += miles

    @property
    def average(self) -> float:
        return self.weighted_sum / self.total_miles if self.total_miles else 0.0


def ranking_key(route: dict) -> tuple:
    """Sort key from the brief: fewest Severe miles, fewest High miles,
    lowest average risk, shortest travel time.

    No Travel miles are worse than Severe, so they are compared first.
    Miles are rounded to 0.1 so tiny sampling differences don't decide a tie.
    """
    m = route["risk"]["miles_by_level"]
    return (
        round(m[NO_TRAVEL], 1),
        round(m[SEVERE], 1),
        round(m[HIGH], 1),
        round(route["risk"]["average"], 3),
        route["duration_s"],
    )


def recommendation_reason(best: dict, others: list) -> str:
    """Short plain-English reason for why `best` won."""
    if not others:
        return "Only one route was available."
    b = best["risk"]["miles_by_level"]
    keys = [(NO_TRAVEL, "No Travel"), (SEVERE, "Severe"), (HIGH, "High")]
    for idx, name in keys:
        if any(round(o["risk"]["miles_by_level"][idx], 1) > round(b[idx], 1) for o in others):
            return f"Fewest {name}-risk miles ({b[idx]:.0f} mi)."
        if any(round(o["risk"]["miles_by_level"][idx], 1) != round(b[idx], 1) for o in others):
            break
    if any(round(o["risk"]["average"], 3) > round(best["risk"]["average"], 3) for o in others):
        return f"Same Severe/High exposure, lowest average risk ({best['risk']['average']:.2f})."
    return "Weather risk is equal, so the fastest route wins."
