"""Real hydrological context for Genissiat dam (Rhone) from the Hub'Eau API.

Fetches the daily mean flow (QmnJ) history of the Rhone station closest to
Genissiat that actually returns data, computes empirical quantiles and
classifies the latest daily value as NORMAL / HIGH (>q90) / EXCEPTIONAL (>q99).

Run: uv run python -m amont.hubeau_context
Fails loudly (non-zero exit, message on stderr) on any HTTP error, timeout,
empty or malformed result. No fallback, no synthetic data.
"""

import json
import math
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = "https://hubeau.eaufrance.fr/api/v2/hydrometrie"
USER_AGENT = "Mozilla/5.0 (compatible; hackathon-client)"
TIMEOUT_S = 90
PAGE_SIZE = 5000

# Approximate position of Genissiat dam (from memory, not verified against
# an official source). Only used to rank candidate stations by distance.
DAM_LAT, DAM_LON = 46.0444, 5.8142
MAX_DISTANCE_KM = 40.0

# Rhone, Hub'Eau river code. QmnJ = daily mean flow; Hub'Eau returns l/s.
RHONE_CODE = "V---0000"
GRANDEUR = "QmnJ"

OUT_PATH = Path(__file__).resolve().parents[4] / "docs" / "presentation" / "data" / "hubeau_genissiat.json"


class HubeauError(RuntimeError):
    """Any failure talking to Hub'Eau or reading its answer."""


def get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            if resp.status not in (200, 206):  # 206 = partial page, normal for Hub'Eau
                raise HubeauError(f"HTTP {resp.status} for {url}")
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise HubeauError(f"HTTP {e.code} for {url}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise HubeauError(f"network error/timeout for {url}: {e}") from e
    except json.JSONDecodeError as e:
        raise HubeauError(f"invalid JSON from {url}: {e}") from e


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def candidate_stations() -> list[dict]:
    """Rhone stations within MAX_DISTANCE_KM of the dam, closest first."""
    fields = "code_station,libelle_station,latitude_station,longitude_station,en_service,date_ouverture_station"
    url = f"{BASE}/referentiel/stations?" + urllib.parse.urlencode(
        {"code_cours_eau": RHONE_CODE, "format": "json", "size": 200, "fields": fields}
    )
    data = get_json(url).get("data") or []
    if not data:
        raise HubeauError(f"empty station referential: {url}")
    out = []
    for s in data:
        if s.get("latitude_station") is None or s.get("longitude_station") is None:
            continue
        s["distance_km"] = haversine_km(DAM_LAT, DAM_LON, s["latitude_station"], s["longitude_station"])
        if s["distance_km"] <= MAX_DISTANCE_KM and s.get("en_service"):
            out.append(s)
    if not out:
        raise HubeauError(f"no in-service Rhone station within {MAX_DISTANCE_KM} km of the dam")
    return sorted(out, key=lambda s: s["distance_km"])


def fetch_daily_flow(code: str) -> tuple[list[tuple[str, float]], str]:
    """Full QmnJ history of one station, as [(date, m3/s)], plus first-page URL."""
    params = {
        "code_entite": code,
        "grandeur_hydro_elab": GRANDEUR,
        "sort": "asc",
        "size": PAGE_SIZE,
        "fields": "code_station,date_obs_elab,resultat_obs_elab",
    }
    url = f"{BASE}/obs_elab?" + urllib.parse.urlencode(params)
    first_url, rows = url, []
    while url:
        page = get_json(url)
        rows.extend(page.get("data") or [])
        url = page.get("next")
    series, seen, nulls = [], set(), 0
    for r in rows:
        d, v = r.get("date_obs_elab"), r.get("resultat_obs_elab")
        if d is None:
            raise HubeauError(f"row without date for station {code}: {r}")
        if v is None:
            nulls += 1
            continue
        if d in seen:
            raise HubeauError(f"duplicate date {d} for station {code}")
        seen.add(d)
        series.append((d, float(v) / 1000.0))  # l/s -> m3/s
    if nulls:
        print(f"note: {nulls} days without value skipped for {code}", file=sys.stderr)
    return series, first_url


def quantile(sorted_vals: list[float], q: float) -> float:
    """Empirical quantile with linear interpolation (numpy default)."""
    pos = (len(sorted_vals) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def classify(value: float, q90: float, q99: float) -> str:
    if value > q99:
        return "EXCEPTIONAL"
    if value > q90:
        return "HIGH"
    return "NORMAL"


def main() -> int:
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    chosen = None
    for st in candidate_stations():
        series, source_url = fetch_daily_flow(st["code_station"])
        if series:
            chosen = st
            break
        print(f"skip {st['code_station']} {st['libelle_station']}: no {GRANDEUR} data", file=sys.stderr)
    if chosen is None:
        raise HubeauError("no candidate station returned any daily flow data")

    series.sort()
    flows = sorted(v for _, v in series)
    q50, q90, q99 = (quantile(flows, q) for q in (0.50, 0.90, 0.99))
    latest_date, latest_val = series[-1]
    top5 = sorted(series, key=lambda dv: dv[1], reverse=True)[:5]
    latest_age_days = (datetime.now(timezone.utc).date() - datetime.fromisoformat(latest_date).date()).days

    result = {
        "station": {
            "code": chosen["code_station"],
            "name": chosen["libelle_station"],
            "latitude": chosen["latitude_station"],
            "longitude": chosen["longitude_station"],
            "distance_to_dam_km_approx": round(chosen["distance_km"], 1),
        },
        "variable": "QmnJ, daily mean flow",
        "unit": "m3/s (Hub'Eau returns l/s in resultat_obs_elab; divided by 1000)",
        "period": {"start": series[0][0], "end": latest_date},
        "n_days": len(series),
        "quantiles_m3s": {"q50": round(q50, 3), "q90": round(q90, 3), "q99": round(q99, 3)},
        "latest": {
            "date": latest_date,
            "flow_m3s": round(latest_val, 3),
            "age_days": latest_age_days,
            "class": classify(latest_val, q90, q99),
        },
        "top5_daily_flows": [{"date": d, "flow_m3s": round(v, 3)} for d, v in top5],
        "series": [{"date": d, "m3s": round(v, 3)} for d, v in series],
        "source_url": source_url,
        "fetched_at": fetched_at,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")

    summary = {k: v for k, v in result.items() if k != "series"}
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"written: {OUT_PATH}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except HubeauError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
