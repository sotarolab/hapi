"""Score the archived reservoir-inflow forecasts against CDEC observed daily inflow (sensor 76), with
persistence and day-of-year climatology as baselines. Products: the HEFS ensemble (data/hefs_daily) and any
model under data/forecasts/<model>/<lid>/<issue date>.csv (date,lead,q05,...), scored as an ensemble of its
quantiles. Every scored forecast day is one row of the ledger; the pooled table is printed.

Run: python score.py [out_dir]   (default: data/)
     writes out/cdec_inflow/<station>.csv (date,cfs; full record, refreshed every run because CDEC
     revises values), out/cdec_inflow_log/<station>.csv (date,cfs,seen; each day's first value and every
     revision, with the time it was seen) and out/scores/inflow_daily.csv
"""

from __future__ import annotations

import csv
import gzip
import sys
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from archive import INFLOW, fetch
from contract import check_forecast

NOISY = {"WSDC1", "NDPC1", "CEGC1", "INVC1"}  # archived, not scored: negative computed inflows at low flow
SCORED = {lid: sta for lid, sta in INFLOW.items() if sta and lid not in NOISY}
CDEC = (
    "https://cdec.water.ca.gov/dynamicapp/req/CSVDataServlet?Stations={sta}&SensorNums=76"
    "&dur_code=D&Start=1980-10-01&End={end:%Y-%m-%d}"
)
LEADS = range(1, 15)
LEVELS = (0.05, 0.25, 0.5, 0.75, 0.95)  # the quantiles every product is scored on (quantile_score)
MIN_CLIM_YEARS = 10


def update_obs(out: Path, now: datetime) -> int:
    """Rewrite out/cdec_inflow/<sta>.csv from CDEC, and log what changed since the last run under
    out/cdec_inflow_log/ (`log_changes`). Returns the number of stations that failed."""
    d = out / "cdec_inflow"
    d.mkdir(parents=True, exist_ok=True)
    failed = 0
    for sta in filter(None, INFLOW.values()):
        body = fetch(CDEC.format(sta=sta, end=now))
        if body is None or not body.startswith(b"STATION_ID"):
            failed += 1
            print(f"BAD PAYLOAD cdec {sta}", file=sys.stderr)
            continue
        rows = csv.DictReader(body.decode().splitlines())
        old = read_obs(d / f"{sta}.csv") if (d / f"{sta}.csv").exists() else None
        with (d / f"{sta}.csv").open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["date", "cfs"])
            for r in rows:
                if r["VALUE"] != "---":  # CDEC's missing marker
                    t = r["DATE TIME"]
                    w.writerow([f"{t[:4]}-{t[4:6]}-{t[6:8]}", r["VALUE"]])
        if old is not None:  # the log starts from the record already here: a first fetch has nothing to compare
            log_changes(out / "cdec_inflow_log" / f"{sta}.csv", old, read_obs(d / f"{sta}.csv"), now)
    return failed


def log_changes(path: Path, old: dict[date, float], new: dict[date, float], now: datetime) -> int:
    """Append to a station's log (date, cfs, seen) every day whose value is new or differs from `old`: the
    first value CDEC published for a day, then each revision, with the time of the run that saw it. Rows are
    only ever added. Returns the number of rows added."""
    rows = [(d, v) for d, v in sorted(new.items()) if old.get(d) != v]
    if rows:
        fresh = not path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", newline="") as f:
            w = csv.writer(f)
            if fresh:
                w.writerow(["date", "cfs", "seen"])
            w.writerows((d.isoformat(), f"{v:g}", f"{now:%Y-%m-%dT%H:%MZ}") for d, v in rows)
    return len(rows)


def read_obs(path: Path) -> dict[date, float]:
    with path.open() as f:
        return {date.fromisoformat(d): float(v) for d, v in list(csv.reader(f))[1:]}


def read_hefs(path: Path) -> dict[date, list[float]]:
    """{day: members in cfs}. A row stamped 12Z is the mean of the 24 hours before it, 04:00 to 04:00 Pacific
    standard time, so it is keyed by the day before its stamp: the Pacific day that holds 20 of those hours and
    the day CDEC's daily value describes. The first day is the day before the issue (all members equal the
    analysis). CNRFC writes -999 for a missing value; those are left out, a day with nothing else is absent, and
    a file whose first row is missing gives nothing, because its issue day is read from that row."""
    rows = {}
    for line in gzip.decompress(path.read_bytes()).decode().splitlines()[2:]:  # 2 header rows
        f = line.split(",")
        members = [float(x) * 1000 for x in f[1:] if x and float(x) != -999]  # kcfs -> cfs
        if members:
            rows[date.fromisoformat(f[0][:10]) - timedelta(days=1)] = members
        elif not rows:
            return {}
    return rows


def read_hefs_hourly(p: Path) -> tuple[datetime, list[tuple[datetime, list[float | None]]]]:
    """(when hapi archived the file, [(hour, its members in cfs)]). A member CNRFC wrote as -999 is None."""
    rows = []
    for line in gzip.decompress(p.read_bytes()).decode().splitlines()[2:]:  # 2 header rows
        f = line.split(",")
        t = datetime.strptime(f[0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
        rows.append((t, [float(x) * 1000 if x and float(x) != -999 else None for x in f[1:]]))  # kcfs -> cfs
    return datetime.strptime(p.stem, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC), rows


def read_quantiles(path: Path) -> tuple[dict[date, list[float]], tuple[int, int] | None, list[int] | None]:
    """{day: quantile values in cfs} from a model forecast CSV (date, lead, q05, q25, ...), where its q05
    and q95 columns sit among the quantiles (the edges of its 90% band), and where the five quantiles of LEVELS
    sit; each is None when the file does not have them."""
    with path.open() as f:
        rows = list(csv.reader(f))
    names = rows[0][2:]
    # shortcut: a file without q05 and q95 has no 90% band and is scored by position, like an ensemble;
    # make the contract require both if a model ever issues another grid.
    band = (names.index("q05"), names.index("q95")) if {"q05", "q95"} <= set(names) else None
    wanted = [f"q{round(100 * level):02d}" for level in LEVELS]
    five = [names.index(q) for q in wanted] if set(wanted) <= set(names) else None
    return {date.fromisoformat(r[0]): [float(x) for x in r[2:]] for r in rows[1:]}, band, five


def forecasts(out: Path, lid: str) -> list[tuple[str, date, dict[date, list[float]], tuple[int, int] | None, dict]]:
    """(product, issue day, {day: members}, band, {day: the five quantiles of LEVELS}) for every archived
    forecast of lid; one per product and issue day. `band` is where a model's q05 and q95 sit among its sorted
    quantiles, None for an ensemble. The five quantiles are an ensemble's percentiles or a model's own columns,
    and an empty dict for a model file without all five."""
    latest = {}  # the newest archived HEFS file per issue day wins
    for p in sorted((out / "hefs_daily" / lid).glob("*.gz")):
        fc = read_hefs(p)
        if fc:  # a file of missing values holds no forecast
            # the first row is the day before the issue
            latest[("hefs", min(fc) + timedelta(days=1))] = (fc, None, {d: percentiles(m) for d, m in fc.items()})
    for p in sorted((out / "forecasts").glob(f"*/{lid}/*.csv")):
        if "T" in p.stem:  # an hourly forecast: drawn by site.py, not scored yet
            continue
        errors = check_forecast(p)
        if errors:  # a file that breaks the contract is left out of the record, and said
            print(f"BAD FORECAST {p.relative_to(out)}: {errors[0]}", file=sys.stderr)
            continue
        fc, band, five = read_quantiles(p)
        latest[(p.parent.parent.name, date.fromisoformat(p.stem))] = (
            fc,
            band,
            {d: [m[i] for i in five] for d, m in fc.items()} if five else {},
        )
    return [(product, issue, *found) for (product, issue), found in latest.items()]


def crps(members: list[float], y: float) -> float:
    """Fair ensemble CRPS (Hersbach 2000): E|X-y| - 0.5 E|X-X'| with the n/(n-1) correction.
    E|X-X'| over all n^2 pairs is computed from the sorted members in O(n)."""
    xs = sorted(members)
    n = len(xs)
    spread = 2 * sum((2 * i - n - 1) * x for i, x in enumerate(xs, 1)) / (n * n)
    return sum(abs(x - y) for x in xs) / n - 0.5 * spread * n / max(n - 1, 1)


def percentiles(members: list[float], qs=LEVELS) -> list[float]:
    m = sorted(members)
    return [m[round(q * (len(m) - 1))] for q in qs]


def quantile_score(quantiles: list[float], y: float, levels=LEVELS) -> float:
    """Twice the mean pinball loss of the quantiles at `levels`, in the forecast's units: a proper score, as
    each level's pinball loss is (Gneiting and Raftery 2007, section 6). It is the one measure every product
    gets, an ensemble through its percentiles and a model through its own quantiles; `crps` treats a model's
    quantiles as equally likely members, which they are not. A single value scores its absolute error."""
    return 2 * sum((y - q) * t if y >= q else (q - y) * (1 - t) for q, t in zip(quantiles, levels)) / len(levels)


def score(out: Path) -> list[dict]:
    rows = []
    for lid, sta in SCORED.items():
        obs_path = out / "cdec_inflow" / f"{sta}.csv"
        if not obs_path.exists():
            continue
        obs = read_obs(obs_path)
        by_doy = defaultdict(list)
        for d, v in obs.items():
            if v >= 0:
                by_doy[(d.month, d.day)].append((d.year, v))
        for product, issue, fc, band, five in forecasts(out, lid):
            last = obs.get(issue - timedelta(days=1))  # the newest complete day when the run was issued
            for lead in LEADS:
                day = issue + timedelta(days=lead)
                y = obs.get(day)
                clim = [v for yr, v in by_doy[(day.month, day.day)] if yr < issue.year]
                if y is None or y < 0 or last is None or last < 0 or day not in fc or len(clim) < MIN_CLIM_YEARS:
                    continue
                m = sorted(fc[day])
                lo, hi = band or (round(0.05 * (len(m) - 1)), round(0.95 * (len(m) - 1)))  # 5% and 95% of an ensemble
                rows.append(
                    {
                        "product": product,
                        "lid": lid,
                        "issue": issue,
                        "lead": lead,
                        "obs_cfs": y,
                        "crps": round(crps(m, y), 1),
                        "crps_persistence": round(abs(last - y), 1),
                        "crps_climatology": round(crps(clim, y), 1),
                        "in90": int(m[lo] <= y <= m[hi]),
                        "qs": round(quantile_score(five[day], y), 1) if day in five else "",
                        "qs_climatology": round(quantile_score(percentiles(clim), y), 1),
                    }
                )
    return rows


def main(out: Path) -> int:
    now = datetime.now(UTC)
    failed = update_obs(out, now)
    rows = score(out)
    path = out / "scores" / "inflow_daily.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = ["product", "lid", "issue", "lead", "obs_cfs", "crps", "crps_persistence", "crps_climatology", "in90"]
    cols += ["qs", "qs_climatology"]
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, cols)
        w.writeheader()
        w.writerows(rows)
    print(f"{now:%Y-%m-%dT%H:%MZ} scored {len(rows)} forecast-days, {failed} stations failed")
    print("product                 lead     n  crps  crps_pers  crps_clim  cov90")
    for product in sorted({x["product"] for x in rows}):
        for lead in LEADS:
            r = [x for x in rows if x["lead"] == lead and x["product"] == product]
            if r:
                mean = lambda k: sum(x[k] for x in r) / len(r)
                print(
                    f"{product:22s} {lead:4d} {len(r):5d} {mean('crps'):5.0f} {mean('crps_persistence'):10.0f} "
                    f"{mean('crps_climatology'):10.0f} {mean('in90'):6.2f}"
                )
    return 1 if failed > len(SCORED) // 2 else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1] if len(sys.argv) > 1 else "data")))
