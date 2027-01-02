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
    mid = lambda k: 1100 if 30 + k == 59 else 500
    lines = [f"{hour(30 + k):%Y-%m-%dT%H:%MZ},{k},300,400,{mid(k)},1200,1300" for k in range(1, 60)]
    (model / f"{hour(30):%Y-%m-%dT%HZ}.csv").write_text("time,lead,q05,q25,q50,q75,q95\n" + "\n".join(lines) + "\n")
    (model / f"{hour(31):%Y-%m-%dT%HZ}.csv").write_text(f"time,lead,q50\n{hour(32):%Y-%m-%dT%H:%MZ},1,9999\n")
    assert len(score_gauges.model_issues(tmp_path, LID)["flow_hourly"]) == 1  # a file without the five is left out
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


def hefs(folder: Path, known: int, members: dict[int, tuple]):
    """An hourly HEFS file archived `known` hours after T0: the members, in kcfs, at each hour of `members`."""
    rows = [f"{hour(h):%Y-%m-%d %H:%M:%S}," + ",".join(map(str, m)) for h, m in members.items()]
    (folder / "hefs_hourly" / LID).mkdir(parents=True, exist_ok=True)
    (folder / "hefs_hourly" / LID / f"{hour(known):%Y%m%dT%H%M%SZ}.gz").write_bytes(
        gzip.compress(("GMT\n,QINE\n" + "\n".join(rows)).encode())
    )


def scored(folder: Path, day: int = 3) -> dict[tuple[str, int, int], dict]:
    """The hourly rows of 2026-12-`day`, by (product, hours after T0, lead)."""
    keep = lambda known: True
    issues = {
        "hefs": score_gauges.hefs_issues(folder, LID, keep),
        "official": score_gauges.official_issues(folder, LID),
    }
    rows = score_gauges.hourly_scores(
        score_gauges.observed_hourly(folder, LID), issues, LID, T0.date().replace(day=day)
    )
    return {(r["product"], round((r["time"] - T0) / timedelta(hours=1)), r["lead_h"]): r for r in rows}


def test_a_point_forecast_scores_its_absolute_error(tmp_path):
    river(tmp_path, {48: 8.0})  # 800 cfs at 2026-12-03 00Z, 500 cfs at every other hour
    official(tmp_path, 20, {h: 11.0 if h == 48 else 6.0 for h in range(21, 61)})  # 1,100 cfs for that hour
    found = scored(tmp_path)
    for lead in (1, 6, 24):  # known 28 hours before: the forecast in force at each of them
        r = found[("official", 48, lead)]
        assert (r["qs"], r["persistence"], r["obs_cfs"], r["known"]) == (300, 300, 800, hour(20))
        assert "in90" not in r and "bin" not in r  # one value: no band, no quantile to count
    assert ("official", 48, 72) not in found  # none was known three days before
    assert found[("official", 54, 6)]["qs"] == 100 and found[("official", 54, 6)]["persistence"] == 300  # 800 to 500


def test_the_bin_counts_quantiles_below(tmp_path):
    river(tmp_path, {48: 3.5, 54: 6.0})  # 350 and 600 cfs
    hefs(tmp_path, 20, {h: (0.1, 0.2, 0.3, 0.4, 0.5) for h in range(21, 61)})  # quantiles 100 to 500 cfs
    found = scored(tmp_path)
    inside, above = found[("hefs", 48, 24)], found[("hefs", 54, 24)]
    assert (round(inside["qs"], 6), inside["in90"], inside["bin"]) == (38, 1, 3)  # 2 * (12.5+37.5+25+12.5+7.5) / 5
    assert (above["in90"], above["bin"]) == (0, 5)  # above every quantile
    assert above["qs"] == score_gauges.quantile_score([100, 200, 300, 400, 500], 600)


def test_rows_pair_products_on_gauge_hour_and_lead(tmp_path):
    river(tmp_path, {48: 8.0}, last=50)  # the record stops at hour 50
    official(tmp_path, -80, {h: 7.0 for h in range(-79, 61)})
    official(tmp_path, 20, {h: 9.0 for h in range(21, 61)})
    official(tmp_path, 45, {h: 8.5 for h in range(46, 61)})
    hefs(tmp_path, 20, {h: (0.8, 0.8, 0.8) for h in range(21, 61)})
    found = scored(tmp_path)
    assert found[("official", 48, 1)]["known"] == hour(45) and found[("official", 48, 1)]["qs"] == 50
    assert found[("official", 48, 6)]["known"] == hour(20) and found[("official", 48, 24)]["qs"] == 100
    assert {lead for product, h, lead in found if h == 48 and product == "hefs"} == {1, 6, 24}  # the same hours
    # 72 hours before hour 48 the river has no reading: no persistence, so no row, whatever was forecast
    assert not any(lead == 72 for _, _, lead in found)
    assert not any(h > 50 for _, h, _ in found)  # no observation, no row


def test_a_finished_day_is_not_rewritten(tmp_path):
    river(tmp_path, {48: 8.0})
    official(tmp_path, 20, {h: 9.0 for h in range(21, 121)})
    now = hour(120)  # 2026-12-06 00Z
    written = score_gauges.write_hourly(tmp_path, now)
    d = tmp_path / "scores" / "flow_hourly"
    assert written > 0 and sorted(p.stem for p in d.glob("*.csv")) == [f"2026-12-0{k}" for k in range(1, 7)]
    first = (d / "2026-12-03.csv").read_text().splitlines()
    assert first[0] == ",".join(score_gauges.LEDGER)
    assert f"{LID},2026-12-03T00:00Z,24,official,2026-12-01T20:00Z,800,100,,,300" in first
    (d / "2026-12-02.csv").write_text("kept")  # older than three days and on file: final
    (d / "2026-12-05.csv").write_text("stale")  # one of the last three days: written again
    (d / "2026-12-01.csv").unlink()  # a missing day is written
    score_gauges.write_hourly(tmp_path, now)
    assert (d / "2026-12-02.csv").read_text() == "kept"
    assert (d / "2026-12-05.csv").read_text().startswith("lid,time,") and (d / "2026-12-01.csv").exists()
    assert score_gauges.write_hourly(tmp_path / "empty", now) == 0  # no forecast archived: nothing to score


def chances(folder: Path) -> dict[str, dict]:
    return {r["time"]: r for r in score_gauges.flood_chances(folder)}


def test_a_row_waits_for_its_five_days(tmp_path):
    hefs(tmp_path, 6, {h: (0.5, 1.5) for h in range(7, 200)})  # archived 2026-12-01 06Z; one of two reaches minor
    river(tmp_path, {}, last=131)  # the five days after 12Z on Dec 1 end at hour 132
    assert score_gauges.flood_chances(tmp_path) == []
    river(tmp_path, {}, last=132)
    (row,) = score_gauges.flood_chances(tmp_path)
    assert row == {
        "lid": LID, "time": "2026-12-01T12:00Z", "category": "Minor", "known": "2026-12-01T06:00Z",
        "members": "2", "reaching": "1", "official": "", "flooded": "0",
    }  # fmt: skip
    assert score_gauges.main(tmp_path) == 0  # writes the file
    path = tmp_path / "scores" / "flood_chance.csv"
    path.write_text(path.read_text().replace(",2,1,,0", ",2,2,,0"))  # a row on file is final, whatever it says
    river(tmp_path, {}, last=156)  # a second day has passed
    first, second = score_gauges.flood_chances(tmp_path)
    assert first["reaching"] == "2" and second["time"] == "2026-12-02T12:00Z" and second["reaching"] == "1"


def test_the_outcome_is_the_river_reaching_minor(tmp_path):
    river(tmp_path, {140: 14.0}, last=160)  # above minor (13 ft) after the first day's five days, inside the second's
    top = {50: (1.4, 0.5, 0.5, 0.5), 140: (0.5, 0.5, 0.5, 2.0)}  # the fourth member peaks after the five days
    hefs(tmp_path, 6, {h: top.get(h, (0.5, 0.5, 1.2, 0.5)) for h in range(7, 200)})
    hefs(tmp_path, 13, {h: (5.0, 5.0, 5.0, 5.0) for h in range(14, 200)})  # archived after 12Z on Dec 1
    official(tmp_path, 6, {h: 13.5 if h == 60 else 6.0 for h in range(7, 100)})
    found = chances(tmp_path)
    first, second = found["2026-12-01T12:00Z"], found["2026-12-02T12:00Z"]
    assert (first["known"], first["members"], first["reaching"]) == (
        "2026-12-01T06:00Z",
        "4",
        "1",
    )  # 1,400 cfs at hour 50
    assert (first["official"], first["flooded"]) == ("1", "0")  # the flood came 8 hours after its five days
    assert (second["known"], second["reaching"], second["flooded"]) == ("2026-12-01T13:00Z", "4", "1")
    assert len(found) == 2  # the third day's five days are not over
