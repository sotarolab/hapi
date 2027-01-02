"""Score the forecasts at the flood gauges against the NWS observed series (data/gauge_obs, kept by live.py).
For every flood that is over, each product's forecast of the peak is set beside the peak observed: the HEFS
hourly ensemble (data/hefs_hourly), the NWS official forecast (data/nwps_forecast) and any hourly model under
data/forecasts/<model>/<lid>/<issue hour>.csv.

Run: python score_gauges.py [out_dir]   (default: data/)
     writes out/scores/flood_peaks.csv, one row per flood, product and lead
"""

from __future__ import annotations

import csv
import gzip
import json
import statistics
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from archive import FLOOD
from contract import check_forecast
from live import rating_latest, rating_stage
from score import percentiles, read_hefs_hourly

PEAK_LEADS = (6, 24, 72, 120)  # hours before the observed peak at which a forecast of it is scored
EVENT_GAP = timedelta(hours=24)  # a flood is over once the river has been below the stage this long
WINDOW = timedelta(hours=24)  # a forecast's peak is looked for this long either side of the observed one
REACH = timedelta(days=16)  # a file older than this before a peak is not opened: newer ones replaced it long ago
COLUMNS = [
    "lid", "start", "peak_time", "obs_ft", "obs_cfs", "category", "product", "lead_h", "known", "fcst_ft",
    "fcst_cfs", "fcst_time", "low_cfs", "high_cfs", "low_ft", "high_ft", "inside", "error_ft", "error_h",
    "fcst_category",
]  # fmt: skip

Issues = list[tuple[datetime, dict[datetime, list]]]  # (when it was known, {hour: values}), oldest first


def observed_hourly(out: Path, lid: str) -> dict[datetime, tuple[float | None, float | None]]:
    """{hour: (cfs, stage in ft)} from a gauge's observed record: the median of the readings in the hour
    ending at it, flow and stage each over the readings that have one. The record holds single bad readings
    (Guerneville, 88,800 cfs for one 15-minute value on 2026-12-12 between values of 249); a median of four
    drops one. The last row of a time is its value now, as NWS revised it."""
    d = out / "gauge_obs" / lid
    current = {}
    for p in sorted(d.glob("*.csv")) if d.is_dir() else []:
        with p.open(newline="") as f:
            current.update({r[0]: (r[1], r[2]) for r in list(csv.reader(f))[1:]})
    hours: dict[datetime, tuple[list[float], list[float]]] = {}
    for t, values in current.items():
        at = datetime.fromisoformat(t.replace("Z", "+00:00"))
        whole = at.replace(minute=0, second=0, microsecond=0)
        kept = hours.setdefault(whole if at == whole else whole + timedelta(hours=1), ([], []))
        for column, v in zip(kept, values):
            if v:
                column.append(float(v))
    median = lambda v: statistics.median(v) if v else None
    return {t: (median(cfs), median(ft)) for t, (cfs, ft) in sorted(hours.items())}


def events(stages: dict[datetime, float], threshold: float) -> list[tuple[datetime, datetime, float]]:
    """(first hour, peak hour, peak in ft) of each finished flood: a run of hours at or above `threshold`, two
    such hours under EVENT_GAP apart being the same flood, and the flood over once the newest observation is
    EVENT_GAP past its last hour. The peak is the first hour of the highest stage."""
    runs: list[list[datetime]] = []
    for t in sorted(t for t, ft in stages.items() if ft >= threshold):
        if runs and t - runs[-1][-1] < EVENT_GAP:
            runs[-1].append(t)
        else:
            runs.append([t])
    found = []
    for run in runs:
        if max(stages) - run[-1] >= EVENT_GAP:
            peak = max(run, key=lambda t: (stages[t], -t.timestamp()))
            found.append((run[0], peak, stages[peak]))
    return found


def known_before(issues: Issues, t: datetime, lead_hours: float) -> tuple[datetime, dict[datetime, list]] | None:
    """The forecast that counts for hour `t` at a lead: the newest of `issues` known at least `lead_hours`
    before `t` that has a value for `t`. HEFS and the official forecast are known from the time hapi archived
    them, a model from its issue hour. The page draws its past bands by the same rule (site.past_forecasts)."""
    for known, rows in reversed(issues):
        if t - known >= timedelta(hours=lead_hours) and t in rows:
            return known, rows
    return None


def stamped(p: Path) -> datetime:
    """When the archive saved a file, from its name."""
    return datetime.strptime(p.stem, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


def hefs_issues(out: Path, lid: str, keep=lambda known: True) -> Issues:
    """Every archived hourly HEFS file of a gauge `keep` wants: {hour: members in cfs, None for a missing one}."""
    d = out / "hefs_hourly" / lid
    return [
        (stamped(p), {t: m for t, m in read_hefs_hourly(p)[1] if any(v is not None for v in m)})
        for p in (sorted(d.glob("*.gz")) if d.is_dir() else [])
        if keep(stamped(p))
    ]


def official_issues(out: Path, lid: str, keep=lambda known: True) -> Issues:
    """Every archived official forecast of a gauge `keep` wants: {hour: [stage in ft, flow in cfs or None]}."""
    d = out / "nwps_forecast" / lid
    found = []
    for p in sorted(d.glob("*.gz")) if d.is_dir() else []:
        if keep(stamped(p)):
            body = json.loads(gzip.decompress(p.read_bytes()))
            scale = 1000 if body.get("secondaryUnits") == "kcfs" else 1
            rows = {
                datetime.fromisoformat(r["validTime"].replace("Z", "+00:00")): [
                    r["primary"],
                    None if r.get("secondary") is None or r["secondary"] < 0 else r["secondary"] * scale,
                ]
                for r in body.get("data", [])
                if r.get("primary") is not None and r["primary"] > -999  # NWPS marks a missing value -999
            }
            found.append((stamped(p), rows))
    return found


def model_issues(out: Path, lid: str, keep=lambda known: True) -> dict[str, Issues]:
    """{model: every hourly forecast of a gauge `keep` wants, as {hour: [its median in cfs]}}. A file that breaks
    the contract is left out, as score.py leaves it out."""
    found: dict[str, Issues] = {}
    for d in sorted((out / "forecasts").glob(f"*/{lid}")) if (out / "forecasts").is_dir() else []:
        for p in sorted(d.glob("*T*Z.csv")):
            known = datetime.strptime(p.stem, "%Y-%m-%dT%HZ").replace(tzinfo=UTC)
            if keep(known) and not check_forecast(p):
                with p.open() as f:
                    rows = {
                        datetime.strptime(r["time"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC): [float(r["q50"])]
                        for r in csv.DictReader(f)
                    }
                found.setdefault(d.parent.name, []).append((known, rows))
    return found


def forecast_peak(product: str, rows: dict[datetime, list], peak_at: datetime, rating: list) -> dict:
    """A forecast's peak within WINDOW of the observed peak hour: its stage, flow and hour, and for HEFS the 5
    and 95% of its members' peaks. The official forecast is issued in feet; a flow becomes a stage on `rating`
    and has none outside the curve. HEFS gives the median of its members' peaks, each at its own hour, at the
    median of those hours; a model gives the peak of its median line."""
    near = {t: v for t, v in sorted(rows.items()) if abs(t - peak_at) <= WINDOW}
    highest = lambda series: max(series, key=lambda pair: (pair[1], -pair[0].timestamp()))  # its first hour
    feet = lambda cfs: None if cfs is None else rating_stage(rating, cfs)
    if product == "official":
        t, ft = highest([(t, v[0]) for t, v in near.items()])
        return {"fcst_ft": ft, "fcst_cfs": near[t][1], "fcst_time": t}
    if product != "hefs":
        t, cfs = highest([(t, v[0]) for t, v in near.items()])
        return {"fcst_ft": feet(cfs), "fcst_cfs": cfs, "fcst_time": t}
    traces = [[(t, v) for t, v in zip(near, member) if v is not None] for member in zip(*near.values())]
    peaks = [highest(trace) for trace in traces if trace]
    low, mid, high = percentiles([v for _, v in peaks], (0.05, 0.5, 0.95))
    return {
        "fcst_ft": feet(mid),
        "fcst_cfs": mid,
        "fcst_time": sorted(t for t, _ in peaks)[len(peaks) // 2],
        "low_cfs": low,
        "high_cfs": high,
        "low_ft": feet(low),
        "high_ft": feet(high),
    }


def reached(alerts: list[dict], ft: float | None, cfs: float | None) -> str:
    """The highest flood category a stage reaches, or a flow where there is no stage; "" below them all."""
    at = lambda a: (ft >= a["ft"]) if ft is not None else (cfs is not None and a["cfs"] is not None and cfs >= a["cfs"])
    return next((a["label"] for a in reversed(alerts) if at(a)), "")


def flood_peaks(out: Path) -> list[dict]:
    """One row per finished flood, product and lead of PEAK_LEADS for which a forecast was known in time."""
    rows = []
    for lid in FLOOD:
        live = out / "live" / f"{lid}.json"
        alerts = json.loads(live.read_text()).get("alerts", []) if live.exists() else []
        observed = observed_hourly(out, lid) if alerts else {}
        stages = {t: ft for t, (_, ft) in observed.items() if ft is not None}
        floods = events(stages, alerts[0]["ft"]) if stages else []
        if not floods:
            continue
        # a forecast of a peak was known between REACH and the shortest lead before it: other files stay shut
        keep = lambda known: any(
            timedelta(hours=min(PEAK_LEADS)) <= peak_at - known <= REACH for _, peak_at, _ in floods
        )
        issues = {"official": official_issues(out, lid, keep), "hefs": hefs_issues(out, lid, keep)}
        issues.update(model_issues(out, lid, keep))
        for start, peak_at, obs_ft in floods:
            obs_cfs = observed[peak_at][0]
            rating = rating_latest(out, lid, at=peak_at)
            for product, series in issues.items():
                for lead in PEAK_LEADS:
                    found = known_before(series, peak_at, lead)
                    if found is None:
                        continue
                    fc = forecast_peak(product, found[1], peak_at, rating)
                    inside = None
                    if "low_cfs" in fc and obs_cfs is not None:
                        inside = int(fc["low_cfs"] <= obs_cfs <= fc["high_cfs"])
                    rows.append(
                        {
                            "lid": lid,
                            "start": start,
                            "peak_time": peak_at,
                            "obs_ft": obs_ft,
                            "obs_cfs": obs_cfs,
                            "category": reached(alerts, obs_ft, None),
                            "product": product,
                            "lead_h": lead,
                            "known": found[0],
                            **fc,
                            "inside": inside,
                            "error_ft": None if fc["fcst_ft"] is None else fc["fcst_ft"] - obs_ft,
                            "error_h": (fc["fcst_time"] - peak_at) / timedelta(hours=1),
                            "fcst_category": reached(alerts, fc["fcst_ft"], fc["fcst_cfs"]),
                        }
                    )
    return rows


def text(key: str, v) -> str:
    """A ledger cell: a time to the minute, a flow to the cfs, feet and hours to 0.01, nothing for None."""
    if isinstance(v, datetime):
        return f"{v:%Y-%m-%dT%H:%MZ}"
    if isinstance(v, float):
        return f"{v:.0f}" if key.endswith("_cfs") else f"{round(v, 2):g}"
    return "" if v is None else str(v)


def main(out: Path) -> int:
    rows = flood_peaks(out)
    path = out / "scores" / "flood_peaks.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        w.writerows([text(k, r.get(k)) for k in COLUMNS] for r in rows)
    floods = {(r["lid"], r["peak_time"]) for r in rows}
    print(
        f"{datetime.now(UTC):%Y-%m-%dT%H:%MZ} {len(floods)} finished floods at {len({lid for lid, _ in floods})} "
        f"gauges, {len(rows)} forecast peaks"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1] if len(sys.argv) > 1 else "data")))
