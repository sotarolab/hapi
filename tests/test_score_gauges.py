import csv
import gzip
import json
import shutil
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import score_gauges

T0 = datetime(2026, 12, 1, tzinfo=UTC)
hour = lambda h: T0 + timedelta(hours=h)
ACTION_MINOR = [{"label": "Action", "ft": 10, "cfs": 1000}, {"label": "Minor", "ft": 13, "cfs": 1300}]
LID = "NVRC1"


def river(folder: Path, stages: dict[int, float], last: int = 120, alerts: list | None = None):
    """A gauge's observed record, one reading an hour from hour 0 to `last` after T0: 5 ft, or `stages` at the
    hours it names, with a flow of 100 cfs a foot; and its flood categories. A second call starts the record anew."""
    shutil.rmtree(folder / "gauge_obs", ignore_errors=True)
    for h in range(last + 1):
        ft = stages.get(h, 5.0)
        path = folder / "gauge_obs" / LID / f"{hour(h):%Y-%m-%d}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", newline="") as f:
            if not f.tell():
                f.write("time,cfs,stage_ft,seen\n")
            csv.writer(f).writerow([f"{hour(h):%Y-%m-%dT%H:%M:%SZ}", f"{ft * 100:g}", f"{ft:g}", "2026-12-09T00:00Z"])
    (folder / "live").mkdir(exist_ok=True)
    (folder / "live" / f"{LID}.json").write_text(json.dumps({"alerts": ACTION_MINOR if alerts is None else alerts}))


def official(folder: Path, known: int, stages: dict[int, float]):
    """An official forecast archived `known` hours after T0: a stage at each hour of `stages`, 100 cfs a foot."""
    row = lambda h, ft: {"validTime": f"{hour(h):%Y-%m-%dT%H:%M:%SZ}", "primary": ft, "secondary": ft * 100}
    body = {"issuedTime": f"{hour(known):%Y-%m-%dT%H:%M:%SZ}", "data": [row(h, ft) for h, ft in stages.items()]}
    (folder / "nwps_forecast" / LID).mkdir(parents=True, exist_ok=True)
    (folder / "nwps_forecast" / LID / f"{hour(known):%Y%m%dT%H%M%SZ}.gz").write_bytes(
        gzip.compress(json.dumps(body).encode())
    )


def peaks(folder: Path) -> dict[tuple[str, int], dict]:
    return {(r["product"], r["lead_h"]): r for r in score_gauges.flood_peaks(folder)}


def test_one_bad_reading_does_not_move_the_hour(tmp_path):
    d = tmp_path / "gauge_obs" / "GUEC1"
    d.mkdir(parents=True)
    (d / "2026-12-12.csv").write_text(
        "time,cfs,stage_ft,seen\n"
        "2026-12-12T17:00:00Z,242,4.62,2026-12-12T17:41Z\n"
        "2026-12-12T17:15:00Z,249,4.64,2026-12-12T18:44Z\n"
        "2026-12-12T17:30:00Z,88800,46.41,2026-12-12T18:44Z\n"
        "2026-12-12T17:45:00Z,246,4.63,2026-12-12T18:44Z\n"
        "2026-12-12T18:00:00Z,,4.62,2026-12-12T18:44Z\n"
        "2026-12-12T17:45:00Z,250,4.65,2026-12-12T19:44Z\n"  # a revision: the last row of a time is its value
    )
    seen = score_gauges.observed_hourly(tmp_path, "GUEC1")
    at = lambda h: datetime(2026, 12, 12, h, tzinfo=UTC)
    assert list(seen) == [at(17), at(18)]  # a reading on the hour belongs to it, the others to the hour they end in
    assert seen[at(17)] == (242, 4.62)
    cfs, ft = seen[at(18)]
    assert (
        cfs == 250 and ft is not None and abs(ft - 4.645) < 1e-9
    )  # of 249, 88,800 and 250 cfs; of 4.64, 46.41, 4.65 and 4.62 ft
    assert score_gauges.observed_hourly(tmp_path, "HOPC1") == {}


def test_an_event_starts_at_the_lowest_category_and_ends_after_a_day_below():
    stages = {hour(h): 5.0 for h in range(121)}
    stages.update({hour(10): 11.0, hour(22): 12.0, hour(23): 12.0, hour(52): 10.0})
    # 10 and 22 are 12 hours apart: one flood, its peak the first hour of 12 ft; 52 is 29 hours on: another
    assert score_gauges.events(stages, 10) == [(hour(10), hour(22), 12.0), (hour(52), hour(52), 10.0)]
    assert score_gauges.events(stages, 12.5) == [] and score_gauges.events({}, 10) == []


def test_a_gauge_with_no_action_stage_starts_its_floods_at_minor(tmp_path):
    river(tmp_path, {40: 12.0, 80: 14.0}, alerts=ACTION_MINOR[1:])
    official(tmp_path, 10, {h: 6.0 for h in range(11, 100)})
    assert {r["peak_time"] for r in score_gauges.flood_peaks(tmp_path)} == {hour(80)}  # 12 ft is under minor


def test_an_event_under_way_is_not_written(tmp_path):
    official(tmp_path, 10, {h: 6.0 for h in range(11, 130)})
    river(tmp_path, {100: 12.0}, last=110)  # ten hours after its last hour above: it may rise again
    assert score_gauges.flood_peaks(tmp_path) == []
    river(tmp_path, {}, last=3)  # no flood at all
    assert score_gauges.flood_peaks(tmp_path) == []


def test_an_event_is_written_a_day_after_its_last_hour_above(tmp_path):
    official(tmp_path, 10, {h: 6.0 for h in range(11, 130)})
    river(tmp_path, {100: 12.0}, last=124)
    assert [(r["peak_time"], r["obs_ft"], r["obs_cfs"]) for r in score_gauges.flood_peaks(tmp_path)][0] == (
        hour(100),
        12.0,
        1200,
    )


def test_the_forecast_counted_was_known_before_the_lead(tmp_path):
    river(tmp_path, {60: 12.0})
    for known, ft in ((30, 11.0), (35, 12.5), (40, 13.0)):  # 30, 25 and 20 hours before the peak
        official(tmp_path, known, {h: ft if h == 60 else 6.0 for h in range(known + 1, 90)})
    found = peaks(tmp_path)
    assert found[("official", 24)]["known"] == hour(35) and found[("official", 24)]["fcst_ft"] == 12.5
    assert found[("official", 6)]["known"] == hour(40) and found[("official", 6)]["fcst_ft"] == 13.0
    assert ("official", 72) not in found and ("official", 120) not in found  # none was known that early
    # an issue that stops short of the peak hour does not count: the one before it does
    official(tmp_path, 50, {h: 6.0 for h in range(51, 58)})
    assert peaks(tmp_path)[("official", 6)]["known"] == hour(40)


def test_peak_error_in_feet_and_hours(tmp_path):
    river(tmp_path, {60: 12.0})
    official(tmp_path, 30, {**{h: 6.0 for h in range(31, 100)}, 63: 13.5, 90: 20.0})  # 20 ft comes 30 hours late
    r = peaks(tmp_path)[("official", 24)]
    assert (r["fcst_ft"], r["fcst_cfs"], r["fcst_time"]) == (13.5, 1350, hour(63))
    assert (r["error_ft"], r["error_h"]) == (1.5, 3)
    assert (r["category"], r["fcst_category"], r["inside"]) == ("Action", "Minor", None)
    assert r["start"] == hour(60) and r["lid"] == LID


def test_an_ensemble_peak_is_the_median_of_member_peaks(tmp_path):
    river(tmp_path, {60: 12.0})
    body = json.dumps({"data": [{"stage": 0, "flow": 0}, {"stage": 20, "flow": 2000}]}).encode()  # 100 cfs a foot
    (tmp_path / "nwps_rating" / LID).mkdir(parents=True)
    (tmp_path / "nwps_rating" / LID / "20270102T000000Z.gz").write_bytes(gzip.compress(body))
    top = {58: (1.0, 0.5, 0.5), 60: (0.5, 1.3, 0.5), 64: (0.5, 0.5, 1.6)}  # kcfs: each member peaks at its own hour
    rows = [f"{hour(h):%Y-%m-%d %H:%M:%S}," + ",".join(map(str, top.get(h, (0.5, 0.5, 0.5)))) for h in range(31, 100)]
    (tmp_path / "hefs_hourly" / LID).mkdir(parents=True)
    (tmp_path / "hefs_hourly" / LID / f"{hour(30):%Y%m%dT%H%M%SZ}.gz").write_bytes(
        gzip.compress(("GMT\n,QINE\n" + "\n".join(rows)).encode())
    )
    model = tmp_path / "forecasts" / "flow_hourly" / LID
    model.mkdir(parents=True)
    lines = [f"{hour(30 + k):%Y-%m-%dT%H:%MZ},{k},{400},{1100 if 30 + k == 59 else 500}" for k in range(1, 60)]
    (model / f"{hour(30):%Y-%m-%dT%HZ}.csv").write_text("time,lead,q05,q50\n" + "\n".join(lines) + "\n")
    found = peaks(tmp_path)
    h = found[("hefs", 24)]
    assert (h["fcst_cfs"], h["fcst_ft"], h["fcst_time"]) == (1300, 13.0, hour(60))  # the middle peak, the middle hour
    assert (h["low_cfs"], h["high_cfs"], h["low_ft"], h["high_ft"]) == (1000, 1600, 10.0, 16.0)
    assert (h["inside"], h["error_ft"], h["error_h"]) == (1, 1.0, 0)  # observed 1,200 cfs sits in 1,000 to 1,600
    m = found[("flow_hourly", 24)]  # a model: the peak of its median line, no range
    assert (m["fcst_cfs"], m["fcst_ft"], m["error_h"], m["inside"]) == (1100, 11.0, -1, None) and "low_cfs" not in m
    assert score_gauges.main(tmp_path) == 0
    with (tmp_path / "scores" / "flood_peaks.csv").open() as f:
        written = {(r["product"], r["lead_h"]): r for r in csv.DictReader(f)}
    assert list(written[("hefs", "24")].values()) == [
        LID, "2026-12-03T12:00Z", "2026-12-03T12:00Z", "12", "1200", "Action", "hefs", "24", "2026-12-02T06:00Z",
        "13", "1300", "2026-12-03T12:00Z", "1000", "1600", "10", "16", "1", "1", "0", "Minor",
    ]  # fmt: skip
    assert written[("flow_hourly", "24")]["inside"] == "" and written[("flow_hourly", "24")]["low_ft"] == ""
