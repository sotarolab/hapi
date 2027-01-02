"""Build the static site's data from the archive, observations and scores: data/site/index.json (points, the
record, the scorecards) and data/site/points/<lid>.json (recent observations, the newest HEFS fan, the newest
model forecasts, the NWS official forecast, the weather panel, the week's hourly flow and the flood categories). The client at app/ reads these files from the data branch.

Run: python site.py [out_dir]   (default: data/)
"""

from __future__ import annotations

import csv
import gzip
import json
import random
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from ar_scale import IVT_AR_THRESHOLD, classify_ar
from basins import BASINS, OUTLINES
from contract import check_forecast, read_manifest
from ivt_field import load as load_ivt
from live import CATEGORIES, rating_latest, rating_stage
from points import BELOW_DAM, GAUGES, RESERVOIRS
from score import LEADS, LEVELS, NOISY, SCORED, percentiles, read_hefs, read_hefs_hourly, read_obs
from score_gauges import FLOOD_DAYS, known_before, main_category
from score_gauges import member_peaks as peaks_within

MIN_PAIRS = 20  # a scorecard cell with fewer forecast-days is shown but flagged thin
MIN_ISSUE_DAYS = 20  # a row of HEFS against a model with fewer issue days is shown but flagged thin
MIN_FLOODS = 10  # a row of the Lab's flood-peak table with fewer floods is shown but flagged thin
BOOT = 1000  # resamples of whole days behind each interval in the Lab's gauge tables
CALIBRATION = (24, 120)  # the leads, in hours, whose calibration the Lab draws for HEFS
FLOOD_LEADS = (72, 24)  # hours before the observed peak that a gauge's own table of floods gives
# A model with no issue for this long has left the Lab: 14 days is the longest lead, so by then every forecast
# it made has been scored. Its rows stay in the ledger. A missed day or two does not take a model off.
RETIRED_DAYS = 14
# Issue #30, ten years of HEFS analyses against two observed series. At SAME_FLOW the analysis matches the scored
# CDEC inflow (its distance to the inflow is at most 1.2 times its distance to full natural flow); at OTHER_FLOW
# it runs nearer full natural flow, so HEFS's score there is partly the gap between two flows. The two scored
# points in neither set were not measured.
SAME_FLOW = {"EXQC1", "ISAC1", "TMDC1", "SCSC1"}
OTHER_FLOW = {"FRAC1", "FOLC1", "NMSC1", "ORDC1", "SHDC1"}
VERSUS_COLUMNS = [  # short, so ten columns fit the Lab's width; the note under the heading spells them out
    "Issue days",
    "Forecast-days",
    "QS HEFS",
    "QS model",
    "Model / HEFS",
    "Skill HEFS",
    "Skill model",
    "Cover HEFS",
    "Cover model",
]
OBS_DAYS = 120
WEATHER_PAST_DAYS = 7
IVT_PAST_HOURS = 48
# A model whose newest issue is older than this has stopped issuing and is not drawn: two days for a daily
# product, six hours for one that issues every hour.
STALE_HOURS = 48
STALE_HOURS_HOURLY = 6
# The past forecasts drawn over a gauge's observed hours: at each hour, the newest forecast made at least this
# many hours before it. The page offers the leads as a switch, the first one shown.
TRACE_LEADS = [(1, "1 h ahead"), (6, "6 h ahead"), (24, "24 h ahead")]
TRACE_HOURS = 7 * 24
QUANTILES = ["q05", "q25", "q50", "q75", "q95"]
HEFS_QUANTILES = ["p05", "p25", "p50", "p75", "p95"]
# The chance of flood counts the next five days of a HEFS file that runs thirty: about the span of the NWS
# official forecast beside it (111 hours on 2026-12-29), so the two describe the same storm. It counts from
# the build time, not the file's: a new file comes once or twice a day, and an hour already past is no chance.
# FLOOD_DAYS itself is score_gauges.py's, which tests the chance against what the river did.
MIN_CHANCE_DAYS = 10  # a range of the chance with fewer gauge-days has no measured share to quote
# The ranges the chance of flood is tested in: up to each edge, 0% on its own.
CHANCE_BINS = [(0.0, "0%"), (0.10, "1 to 10%"), (0.50, "11 to 50%"), (0.90, "51 to 90%"), (1.0, "over 90%")]
INFLOW_DAYS = 5  # the days after the issue day a reservoir's inflow volume is summed over
AF_PER_CFS_DAY = 86400 / 43560  # acre-feet in a day at 1 cfs: 1.98
# A day's mean outflow is flagged at this many times the mean of the day before and this many cfs more. A
# day's mean needs OUTFLOW_HOURS of its 24 hourly values.
RELEASE_RATIO, RELEASE_STEP, OUTFLOW_HOURS = 1.5, 500, 18
OUTFLOW_COLOUR = "--official"
FAN_DAYS = 15  # a gauge's hourly HEFS fan runs as far ahead as the daily fan of a reservoir
# What the page calls each model, until caudal writes a MODEL.json that names it. A product not listed keeps its own name.
MODEL_LABELS = {
    "quantile_inflow_v2_s0": "caudal daily inflow v2",
    "quantile_flow_hourly_v2_s0": "caudal hourly flow v2",
}
PACIFIC = ZoneInfo("America/Los_Angeles")
# A gauge's chart can draw the official forecast's earlier issues: the newest HISTORY_ISSUES among the files
# archived in the last HISTORY_DAYS days, in one hue from HISTORY_OLD (the darkest that still reads on the
# page's ground) to HISTORY_NEW.
HISTORY_DAYS = 7
HISTORY_ISSUES = 12
HISTORY_OLD, HISTORY_NEW = (23, 87, 172), (182, 213, 248)
# What a point wears on the map, in the legend's order: a reservoir, then a gauge by the highest flood category
# its official forecast still reaches (none, then live.CATEGORIES in order). The categories keep the order of
# colours of the NWS's river maps (yellow, orange, red, purple), so a reader who knows those reads this one.
STATUSES = [
    {"label": "Reservoir", "colour": "#4f7cff", "shape": "square"},
    {"label": "No flood forecast", "colour": "#9a9890", "shape": "circle"},
    {"label": "Action", "colour": "#f2c14e", "shape": "circle"},
    {"label": "Minor", "colour": "#ff9d2e", "shape": "circle"},
    {"label": "Moderate", "colour": "#e5484d", "shape": "circle"},
    {"label": "Major", "colour": "#c45cf2", "shape": "circle"},
]
LEGEND_NOTE = (
    "A gauge's colour is the highest NWS flood category its official forecast reaches in the hours ahead. "
    "A faint square is a reservoir that is archived but not scored. The outline is the basin above the selected "
    "point, as the USGS NLDI draws it; a reservoir's is taken at the USGS gauge below its dam."
)
# The colour steps of the IVT map: the peak-IVT thresholds of the AR scale (ar_scale.py), from the floor of AR
# conditions up. Below the first step the map shows nothing.
IVT_STEPS = [(250, "#3f73d8"), (500, "#35b3a0"), (750, "#f1c642"), (1000, "#f08a3c"), (1250, "#e2457c")]
GAUGE_PANELS = ("precip", "ivt", "soil")  # a gauge's weather charts, all in view: what drives the river there
OPEN_PANELS = (
    "precip",
    "ivt",
    "temperature",
)  # of a reservoir's seven charts, the ones in view before the reader picks
SOIL_COLOURS = ["--cool", "--ml", "--warn"]  # soil layers, in the order the files list them
WEATHER_COLOURS = {
    "GFS": "--cool",
    "ECMWF": "--ml",
    "ICON": "--warn",
    "NBM": "--official",
}  # tokens in app/src/index.css


def newest(d: Path, suffix: str) -> Path | None:
    files = sorted(d.glob(f"*{suffix}")) if d.is_dir() else []
    return files[-1] if files else None


def hefs_latest(out: Path, lid: str) -> dict | None:
    p = newest(out / "hefs_daily" / lid, ".gz")
    if p is None:
        return None
    fc = read_hefs(p)
    days = sorted(fc)[1 : LEADS.stop + 1]  # from the issue day on: the day before it is the analysis, already observed
    if not days:  # a file of missing values: no fan
        return None
    cols = list(zip(*(percentiles(fc[d]) for d in days)))
    return {
        "issued": p.stem,
        "dates": [d.isoformat() for d in days],
        **{k: [round(v) for v in c] for k, c in zip(["p05", "p25", "p50", "p75", "p95"], cols)},
    }


def hefs_hourly_latest(out: Path, lid: str, now: datetime) -> dict | None:
    """A gauge's HEFS fan, in hefs_latest's shape with hours for dates: from its newest hourly file, the
    quantiles of the members at each hour after `now`, for FAN_DAYS days. It is hourly flow, like the river
    beside it and the past fans before it, and the hours up to `now` are left to past_forecasts, so no hour is
    drawn twice. None with no file or no hour ahead."""
    p = newest(out / "hefs_hourly" / lid, ".gz")
    if p is None:
        return None
    rows = [
        (t, percentiles(members))
        for t, values in read_hefs_hourly(p)[1]
        if now < t <= now + timedelta(days=FAN_DAYS) and (members := [v for v in values if v is not None])
    ]
    if not rows:
        return None
    return {
        "issued": p.stem,
        "dates": [f"{t:%Y-%m-%dT%H:%MZ}" for t, _ in rows],
        **{k: [round(q[i]) for _, q in rows] for i, k in enumerate(["p05", "p25", "p50", "p75", "p95"])},
    }


def flow_text(cfs: float) -> str:
    """A flow as a tile writes it: whole under 10,000 cfs, in thousands above ("6,050", "19.7K", "123K")."""
    return f"{cfs:,.0f}" if cfs < 10_000 else f"{cfs / 1000:.{0 if cfs >= 100_000 else 1}f}K"


def with_feet(fan: dict | None, rating: list, keys: list[str]) -> dict | None:
    """A gauge's band with its quantiles in feet as well, under `ft`, for the stage view: each flow read off
    the rating curve, None past an end of it. The band as it is where the gauge has no curve."""
    if not fan or not rating:
        return fan
    feet = lambda cfs: None if (ft := rating_stage(rating, cfs)) is None else round(ft, 2)
    return {**fan, "ft": {k: [feet(v) for v in fan[k]] for k in keys}}


def peak_range(peaks: tuple[datetime, datetime, list[float]] | None, rating: list) -> str:
    """The 5 to 95% range of the HEFS members' peaks (member_peaks) as stages, as the board writes it:
    "26.8 to >50.0" where the range passes the top of the curve."""
    if not peaks:
        return "no ensemble"
    if not rating:
        return "no rating curve"
    low, high = percentiles(peaks[2], (0.05, 0.95))
    return f"{stage_text(rating, low, '>', '<')} to {stage_text(rating, high, '>', '<')}"


def stage_text(rating: list, flow: float, above: str = "above ", below: str = "below ") -> str:
    """A flow as a stage in feet, "12.3"; past an end of the rating curve, "above 50.0" or "below 4.1"."""
    ft = rating_stage(rating, flow)
    if ft is not None:
        return f"{ft:.1f}"
    low, high = min(rating, key=lambda p: p[1]), max(rating, key=lambda p: p[1])
    return f"{above}{high[0]:.1f}" if flow > high[1] else f"{below}{low[0]:.1f}"


def hefs_tile(
    hefs: dict | None, peaks: tuple[datetime, datetime, list[float]] | None = None, rating: list | None = None
) -> dict | None:
    """The HEFS tile of a point, in the weather tiles' shape. With `peaks` (member_peaks, a gauge): the median
    of the members' peaks over the days the chance of flood counts, with their 5 to 95% range, as stages
    where `rating` covers the median and as flows where it does not. Without (a reservoir): the median of day
    1, the day after the issue day, from the daily fan `hefs`. None when there is nothing to say."""
    if peaks:
        _, until, cfs = peaks
        low, mid, high = percentiles(cfs, (0.05, 0.5, 0.95))
        rating = rating or []
        staged = rating_stage(rating, mid) is not None
        spread = (
            f"{stage_text(rating, low)} to {stage_text(rating, high)} ft"
            if staged
            else f"{flow_text(low)} to {flow_text(high)}"
        )
        return {
            "label": f"HEFS peak, next {FLOOD_DAYS} days",
            "value": f"{stage_text(rating, mid)} ft" if staged else f"{flow_text(mid)} cfs",
            "note": (f"{flow_text(mid)} cfs · " if staged else "")
            + f"5-95% of {len(cfs)} members' peaks: {spread} · each at its own hour, by {both_times(until)}",
            "flag": None,
        }
    if hefs and len(hefs["dates"]) > 1 and len(hefs["dates"][0]) == 10:
        return {
            "label": "HEFS median, day 1",
            "value": f"{flow_text(hefs['p50'][1])} cfs",
            "note": f"5-95%: {flow_text(hefs['p05'][1])} to {flow_text(hefs['p95'][1])} · issued {hefs['issued'][:8]}",
            "flag": None,
        }
    return None


def model_label(product: str) -> str:
    return MODEL_LABELS.get(product, product)


def both_times(t: datetime) -> str:
    """An hour as the record writes it and as a Californian reads it: "Jan 6 12Z (4 am PST)", with the local
    day when it is not the UTC one: "Jan 2 04Z (Jan 1, 8 pm PST)". Minutes are written when there are any."""
    local = t.astimezone(PACIFIC)
    minutes = f":{t:%M}" if t.minute else ""
    day = "" if local.date() == t.date() else f"{local:%b} {local.day}, "
    clock = f"{local.hour % 12 or 12}{minutes} {'am' if local.hour < 12 else 'pm'} {local:%Z}"
    return f"{t:%b} {t.day} {t:%H}{minutes}Z ({day}{clock})"


def where(ft: float, alerts: list[dict]) -> str:
    """Where a stage sits among a gauge's flood categories, as the end of a sentence: ", above minor flood
    stage", ", below action stage"; nothing at a gauge with no category."""
    if not alerts:
        return ""
    name = lambda a: f"{a['label'].lower()} {'stage' if a['label'] == 'Action' else 'flood stage'}"
    reached = [a for a in alerts if ft >= a["ft"]]
    return f", above {name(reached[-1])}" if reached else f", below {name(alerts[0])}"


def peak_ahead(official: dict | None, now: datetime) -> tuple[str, float, float | None, bool] | None:
    """The highest stage of an official forecast among its hours from `now` on, hours past do not count: its
    hour, the stage, the flow, and whether it is the forecast's last hour (so still rising). None without one."""
    hour = f"{now:%Y-%m-%dT%H:%M:%SZ}"  # how the official forecast writes its hours
    hours = zip(official["times"], official["stage_ft"], official["flow_cfs"]) if official else []
    ahead = [h for h in hours if h[1] is not None and h[0] >= hour]
    if not ahead:
        return None
    t, ft, cfs = max(ahead, key=lambda h: h[1])
    return t, ft, cfs, t == ahead[-1][0]


def tile(label: str, value: str, *note: str) -> dict:
    """A tile in the weather tiles' shape; the parts of its note are joined with a dot, empty ones left out."""
    return {"label": label, "value": value, "note": " · ".join(n for n in note if n), "flag": None}


def gauge_tiles(
    live: dict, alerts: list[dict], official: dict | None, peaks: tuple | None, rating: list, now: datetime
) -> list[dict]:
    """A gauge's tiles, stage first, the unit its flood categories are in: the newest observed stage, the
    ensemble's peak (hefs_tile) and the peak of the official forecast in the hours ahead. A tile with no data
    is left out."""
    read = lambda t: datetime.fromisoformat(t.replace("Z", "+00:00"))
    cfs_text = lambda cfs: "" if cfs is None else f"{flow_text(cfs)} cfs"
    times = live.get("times", [])
    none = [None] * len(times)
    rows: list[tuple[str, float | None, float | None]] = list(
        zip(times, live.get("stage_ft") or none, live.get("cfs") or none)
    )
    staged = [(t, ft, cfs) for t, ft, cfs in rows if ft is not None]
    flowed = [(t, cfs) for t, _, cfs in rows if cfs is not None]
    tiles = []
    if staged:
        t, ft, cfs = staged[-1]
        tiles.append(tile("River now", f"{ft:.1f} ft", cfs_text(cfs), where(ft, alerts)[2:], both_times(read(t))))
    elif flowed:
        tiles.append(tile("River now", cfs_text(flowed[-1][1]), both_times(read(flowed[-1][0]))))
    tiles.append(hefs_tile(None, peaks, rating))
    peak = peak_ahead(official, now)
    if peak and official:
        t, ft, cfs, ends = peak
        issued = read(official["issued"]) if official["issued"] else None
        tiles.append(
            tile(
                "NWS official peak",
                f"{ft:.1f} ft",
                both_times(read(t)),
                cfs_text(cfs),
                where(ft, alerts)[2:],
                "still rising at its last hour" if ends else "",
                f"issued {issued:%b} {issued.day} {issued:%H:%M}Z" if issued else "",
            )
        )
    return [t for t in tiles if t]


def reservoir_tiles(obs: list, live: dict | None, hefs: dict | None) -> list[dict]:
    """A reservoir's tiles: the newest daily observed inflow, the newest hourly value and HEFS's day 1."""
    tiles = []
    if obs:
        day, cfs = obs[-1]
        tiles.append(tile(f"Observed {day:%b} {day.day}", f"{flow_text(cfs)} cfs", "CDEC daily mean inflow"))
    seen = [(t, v) for t, v in zip(live["times"], live["cfs"]) if v is not None] if live else []
    if seen and live:
        t = datetime.fromisoformat(seen[-1][0].replace("Z", "+00:00"))
        hour = f"{t:%b} {t.day}, {t.hour % 12 or 12} {'AM' if t.hour < 12 else 'PM'} UTC"
        tiles.append(tile(f"Hourly, {hour}", f"{flow_text(seen[-1][1])} cfs", live["source"]))
    return [t for t in [*tiles, hefs_tile(hefs)] if t]


def ops_latest(out: Path, lid: str) -> dict | None:
    """What live.py fetched of a reservoir's operation: the week's hourly outflow and storage and the newest
    top of conservation."""
    p = out / "reservoir_ops" / f"{lid}.json"
    return json.loads(p.read_text()) if p.exists() else None


def inflow_volumes(out: Path, lid: str) -> list[float] | None:
    """Each HEFS member's inflow volume over the INFLOW_DAYS days after the issue day, in acre-feet, from
    the newest daily file: a member is summed over its own days, so the range of the volumes is the
    ensemble's and not a sum of daily quantiles. None without those days, or where a member misses one."""
    p = newest(out / "hefs_daily" / lid, ".gz")
    fc = read_hefs(p) if p else {}
    days = [fc[d] for d in sorted(fc)[2 : 2 + INFLOW_DAYS]]  # after the analysis day and the issue day
    if len(days) < INFLOW_DAYS or len({len(d) for d in days}) != 1:
        return None
    return [sum(member) * AF_PER_CFS_DAY for member in zip(*days)]


def taf(af: float) -> str:
    """A volume in thousand acre-feet: one decimal under 100, whole above ("9.9", "438")."""
    return f"{af / 1000:,.1f}" if abs(af) < 99_950 else f"{af / 1000:,.0f}"


def ops_tiles(ops: dict | None, volumes: list[float] | None, lid: str) -> list[dict]:
    """A reservoir's operator tiles, each only where its data exists: storage against the top of
    conservation, the mean outflow of the newest 24 hours against the 24 before, and the inflow volume HEFS
    expects. Storage above the top of conservation and a step up in the outflow (RELEASE_RATIO, RELEASE_STEP)
    are flagged. Where HEFS forecasts the flow CDEC measures (SAME_FLOW) and the three are known, a fourth
    tile counts the members that would fill the space below the top of conservation at that outflow."""
    read = lambda t: datetime.fromisoformat(t.replace("Z", "+00:00"))
    warn = lambda t, flagged: {**t, "flag": "warn" if flagged else None}
    tiles = []
    space = outflow = None  # the space below top of conservation (af) and the day's mean outflow (cfs), if known
    times = ops["times"] if ops else []
    stored = [(t, v) for t, v in zip(times, ops["storage_af"] if ops else []) if v is not None]
    if stored and ops:
        t, af = stored[-1]
        top = ops["top_af"]
        if top is None:
            parts = []
        else:
            day = datetime.fromisoformat(ops["top_day"])
            limit = f"top of conservation ({taf(top)} TAF, {day:%b} {day.day})"
            parts = (
                [f"in the flood pool: {taf(af - top)} TAF above {limit}"]
                if af > top
                else [f"{af / top:.0%} of {limit}", f"{taf(top - af)} TAF of space below it"]
            )
        tiles.append(warn(tile("Storage", f"{taf(af)} TAF", *parts, both_times(read(t))), top is not None and af > top))
        space = top - af if top is not None and af <= top else None
    # Hourly outflow swings with power generation (Shasta, 300 to 3,400 cfs within a day), so the tile and the
    # flag compare the mean of the newest 24 hours with the mean of the 24 before them.
    flows = {read(t): v for t, v in zip(times, ops["outflow_cfs"] if ops else []) if v is not None}
    if flows:
        t = max(flows)
        day = lambda back: [v for h, v in flows.items() if 0 <= (t - h) / timedelta(hours=24) - back < 1]
        now, before = sum(day(0)) / len(day(0)), sum(day(1)) / max(len(day(1)), 1)
        known = min(len(day(0)), len(day(1))) >= OUTFLOW_HOURS
        outflow = now
        step = known and now >= RELEASE_RATIO * before and now - before >= RELEASE_STEP
        tiles.append(
            warn(
                tile(
                    "Outflow, 24 h mean",
                    f"{flow_text(now)} cfs",
                    f"{now - before:+,.0f} cfs on the 24 h before" if known else "",
                    f"newest hour {flow_text(flows[t])} cfs, {both_times(t)}",
                    f"flagged at {RELEASE_RATIO:g} times and {RELEASE_STEP} cfs more than the 24 h before",
                ),
                step,
            )
        )
    if volumes:
        low, mid, high = percentiles(volumes, (0.05, 0.5, 0.95))
        other = "HEFS forecasts a flow nearer full natural flow here, not this inflow" if lid in OTHER_FLOW else ""
        tiles.append(
            tile(
                f"HEFS inflow, next {INFLOW_DAYS} days",
                f"{taf(mid)} TAF",
                f"5-95% of {len(volumes)} members: {taf(low)} to {taf(high)} TAF",
                other,
            )
        )
        if lid in SAME_FLOW and space is not None and outflow is not None:
            released = outflow * AF_PER_CFS_DAY * INFLOW_DAYS
            n = sum(v - released > space for v in volumes)
            tiles.append(
                warn(
                    tile(
                        f"Chance of reaching the flood pool, {INFLOW_DAYS} days",
                        f"{n / len(volumes):.0%}",
                        f"{n} of {len(volumes)} HEFS members bring more than the {taf(space)} TAF of space and "
                        f"the {taf(released)} TAF released at {flow_text(outflow)} cfs",
                        "a raw count of members at a constant outflow, not scored",
                    ),
                    2 * n >= len(volumes),
                )
            )
    return tiles


def outflow_line(ops: dict | None) -> list[dict]:
    """The lines a reservoir's flow chart draws beside its inflow: the hourly outflow, where CDEC reports it."""
    if not ops or not any(v is not None for v in ops["outflow_cfs"]):
        return []
    return [{"label": "Outflow, hourly", "colour": OUTFLOW_COLOUR, "times": ops["times"], "values": ops["outflow_cfs"]}]


def summary(live: dict, alerts: list[dict], official: dict | None, flood: dict | None, now: datetime) -> str | None:
    """A gauge's page in sentences: the newest observed stage, the peak of the official forecast in the hours
    ahead, and the ensemble's count (flood_chance). A part with no data is left out; None with none."""
    read = lambda t: datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    flow = lambda cfs: "" if cfs is None else f" ({cfs:,.0f} cfs)"
    parts = []
    seen = [s for s in zip(live.get("times", []), live.get("stage_ft", []), live.get("cfs", [])) if s[1] is not None]
    if seen:
        t, ft, cfs = seen[-1]
        parts.append(f"The river was at {ft:.1f} ft{flow(cfs)} at {both_times(read(t))}{where(ft, alerts)}.")
    peak = peak_ahead(official, now)
    if peak:
        t, ft, cfs, ends = peak
        rising = ", and is still rising at its last hour" if ends else ""
        parts.append(
            f"The official forecast peaks at {ft:.1f} ft{flow(cfs)} on {both_times(read(t))}{where(ft, alerts)}{rising}."
        )
    if flood:
        parts.append(flood["sentence"])
    return " ".join(parts) or None


def issued_at(p: Path) -> datetime:
    """The issue time of a model forecast file, from its name: a day (at 00Z) or an hour."""
    return datetime.strptime(p.stem, "%Y-%m-%dT%HZ" if "T" in p.stem else "%Y-%m-%d").replace(tzinfo=UTC)


def stale(p: Path, now: datetime) -> bool:
    """Whether the newest file of a product, `p`, is too old to draw."""
    return now - issued_at(p) > timedelta(hours=STALE_HOURS_HOURLY if "T" in p.stem else STALE_HOURS)


def models_latest(out: Path, lid: str, now: datetime) -> dict:
    """The newest forecast of each model that still issues: one whose newest issue is under STALE_HOURS old."""
    models = {}
    for d in sorted((out / "forecasts").glob("*")) if (out / "forecasts").is_dir() else []:
        files = sorted((d / lid).glob("*.csv")) if (d / lid).is_dir() else []
        p = next((f for f in reversed(files) if not check_forecast(f)), None)  # the newest that holds the contract
        if p is None or stale(p, now):
            continue
        with p.open() as f:
            rows = list(csv.DictReader(f))
        hourly = "time" in rows[0]  # an hourly product: each value is drawn at its hour, a daily one at its day
        if hourly:  # the hours up to now are drawn by past_forecasts
            rows = [r for r in rows if r["time"] > f"{now:%Y-%m-%dT%H:%MZ}"]
            if not rows:
                continue
        models[d.name] = {
            "label": model_label(d.name),
            "issued": p.stem,
            "dates": [r["time" if hourly else "date"] for r in rows],
            "tile": tile(
                f"{model_label(d.name)}, {'next hour' if hourly else 'day 1'}",
                f"{flow_text(float(rows[0]['q50']))} cfs",
                f"5-95%: {flow_text(float(rows[0]['q05']))} to {flow_text(float(rows[0]['q95']))}",
                f"issued {p.stem}",
            ),
            **{k: [round(float(r[k])) for r in rows] for k in ["q05", "q25", "q50", "q75", "q95"] if k in rows[0]},
            "manifest": read_manifest(d / "MODEL.json"),
        }
    return models


def member_peaks(out: Path, lid: str, now: datetime) -> tuple[datetime, datetime, list[float]] | None:
    """(when the newest hourly HEFS file of a gauge was archived, the last hour counted, each member's peak in
    cfs) over the FLOOD_DAYS days after `now`. None with no file or no hour ahead."""
    p = newest(out / "hefs_hourly" / lid, ".gz")
    if p is None:
        return None
    known, hours = read_hefs_hourly(p)
    until = now + timedelta(days=FLOOD_DAYS)
    ahead = [(t, values) for t, values in hours if now <= t <= until and any(v is not None for v in values)]
    peaks = peaks_within(dict(ahead), now, until)
    return (known, ahead[-1][0], peaks) if peaks else None


def chance_rows(out: Path) -> list[dict]:
    """The ledger of the chance of flood (score_gauges.py): one row per gauge and day, with what happened."""
    path = out / "scores" / "flood_chance.csv"
    if not path.exists():
        return []
    with path.open() as f:
        return list(csv.DictReader(f))


def chance_bin(chance: float) -> int:
    """Which range of CHANCE_BINS a chance falls in."""
    return next(k for k, (edge, _) in enumerate(CHANCE_BINS) if chance <= edge)


def chance_record(rows: list[dict], chance: float) -> str:
    """What the ledger says of the range a chance falls in: how often the river reached the stage on the
    gauge-days the page gave a chance in that range, or how few such days there are yet."""
    k = chance_bin(chance)
    mine = [r for r in rows if chance_bin(int(r["reaching"]) / int(r["members"])) == k]
    label = CHANCE_BINS[k][1]
    if len(mine) < MIN_CHANCE_DAYS:
        return f"The page gave {label} on {len(mine)} gauge-days so far, too few to test."
    return f"Of {len(mine)} gauge-days the page gave {label}, the river reached it on {sum(int(r['flooded']) for r in mine)}."


def chance_tested(rows: list[dict]) -> dict | None:
    """The Lab's test of the chance of flood: a reliability table over its ranges, its Brier score beside that
    of always giving the overall share, and what followed the official forecast's yes and no. None with no row."""
    if not rows:
        return None
    pairs = [(int(r["reaching"]) / int(r["members"]), int(r["flooded"])) for r in rows]
    base = sum(y for _, y in pairs) / len(pairs)
    brier = sum((p - y) ** 2 for p, y in pairs) / len(pairs)
    lines = []
    for k, (_, label) in enumerate(CHANCE_BINS):
        mine = [y for p, y in pairs if chance_bin(p) == k]
        share = f"{sum(mine) / len(mine):.0%}" if mine else "–"
        lines.append(
            {
                "cells": [label, f"{len(mine):,}", str(sum(mine)), share],
                "thin": len(mine) < MIN_CHANCE_DAYS,
                "lid": None,
            }
        )
    said = {flag: [int(r["flooded"]) for r in rows if r["official"] == flag] for flag in ("1", "0")}
    official = [
        {
            "cells": [label, f"{len(said[flag]):,}", str(sum(said[flag]))],
            "thin": len(said[flag]) < MIN_CHANCE_DAYS,
            "lid": None,
        }
        for flag, label in (("1", "Forecast reached the stage"), ("0", "Forecast stayed below it"))
    ]
    return {
        "product": "gauges-chance",
        "label": "Chance of flood, tested",
        "note": (
            f"Each day at 12Z, at each gauge, the share of HEFS members whose peak reaches minor flood (the lowest "
            f"stage the gauge has a flow for, without one) in the next {FLOOD_DAYS} days, as the page showed it, "
            f"against whether the observed stage reached it in those days: {len(pairs):,} gauge-days, "
            f"{sum(y for _, y in pairs)} of them flooded ({base:.1%}). A reliable chance floods as often as it says. "
            f"Brier score {brier:.4f}, against {base * (1 - base):.4f} for giving {base:.1%} every day; lower is "
            f"better. One flood counts on each of the {FLOOD_DAYS} days before it, so the gauge-days are not "
            f"independent. A range with under {MIN_CHANCE_DAYS} gauge-days is dimmed."
        ),
        "tables": [
            {
                "label": "HEFS chance",
                "note": "",
                "columns": ["Chance the page gave", "Gauge-days", "Flooded", "Observed share"],
                "rows": lines,
            },
            {
                "label": "NWS official forecast",
                "note": "The newest official forecast known by 12Z, over the hours it covers of the same days.",
                "columns": ["What it said", "Gauge-days", "Flooded"],
                "rows": official,
            },
        ],
        "x": [],
        "x_label": "",
        "chart": None,
    }


def flood_chance(
    out: Path, lid: str, alerts: list[dict], now: datetime, record: list[dict] | None = None
) -> dict | None:
    """How likely each flood category is at a gauge, from its newest hourly HEFS file: the share of members whose
    peak, in the FLOOD_DAYS days after `now`, reaches the category's flow. Returned as one
    tile in the weather tiles' shape, about the minor category (the lowest the gauge has, without one), and
    that category's share as `chance`. None with no file, no hour ahead or no category that has a flow."""
    levels = [a for a in alerts if a.get("cfs") is not None]
    found = member_peaks(out, lid, now) if levels else None
    if found is None:
        return None
    known, until, peaks = found
    counts = {a["label"]: sum(peak >= a["cfs"] for peak in peaks) for a in levels}
    main = (main_category(alerts) or levels[0])["label"]
    half = lambda label: 2 * counts.get(label, 0) >= len(peaks)
    stamp = lambda t: f"{t:%b} {t.day} {t:%HZ}"
    what = f"{main.lower()} {'stage' if main == 'Action' else 'flood'}"
    by = both_times(until)
    return {
        "chance": counts[main] / len(peaks),
        "of": main.lower(),
        "sentence": f"{counts[main]} of {len(peaks)} HEFS ensemble members reach{'es' if counts[main] == 1 else ''} {what} by {by}.",
        "tiles": [
            {
                "label": f"Chance of {what}",
                "value": f"{counts[main] / len(peaks):.0%}",
                "note": f"HEFS hourly archived {stamp(known)}, members that reach each category by {by}: "
                + " · ".join(f"{label.lower()} {n} of {len(peaks)}" for label, n in counts.items())
                + ". A raw count of ensemble members. "
                + chance_record(record or [], counts[main] / len(peaks)),
                "flag": "danger" if half("Moderate") else "warn" if half("Minor") else None,
            }
        ],
    }


def board(gauges: list[dict]) -> dict:
    """Where flooding is nearest, over every gauge: a sentence that counts the gauges by the category their
    official forecast reaches, and a table of those near flooding (a category reached, or any ensemble chance),
    the nearest first, in the shape of the Lab's worded tables. `gauges` holds, per gauge, lid, name, `reached`
    (0 for no category, else 1 + its place in CATEGORIES), `chance` and `of` (flood_chance), `now_ft`,
    `peak_ft`, `peak_at`, `ends` (the peak is the forecast's last hour, so the river is still rising where
    the forecast stops) and `ensemble_ft` (peak_range). The table is None while no gauge is near."""
    near = sorted(
        (g for g in gauges if g["reached"] or g["chance"]), key=lambda g: (g["reached"], g["chance"]), reverse=True
    )
    minor = CATEGORIES.index("minor") + 1
    flood = sum(g["reached"] >= minor for g in near)
    action = sum(0 < g["reached"] < minor for g in near)
    n = len(gauges)
    be = lambda k: "is" if k == 1 else "are"
    if flood:
        more = f", {action} more reach{'es' if action == 1 else ''} action stage" if action else ""
        sentence = f"{flood} of {n} gauges {be(flood)} forecast to reach minor flood or higher{more}."
    elif action:
        sentence = f"{action} of {n} gauges {be(action)} forecast to reach action stage, none higher."
    else:
        sentence = f"None of the {n} gauges is forecast to reach action stage."
    feet = lambda v, missing: missing if v is None else f"{v:.1f}"
    hour = lambda t: both_times(t.replace(tzinfo=UTC))
    rows = [
        {
            "cells": [
                g["name"],
                feet(g["now_ft"], "no reading"),
                feet(g["peak_ft"], "no forecast"),
                hour(datetime.strptime(g["peak_at"], "%Y-%m-%dT%H:%M:%SZ")) + (", rising" if g["ends"] else "")
                if g["peak_at"]
                else "",
                g["ensemble_ft"],
                STATUSES[1 + g["reached"]]["label"] if g["reached"] else "none",
                f"{g['chance']:.0%} {g['of']}" if g["of"] else "no ensemble",
            ],
            "thin": False,
            "lid": g["lid"],
        }
        for g in near
    ]
    table = {
        "label": "Gauges nearest to flooding",
        "note": "The peak is the highest stage of the NWS official forecast in the hours ahead; where it is marked "
        "rising it is the forecast's last hour and the river is still rising there. The ensemble peak is the 5 to "
        f"95% range of the HEFS members' peaks over the next {FLOOD_DAYS} days, each flow read as a stage on the "
        "gauge's rating curve (\">\" past the curve's top). The chance is the share "
        f"of HEFS ensemble members that reach the category within {FLOOD_DAYS} days: a raw count, tested in the Lab. "
        f"{n - len(near)} of {n} gauges are not listed: no category reached and no member reaching flood.",
        "columns": [
            "Gauge",
            "Now, ft",
            "Official peak, ft",
            "Peak hour",
            "Ensemble peak, ft",
            "Category reached",
            "Ensemble chance",
        ],
        "rows": rows,
    }
    return {"label": table["label"], "sentence": sentence, "table": table if rows else None}


def past_forecasts(out: Path, lid: str, now: datetime) -> dict | None:
    """What each product said about the hours already past, for a gauge: at each of the last TRACE_HOURS hours,
    and for each lead of TRACE_LEADS, the 5 to 95% quantiles of the newest forecast made at least that many
    hours before the hour. HEFS counts from the time hapi archived it, which is when it was known to be out;
    a model from its issue hour. None when no product has a past hour."""
    start = now - timedelta(hours=TRACE_HOURS)
    issues: dict[str, list[tuple[datetime, dict[datetime, list]]]] = {}  # per product, oldest first
    for p in sorted((out / "hefs_hourly" / lid).glob("*.gz")) if (out / "hefs_hourly" / lid).is_dir() else []:
        known, hours = read_hefs_hourly(p)
        rows = {}
        for t, values in hours:
            members = [v for v in values if v is not None]
            if members and start <= t <= now:
                rows[t] = percentiles(members)
        issues.setdefault("HEFS", []).append((known, rows))
    for d in sorted((out / "forecasts").glob("*")) if (out / "forecasts").is_dir() else []:
        files = sorted((d / lid).glob("*T*Z.csv")) if (d / lid).is_dir() else []  # hourly products only
        if not files or stale(files[-1], now):  # a product no longer issued is not drawn, past or future
            continue
        for p in files:
            if check_forecast(p):
                continue
            with p.open() as f:
                rows = {
                    t: [float(r[q]) for q in QUANTILES]
                    for r in csv.DictReader(f)
                    if start <= (t := datetime.strptime(r["time"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC)) <= now
                }
            issues.setdefault(d.name, []).append((issued_at(p), rows))
    fans: dict[str, dict[int, dict[datetime, list[float]]]] = {}
    for product, series in issues.items():
        for lead, _ in TRACE_LEADS:
            for t in sorted({t for _, rows in series for t in rows}):
                found = known_before(series, t, lead)
                if found:
                    fans.setdefault(product, {}).setdefault(lead, {})[t] = found[1][t]
    if not fans:
        return None
    return {
        "leads": [{"hours": h, "label": label} for h, label in TRACE_LEADS],
        "fans": [
            {
                "product": product,
                "label": model_label(product),
                "lead": lead,
                "times": [f"{t:%Y-%m-%dT%H:%MZ}" for t in sorted(series)],
                **{q: [round(series[t][k]) for t in sorted(series)] for k, q in enumerate(QUANTILES)},
            }
            for product, by_lead in fans.items()
            for lead, series in sorted(by_lead.items())
        ],
    }


def official_trace(d: dict) -> dict:
    """One archived official forecast as the page draws it: its issue time, hours, stage and flow."""
    flow_scale = 1000 if d.get("secondaryUnits") == "kcfs" else 1
    return {
        "issued": d.get("issuedTime"),
        "times": [r["validTime"] for r in d["data"]],
        "stage_ft": [r.get("primary") for r in d["data"]],
        "flow_cfs": [None if r.get("secondary") is None else round(r["secondary"] * flow_scale) for r in d["data"]],
    }


def official_latest(out: Path, lid: str) -> dict | None:
    p = newest(out / "nwps_forecast" / lid, ".gz")
    return None if p is None else official_trace(json.loads(gzip.decompress(p.read_bytes())))


def official_history(out: Path, lid: str, now: datetime) -> list[dict]:
    """How a gauge's official forecast changed: one trace per issue time among the files archived in the last
    HISTORY_DAYS days (the archive saves a file every hour, so most repeat an issue), the newest HISTORY_ISSUES
    of them, oldest first. Each has a label with its issue hour and a colour, darker the older."""
    d = out / "nwps_forecast" / lid
    since = f"{now - timedelta(days=HISTORY_DAYS):%Y%m%dT%H%M%SZ}"  # how the archive names a file
    issues = {}
    for p in sorted(d.glob("*.gz")) if d.is_dir() else []:
        if p.stem >= since:
            body = json.loads(gzip.decompress(p.read_bytes()))
            if body.get("issuedTime"):
                issues.setdefault(body["issuedTime"], body)
    kept = [body for _, body in sorted(issues.items())][-HISTORY_ISSUES:]
    mix = lambda k: tuple(round(a + (b - a) * k / max(len(kept) - 1, 1)) for a, b in zip(HISTORY_OLD, HISTORY_NEW))
    return [
        {
            **official_trace(body),
            "label": f"Official, issued {both_times(datetime.fromisoformat(body['issuedTime']))}",
            "colour": "#{:02x}{:02x}{:02x}".format(*mix(k)),
        }
        for k, body in enumerate(kept)
    ]


def chart_note(past: bool, levels: bool, issues: int, feet: bool = False) -> str:
    """The sentences under a point's chart, one for each thing it draws that its legend has no room to explain."""
    note = "A band runs from the 5% to the 95% quantile of a forecast, darker from 25% to 75%, around its median."
    if past:
        note += (
            " Before now, a band is what that forecast said the chosen lead ahead of each observed hour; after"
            " now it is the newest forecast, hour by hour."
        )
    if levels:
        note += (
            " The flood categories are stages: the flow view draws each at its flow on the rating curve, where"
            " the chart reaches it."
        )
    if feet:
        note += (
            " In the stage view a band is the forecast's flow read as a stage on the gauge's rating curve; it"
            " stops where the curve does."
        )
    if issues > 1:
        note += (
            f" Revisions draws the {issues} newest issues of the official forecast archived in the last"
            f" {HISTORY_DAYS} days, the oldest darkest."
        )
    return note


def weather_window(out: Path, lid: str) -> tuple[Path, dict] | None:
    """(the newest archived file, the merged weather) from every file of the last WEATHER_PAST_DAYS days. Each
    hour takes the value of the newest file that has one, so past hours come from the run just before them
    and future hours from the newest run. The merged dict has a file's shape, with IVT under its model."""
    files = sorted((out / "weather" / lid).glob("*.gz")) if (out / "weather" / lid).is_dir() else []
    if not files:
        return None
    since = datetime.strptime(files[-1].stem, "%Y%m%dT%H%M%SZ") - timedelta(days=WEATHER_PAST_DAYS)
    hours: dict[str, dict[tuple[str, str], float | None]] = {}
    keys: dict[tuple[str, str], None] = {}  # (variable, model), in the order the newest files list them
    for p in reversed([f for f in files if f.stem >= f"{since:%Y%m%dT%H%M%SZ}"]):
        w = json.loads(gzip.decompress(p.read_bytes()))
        columns = {("ivt", "GFS"): w["ivt"]}
        columns.update({(var, m): v for var, group in w.items() if isinstance(group, dict) for m, v in group.items()})
        keys.update(dict.fromkeys(columns))
        for i, t in enumerate(w["times"]):
            cell = hours.setdefault(t, {})
            for k, v in columns.items():
                if cell.get(k) is None:  # files run newest first: an hour keeps the newest value it was given
                    cell[k] = v[i]
    times = sorted(t for t in hours if t >= f"{since:%Y-%m-%dT%H:00}")
    merged: dict = {"times": times}
    for var, m in keys:
        merged.setdefault(var, {})[m] = [hours[t].get((var, m)) for t in times]
    return files[-1], merged


def basin_shape(lid: str) -> dict | None:
    """The basin of a point for the map to draw: its rings as [lat, lon] (basins.py) and the colour of the line."""
    return {"rings": OUTLINES[lid], "colour": "--ink"} if lid in OUTLINES else None


def basin_note(lid: str, basin: dict) -> str:
    """What the basin rain of a point is the mean over. A reservoir's basin is taken at the USGS gauge below its
    dam, so its sentence names that gauge and sets the outline's area beside the one USGS publishes there."""
    spread = f" Basin rain is the mean of {len(basin['samples'])} points spread over the {basin['area_sq_mi']:,} "
    if lid not in BELOW_DAM:
        return (
            spread
            + "square mile basin above the gauge, as the USGS NLDI outlines it; the other panels are at the gauge."
        )
    usgs, name = BELOW_DAM[lid]
    return (
        spread + f"square mile basin above {name} (USGS {usgs}), the gauge below the dam, as the USGS NLDI outlines "
        f"it; USGS publishes {basin['published_sq_mi']:,} square miles there. The other panels are at the dam."
    )


def weather_latest(out: Path, lid: str, gauge: bool = False) -> dict | None:
    """The weather panel for a point, ready to draw: tiles and chart series with their labels, units and
    colours (names of the page's CSS tokens). The page draws whatever is here, so changing what it says or
    shows is an edit to this function. The charts cover the past week and the forecast (weather_window);
    the tiles, the AR scale and the running totals start at the newest file's issue hour. A reservoir has
    every chart; a `gauge` has GAUGE_PANELS, and the freezing level only where its basin reaches it."""
    found = weather_window(out, lid)
    if found is None:
        return None
    p, w = found
    times = w["times"]
    issue_hour = f"{p.stem[:4]}-{p.stem[4:6]}-{p.stem[6:8]}T{p.stem[9:11]}:00"  # the stem is the UTC fetch time
    start = next((i for i, t in enumerate(times) if t >= issue_hour), None)
    if start is None:  # the newest file is older than its own forecast: nothing current to show
        return None
    ahead = times[start:]
    when = lambda t: f"{datetime.fromisoformat(t):%b} {int(t[8:10])} {t[11:13]}Z"
    convert = lambda var, f: {m: [None if x is None else f(x) for x in v] for m, v in w.get(var, {}).items()}
    lines = lambda group: [
        {"label": m, "colour": WEATHER_COLOURS.get(m, "--official"), "values": v} for m, v in group.items()
    ]
    tiles = []

    ivt = w["ivt"]["GFS"]
    ar = classify_ar([v or 0 for v in ivt[start:]], 1.0, ahead)  # an hour with no IVT counts as no transport
    if ar.onset_time is None:
        note = f"peak IVT {ar.max_ivt:.0f} kg/m/s, below {IVT_AR_THRESHOLD:.0f}"
    else:
        arrival = "under way" if ar.onset_time == ahead[0] else f"arrives {when(ar.onset_time)}"
        note = (
            f"peak {ar.max_ivt:.0f} kg/m/s · {arrival} · {ar.duration_hours:.0f} h above "
            f"{IVT_AR_THRESHOLD:.0f} · {ar.impact}"
        )
    tiles.append(
        {
            "label": "AR scale, GFS",
            "value": ar.label,
            "note": note,
            "flag": {2: "warn", 3: "warn", 4: "danger", 5: "danger"}.get(ar.category),
        }
    )

    # a model that stops short has no total
    total = lambda group: {
        m: sum(x for x in v[start:] if x is not None) for m, v in group.items() if None not in v[start:]
    }
    # The rain is the mean over the point's basin (weather.py, basin_rain). A point with no sample points, a
    # file saved before they were asked for and a cycle whose sample request failed show the rain at the point.
    precip = convert("basin_precip_mm", lambda x: x / 25.4)  # inches
    basin = BASINS.get(lid) if total(precip) else None
    if basin is None:
        precip = convert("precip_mm", lambda x: x / 25.4)
    rain = "Basin rain" if basin else "Precip"
    totals = total(precip)
    if totals:
        lead = next(iter(totals))
        tiles.append(
            {
                "label": f"{rain} through {when(times[-1])[:-4]}, {lead}",
                "value": f"{totals[lead]:.2f} in",
                "note": " · ".join(f"{m} {t:.2f}" for m, t in totals.items() if m != lead),
                "flag": None,
            }
        )

    freezing = convert("freezing_m", lambda x: round(x * 3.28084, -1))  # feet
    # At a gauge the freezing level is shown only where rain could fall as snow in the basin: where its lowest
    # level of 72 hours is below the highest sample point. The sample points are in the newest file alone.
    heights = [s.get("elevation_m") for s in json.loads(gzip.decompress(p.read_bytes())).get("basin_samples", [])]
    top_ft = max((h * 3.28084 for h in heights if h is not None), default=None)
    snow_line = not gauge
    for m, v in freezing.items():
        soon = [x for x in v[start : start + 72] if x is not None]
        snow_line = snow_line or bool(soon and top_ft is not None and min(soon) < top_ft)
        if soon and snow_line:
            tiles.append(
                {
                    "label": "Freezing level, next 72 h",
                    "value": f"{min(soon):,.0f} to {max(soon):,.0f} ft",
                    "note": m,
                    "flag": None,
                }
            )
            break

    def running(xs: list) -> list:  # running total from the issue hour; the line ends where the model does
        total, out_ = 0.0, [None] * start
        for x in xs[start:]:
            total = None if x is None or total is None else total + x
            out_.append(None if total is None else round(total, 2))
        return out_

    def bars(group: dict, digits: int) -> dict:  # the first model's hourly amounts, hanging from the top
        return {
            "bars": {
                "label": f"{m}, hourly",
                "colour": WEATHER_COLOURS[m],
                "values": [None if x is None else round(x, digits) for x in v],
            }
            for m, v in list(group.items())[:1]
        }

    charts = [
        {
            "id": "precip",
            "label": rain,
            "unit": "in",
            "digits": 2,
            "series": [
                {"label": f"{m}, running total", "colour": WEATHER_COLOURS[m], "values": running(v)}
                for m, v in precip.items()
            ],
            **bars(precip, 3),
        },
        {
            "id": "ivt",
            "label": "IVT",
            "unit": "kg/m/s",
            "digits": 0,
            "line": {"value": IVT_AR_THRESHOLD, "label": f"AR conditions, {IVT_AR_THRESHOLD:.0f} kg/m/s"},
            "series": [{"label": "GFS IVT", "colour": WEATHER_COLOURS["GFS"], "values": ivt}],
        },
        {"id": "freezing", "label": "Freezing level", "unit": "ft", "digits": 0, "series": lines(freezing)},
        {
            "id": "temperature",
            "label": "Temperature",
            "unit": "°F",
            "digits": 0,
            "line": {"value": 32, "label": "freezing, 32 °F"},
            "series": lines(convert("temperature_c", lambda x: round(x * 9 / 5 + 32, 1))),
        },
        {
            "id": "snow",
            "label": "Snow",
            "unit": "in",
            "digits": 1,
            "series": [
                {**s, "label": f"{s['label']}, depth"}
                for s in lines(convert("snow_depth_m", lambda x: round(x * 39.3701, 1)))
            ],
            **bars(convert("snowfall_cm", lambda x: x / 2.54), 2),
        },
        {
            "id": "soil",
            "label": "Soil moisture",
            "unit": "%",
            "digits": 0,
            "series": [
                {"label": m, "colour": SOIL_COLOURS[i % len(SOIL_COLOURS)], "values": v}
                for i, (m, v) in enumerate(convert("soil_m3m3", lambda x: round(x * 100, 1)).items())
            ],
        },
        {
            "id": "gusts",
            "label": "Wind gusts",
            "unit": "mph",
            "digits": 0,
            "series": lines(convert("gust_kmh", lambda x: round(x * 0.621371))),
        },
    ]
    return {
        "issued": p.stem,
        "times": times,
        "tiles": tiles,
        "charts": [
            {**c, "open": c["id"] in (GAUGE_PANELS if gauge else OPEN_PANELS)}
            for c in charts
            if c["series"] and (not gauge or c["id"] in GAUGE_PANELS or (c["id"] == "freezing" and snow_line))
        ],
        "note": "Open-Meteo forecasts: GFS, ECMWF IFS, ICON, NBM. IVT from GFS winds and humidity, 1000 to 300 hPa; "
        "AR scale after Ralph et al. (2019), on hourly IVT. Past hours show each model's newest archived value "
        f"for that hour. Hours are UTC; fetched {issue_hour[:10]} {p.stem[9:11]}:{p.stem[11:13]}Z."
        + (basin_note(lid, basin) if basin else ""),
    }


def ivt_page(out: Path, now: datetime) -> dict | None:
    """The IVT field for the map, ready to draw: one frame of eastward and northward IVT per valid time, with
    its label, the frame that is now, and the legend. The frames are the hour 0 fields of the cycles saved
    over the IVT_PAST_HOURS before the newest full cycle, then that cycle's forecast. None before ivt_field.py
    has saved a full cycle."""
    cycles = [load_ivt(p) for p in sorted((out / "ivt_gfs").glob("*.gz"))[-(IVT_PAST_HOURS // 6 + 4) :]]
    full = [c for c in cycles if len(c["hours"]) > 1]
    if not full:
        return None
    newest = full[-1]
    start = lambda c: datetime.strptime(c["cycle"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC)
    frames = {}  # valid time -> (u, v); the newest cycle is put last, so its hours win
    for c in [c for c in cycles if timedelta(0) < start(newest) - start(c) <= timedelta(hours=IVT_PAST_HOURS)]:
        frames[start(c)] = (c["u"][0], c["v"][0])
    for k, hour in enumerate(newest["hours"]):
        frames[start(newest) + timedelta(hours=hour)] = (newest["u"][k], newest["v"][k])
    times = sorted(frames)
    return {
        "issued": f"GFS {start(newest):%Y-%m-%d %H}Z",
        "source": "GFS 1 degree, NOAA; IVT from wind and humidity, 1000 to 300 hPa",
        "unit": "kg/m/s",
        **{k: newest[k] for k in ("north", "south", "west", "east", "nx", "ny")},
        "times": [f"{t:%Y-%m-%dT%H:%MZ}" for t in times],
        "labels": [f"{t:%b} {t.day} {t:%H}Z" for t in times],
        "now": max((i for i, t in enumerate(times) if t <= now), default=0),
        "u": [frames[t][0] for t in times],
        "v": [frames[t][1] for t in times],
        "legend": [{"from": level, "colour": colour, "label": f"{level:,}"} for level, colour in IVT_STEPS],
        "floor": f"AR conditions from {IVT_AR_THRESHOLD:.0f} kg/m/s",
    }


def live_latest(out: Path, lid: str) -> dict | None:
    """What live.py fetched for the point: the week's hourly flow and, at a gauge, its flood categories."""
    p = out / "live" / f"{lid}.json"
    return json.loads(p.read_text()) if p.exists() else None


def peak_rows(out: Path) -> list[dict]:
    """The ledger of flood peaks (score_gauges.py): one row per finished flood, product and lead."""
    path = out / "scores" / "flood_peaks.csv"
    if not path.exists():
        return []
    with path.open() as f:
        return list(csv.DictReader(f))


def product_label(product: str) -> str:
    return {"hefs": "HEFS", "official": "NWS official"}.get(product) or model_label(product)


def peak_cell(r: dict | None) -> str:
    """A forecast of a flood peak beside what happened: "23.7 ft (-0.8), 1 h early". The figure in brackets is
    the forecast less the observed peak in feet; a flow past the rating curve's ends stays in cfs."""
    if r is None:
        return "–"
    hours = float(r["error_h"])
    timing = "on the hour" if hours == 0 else f"{abs(hours):g} h {'late' if hours > 0 else 'early'}"
    size = (
        f"{float(r['fcst_ft']):.1f} ft ({float(r['error_ft']):+.1f})"
        if r["fcst_ft"]
        else f"{flow_text(float(r['fcst_cfs']))} cfs"
    )
    return f"{size}, {timing}"


def floods_table(rows: list[dict], lid: str) -> dict | None:
    """A gauge's finished floods, newest first, each forecast's peak at FLOOD_LEADS beside the observed one.
    None for a gauge with no flood in the ledger."""
    mine = [r for r in rows if r["lid"] == lid]
    if not mine:
        return None
    lines = []
    for peak_time in sorted({r["peak_time"] for r in mine}, reverse=True):
        flood = [r for r in mine if r["peak_time"] == peak_time]
        t = datetime.strptime(peak_time, "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC)
        category = f", {flood[0]['category'].lower()}" if flood[0]["category"] else ""
        observed = f"{float(flood[0]['obs_ft']):.1f} ft{category}, {both_times(t)}"
        for product in dict.fromkeys(r["product"] for r in flood):  # the ledger's order: official, HEFS, models
            at = {int(r["lead_h"]): r for r in flood if r["product"] == product}
            lines.append(
                {
                    "cells": [
                        f"{product_label(product)}, flood of {t:%b} {t.day}",
                        observed,
                        *(peak_cell(at.get(lead)) for lead in FLOOD_LEADS),
                    ],
                    "thin": False,
                    "lid": None,
                }
            )
    return {
        "label": "Floods at this gauge",
        "note": (
            "A flood is a rise to the gauge's lowest flood stage or above, listed once the river has been below "
            "it for 24 hours. The observed peak is the highest hourly stage, each hour the median of the NWS "
            "readings in it. A forecast's peak is its highest hour within 24 hours of the observed peak, from "
            "the newest forecast known at least that long before it; the figure in brackets is the forecast "
            "less the observed peak, in feet. HEFS gives the median of its members' peaks, a model the peak of "
            "its median line, both flows read as a stage on the gauge's rating curve. – means no forecast of "
            "that hour was archived in time."
        ),
        "columns": ["Forecast", "Observed peak", *(f"{lead} h ahead" for lead in FLOOD_LEADS)],
        "rows": lines,
    }


def peaks_table(rows: list[dict]) -> dict | None:
    """The Lab's table of flood peaks: per product and lead, over every finished flood at every gauge, the mean
    absolute error of the forecast peak in feet, the mean error of its hour, and how many HEFS ranges held the
    observed peak. A row with fewer than MIN_FLOODS floods is thin. None with no flood in the ledger."""
    if not rows:
        return None
    groups = defaultdict(list)
    for r in rows:
        groups[(r["product"], int(r["lead_h"]))].append(r)
    mean = lambda values: sum(values) / len(values)
    lines = []
    for product in sorted({r["product"] for r in rows}, key=lambda p: (p not in ("official", "hefs"), p == "hefs", p)):
        for lead in sorted({lead for p, lead in groups if p == product}, reverse=True):
            g = groups[(product, lead)]
            feet = [abs(float(r["error_ft"])) for r in g if r["error_ft"]]
            held = [int(r["inside"]) for r in g if r["inside"]]
            lines.append(
                {
                    "cells": [
                        f"{product_label(product)}, {lead} h ahead",
                        str(len(g)),
                        str(len({r["lid"] for r in g})),
                        f"{mean(feet):.1f}" if feet else "–",
                        f"{mean([float(r['error_h']) for r in g]):+.1f}",
                        f"{sum(held)} of {len(held)}" if held else "–",
                    ],
                    "thin": len(g) < MIN_FLOODS,
                    "lid": None,
                }
            )
    floods = {(r["lid"], r["peak_time"]) for r in rows}
    return {
        "label": "Flood peaks, forecast against observed",
        "note": (
            f"{len(floods)} finished floods at {len({lid for lid, _ in floods})} gauges so far. A flood is a rise "
            "to a gauge's lowest flood stage or above, counted once the river has been below it for 24 hours. "
            "Each row takes the newest forecast known at least that long before the observed peak and its "
            "highest hour within 24 hours of that peak. The error in feet is the mean distance between the two "
            "peaks; the error in hours is the mean of forecast hour less observed hour, so + is late. HEFS "
            "gives the median of its members' peaks, and the last column counts the floods whose observed peak "
            "fell inside the 5 to 95% range of those peaks. A model gives the peak of its median line. A row "
            f"with fewer than {MIN_FLOODS} floods is faint: too few to rank the forecasts."
        ),
        "columns": [
            "Forecast and lead",
            "Floods",
            "Gauges",
            "Mean abs error, ft",
            "Mean error, h",
            "HEFS range held the peak",
        ],
        "rows": lines,
    }


def hourly_rows(out: Path) -> list[dict]:
    """The hourly ledger of the gauges (score_gauges.py): one row per gauge, valid hour, lead and product."""
    d = out / "scores" / "flow_hourly"
    rows = []
    for p in sorted(d.glob("*.csv")) if d.is_dir() else []:
        with p.open() as f:
            rows += csv.DictReader(f)
    return rows


def bootstrap(blocks: list[tuple], stats: list, n: int = BOOT, seed: int = 0) -> list[tuple[float, float] | None]:
    """For each of `stats`, a function of the column sums of `blocks`, the 5 and 95% of its value over `n`
    resamples of the blocks drawn with replacement. A block is one valid day's sums: the hours of a storm rise
    and fall together across gauges and leads, so days are drawn whole. Days are still not independent, so the
    range is narrower than the truth by an amount not estimated. The seed is fixed: the same ledger gives the
    same range. None for a statistic no resample could compute."""
    rng = random.Random(seed)
    k = len(blocks)
    sums = [[sum(column) for column in zip(*(blocks[rng.randrange(k)] for _ in range(k)))] for _ in range(n)]
    found = []
    for stat in stats:
        values = sorted(v for v in map(stat, sums) if v is not None)
        found.append(
            (values[round(0.05 * (len(values) - 1))], values[round(0.95 * (len(values) - 1))]) if values else None
        )
    return found


def calibration(rows: list[dict]) -> list[float | None]:
    """At each of the five scored quantiles, the share (%) of observations at or below the forecast's quantile:
    5, 25, 50, 75 and 95 for a calibrated forecast. From `bin`, the number of quantiles below the observation."""
    bins = [int(r["bin"]) for r in rows if r["bin"] != ""]
    return [round(100 * sum(b < k for b in bins) / len(bins), 1) if bins else None for k in range(1, 6)]


def gauge_versus(rows: list[dict], other: str) -> dict | None:
    """HEFS against another product at the flood gauges, over the rows both have for the same gauge, valid hour
    and lead: a table by lead, worded, with a bootstrap range on the ratio and on each skill, and a chart of
    calibration. None when they share no row."""
    key = lambda r: (r["lid"], r["time"], r["lead_h"])
    hefs = {key(r): r for r in rows if r["product"] == "hefs"}
    pairs = [(hefs[key(r)], r) for r in rows if r["product"] == other and key(r) in hefs]
    if not pairs:
        return None
    name = product_label(other)
    short = "official" if other == "official" else "model"
    banded = other != "official"  # the official forecast is one value: no band to cover with
    over = lambda a, b: a / b if b else None
    stats = [
        lambda s: over(s[1], s[0]),
        lambda s: None if not s[2] else 1 - s[0] / s[2],
        lambda s: None if not s[2] else 1 - s[1] / s[2],
    ]
    ranged = lambda value, found, form: (
        "–"
        if value is None
        else format(value, form) + (f" ({format(found[0], form)} to {format(found[1], form)})" if found else "")
    )
    lines = []
    for lead in sorted({int(h["lead_h"]) for h, _ in pairs}):
        group = [(h, o) for h, o in pairs if int(h["lead_h"]) == lead]
        days: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
        for h, o in group:
            day = days[h["time"][:10]]
            day[0] += float(h["qs"])
            day[1] += float(o["qs"])
            day[2] += float(h["persistence"])
        blocks = [tuple(v) for v in days.values()]
        total = [sum(column) for column in zip(*blocks)]
        ratio, skill_hefs, skill_other = bootstrap(blocks, stats)
        cover = lambda side: f"{sum(int(pair[side]['in90']) for pair in group) / len(group):.0%}"
        lines.append(
            {
                "cells": [
                    str(lead),
                    str(len(days)),
                    f"{len(group):,}",
                    f"{total[0] / len(group):,.0f}",
                    f"{total[1] / len(group):,.0f}",
                    ranged(stats[0](total), ratio, ".2f"),
                    ranged(stats[1](total), skill_hefs, ".0%"),
                    ranged(stats[2](total), skill_other, ".0%"),
                    cover(0),
                    *([cover(1)] if banded else []),
                ],
                "thin": len(days) < MIN_ISSUE_DAYS,
                "lid": None,
            }
        )
    gauges = sorted({h["lid"] for h, _ in pairs})
    where = (
        "every gauge both scored"
        if other == "official"
        else ", ".join(GAUGES[lid][0] for lid in GAUGES if lid in gauges)
    )
    at = lambda product, lead, among: calibration(
        [r for pair in among for r in pair if r["product"] == product and int(r["lead_h"]) == lead]
    )
    diagonal = {"label": "calibrated", "colour": "--official", "values": [100 * level for level in LEVELS]}
    if banded:
        chart_label = f"Calibration {CALIBRATION[0]} hours ahead, on the hours both scored"
        series = [
            {"label": "HEFS", "colour": "--cool", "values": at("hefs", CALIBRATION[0], pairs)},
            {"label": name, "colour": "--ml", "values": at(other, CALIBRATION[0], pairs)},
        ]
    else:
        chart_label = "Calibration of HEFS, every hour it scored"
        alone = [(r,) for r in hefs.values()]
        series = [
            {"label": f"HEFS, {lead} h ahead", "colour": colour, "values": at("hefs", lead, alone)}
            for lead, colour in zip(CALIBRATION, ("--cool", "--warn"))
        ]
    return {
        "product": f"gauges-{other}",
        "label": f"Flood gauges, hour by hour: HEFS against {name}",
        "note": (
            f"Scored at {where}, at 00, 06, 12 and 18Z, on the hours both have a forecast for. QS is the quantile "
            "score in cfs at the 5, 25, 50, 75 and 95% quantiles (Gneiting and Raftery 2007), lower is better; the "
            "official forecast is one value, so its QS is its absolute error. A row takes the newest forecast "
            "known at least the lead before the hour: HEFS and the official forecast come once or twice a day, "
            "so at 1 and 6 hours theirs is often half a day old, while a model issues every hour. Skill is 1 "
            "minus QS over the absolute error of persistence, the flow observed the lead before. The ratio and "
            f"the skills carry the 5 to 95% range of {BOOT:,} resamples of whole days; days of one storm are not "
            "independent, so the true range is wider. Cover is the share of observations inside the 5 to 95% "
            f"band, 90% when calibrated. A row under {MIN_ISSUE_DAYS} days is dimmed. The chart gives the share "
            "of observations at or below each forecast quantile: on the line when calibrated, a curve flatter "
            "than the line when the bands are too narrow."
        ),
        "tables": [
            {
                "label": "By lead",
                "note": "",
                "columns": [
                    "Lead, h",
                    "Days",
                    "Hours",
                    "QS HEFS",
                    f"QS {short}",
                    f"{short.capitalize()} / HEFS",
                    "Skill HEFS",
                    f"Skill {short}",
                    "Cover HEFS",
                    *([f"Cover {short}"] if banded else []),
                ],
                "rows": lines,
            }
        ],
        "x": [round(100 * level) for level in LEVELS],
        "x_label": "forecast quantile, %",
        "chart": {
            "id": f"calibration-{other}",
            "label": chart_label,
            "unit": "%",
            "digits": 0,
            "series": [*series, diagonal],
        },
    }


def gauge_scores(rows: list[dict], now: datetime) -> list[dict]:
    """The Lab's comparisons at the gauges: HEFS against the official forecast, then against each model that
    has a scored hour in the last RETIRED_DAYS days (a model that stopped leaves the Lab, as at the reservoirs)."""
    since = f"{now - timedelta(days=RETIRED_DAYS):%Y-%m-%dT%H:%MZ}"
    newest: dict[str, str] = {}
    for r in rows:
        newest[r["product"]] = max(newest.get(r["product"], ""), r["time"])
    others = sorted((p for p, t in newest.items() if p != "hefs" and t >= since), key=lambda p: (p != "official", p))
    return [found for other in others if (found := gauge_versus(rows, other))]


def paired(pairs: list[tuple[dict, dict]]) -> dict:
    """The numbers of one row of HEFS against a model, over (HEFS row, model row) pairs of the same forecast-days:
    issue days, forecast-days, and for the two in that order the mean quantile score, the skill against
    climatology (1 minus the mean score over climatology's, None when climatology scores 0) and the 90% coverage."""
    mean = lambda side, k: sum(float(pair[side][k]) for pair in pairs) / len(pairs)
    clim = mean(0, "qs_climatology")  # the same on both sides: it depends on the point and the day only
    return {
        "issue_days": len({h["issue"] for h, _ in pairs}),
        "n": len(pairs),
        "qs": [mean(0, "qs"), mean(1, "qs")],
        "skill": [1 - mean(side, "qs") / clim if clim > 0 else None for side in (0, 1)],
        "cov90": [mean(0, "in90"), mean(1, "in90")],
    }


def versus_row(first: list[str], pairs: list[tuple[dict, dict]], lid: str | None = None) -> dict:
    """A table row of HEFS against a model, worded: `first`, then the cells of VERSUS_COLUMNS."""
    s = paired(pairs)
    pct = lambda v: "–" if v is None else f"{v:.0%}"
    ratio = f"{s['qs'][1] / s['qs'][0]:.2f}" if s["qs"][0] > 0 else "–"
    cells = [str(s["issue_days"]), f"{s['n']:,}", *(f"{q:,.1f}" for q in s["qs"]), ratio]
    return {
        "cells": [*first, *cells, *map(pct, s["skill"]), *map(pct, s["cov90"])],
        "thin": s["issue_days"] < MIN_ISSUE_DAYS,
        "lid": lid,
    }


def versus(rows: list[dict], model: str) -> dict | None:
    """HEFS against one model over the forecast-days both have in the ledger, scored with the quantile score:
    three tables ready to draw (by lead on the SAME_FLOW points, by lead on every point, by point) and a chart
    of skill against climatology by lead on the SAME_FLOW points. None when they share no forecast-day."""
    key = lambda r: (r["lid"], r["issue"], r["lead"])
    hefs = {key(r): r for r in rows if r["product"] == "hefs" and r.get("qs")}
    pairs = [(hefs[key(r)], r) for r in rows if r["product"] == model and r.get("qs") and key(r) in hefs]
    if not pairs:
        return None

    def group(by, among: set[str] | None = None) -> list[tuple]:
        groups = defaultdict(list)
        for pair in pairs:
            if among is None or pair[0]["lid"] in among:
                groups[by(pair[0])].append(pair)
        return sorted(groups.items())

    lead = lambda r: int(r["lead"])
    same, everywhere, points = group(lead, SAME_FLOW), group(lead), group(lambda r: r["lid"])
    name = lambda lid: RESERVOIRS[lid][0] if lid in RESERVOIRS else lid
    names = lambda lids: ", ".join(name(lid) for lid in RESERVOIRS if lid in lids)
    flow = lambda lid: (
        "the scored inflow" if lid in SAME_FLOW else "another flow (#30)" if lid in OTHER_FLOW else "not measured"
    )
    tables = [
        {
            "label": "By lead, like-for-like points",
            "note": f"The points where HEFS's analysis matches the scored CDEC inflow ({names(SAME_FLOW)}), so both "
            "products are scored against the flow they forecast.",
            "columns": ["Lead (days)", *VERSUS_COLUMNS],
            "rows": [versus_row([str(k)], p) for k, p in same],
        },
        {
            "label": "By lead, all points",
            "note": f"Every point both products scored. At {names(OTHER_FLOW)} HEFS forecasts a flow nearer full "
            "natural flow than the scored inflow (issue #30), so part of its score there is the gap between two "
            "flows, not forecast error.",
            "columns": ["Lead (days)", *VERSUS_COLUMNS],
            "rows": [versus_row([str(k)], p) for k, p in everywhere],
        },
        {
            "label": "By point, leads 1 to 14 pooled",
            "note": "What HEFS forecasts at each point comes from issue #30; a point not measured is absent from "
            "that issue's table.",
            "columns": ["Point", "HEFS forecasts", *VERSUS_COLUMNS],
            "rows": [versus_row([f"{name(lid)} · {lid}", flow(lid)], p, lid) for lid, p in points],
        },
    ]
    by_lead = dict(same)
    skill = lambda side: [
        None if k not in by_lead or (s := paired(by_lead[k])["skill"][side]) is None else round(100 * s, 1)
        for k in LEADS
    ]
    return {
        "product": model,
        "label": f"HEFS against {model_label(model)}, on the forecast-days both scored",
        "note": "QS is the quantile score in cfs: twice the mean pinball loss at the 5, 25, 50, 75 and 95% quantiles "
        "(Gneiting and Raftery 2007), lower is better; Model / HEFS under 1 means the model scored better. Skill "
        "is against climatology: 1 minus QS over the QS of day-of-year climatology on the same forecast-days. "
        "Cover is the share of observations inside the product's 5 to 95% band, 90% when it is calibrated. A "
        f"row under {MIN_ISSUE_DAYS} issue days is dimmed.",
        "tables": [t for t in tables if t["rows"]],
        "x": list(LEADS),
        "x_label": "lead, days",
        "chart": {
            "id": f"versus-{model}",
            "label": "Skill against climatology by lead, like-for-like points",
            "unit": "%",
            "digits": 0,
            "series": [
                {"label": "HEFS", "colour": "--cool", "values": skill(0)},
                {"label": model_label(model), "colour": "--ml", "values": skill(1)},
            ],
            "line": {"value": 0, "label": "climatology"},
        }
        if same
        else None,
    }


def scorecards(out: Path, now: datetime) -> dict:
    """The Lab's numbers from the score ledger: each product's cells by lead and by point, HEFS against each
    model (`versus`) and the headline. A model with no issue in RETIRED_DAYS days is left out of all of them."""
    path = out / "scores" / "inflow_daily.csv"
    none = "No forecast-day has an observation yet; scores appear once the first forecast days pass."
    if not path.exists():
        return {"by_lead": [], "by_point": [], "versus": [], "headline": none, "labels": {}}
    with path.open() as f:
        rows = list(csv.DictReader(f))
    newest_issue = lambda m: max((out / "forecasts" / m).glob("*/*.csv"), key=lambda p: p.stem, default=None)
    issues = lambda m: (p := newest_issue(m)) is not None and now - issued_at(p) <= timedelta(days=RETIRED_DAYS)
    issuing = [m for m in sorted({r["product"] for r in rows} - {"hefs"}) if issues(m)]
    rows = [r for r in rows if r["product"] in {"hefs", *issuing}]
    lead1 = {(r["lid"], r["issue"]) for r in rows if r["product"] == "hefs" and r["lead"] == "1"}
    shared = lambda m: sum(r["product"] == m and r["lead"] == "1" and (r["lid"], r["issue"]) in lead1 for r in rows)
    headline = f"{len(lead1):,} lead-1 forecast-days scored for HEFS so far"
    headline += "".join(f"; {model_label(m)} shares {shared(m):,} of them" for m in issuing) + "."
    groups = {"by_lead": defaultdict(list), "by_point": defaultdict(list)}
    for r in rows:
        groups["by_lead"][(r["product"], int(r["lead"]))].append(r)
        groups["by_point"][(r["product"], r["lid"])].append(r)
    out_ = {}
    for name, g in groups.items():
        cells = []
        for (product, key), rs in sorted(g.items()):
            mean = lambda k, digits=1: round(sum(float(x[k]) for x in rs) / len(rs), digits)
            cells.append(
                {
                    "product": product,
                    "lead" if name == "by_lead" else "lid": key,
                    "n": len(rs),
                    "crps": mean("crps"),
                    "crps_persistence": mean("crps_persistence"),
                    "crps_climatology": mean("crps_climatology"),
                    "cov90": mean("in90", 3),
                    "thin": len(rs) < MIN_PAIRS,
                }
            )
        out_[name] = cells
    out_["versus"] = [v for m in issuing if (v := versus(rows, m))]
    out_["headline"] = headline if lead1 else none
    out_["labels"] = {"hefs": "HEFS", **{m: model_label(m) for m in issuing}}  # what the Lab calls each product
    return out_


def build(out: Path, now: datetime) -> dict:
    site = out / "site"
    (site / "points").mkdir(parents=True, exist_ok=True)
    points = []
    archive_days = set()
    # per gauge: (the highest flood category the official stage forecast still reaches, its chance of flood)
    nearness = {}
    gauges = []  # what board() reads, per gauge
    flood_rows = peak_rows(out)
    hourly = hourly_rows(out)
    chances = chance_rows(out)
    scored_hours = Counter(r["lid"] for r in hourly if r["product"] == "hefs")
    for lid, (name, lat, lon) in RESERVOIRS.items():
        files = list((out / "hefs_daily" / lid).glob("*.gz")) if (out / "hefs_daily" / lid).is_dir() else []
        archive_days |= {p.stem[:8] for p in files}
        obs_path = out / "cdec_inflow" / f"{SCORED.get(lid, '')}.csv"
        obs = sorted(read_obs(obs_path).items())[-OBS_DAYS:] if obs_path.exists() else []
        hefs = hefs_latest(out, lid)
        live = live_latest(out, lid)
        ops = ops_latest(out, lid)
        point = {
            "lid": lid,
            "kind": "reservoir",
            "name": name,
            "lat": lat,
            "lon": lon,
            "cdec": SCORED.get(lid),
            "scored": lid in SCORED,
            "note": "negative computed inflows at low flow; archived, not scored" if lid in NOISY else None,
            "status": {**STATUSES[0], "faint": lid not in SCORED},
        }
        points.append(point)
        (site / "points" / f"{lid}.json").write_text(
            json.dumps(
                {
                    **point,
                    "obs": [[d.isoformat(), v] for d, v in obs],
                    "chart_note": chart_note(False, False, 0),
                    "hefs": hefs,
                    "tiles": reservoir_tiles(obs, live, hefs) + ops_tiles(ops, inflow_volumes(out, lid), lid),
                    "lines": outflow_line(ops),
                    "models": models_latest(out, lid, now),
                    "official": None,
                    "weather": weather_latest(out, lid),
                    "basin": basin_shape(lid),
                    "live": live,
                    "alerts": [],
                }
            )
        )
    for lid, (name, lat, lon, usgs) in GAUGES.items():
        files = list((out / "hefs_daily" / lid).glob("*.gz")) if (out / "hefs_daily" / lid).is_dir() else []
        archive_days |= {p.stem[:8] for p in files}
        point = {
            "lid": lid,
            "kind": "gauge",
            "name": name,
            "lat": lat,
            "lon": lon,
            "usgs": usgs,
            # scored once the hourly ledger holds MIN_PAIRS hours of HEFS at the gauge
            "scored": scored_hours[lid] >= MIN_PAIRS,
            "note": None if scored_hours[lid] >= MIN_PAIRS else f"under {MIN_PAIRS} scored hours so far",
        }
        points.append(point)
        live = live_latest(out, lid) or {}
        alerts = live.get("alerts", [])
        official = official_latest(out, lid)
        flood = flood_chance(out, lid, alerts, now, chances)
        rating = rating_latest(out, lid)
        peaks = member_peaks(out, lid, now)
        peak_at, peak, _, ends = peak_ahead(official, now) or (None, None, None, False)
        reached = [CATEGORIES.index(a["label"].lower()) + 1 for a in alerts if peak is not None and peak >= a["ft"]]
        nearness[lid] = (max(reached, default=0), flood["chance"] if flood else 0)
        gauges.append(
            {
                "lid": lid,
                "name": name,
                "reached": nearness[lid][0],
                "chance": nearness[lid][1],
                "of": flood["of"] if flood else None,
                "now_ft": next((v for v in reversed(live.get("stage_ft", [])) if v is not None), None),
                "peak_ft": peak,
                "peak_at": peak_at,
                "ends": ends,
                "ensemble_ft": peak_range(peaks, rating),
            }
        )
        point["status"] = {**STATUSES[1 + nearness[lid][0]], "faint": False}
        history = official_history(out, lid, now)
        past = past_forecasts(out, lid, now)
        if past:
            past = {**past, "fans": [with_feet(f, rating, QUANTILES) for f in past["fans"]]}
        (site / "points" / f"{lid}.json").write_text(
            json.dumps(
                {
                    **point,
                    "obs": [],
                    "hefs": with_feet(hefs_hourly_latest(out, lid, now), rating, HEFS_QUANTILES),
                    "tiles": gauge_tiles(live, alerts, official, peaks, rating, now),
                    "models": {k: with_feet(m, rating, QUANTILES) for k, m in models_latest(out, lid, now).items()},
                    "official": official,
                    "weather": weather_latest(out, lid, gauge=True),
                    "basin": basin_shape(lid),
                    "live": {k: v for k, v in live.items() if k != "alerts"} or None,
                    "alerts": alerts,
                    "flood": flood,
                    "summary": summary(live, alerts, official, flood, now),
                    "official_history": history,
                    "chart_note": chart_note(past is not None, bool(alerts), len(history), bool(rating)),
                    "past": past,
                    "floods": floods_table(flood_rows, lid),
                }
            )
        )
    featured = max(nearness, key=lambda lid: nearness[lid], default=None)
    index = {
        "built": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "record_start": min(archive_days) if archive_days else None,
        "archive_days": len(archive_days),
        "leads": list(LEADS),
        "min_pairs": MIN_PAIRS,
        "points": points,
        # the gauge the page opens on: the one nearest to flooding, none while every gauge is clear
        "featured": featured if featured and nearness[featured] > (0, 0) else None,
        "legend": {"items": STATUSES, "note": LEGEND_NOTE},
        "board": board(gauges),
        "scores": {
            **scorecards(out, now),
            "peaks": peaks_table(flood_rows),
            "gauges": [*gauge_scores(hourly, now), *filter(None, [chance_tested(chances)])],
        },
    }
    (site / "index.json").write_text(json.dumps(index))
    field = ivt_page(out, now)
    if field:
        (site / "ivt.json").write_text(json.dumps(field, separators=(",", ":")))
    return index


if __name__ == "__main__":
    idx = build(Path(sys.argv[1] if len(sys.argv) > 1 else "data"), datetime.now(UTC))
    print(
        f"site: {len(idx['points'])} points, record since {idx['record_start']}, {idx['archive_days']} archive days, "
        f"{len(idx['scores']['by_lead'])} scorecard cells"
    )
