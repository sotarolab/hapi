"""Archive the weather forecast at every point the site shows: hourly precipitation and freezing level from
four models, temperature, snowfall, snow depth, wind gusts and soil moisture where a model serves them, and
integrated vapor transport (IVT) computed from GFS winds and humidity on pressure levels.
Source: Open-Meteo (no key). One derived file per point and run, data/weather/<point>/<UTC time>.gz;
site.py turns the newest into the page's weather panel and the atmospheric river scale.
At a point with a basin, one more request asks for the rain at the points basins.py chose inside it; the file keeps
every point's answer and their mean, the basin rain the page shows.

Run: python weather.py [out_dir]   (default: data/)
"""

from __future__ import annotations

import json
import math
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from archive import fetch, save
from basins import BASINS
from points import GAUGES, RESERVOIRS

MODELS = {"gfs_seamless": "GFS", "ecmwf_ifs025": "ECMWF", "icon_seamless": "ICON", "ncep_nbm_conus": "NBM"}
IVT_MODEL = "gfs_seamless"  # the only one Open-Meteo serves with every level below
LEVELS = [1000, 975, 950, 925, 900, 850, 800, 700, 600, 500, 400, 300]  # hPa, surface upward
LEVEL_VARS = ["wind_speed", "wind_direction", "relative_humidity", "temperature"]
GRAVITY = 9.81
FRESH_HOURS = 5  # Open-Meteo refreshes each 6 h cycle; the archive job runs hourly for the observed flow

API = "https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&forecast_days=7&timezone=UTC"
# variable -> the key it is archived under, with its unit. Soil moisture comes in layers that differ by model.
SURFACE_VARS = {
    "precipitation": "precip_mm",
    "freezing_level_height": "freezing_m",
    "temperature_2m": "temperature_c",
    "snowfall": "snowfall_cm",
    "snow_depth": "snow_depth_m",
    "wind_gusts_10m": "gust_kmh",
}
SOIL_LAYERS = {
    "soil_moisture_0_to_10cm": "0-10 cm",
    "soil_moisture_10_to_40cm": "10-40 cm",
    "soil_moisture_0_to_7cm": "0-7 cm",
}
SURFACE = API + "&hourly=" + ",".join([*SURFACE_VARS, *SOIL_LAYERS]) + "&models=" + ",".join(MODELS)
SAMPLE = API + "&hourly=precipitation&models=" + ",".join(MODELS)  # lat and lon take a list: one answer a location
PROFILE = (
    API
    + "&wind_speed_unit=ms&models="
    + IVT_MODEL
    + "&hourly="
    + ",".join(f"{v}_{p}hPa" for p in LEVELS for v in LEVEL_VARS)
)


def transport(flux: list[tuple[float, float, float]]) -> tuple[float, float]:
    """Eastward and northward IVT (kg/m/s) from the moisture flux at each level. Rows are (pressure Pa, q*u,
    q*v), ordered from the surface upward; the flux is integrated over pressure by the trapezoid rule and
    divided by g."""
    qu, qv = (sum((lo[k] + hi[k]) / 2 * (lo[0] - hi[0]) for lo, hi in zip(flux, flux[1:])) / GRAVITY for k in (1, 2))
    return qu, qv


def ivt(profile: list[tuple]) -> float | None:
    """IVT magnitude (kg/m/s) from one sounding. Rows are (pressure hPa, wind speed m/s, wind direction deg,
    relative humidity %, temperature C), ordered from the surface upward. None if any value is missing.

    Specific humidity comes from RH and temperature (Bolton 1980); `transport` integrates the moisture flux."""
    flux = []
    for p, speed, direction, rh, temp in profile:
        if None in (speed, direction, rh, temp):
            return None
        e = min(max(rh, 0) / 100 * 6.112 * math.exp(17.67 * temp / (temp + 243.5)), p * 0.99)  # vapor pressure, hPa
        q = 0.622 * e / (p - 0.378 * e)
        a = math.radians(direction)  # the direction the wind blows from
        flux.append((p * 100, -q * speed * math.sin(a), -q * speed * math.cos(a)))
    return math.hypot(*transport(flux))


def derive(surface: dict, profile: dict) -> dict:
    """The two Open-Meteo answers reduced to what is archived: hourly times (UTC), each surface variable per
    model under its key in SURFACE_VARS, soil moisture (m3/m3) per model and layer, and IVT (kg/m/s). A model
    with no values for a variable is left out."""
    s, p = surface["hourly"], profile["hourly"]
    if s["time"] != p["time"]:
        raise ValueError("surface and profile times differ")
    has = lambda key: any(v is not None for v in s.get(key, []))
    by_model = lambda var: {name: s[f"{var}_{m}"] for m, name in MODELS.items() if has(f"{var}_{m}")}
    values = [
        ivt([(lev, *(p[f"{v}_{lev}hPa"][i] for v in LEVEL_VARS)) for lev in LEVELS]) for i in range(len(p["time"]))
    ]
    return {
        "times": s["time"],
        **{key: by_model(var) for var, key in SURFACE_VARS.items()},
        "soil_m3m3": {
            f"{name} {layer}": s[f"{var}_{m}"]
            for var, layer in SOIL_LAYERS.items()
            for m, name in MODELS.items()
            if has(f"{var}_{m}")
        },
        "ivt": [None if v is None else round(v) for v in values],
    }


def sample_url(points: list[list[float]]) -> str:
    """The request for rain at a basin's sample points, [lat, lon] each."""
    return SAMPLE.format(lat=",".join(str(lat) for lat, _ in points), lon=",".join(str(lon) for _, lon in points))


def basin_rain(answer: dict | list, times: list[str]) -> dict:
    """Open-Meteo's answer for a basin's sample points reduced to what is archived: every sample with where the
    source placed it and its hourly rain (mm) per model, and the basin rain per model, the mean of the samples.
    An hour where a sample has no value has no mean, and a model with no mean at all is left out."""
    blocks = answer if isinstance(answer, list) else [answer]  # one location is answered bare, several as a list
    if any(b["hourly"]["time"] != times for b in blocks):
        raise ValueError("sample and point times differ")
    samples = [
        {
            "lat": b["latitude"],
            "lon": b["longitude"],
            "elevation_m": b["elevation"],
            "precip_mm": {name: b["hourly"][f"precipitation_{m}"] for m, name in MODELS.items()},
        }
        for b in blocks
    ]
    mean = lambda hour: None if None in hour else round(sum(hour) / len(hour), 2)
    means = {name: [mean(hour) for hour in zip(*(s["precip_mm"][name] for s in samples))] for name in MODELS.values()}
    return {
        "basin_precip_mm": {m: v for m, v in means.items() if any(x is not None for x in v)},
        "basin_samples": samples,
    }


def fresh(out: Path, lid: str, now: datetime) -> bool:
    """True when the point's newest archived forecast is under FRESH_HOURS old (the stem is its UTC fetch time)."""
    files = sorted((out / "weather" / lid).glob("*.gz")) if (out / "weather" / lid).is_dir() else []
    return bool(files) and now - datetime.strptime(files[-1].stem, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC) < timedelta(
        hours=FRESH_HOURS
    )


def main(out: Path) -> int:
    now = datetime.now(UTC)
    saved = failed = skipped = 0
    points = {lid: v[1:3] for lid, v in {**RESERVOIRS, **GAUGES}.items()}
    for lid, (lat, lon) in points.items():
        if fresh(out, lid, now):
            skipped += 1
            continue
        bodies = [fetch(url.format(lat=lat, lon=lon)) for url in (SURFACE, PROFILE)]
        try:
            derived = derive(*(json.loads(b or b"") for b in bodies))  # a failed fetch reads as bad JSON
        except (TypeError, ValueError, KeyError) as e:  # a failed fetch, bad JSON, or Open-Meteo's error object
            failed += 1
            print(f"BAD PAYLOAD {lid} weather: {e!r}", file=sys.stderr)
            continue
        if lid in BASINS:
            try:
                answer = json.loads(fetch(sample_url(BASINS[lid]["samples"])) or b"")
                derived.update(basin_rain(answer, derived["times"]))
            except (
                TypeError,
                ValueError,
                KeyError,
            ) as e:  # the point is saved without it and the page shows point rain
                print(f"BAD PAYLOAD {lid} basin rain: {e!r}", file=sys.stderr)
        saved += save(out, lid, "weather", json.dumps(derived).encode(), now) is not None
    print(f"{now:%Y-%m-%dT%H:%MZ} weather: saved {saved} new, {failed} failed, {skipped} still fresh, of {len(points)}")
    return 0  # the page shows no weather panel for a point without a file; never block the official archive


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1] if len(sys.argv) > 1 else "data")))
