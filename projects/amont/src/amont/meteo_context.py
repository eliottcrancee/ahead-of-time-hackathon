"""Hourly precipitation forecast for the next 48 h near Genissiat dam, from Open-Meteo (Meteo-France AROME model).

AROME is a PHYSICAL numerical weather prediction model run by Meteo-France. It is NOT an AI model (nor is ARPEGE).
Pure `meteofrance_arome_france` stops about 47 h ahead (null values), so the 48 h window uses `meteofrance_seamless`:
AROME first, then ARPEGE. The API does not say which hour comes from which model.
One GET to the public Open-Meteo forecast API (no API key, no personal data). The position is APPROXIMATE
(46.05 N, 5.81 E, from memory, not an official coordinate of the dam); the API snaps it to its own model grid.
Writes docs/presentation/data/meteo_genissiat.json: model, fetch time, hourly series, totals over 24 h and 48 h,
max hourly mm, source URL. Not wired into the agent worker.

Run: cd projects/amont ; uv run python -m amont.meteo_context
Fails loudly (message on stderr, exit 1) on HTTP error, timeout, empty or malformed response. No fallback.
"""

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API_URL = "https://api.open-meteo.com/v1/forecast"
# Meteo-France AROME first, ARPEGE after. Pure `meteofrance_arome_france` returns nulls past ~47 h (checked 2026-12-05).
MODEL = "meteofrance_seamless"
LAT, LON = 46.05, 5.81  # approximate position of Genissiat dam
HOURS = 48
TIMEOUT_S = 30
USER_AGENT = "Mozilla/5.0 (compatible; hackathon-client)"

OUT_PATH = Path(__file__).resolve().parents[4] / "docs" / "presentation" / "data" / "meteo_genissiat.json"


class MeteoError(RuntimeError):
    """Any failure talking to Open-Meteo or reading its answer."""


def fetch_forecast() -> tuple[dict, str]:
    """One GET. Returns (parsed JSON, request URL). Raises MeteoError on any failure."""
    params = {
        "latitude": LAT,
        "longitude": LON,
        "hourly": "precipitation",
        "models": MODEL,
        "forecast_days": 3,  # covers the next 48 h from any hour of today
        "timezone": "UTC",
    }
    url = f"{API_URL}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            if resp.status != 200:
                raise MeteoError(f"HTTP {resp.status} for {url}")
            return json.loads(resp.read().decode("utf-8")), url
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise MeteoError(f"HTTP {e.code} for {url} {detail}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise MeteoError(f"network error/timeout for {url}: {e}") from e
    except json.JSONDecodeError as e:
        raise MeteoError(f"invalid JSON from {url}: {e}") from e


def next_hours(data: dict, now: datetime) -> tuple[list[dict], str]:
    """Return the HOURS hourly values starting at the current UTC hour, and the unit. Fails on null or short data."""
    try:
        hourly = data["hourly"]
        times, values = hourly["time"], hourly["precipitation"]
        unit = data["hourly_units"]["precipitation"]
    except (KeyError, TypeError) as e:
        raise MeteoError(f"malformed response, missing key {e}") from e
    if not times or len(times) != len(values):
        raise MeteoError("empty or inconsistent hourly series")
    start = now.replace(minute=0, second=0, microsecond=0, tzinfo=None)
    series = []
    for t, v in zip(times, values):
        dt = datetime.fromisoformat(t)
        if dt < start or dt >= start + timedelta(hours=HOURS):
            continue
        if not isinstance(v, (int, float)):
            raise MeteoError(f"null or non-numeric precipitation at {t} (model horizon too short?)")
        series.append({"time_utc": t, "precip_mm": float(v)})
    if len(series) != HOURS:
        raise MeteoError(f"expected {HOURS} hourly values from {start.isoformat()}, got {len(series)}")
    return series, unit


def main() -> int:
    now = datetime.now(timezone.utc)
    data, url = fetch_forecast()
    series, unit = next_hours(data, now)
    mm = [h["precip_mm"] for h in series]
    peak = max(series, key=lambda h: h["precip_mm"])
    result = {
        "model": MODEL,
        "model_note": "Meteo-France seamless = AROME France then ARPEGE past the AROME horizon: physical weather models, not AI. "
        "Name as requested: the API does not echo it, nor say which hour comes from which model.",
        "position_approx": {"latitude_requested": LAT, "longitude_requested": LON,
                            "latitude_grid": data.get("latitude"), "longitude_grid": data.get("longitude"),
                            "elevation_m": data.get("elevation")},
        "fetched_at": now.isoformat(timespec="seconds"),
        "window": {"start_utc": series[0]["time_utc"], "hours": HOURS},
        "unit": unit,
        "total_24h_mm": round(sum(mm[:24]), 2),
        "total_48h_mm": round(sum(mm), 2),
        "max_hourly_mm": peak["precip_mm"],
        "max_hourly_time_utc": peak["time_utc"],
        "hourly": series,
        "source_url": url,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")

    print(json.dumps({k: v for k, v in result.items() if k != "hourly"}, indent=2, ensure_ascii=False))
    print(f"written: {OUT_PATH}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except MeteoError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
