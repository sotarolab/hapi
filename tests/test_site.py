import csv
import gzip
import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from test_score import (
    test_score_one_forecast_day as make_fixture,  # builds obs, a HEFS file and a model forecast in tmp_path
)

import score_gauges
from live import rating_flow

spec = importlib.util.spec_from_file_location("site_builder", Path(__file__).parent.parent / "site.py")
assert spec is not None and spec.loader is not None
site = importlib.util.module_from_spec(spec)
spec.loader.exec_module(site)


def test_build_writes_index_and_point_files(tmp_path):
    make_fixture(tmp_path)
    idx = site.build(tmp_path, datetime(2026, 11, 15, tzinfo=UTC))
    assert idx["record_start"] == "20261114" and idx["archive_days"] == 1
    assert {p["kind"] for p in idx["points"]} == {"reservoir", "gauge"} and len(idx["points"]) == 15 + 17
    fol = json.loads((tmp_path / "site" / "points" / "FOLC1.json").read_text())
    # issued 2026-11-14: the fan starts on the issue day, and its second day is lead 1, the row stamped 2026-11-16
    assert fol["hefs"]["dates"] == ["2026-11-14", "2026-11-15"] and fol["hefs"]["p50"] == [700, 1000]
    assert fol["models"]["embalse_v1"]["q50"] == [1000, 600] and fol["obs"][-1] == ["2026-11-15", 1000.0]
    assert site.percentiles([3, 1, 2]) == [1, 1, 2, 3, 3]
    guec = json.loads((tmp_path / "site" / "points" / "GUEC1.json").read_text())
    assert guec["hefs"] is None and guec["official"] is None and guec["live"] is None and guec["alerts"] == []
    assert fol["live"] is None and fol["alerts"] == []
    (tmp_path / "live").mkdir()
    (tmp_path / "live" / "GUEC1.json").write_text(
        json.dumps(
            {
                "source": "NWS observed at GUEC1",
                "times": ["2026-11-15T00:00:00Z"],
                "cfs": [204],
                "stage_ft": [4.5],
                "alerts": [{"label": "Action", "ft": 29, "cfs": 37700}],
            }
        )
    )
    site.build(tmp_path, datetime(2026, 11, 15, tzinfo=UTC))
    guec = json.loads((tmp_path / "site" / "points" / "GUEC1.json").read_text())
    assert guec["live"]["cfs"] == [204] and "alerts" not in guec["live"] and guec["alerts"][0]["cfs"] == 37700
    assert fol["weather"] is None and guec["weather"] is None  # nothing archived by weather.py


def test_scorecard_coverage_keeps_three_decimals(tmp_path):
    (tmp_path / "scores").mkdir()
    rows = [f"hefs,FOLC1,2026-11-{14 + i},1,1000,50.0,500.0,60.0,{inside}" for i, inside in enumerate([1, 1, 0])]
    (tmp_path / "scores" / "inflow_daily.csv").write_text(
        "product,lid,issue,lead,obs_cfs,crps,crps_persistence,crps_climatology,in90\n" + "\n".join(rows) + "\n"
    )
    [cell] = site.scorecards(tmp_path, datetime(2026, 11, 20, tzinfo=UTC))["by_lead"]
    assert cell["cov90"] == 0.667 and cell["crps"] == 50.0  # two of three days, not 0.7


def test_ivt_file_stitches_past_analyses_and_the_newest_forecast(tmp_path):
    d = tmp_path / "ivt_gfs"
    d.mkdir()
    grid = {"north": 39, "south": 38, "west": -124, "east": -123, "nx": 2, "ny": 2}

    def save(name, cycle, hours, first):
        body = {"cycle": cycle, "hours": hours, **grid, "u": [[first + k] * 4 for k in range(len(hours))]}
        (d / f"{name}.gz").write_bytes(gzip.compress(json.dumps({**body, "v": body["u"]}).encode()))

    save("2026111400", "2026-11-14T00:00Z", [0], 1)  # older than the two days kept
    save("2026111712", "2026-11-17T12:00Z", [0], 2)
    save("2026111718", "2026-11-17T18:00Z", [0, 6], 3)  # an older full cycle: only its analysis is used
    save("2026111800", "2026-11-18T00:00Z", [0, 6, 12], 10)
    site.build(tmp_path, datetime(2026, 11, 18, 7, tzinfo=UTC))
    f = json.loads((tmp_path / "site" / "ivt.json").read_text())
    assert f["times"] == [f"2026-11-{d}:00Z" for d in ("17T12", "17T18", "18T00", "18T06", "18T12")]
    assert [u[0] for u in f["u"]] == [2, 3, 10, 11, 12]  # at 00Z the newest cycle's own analysis, not the 18Z forecast
    assert f["now"] == 3 and f["labels"][3] == "Nov 18 06Z" and f["issued"] == "GFS 2026-11-18 00Z"
    assert [s["from"] for s in f["legend"]] == [250, 500, 750, 1000, 1250] and (f["nx"], f["north"]) == (2, 39)


def test_past_forecasts_are_the_newest_made_at_least_the_lead_before(tmp_path):
    d = tmp_path / "forecasts" / "flow_hourly" / "GUEC1"
    d.mkdir(parents=True)
    head = "time,lead,q05,q25,q50,q75,q95\n"
    row = lambda t, lead, v: f"2026-11-18T{t:02d}:00Z,{lead},{v},{v},{v},{v},{v}\n"
    (d / "2026-11-18T04Z.csv").write_text(head + "".join(row(4 + k, k, 100 + k) for k in range(1, 4)))
    (d / "2026-11-18T05Z.csv").write_text(head + "".join(row(5 + k, k, 200 + k) for k in range(1, 4)))
    hefs = tmp_path / "hefs_hourly" / "GUEC1"
    hefs.mkdir(parents=True)
    rows = "".join(f"2026-11-18 {h:02d}:00:00,0.5,-999,1.0,1.5\n" for h in range(3, 9))  # kcfs, a missing member
    (hefs / "20261118T034000Z.gz").write_bytes(
        gzip.compress(("GMT,GUEC1,GUEC1,GUEC1,GUEC1\n,QINE,QINE,QINE,QINE\n" + rows).encode())
    )
    past = site.past_forecasts(tmp_path, "GUEC1", datetime(2026, 11, 18, 7, tzinfo=UTC))
    fans = {(f["product"], f["lead"]): f for f in past["fans"]}
    one = fans[("flow_hourly", 1)]
    assert one["label"] == "flow_hourly" and fans[("HEFS", 1)]["label"] == "HEFS"  # no entry in MODEL_LABELS
    # 06Z: the 05Z issue at lead 1 beats the 04Z one at lead 2; 07Z: only the 05Z issue at lead 2 is left, none at lead 1
    assert one["times"] == ["2026-11-18T05:00Z", "2026-11-18T06:00Z", "2026-11-18T07:00Z"] and one["q50"] == [
        101,
        201,
        202,
    ]
    assert ("flow_hourly", 24) not in fans and [x["hours"] for x in past["leads"]] == [1, 6, 24]
    h = fans[("HEFS", 1)]  # archived at 03:40, so its first hour a lead of 1 h reaches is 05Z; nothing after now
    assert h["times"] == ["2026-11-18T05:00Z", "2026-11-18T06:00Z", "2026-11-18T07:00Z"] and h["q50"] == [1000] * 3
    assert site.past_forecasts(tmp_path, "HOPC1", datetime(2026, 11, 18, 7, tzinfo=UTC)) is None


def test_past_forecasts_uses_the_shared_rule(tmp_path):
    d = tmp_path / "forecasts" / "flow_hourly" / "GUEC1"
    d.mkdir(parents=True)
    head = "time,lead,q05,q25,q50,q75,q95\n"
    row = lambda t, lead, v: f"2026-11-18T{t:02d}:00Z,{lead},{v},{v},{v},{v},{v}\n"
    (d / "2026-11-18T04Z.csv").write_text(head + "".join(row(4 + k, k, 100 + k) for k in range(1, 6)))  # to 09Z
    (d / "2026-11-18T05Z.csv").write_text(head + "".join(row(5 + k, k, 200 + k) for k in range(1, 3)))  # to 07Z
    past = site.past_forecasts(tmp_path, "GUEC1", datetime(2026, 11, 18, 9, tzinfo=UTC))
    one = next(f for f in past["fans"] if f["lead"] == 1)
    # at 08Z and 09Z the newer issue has stopped, so the older one is still the newest that speaks of the hour
    assert dict(zip(one["times"], one["q50"])) == {
        "2026-11-18T05:00Z": 101,
        "2026-11-18T06:00Z": 201,
        "2026-11-18T07:00Z": 202,
        "2026-11-18T08:00Z": 104,
        "2026-11-18T09:00Z": 105,
    }
    issues = score_gauges.model_issues(tmp_path, "GUEC1")["flow_hourly"]  # the scores pick the same forecast
    for t, q50 in zip(one["times"], one["q50"]):
        when = datetime.strptime(t, "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC)
        found = score_gauges.known_before(issues, when, 1)
        assert found is not None and found[1][when] == [q50] * 5  # its five quantiles, equal in this file
    assert score_gauges.known_before(issues, datetime(2026, 11, 18, 5, tzinfo=UTC), 6) is None


def flood_ledger(folder: Path, rows: list[dict]):
    """scores/flood_peaks.csv, as score_gauges.py writes it, from the columns each row names."""
    (folder / "scores").mkdir(exist_ok=True)
    with (folder / "scores" / "flood_peaks.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, score_gauges.COLUMNS, restval="")
        w.writeheader()
        w.writerows(rows)


def test_a_gauge_lists_its_floods(tmp_path):
    flood = {"lid": "NVRC1", "peak_time": "2026-12-30T10:00Z", "obs_ft": "24.43", "category": "Minor"}
    at = lambda product, lead, **more: {**flood, "product": product, "lead_h": lead, **more}
    flood_ledger(
        tmp_path,
        [
            at("official", 24, fcst_ft="23.6", error_ft="-0.8", error_h="4"),
            at("official", 72, fcst_ft="19.9", error_ft="-4.5", error_h="5"),
            at("hefs", 24, fcst_cfs="12000", error_h="0", inside="1"),  # past the rating curve: no stage
            at("quantile_flow_hourly_v2_s0", 24, fcst_ft="25.1", error_ft="0.7", error_h="-2"),
        ],
    )
    index = site.build(tmp_path, datetime(2027, 1, 2, tzinfo=UTC))
    page = lambda lid: json.loads((tmp_path / "site" / "points" / f"{lid}.json").read_text())
    floods = page("NVRC1")["floods"]
    observed = "24.4 ft, minor, Dec 30 10Z (2 am PST)"
    assert floods["label"] == "Floods at this gauge" and "median of its members' peaks" in floods["note"]
    assert floods["columns"] == ["Forecast", "Observed peak", "72 h ahead", "24 h ahead"]
    assert [r["cells"] for r in floods["rows"]] == [
        ["NWS official, flood of Dec 30", observed, "19.9 ft (-4.5), 5 h late", "23.6 ft (-0.8), 4 h late"],
        ["HEFS, flood of Dec 30", observed, "–", "12.0K cfs, on the hour"],
        ["caudal hourly flow v2, flood of Dec 30", observed, "–", "25.1 ft (+0.7), 2 h early"],
    ]
    assert page("GUEC1")["floods"] is None  # no flood of its own in the ledger
    lab = index["scores"]["peaks"]
    assert lab["note"].startswith("1 finished floods at 1 gauges so far.") and all(r["thin"] for r in lab["rows"])
    assert [r["cells"] for r in lab["rows"]] == [
        ["NWS official, 72 h ahead", "1", "1", "4.5", "+5.0", "–"],
        ["NWS official, 24 h ahead", "1", "1", "0.8", "+4.0", "–"],
        ["HEFS, 24 h ahead", "1", "1", "–", "+0.0", "1 of 1"],
        ["caudal hourly flow v2, 24 h ahead", "1", "1", "0.7", "-2.0", "–"],
    ]
    ten = [
        at("official", 24, peak_time=f"2026-12-{d}T10:00Z", fcst_ft="23", error_ft="-1.4", error_h="1")
        for d in range(10, 20)
    ]
    flood_ledger(tmp_path, ten)
    (row,) = site.peaks_table(site.peak_rows(tmp_path))["rows"]
    assert row["cells"] == ["NWS official, 24 h ahead", "10", "1", "1.4", "+1.0", "–"] and not row["thin"]
    (tmp_path / "scores" / "flood_peaks.csv").unlink()
    assert site.build(tmp_path, datetime(2027, 1, 2, tzinfo=UTC))["scores"]["peaks"] is None


def hourly_ledger(folder: Path, rows: list[dict], day: str = "2026-12-30"):
    """One day file of the gauges' hourly ledger, as score_gauges.py writes it, from the columns each row names."""
    (folder / "scores" / "flow_hourly").mkdir(parents=True, exist_ok=True)
    with (folder / "scores" / "flow_hourly" / f"{day}.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, score_gauges.LEDGER, restval="")
        w.writeheader()
        w.writerows(rows)


scored_hour = lambda product, time, qs, lid="GUEC1", lead=24, **more: {
    "lid": lid, "time": time, "lead_h": lead, "product": product, "qs": qs, "persistence": 400, **more
}  # fmt: skip


def test_the_bootstrap_is_reproducible_and_brackets_the_mean():
    blocks = [(1.0, 2.0), (2.0, 3.0), (4.0, 2.0), (3.0, 6.0)]
    ratio = lambda s: s[1] / s[0]
    (first,) = site.bootstrap(blocks, [ratio])
    assert first == site.bootstrap(blocks, [ratio])[0]  # a fixed seed: the same ledger gives the same range
    assert first is not None and first[0] < 13 / 10 < first[1]  # it holds the ratio of the whole sample
    assert site.bootstrap([(1.0, 2.0)], [ratio]) == [(2.0, 2.0)]  # one day: every resample is that day
    assert site.bootstrap(blocks, [lambda s: None]) == [None]


def test_calibration_of_a_perfect_forecast_sits_on_the_diagonal():
    spread = {0: 5, 1: 20, 2: 25, 3: 25, 4: 20, 5: 5}  # how often an observation falls between the quantiles
    rows = [{"bin": str(b)} for b, n in spread.items() for _ in range(n)] + [{"bin": ""}]  # the official has none
    assert site.calibration(rows) == [5, 25, 50, 75, 95]
    assert site.calibration([{"bin": "0"}] * 4) == [100] * 5  # always under the forecast: every band too high
    assert site.calibration([{"bin": ""}]) == [None] * 5


def test_gauge_scores_compare_shared_hours_only():
    rows = [
        scored_hour("hefs", "2026-12-30T00:00Z", 100, in90=1, bin=2),
        scored_hour("official", "2026-12-30T00:00Z", 160),
        scored_hour("hefs", "2026-12-30T06:00Z", 900, in90=0, bin=5),  # the official forecast has no such hour
        scored_hour("official", "2026-12-30T12:00Z", 900),  # and HEFS has none for this one
        scored_hour("old_model", "2026-12-01T00:00Z", 50, in90=1, bin=2),
        scored_hour("hefs", "2026-12-01T00:00Z", 50, in90=1, bin=2),
    ]
    now = datetime(2027, 1, 2, tzinfo=UTC)
    (found,) = site.gauge_scores(rows, now)  # the model's newest hour is a month old: it has left the Lab
    assert found["label"] == "Flood gauges, hour by hour: HEFS against NWS official"
    (table,) = found["tables"]
    assert table["columns"][4:9] == ["QS official", "Official / HEFS", "Skill HEFS", "Skill official", "Cover HEFS"]
    (row,) = table["rows"]
    assert row["cells"] == [
        "24",
        "1",
        "1",
        "100",
        "160",
        "1.60 (1.60 to 1.60)",
        "75% (75% to 75%)",
        "60% (60% to 60%)",
        "100%",
    ]
    assert row["thin"]  # one day of twenty
    assert found["x"] == [5, 25, 50, 75, 95] and found["chart"]["series"][-1]["values"] == [5, 25, 50, 75, 95]
    assert found["chart"]["series"][0]["values"] == [0, 0, 66.7, 66.7, 66.7]  # all three HEFS hours, not the shared one
    days = [f"2026-12-{d:02d}T00:00Z" for d in range(10, 30)]
    many = [scored_hour(p, t, qs, in90=1, bin=2) for t in days for p, qs in (("hefs", 100), ("a_model", 80))]
    model = site.gauge_versus(many, "a_model")
    assert model is not None and not model["tables"][0]["rows"][0]["thin"]
    assert model["tables"][0]["columns"][-1] == "Cover model" and model["tables"][0]["rows"][0]["cells"][5:] == [
        "0.80 (0.80 to 0.80)",
        "75% (75% to 75%)",
        "80% (80% to 80%)",
        "100%",
        "100%",
    ]
    assert site.gauge_versus(many, "official") is None and site.gauge_scores([], now) == []


def test_a_gauge_with_few_rows_keeps_the_badge(tmp_path):
    hours = [f"2026-12-{d:02d}T00:00Z" for d in range(10, 30)]
    hourly_ledger(
        tmp_path,
        [scored_hour("hefs", t, 100, in90=1, bin=2) for t in hours]
        + [scored_hour("hefs", t, 100, lid="HOPC1", in90=1, bin=2) for t in hours[:19]],
    )
    index = site.build(tmp_path, datetime(2027, 1, 2, tzinfo=UTC))
    points = {p["lid"]: p for p in index["points"]}
    assert points["GUEC1"]["scored"] and points["GUEC1"]["note"] is None  # twenty scored hours
    assert not points["HOPC1"]["scored"] and points["HOPC1"]["note"] == "under 20 scored hours so far"
    assert not points["NVRC1"]["scored"]


def chance_days(n: int, reaching: int, flooded: int, official: str = "0") -> list[dict]:
    """`n` gauge-days of the chance ledger on which `reaching` of 10 members reached the stage; the river did on
    the first `flooded` of them."""
    return [
        {
            "lid": "GUEC1",
            "members": "10",
            "reaching": str(reaching),
            "official": official,
            "flooded": str(int(k < flooded)),
        }
        for k in range(n)
    ]


def test_reliability_bins_count_days_and_floods():
    rows = (
        chance_days(12, 0, 0) + chance_days(10, 3, 2) + chance_days(3, 10, 3, official="1") + chance_days(1, 5, 1, "")
    )
    found = site.chance_tested(rows)
    assert found is not None and found["label"] == "Chance of flood, tested" and found["chart"] is None
    chance, official = found["tables"]
    assert [(r["cells"], r["thin"]) for r in chance["rows"]] == [
        (["0%", "12", "0", "0%"], False),
        (["1 to 10%", "0", "0", "–"], True),
        (["11 to 50%", "11", "3", "27%"], False),  # 30% on ten days and 50% on one: the edge belongs to the range
        (["51 to 90%", "0", "0", "–"], True),
        (["over 90%", "3", "3", "100%"], True),  # under ten gauge-days
    ]
    assert [(r["cells"], r["thin"]) for r in official["rows"]] == [
        (["Forecast reached the stage", "3", "3"], True),
        (["Forecast stayed below it", "22", "2"], False),  # the day with no official forecast is in neither
    ]
    assert "26 gauge-days, 6 of them flooded (23.1%)" in found["note"] and site.chance_tested([]) is None


def test_brier_of_a_base_rate_forecast():
    base = site.chance_tested(chance_days(10, 2, 2))  # 20% every day, and 2 days of 10 flooded
    assert base is not None and "Brier score 0.1600, against 0.1600 for giving 20.0% every day" in base["note"]
    perfect = site.chance_tested(chance_days(2, 10, 2) + chance_days(8, 0, 0))
    assert perfect is not None and "Brier score 0.0000, against 0.1600" in perfect["note"]


def test_the_tile_quotes_the_measured_share(tmp_path):
    rows = chance_days(10, 3, 2) + chance_days(3, 10, 3)
    assert site.chance_record(rows, 0.3) == "Of 10 gauge-days the page gave 11 to 50%, the river reached it on 2."
    assert site.chance_record(rows, 0.95) == "The page gave over 90% on 3 gauge-days so far, too few to test."
    assert site.chance_record(rows, 0.0) == "The page gave 0% on 0 gauge-days so far, too few to test."
    hourly_hefs(tmp_path, "GUEC1", "20261118T034000Z", ["2026-11-18 05:00:00,1.5,0.1,0.1,0.1"])  # 1 of 4 reach minor
    flood = site.flood_chance(tmp_path, "GUEC1", ALERTS, datetime(2026, 11, 18, 4, tzinfo=UTC), rows)
    assert flood["tiles"][0]["note"].endswith(
        "A raw count of ensemble members. Of 10 gauge-days the page gave 11 to 50%, the river reached it on 2."
    )


def test_the_tile_and_the_ledger_count_the_same_members(tmp_path):
    hours = [f"2026-11-{18 + h // 24} {h % 24:02d}:00:00," for h in range(13, 200)]
    top = {20: "1.5,0.1,0.1", 60: "0.1,1.2,0.1", 150: "0.1,0.1,9.9"}  # the third member peaks after the five days
    hourly_hefs(
        tmp_path, "GUEC1", "20261118T034000Z", [t + top.get(h, "0.1,0.1,0.1") for h, t in zip(range(13, 200), hours)]
    )
    now = datetime(2026, 11, 18, 12, tzinfo=UTC)
    tile = site.flood_chance(tmp_path, "GUEC1", ALERTS, now)
    (issue,) = score_gauges.hefs_issues(tmp_path, "GUEC1")
    peaks = score_gauges.member_peaks(issue[1], now, now + timedelta(days=score_gauges.FLOOD_DAYS))
    minor = score_gauges.main_category(ALERTS)
    assert minor is not None and minor["label"] == "Minor" and peaks == [1500, 1200, 100]
    assert tile["chance"] == sum(peak >= minor["cfs"] for peak in peaks) / len(peaks) == 2 / 3
    assert score_gauges.main_category(ALERTS[:1]) == ALERTS[0] and score_gauges.main_category([]) is None


def test_a_model_that_stopped_issuing_is_not_drawn(tmp_path):
    d = tmp_path / "forecasts" / "old_model" / "FOLC1"
    d.mkdir(parents=True)
    (d / "2026-11-15.csv").write_text("date,lead,q05,q50,q95\n2026-11-16,1,1,2,3\n")
    assert list(site.models_latest(tmp_path, "FOLC1", datetime(2026, 11, 16, tzinfo=UTC))) == ["old_model"]
    assert site.models_latest(tmp_path, "FOLC1", datetime(2026, 11, 18, tzinfo=UTC)) == {}


def test_an_hourly_model_not_issued_for_six_hours_is_not_drawn(tmp_path):
    d = tmp_path / "forecasts" / "old_hourly" / "GUEC1"
    d.mkdir(parents=True)
    rows = "".join(f"2026-11-18T{4 + k:02d}:00Z,{k},1,2,3,4,5\n" for k in range(1, 9))  # hours 05Z to 12Z
    (d / "2026-11-18T04Z.csv").write_text("time,lead,q05,q25,q50,q75,q95\n" + rows)
    soon, later = datetime(2026, 11, 18, 9, tzinfo=UTC), datetime(2026, 11, 18, 11, tzinfo=UTC)
    assert list(site.models_latest(tmp_path, "GUEC1", soon)) == ["old_hourly"]
    assert site.models_latest(tmp_path, "GUEC1", later) == {}
    assert site.past_forecasts(tmp_path, "GUEC1", later) is None  # nor in the past-forecast view


def test_weather_panel_is_built_from_the_issue_hour(tmp_path):
    hours = [f"2026-11-{16 + h // 24:02d}T{h % 24:02d}:00" for h in range(96)]
    ivt = [100] * 12 + [600] * 30 + [100] * 54  # 30 h at tier 2: CAT 2, starting at hour 12
    w = {
        "times": hours,
        "ivt": ivt,
        "precip_mm": {"GFS": [2.54] * 96, "ICON": [5.08] * 90 + [None] * 6},
        "freezing_m": {"GFS": [2000.0] * 48 + [3000.0] * 48},
    }
    d = tmp_path / "weather" / "FOLC1"
    d.mkdir(parents=True)
    (d / "20261116T063700Z.gz").write_bytes(gzip.compress(json.dumps(w).encode()))
    panel = site.weather_latest(tmp_path, "FOLC1")
    assert panel["times"][0] == "2026-11-16T00:00" and len(panel["times"]) == 96  # the charts keep every archived hour
    ar, precip, freezing = panel["tiles"]
    assert ar["value"] == "CAT 2: Moderate" and ar["flag"] == "warn"
    assert "peak 600 kg/m/s · arrives Nov 16 12Z · 30 h above 250" in ar["note"]
    assert precip == {
        "label": "Precip through Nov 19, GFS",
        "value": "9.00 in",
        "note": "",
        "flag": None,
    }  # ICON stops short
    assert freezing["value"] == "6,560 to 9,840 ft"
    charts = {c["id"]: c for c in panel["charts"]}
    assert (
        list(charts) == ["precip", "ivt", "freezing"]
        and charts["ivt"]["line"]["value"] == 250
        and "fetched 2026-11-16 06:37Z" in panel["note"]
    )
    assert charts["precip"]["series"][0]["values"][-1] == 9.0 and charts["precip"]["series"][1]["values"][-1] is None
    assert charts["precip"]["series"][0]["values"][:7] == [None] * 6 + [
        0.1
    ]  # the running total starts at the issue hour
    assert charts["precip"]["bars"]["label"] == "GFS, hourly"
    (d / "20261125T003700Z.gz").write_bytes(gzip.compress(json.dumps(w).encode()))
    assert site.weather_latest(tmp_path, "FOLC1") is None  # a file fetched after its last forecast hour shows nothing


def weather_file(folder: Path, lid: str, **more):
    """One archived weather file of 48 hours fetched at the first: an inch of rain an hour at the point."""
    hours = [f"2026-11-{16 + h // 24:02d}T{h % 24:02d}:00" for h in range(48)]
    (folder / "weather" / lid).mkdir(parents=True)
    body = {"times": hours, "ivt": [100] * 48, "precip_mm": {"GFS": [25.4] * 48, "NBM": [25.4] * 48}, **more}
    (folder / "weather" / lid / "20261116T003700Z.gz").write_bytes(gzip.compress(json.dumps(body).encode()))


def test_a_gauge_rain_tile_is_the_basin_mean(tmp_path):
    inches = lambda total: [total * 25.4 / 48] * 48  # hourly mm that add up to the total
    samples = [{"lat": 38.5, "lon": -123.0, "elevation_m": 50.0, "precip_mm": {"GFS": inches(t)}} for t in (1, 2, 3)]
    weather_file(tmp_path, "GUEC1", basin_precip_mm={"GFS": inches(2)}, basin_samples=samples)
    panel = site.weather_latest(tmp_path, "GUEC1")
    rain = panel["tiles"][1]
    assert rain["label"] == "Basin rain through Nov 17, GFS" and rain["value"] == "2.00 in"
    assert rain["note"] == ""  # NBM has no basin mean, and the point's total is not mixed in
    chart = panel["charts"][0]
    assert chart["label"] == "Basin rain" and chart["series"][0]["values"][-1] == 2.0
    basin = site.BASINS["GUEC1"]
    assert f"the mean of {len(basin['samples'])} points spread over the {basin['area_sq_mi']:,} square" in panel["note"]


EVERY = {  # the other variables of a weather file, 48 hours each; the freezing level is 1,000 m
    "freezing_m": {"GFS": [1000.0] * 48},
    "temperature_c": {"GFS": [10.0] * 48},
    "snow_depth_m": {"GFS": [0.0] * 48},
    "snowfall_cm": {"GFS": [0.0] * 48},
    "soil_m3m3": {"0 to 7 cm": [0.3] * 48},
    "gust_kmh": {"GFS": [20.0] * 48},
}
samples_at = lambda *metres: [{"lat": 38.5, "lon": -123.0, "elevation_m": m, "precip_mm": {}} for m in metres]
panels = lambda w: ([c["id"] for c in w["charts"]], [c["id"] for c in w["charts"] if c["open"]])


def test_a_gauge_has_three_weather_panels(tmp_path):
    weather_file(tmp_path, "GUEC1", **EVERY, basin_samples=samples_at(50.0, 900.0))  # a basin under the 1,000 m
    got = site.weather_latest(tmp_path, "GUEC1", gauge=True)
    assert panels(got) == (["precip", "ivt", "soil"], ["precip", "ivt", "soil"])  # no temperature, snow or gusts
    assert [t["label"].split(",")[0] for t in got["tiles"]] == ["AR scale", "Precip through Nov 17"]
    site.build(tmp_path, datetime(2026, 11, 16, 1, tzinfo=UTC))
    built = json.loads((tmp_path / "site" / "points" / "GUEC1.json").read_text())["weather"]
    assert panels(built) == panels(got)


def test_freezing_level_shows_only_where_the_basin_reaches_it(tmp_path):
    has = lambda w: ("freezing" in panels(w)[0], any(t["label"].startswith("Freezing level") for t in w["tiles"]))
    weather_file(tmp_path, "GUEC1", **EVERY, basin_samples=samples_at(50.0, 1200.0))  # a ridge above the 1,000 m
    reached = site.weather_latest(tmp_path, "GUEC1", gauge=True)
    assert has(reached) == (True, True) and "freezing" not in panels(reached)[1]  # offered, not in view
    assert reached["tiles"][-1]["value"] == "3,280 to 3,280 ft"
    weather_file(tmp_path, "HOPC1", **EVERY, basin_samples=samples_at(50.0, 999.0))  # every point below it
    assert has(site.weather_latest(tmp_path, "HOPC1", gauge=True)) == (False, False)
    weather_file(tmp_path, "HEAC1", **EVERY)  # no sample points: nothing says the basin reaches it
    assert has(site.weather_latest(tmp_path, "HEAC1", gauge=True)) == (False, False)


def test_a_reservoir_keeps_every_panel(tmp_path):
    weather_file(tmp_path, "FOLC1", **EVERY)
    site.build(tmp_path, datetime(2026, 11, 16, 1, tzinfo=UTC))
    got = json.loads((tmp_path / "site" / "points" / "FOLC1.json").read_text())["weather"]
    assert panels(got) == (
        ["precip", "ivt", "freezing", "temperature", "snow", "soil", "gusts"],
        ["precip", "ivt", "temperature"],
    )
    assert [t["label"].split(",")[0] for t in got["tiles"]] == ["AR scale", "Precip through Nov 17", "Freezing level"]


def test_a_point_file_carries_its_basin(tmp_path, monkeypatch):
    monkeypatch.delitem(site.OUTLINES, "HOPC1")  # a point that outlines.json does not hold
    for lid in ("GUEC1", "FOLC1", "HOPC1"):
        weather_file(tmp_path, lid)
    index = site.build(tmp_path, datetime(2026, 11, 16, 1, tzinfo=UTC))
    file = lambda lid: json.loads((tmp_path / "site" / "points" / f"{lid}.json").read_text())
    for lid in ("GUEC1", "FOLC1"):  # a gauge and a reservoir
        assert file(lid)["basin"] == {"rings": site.OUTLINES[lid], "colour": "--ink"}
        assert all(len(point) == 2 and 32 < point[0] < 42.5 for ring in file(lid)["basin"]["rings"] for point in ring)
    assert file("HOPC1")["basin"] is None
    assert "The outline is the basin above the selected point" in index["legend"]["note"]
    assert "a reservoir's is taken at the USGS gauge below its dam" in index["legend"]["note"]


def test_a_reservoir_shows_basin_rain_and_names_its_gauge(tmp_path):
    weather_file(tmp_path, "FOLC1", basin_precip_mm={"GFS": [25.4 / 48] * 48})
    panel = site.weather_latest(tmp_path, "FOLC1")
    assert panel["tiles"][1]["label"] == "Basin rain through Nov 17, GFS" and panel["tiles"][1]["value"] == "1.00 in"
    assert panel["charts"][0]["label"] == "Basin rain"
    basin = site.BASINS["FOLC1"]
    assert f"over the {basin['area_sq_mi']:,} square mile basin above American River below Folsom Dam" in panel["note"]
    assert "(USGS 11446220), the gauge below the dam" in panel["note"]
    assert f"USGS publishes {basin['published_sq_mi']:,} square miles there" in panel["note"]
    assert panel["note"].endswith("The other panels are at the dam.")


def test_a_point_without_samples_keeps_point_rain(tmp_path, monkeypatch):
    monkeypatch.delitem(site.BASINS, "FOLC1")  # a point that basins.json does not hold
    weather_file(tmp_path, "GUEC1")  # a gauge's file from before the sample points were asked for
    weather_file(tmp_path, "FOLC1", basin_precip_mm={"GFS": [25.4] * 48})
    weather_file(tmp_path, "HEAC1", basin_precip_mm={"GFS": [25.4] * 47 + [None]})  # the basin mean stops short
    for lid in ("GUEC1", "FOLC1", "HEAC1"):
        panel = site.weather_latest(tmp_path, lid)
        assert panel["tiles"][1]["label"] == "Precip through Nov 17, GFS" and panel["tiles"][1]["value"] == "48.00 in"
        assert panel["charts"][0]["label"] == "Precip" and "Basin rain" not in panel["note"]


def test_weather_stitches_the_newest_value_per_hour(tmp_path):
    day = lambda d: [f"2026-11-{d + h // 24:02d}T{h % 24:02d}:00" for h in range(48)]
    old = {
        "times": day(16),
        "ivt": [100] * 48,
        "precip_mm": {"GFS": [25.4] * 48},
    }  # a file from before the new variables
    new = {
        "times": day(17),
        "ivt": [200] * 48,
        "precip_mm": {"GFS": [50.8] * 48},
        "temperature_c": {"GFS": [0.0] * 48},
        "snow_depth_m": {"GFS": [0.0254] * 48},
        "snowfall_cm": {"GFS": [2.54] * 48},
        "soil_m3m3": {"GFS 0-10 cm": [0.25] * 48},
        "gust_kmh": {"GFS": [16.0934] * 48},
    }
    d = tmp_path / "weather" / "FOLC1"
    d.mkdir(parents=True)
    (d / "20261116T003700Z.gz").write_bytes(gzip.compress(json.dumps(old).encode()))
    (d / "20261117T003700Z.gz").write_bytes(gzip.compress(json.dumps(new).encode()))
    panel = site.weather_latest(tmp_path, "FOLC1")
    charts = {c["id"]: c for c in panel["charts"]}
    assert len(panel["times"]) == 72 and list(charts) == ["precip", "ivt", "temperature", "snow", "soil", "gusts"]
    ivt = charts["ivt"]["series"][0]["values"]
    assert ivt[0] == 100 and ivt[24] == 200  # Nov 16 from the older file, Nov 17 on from the newer
    assert (
        charts["precip"]["bars"]["values"][23:25] == [1.0, 2.0] and charts["precip"]["series"][0]["values"][24] == 2.0
    )
    assert (
        charts["temperature"]["series"][0]["values"][23:25] == [None, 32.0]
        and charts["temperature"]["line"]["value"] == 32
    )
    assert charts["snow"]["series"][0] == {
        "label": "GFS, depth",
        "colour": "--cool",
        "values": [None] * 24 + [1.0] * 48,
    }
    assert charts["snow"]["bars"]["values"][24] == 1.0 and charts["soil"]["series"][0]["values"][24] == 25.0
    assert charts["gusts"]["series"][0]["values"][24] == 10 and charts["soil"]["series"][0]["label"] == "GFS 0-10 cm"


def test_gauge_page_carries_the_newest_hourly_model_forecast(tmp_path):
    d = tmp_path / "forecasts" / "quantile_flow_hourly_v1_s0" / "GUEC1"
    d.mkdir(parents=True)
    rows = "2026-11-18T07:00Z,1,900,950,1000,1050,1100\n2026-11-18T08:00Z,2,950,1000,1050,1150,1200\n"
    (d / "2026-11-18T06Z.csv").write_text("time,lead,q05,q25,q50,q75,q95\n" + rows)
    (d / "2026-11-18T00Z.csv").write_text(
        "time,lead,q05,q25,q50,q75,q95\n" + rows.replace("T07", "T01").replace("T08", "T02")
    )
    (d / "2026-11-18T12Z.csv").write_text("time,lead,q50\n2026-11-18T19:00Z,1,1\n")  # breaks the contract: passed over
    site.build(tmp_path, datetime(2026, 11, 18, 7, tzinfo=UTC))
    model = json.loads((tmp_path / "site" / "points" / "GUEC1.json").read_text())["models"][
        "quantile_flow_hourly_v1_s0"
    ]
    # built at 07Z: the 07Z value is an hour already here, so the fan starts at 08Z
    assert model["issued"] == "2026-11-18T06Z" and model["dates"] == ["2026-11-18T08:00Z"]
    assert model["q50"] == [1050] and model["tile"] == {  # the tile's words are the first hour ahead
        "label": f"{site.model_label('quantile_flow_hourly_v1_s0')}, next hour",
        "value": "1,050 cfs",
        "note": "5-95%: 950 to 1,200 · issued 2026-11-18T06Z",
        "flag": None,
    }


ALERTS = [
    {"label": "Action", "ft": 29, "cfs": 500},
    {"label": "Minor", "ft": 32, "cfs": 1000},
    {"label": "Moderate", "ft": 37, "cfs": 2000},
    {"label": "Major", "ft": 41, "cfs": None},  # the rating curve does not reach it
]


def hourly_hefs(folder: Path, lid: str, stem: str, rows: list[str]):
    (folder / "hefs_hourly" / lid).mkdir(parents=True, exist_ok=True)
    (folder / "hefs_hourly" / lid / f"{stem}.gz").write_bytes(
        gzip.compress(("GMT\n,QINE\n" + "\n".join(rows)).encode())
    )


def test_flood_chance_counts_members_by_their_peak(tmp_path):
    # 10 members in kcfs: 3 peak above minor (1,000 cfs), 1 of them above moderate (2,000), at different hours
    hourly_hefs(
        tmp_path,
        "GUEC1",
        "20261118T034000Z",
        [
            "2026-11-18 04:00:00,0.1,0.1,0.1,0.1,0.1,0.1,0.1,1.2,0.1,0.1",
            "2026-11-18 05:00:00,0.1,0.1,0.1,0.1,0.1,0.1,0.1,0.1,1.0,2.5",
            "2026-11-18 06:00:00,-999,-999,-999,-999,-999,-999,-999,-999,-999,-999",
        ],
    )
    now = datetime(2026, 11, 18, 3, 40, tzinfo=UTC)
    flood = site.flood_chance(tmp_path, "GUEC1", ALERTS, now)
    [tile] = flood["tiles"]
    assert tile["label"] == "Chance of minor flood" and tile["value"] == "30%" and tile["flag"] is None
    assert "action 3 of 10" in tile["note"] and "minor 3 of 10" in tile["note"] and "moderate 1 of 10" in tile["note"]
    assert "major" not in tile["note"] and "by Nov 18 05Z" in tile["note"]  # the last hour with a value
    assert flood["chance"] == 0.3
    half = [{**a, "cfs": 90} if a["label"] == "Minor" else a for a in ALERTS]
    assert site.flood_chance(tmp_path, "GUEC1", half, now)["tiles"][0]["flag"] == "warn"
    assert site.flood_chance(tmp_path, "GUEC1", [{"label": "Moderate", "ft": 37, "cfs": 90}], now)["tiles"][0] == {
        "label": "Chance of moderate flood",
        "value": "100%",
        "note": "HEFS hourly archived Nov 18 03Z, members that reach each category by Nov 18 05Z (Nov 17, 9 pm PST): "
        "moderate 10 of 10. A raw count of ensemble members. The page gave over 90% on 0 gauge-days so far, too few to test.",
        "flag": "danger",
    }
    assert site.flood_chance(tmp_path, "GUEC1", [ALERTS[-1]], now) is None  # no category has a flow
    assert site.flood_chance(tmp_path, "FTSC1", ALERTS, now) is None  # nothing archived


def test_flood_chance_ignores_hours_already_past(tmp_path):
    hourly_hefs(
        tmp_path,
        "GUEC1",
        "20261118T034000Z",
        ["2026-11-18 03:00:00,1.5,0.1", "2026-11-18 04:00:00,0.1,1.5", "2026-11-18 05:00:00,0.1,0.1"],
    )
    at = lambda hour, minute: datetime(2026, 11, 18, hour, minute, tzinfo=UTC)
    [tile] = site.flood_chance(tmp_path, "GUEC1", ALERTS, at(3, 40))["tiles"]  # 03Z was past when the file came
    assert tile["value"] == "50%" and "minor 1 of 2" in tile["note"]
    [tile] = site.flood_chance(tmp_path, "GUEC1", ALERTS, at(4, 40))["tiles"]  # the same file an hour later
    assert tile["value"] == "0%" and "minor 0 of 2" in tile["note"]
    assert site.flood_chance(tmp_path, "GUEC1", ALERTS, at(5, 40)) is None  # no hour ahead


def test_flood_chance_stops_five_days_ahead(tmp_path):
    hourly_hefs(
        tmp_path,
        "GUEC1",
        "20261118T034000Z",
        ["2026-11-18 04:00:00,0.1,0.1", "2026-11-23 03:00:00,0.1,1.5", "2026-11-23 04:00:00,1.5,0.1"],
    )
    now = datetime(2026, 11, 18, 3, 40, tzinfo=UTC)
    [tile] = site.flood_chance(tmp_path, "GUEC1", ALERTS, now)["tiles"]  # the file runs on: 04Z on the 23rd is too far
    assert tile["value"] == "50%" and "by Nov 23 03Z" in tile["note"]


def official_peak(folder: Path, lid: str, peak_ft: float, now_ft: float | None = None, falls: bool = True):
    """A gauge with ALERTS as its flood stages and one official forecast, issued 03Z, that peaks at 06Z and,
    with `falls`, has a lower hour after it; `now_ft` is its newest observed stage, after an hour with no reading."""
    (folder / "live").mkdir(exist_ok=True)
    times = ["2026-11-18T01:00:00Z", "2026-11-18T02:45:00Z", "2026-11-18T03:00:00Z"]
    seen = {} if now_ft is None else {"times": times, "stage_ft": [1.0, now_ft, None], "cfs": [10, 450, None]}
    (folder / "live" / f"{lid}.json").write_text(json.dumps({"alerts": ALERTS, **seen}))
    (folder / "nwps_forecast" / lid).mkdir(parents=True, exist_ok=True)
    hours = [("06", peak_ft), ("09", 1.0)][: 2 if falls else 1]
    row = lambda h, v: {"validTime": f"2026-11-18T{h}:00:00Z", "primary": v, "secondary": v * 100}  # ft, cfs
    body = {"issuedTime": "2026-11-18T03:00:00Z", "data": [row(h, v) for h, v in hours]}
    (folder / "nwps_forecast" / lid / "20261118T034000Z.gz").write_bytes(gzip.compress(json.dumps(body).encode()))


def test_rating_stage_inverts_rating_flow():
    rating = [[2.0, 100], [4.0, 500], [10.0, 5000]]
    for stage in (2.0, 3.0, 4.0, 7.3, 10.0):  # at the curve's points and between them
        flow = rating_flow([(s, f) for s, f in rating], stage)
        assert flow is not None and abs(site.rating_stage(rating, flow) - stage) < 0.01  # rating_flow rounds to 1 cfs
    assert site.rating_stage(rating, 99) is None and site.rating_stage(rating, 5001) is None  # outside the curve
    assert site.rating_stage([], 300) is None
    assert site.rating_stage([[2.0, 100], [3.0, 100], [4.0, 200]], 100) in (
        2.0,
        3.0,
    )  # a flat stretch: one of its stages


def rating_file(folder: Path, lid: str, rating: list):
    """A gauge's archived rating curve, from pairs of stage (ft) and flow (cfs)."""
    body = json.dumps({"data": [{"stage": s, "flow": f} for s, f in rating]}).encode()
    (folder / "nwps_rating" / lid).mkdir(parents=True, exist_ok=True)
    (folder / "nwps_rating" / lid / "20261118T034000Z.gz").write_bytes(gzip.compress(body))


def test_a_gauge_fan_has_feet_within_the_rating_curve(tmp_path):
    now, model = datetime(2026, 11, 18, 7, tzinfo=UTC), "quantile_flow_hourly_v2_s0"
    make_fixture(tmp_path)  # a reservoir with a HEFS fan
    for lid in ("GUEC1", "HOPC1"):
        hourly_hefs(tmp_path, lid, "20261118T034000Z", [f"2026-11-18 {h:02d}:00:00,0.5,1.0,1.5" for h in range(3, 12)])
    d = tmp_path / "forecasts" / model / "GUEC1"
    d.mkdir(parents=True)
    for issue in (4, 6):
        rows = "".join(f"2026-11-18T{issue + k:02d}:00Z,{k},100,200,300,400,500\n" for k in range(1, 6))
        (d / f"2026-11-18T{issue:02d}Z.csv").write_text("time,lead,q05,q25,q50,q75,q95\n" + rows)
    rating_file(tmp_path, "GUEC1", [[11.0, 1000], [1.0, 0]])  # 100 cfs a foot up to 1,000 cfs, in any order
    site.build(tmp_path, now)
    page = lambda lid: json.loads((tmp_path / "site" / "points" / f"{lid}.json").read_text())
    point = page("GUEC1")
    hefs = point["hefs"]
    assert hefs["p50"][0] == 1000 and hefs["ft"]["p50"] == [11.0] * len(hefs["dates"])  # the curve's top itself
    assert hefs["ft"]["p05"][0] == round(1.0 + hefs["p05"][0] / 100, 2)
    assert hefs["p95"][0] > 1000 and hefs["ft"]["p95"] == [None] * len(hefs["dates"])  # above the curve: no stage
    fan = point["models"][model]
    assert fan["ft"] == {k: [1.0 + v / 100 for v in fan[k]] for k in site.QUANTILES} and fan["ft"]["q50"][0] == 4.0
    assert point["past"]["fans"] and all(
        len(f["ft"][k]) == len(f["times"]) == len(f[k]) for f in point["past"]["fans"] for k in site.QUANTILES
    )
    assert "In the stage view a band is" in point["chart_note"]
    bare = page("HOPC1")  # a gauge with no curve: its bands stay in cfs alone
    assert "ft" not in bare["hefs"] and "In the stage view" not in bare["chart_note"]
    assert "ft" not in page("FOLC1")["hefs"]  # a reservoir


def test_the_board_gives_the_ensemble_peak_range(tmp_path):
    for lid in ("GUEC1", "HEAC1", "HOPC1"):
        official_peak(tmp_path, lid, 33.0)
    for lid in ("GUEC1", "HEAC1"):  # five members peaking at 100 to 500 cfs
        hourly_hefs(tmp_path, lid, "20261118T034000Z", ["2026-11-18 05:00:00,0.1,0.2,0.3,0.4,0.5"])
    rating_file(tmp_path, "GUEC1", [[1.0, 0], [5.0, 400]])  # 100 cfs a foot, up to 400 cfs
    table = site.build(tmp_path, datetime(2026, 11, 18, 4, tzinfo=UTC))["board"]["table"]
    at = table["columns"].index("Ensemble peak, ft")
    assert {r["lid"]: r["cells"][at] for r in table["rows"]} == {
        "GUEC1": "2.0 to >5.0",  # 100 cfs is 2 ft; 500 cfs is past the curve's top
        "HEAC1": "no rating curve",
        "HOPC1": "no ensemble",
    }
    assert "The ensemble peak is the 5 to 95% range" in table["note"]


def gauge_page(tmp_path, now, rating=None):
    """GUEC1's page with an official forecast peaking at 33 ft at 06Z, the river at 30.2 ft and 450 cfs at
    02:45Z, and five HEFS members peaking at 100 to 500 cfs; `rating` is its archived rating curve."""
    official_peak(tmp_path, "GUEC1", 33.0, now_ft=30.2)
    if rating:
        rating_file(tmp_path, "GUEC1", rating)
    hourly_hefs(tmp_path, "GUEC1", "20261118T034000Z", [f"2026-11-18 {now.hour + 1:02d}:00:00,0.1,0.2,0.3,0.4,0.5"])
    site.build(tmp_path, now)
    return json.loads((tmp_path / "site" / "points" / "GUEC1.json").read_text())


def test_a_gauge_leads_with_stage(tmp_path):
    page = gauge_page(tmp_path, datetime(2026, 11, 18, 4, tzinfo=UTC), rating=[[1.0, 0], [31.0, 600]])
    now, hefs, _ = page["tiles"]
    assert (now["label"], now["value"]) == ("River now", "30.2 ft")
    assert now["note"] == "450 cfs · above action stage · Nov 18 02:45Z (Nov 17, 6:45 pm PST)"
    assert (hefs["label"], hefs["value"]) == ("HEFS peak, next 5 days", "16.0 ft")  # 300 cfs on a line of 20 cfs a ft
    assert hefs["note"].startswith("300 cfs · 5-95% of 5 members' peaks: 6.0 to 26.0 ft · each at its own hour, by ")
    assert "rating" not in page  # the curve is not sent to the page
    # a curve that stops short of the highest peaks says so; one that stops short of the median leaves cfs
    short = gauge_page(tmp_path, datetime(2026, 11, 18, 4, tzinfo=UTC), rating=[[1.5, 150], [5.0, 350]])
    assert short["tiles"][1]["value"] == "4.1 ft"
    assert "peaks: below 1.5 to above 5.0 ft · each" in short["tiles"][1]["note"]
    none = gauge_page(tmp_path, datetime(2026, 11, 18, 4, tzinfo=UTC), rating=[[1.0, 0], [2.0, 250]])
    assert none["tiles"][1]["value"] == "300 cfs" and "100 to 500 · each" in none["tiles"][1]["note"]


def test_a_gauge_with_no_observed_stage_gives_the_river_in_cfs(tmp_path):
    (tmp_path / "live").mkdir()
    seen = {"times": ["2026-11-18T01:00:00Z", "2026-11-18T02:00:00Z"], "stage_ft": [None, None], "cfs": [12_345, None]}
    (tmp_path / "live" / "GUEC1.json").write_text(json.dumps({"alerts": [], **seen}))
    site.build(tmp_path, datetime(2026, 11, 18, 4, tzinfo=UTC))
    tiles = json.loads((tmp_path / "site" / "points" / "GUEC1.json").read_text())["tiles"]
    assert tiles == [
        {"label": "River now", "value": "12.3K cfs", "note": "Nov 18 01Z (Nov 17, 5 pm PST)", "flag": None}
    ]
    assert json.loads((tmp_path / "site" / "points" / "HOPC1.json").read_text())["tiles"] == []  # nothing archived


def test_the_official_peak_tile_has_its_stage_and_hour(tmp_path):
    page = gauge_page(tmp_path, datetime(2026, 11, 18, 4, tzinfo=UTC))
    peak = page["tiles"][-1]
    assert (peak["label"], peak["value"], peak["flag"]) == ("NWS official peak", "33.0 ft", None)
    assert peak["note"] == (
        "Nov 18 06Z (Nov 17, 10 pm PST) · 3,300 cfs · above minor flood stage · issued Nov 18 03:00Z"
    )
    later = gauge_page(tmp_path, datetime(2026, 11, 18, 7, tzinfo=UTC))["tiles"][-1]  # the 33 ft hour is past
    assert later["value"] == "1.0 ft" and "Nov 18 09Z (1 am PST)" in later["note"]
    assert later["note"].endswith("below action stage · still rising at its last hour · issued Nov 18 03:00Z")


def test_a_reservoir_keeps_its_tiles(tmp_path):
    make_fixture(tmp_path)
    (tmp_path / "live").mkdir()
    live = {"source": "CDEC FOL, hourly", "times": ["2026-11-14T22:00Z", "2026-11-14T23:00Z"], "cfs": [640, None]}
    (tmp_path / "live" / "FOLC1.json").write_text(json.dumps({**live, "stage_ft": None}))
    site.build(tmp_path, datetime(2026, 11, 15, tzinfo=UTC))
    fol = json.loads((tmp_path / "site" / "points" / "FOLC1.json").read_text())
    day, cfs = fol["obs"][-1]
    assert [(t["label"], t["value"], t["note"].split(" · ")[0]) for t in fol["tiles"]] == [
        (f"Observed Nov {int(day[8:])}", f"{cfs:,.0f} cfs", "CDEC daily mean inflow"),
        ("Hourly, Nov 14, 10 PM UTC", "640 cfs", "CDEC FOL, hourly"),
        ("HEFS median, day 1", "1,000 cfs", fol["tiles"][-1]["note"].split(" · ")[0]),
    ]


def ops_file(folder: Path, lid: str, outflow: list, storage: list, top: float | None = 500_000):
    """A reservoir's operation file: hourly values ending 2026-11-18 03Z, and its top of conservation."""
    hours = [datetime(2026, 11, 18, 3, tzinfo=UTC) - timedelta(hours=h) for h in reversed(range(len(outflow)))]
    ops = {"times": [f"{t:%Y-%m-%dT%H:%MZ}" for t in hours], "outflow_cfs": outflow, "storage_af": storage}
    (folder / "reservoir_ops").mkdir(exist_ok=True)
    (folder / "reservoir_ops" / f"{lid}.json").write_text(
        json.dumps({**ops, "top_af": top, "top_day": "2026-11-15" if top else None})
    )


def test_storage_above_top_of_conservation_is_flagged(tmp_path):
    storage = lambda af, top: site.ops_tiles({**ops, "storage_af": [af], "top_af": top}, None, "FOLC1")[0]
    ops = {"times": ["2026-11-18T03:00Z"], "outflow_cfs": [None], "top_day": "2026-11-15"}
    above = storage(523_600, 500_000)
    assert (above["label"], above["value"], above["flag"]) == ("Storage", "524 TAF", "warn")
    assert above["note"] == (
        "in the flood pool: 23.6 TAF above top of conservation (500 TAF, Nov 15) · Nov 18 03Z (Nov 17, 7 pm PST)"
    )
    below = storage(438_384, 566_823)
    assert below["flag"] is None and below["note"].startswith(
        "77% of top of conservation (567 TAF, Nov 15) · 128 TAF of space below it · Nov 18 03Z"
    )
    alone = storage(18_486, None)  # a reservoir with no top of conservation: the storage and its hour
    assert (alone["value"], alone["note"], alone["flag"]) == ("18.5 TAF", "Nov 18 03Z (Nov 17, 7 pm PST)", None)


def test_an_outflow_step_is_flagged(tmp_path):
    def outflow(before, now, hours=24):
        """The tile for `hours` hourly values at `before` cfs, then 24 at `now`, the newest twice as high."""
        values = [before] * hours + [now] * 23 + [2 * now]
        at = [datetime(2026, 11, 18, 3, tzinfo=UTC) - timedelta(hours=h) for h in reversed(range(len(values)))]
        ops = {"times": [f"{t:%Y-%m-%dT%H:%MZ}" for t in at], "outflow_cfs": values, "storage_af": [None] * len(at)}
        return site.ops_tiles({**ops, "top_af": None, "top_day": None}, None, "FOLC1")[0]

    step = outflow(1000, 1536)  # a day's mean of 1,600 cfs with its last hour at 3,072
    assert (step["label"], step["value"], step["flag"]) == ("Outflow, 24 h mean", "1,600 cfs", "warn")
    assert step["note"] == (
        "+600 cfs on the 24 h before · newest hour 3,072 cfs, Nov 18 03Z (Nov 17, 7 pm PST)"
        " · flagged at 1.5 times and 500 cfs more than the 24 h before"
    )
    assert outflow(1000, 1344)["flag"] is None  # 1,400: 1.4 times, and under 500 cfs more
    assert outflow(4000, 4416)["flag"] is None  # 4,600: 600 cfs more, but under 1.5 times
    assert outflow(100, 192)["flag"] is None  # 200: twice, but 100 cfs more
    assert outflow(1600, 960)["note"].startswith("-600 cfs on the 24 h before")
    short = outflow(1000, 1536, hours=17)  # under 18 hours the day before: no change, no flag
    assert short["flag"] is None and short["note"].startswith("newest hour 3,072 cfs")
    assert outflow(None, 1536)["flag"] is None  # no value the day before


def test_five_day_inflow_is_in_acre_feet(tmp_path):
    rows = ["GMT,FOLC1,FOLC1", ",SQME,SQME", "2026-11-14 12:00:00,0.5,0.5", "2026-11-15 12:00:00,0.7,0.7"]
    rows += [f"2026-11-{day} 12:00:00,1.0,2.0" for day in range(16, 22)]  # six days: only the first five count
    for lid in ("FOLC1", "ISAC1"):
        (tmp_path / "hefs_daily" / lid).mkdir(parents=True)
        (tmp_path / "hefs_daily" / lid / "20261114T123000Z.gz").write_bytes(gzip.compress("\n".join(rows).encode()))
    volumes = site.inflow_volumes(tmp_path, "FOLC1")
    assert [round(v) for v in volumes] == [9917, 19835]  # 1,000 and 2,000 cfs for five days
    ops_file(tmp_path, "FOLC1", [1000.0, 1200.0], [400_000, 401_000])
    site.build(tmp_path, datetime(2026, 11, 18, 4, tzinfo=UTC))
    page = lambda lid: json.loads((tmp_path / "site" / "points" / f"{lid}.json").read_text())
    fol = page("FOLC1")
    assert [t["label"] for t in fol["tiles"]] == [
        "HEFS median, day 1",
        "Storage",
        "Outflow, 24 h mean",
        "HEFS inflow, next 5 days",
    ]
    inflow = fol["tiles"][-1]
    assert inflow["value"] == "9.9 TAF" and inflow["note"] == (
        "5-95% of 2 members: 9.9 to 19.8 TAF · HEFS forecasts a flow nearer full natural flow here, not this inflow"
    )
    assert page("ISAC1")["tiles"][-1]["note"] == "5-95% of 2 members: 9.9 to 19.8 TAF"  # HEFS matches its inflow
    assert (
        fol["lines"]
        == [
            {
                "label": "Outflow, hourly",
                "colour": "--official",
                "times": fol["lines"][0]["times"],
                "values": [1000.0, 1200.0],
            }
        ]
        and fol["lines"][0]["times"][-1] == "2026-11-18T03:00Z"
    )
    short = rows[:6]  # two days after the issue day: no five-day volume
    (tmp_path / "hefs_daily" / "FOLC1" / "20261114T123000Z.gz").write_bytes(gzip.compress("\n".join(short).encode()))
    assert site.inflow_volumes(tmp_path, "FOLC1") is None and site.inflow_volumes(tmp_path, "SHDC1") is None


def pool_tiles(lid, storage=100_000, top: float | None = 110_000, outflow: float | None = 500.0):
    """The operator tiles of a reservoir with 10 TAF of space by default, a steady outflow, and three HEFS
    members bringing 9.9, 15.9 and 19.8 TAF in five days (1,000, 1,600 and 2,000 cfs)."""
    ops = {"times": ["2026-11-18T03:00Z"], "outflow_cfs": [outflow], "storage_af": [storage]}
    volumes = [cfs * site.AF_PER_CFS_DAY * 5 for cfs in (1000, 1600, 2000)]
    return site.ops_tiles({**ops, "top_af": top, "top_day": "2026-11-15"}, volumes, lid)


def test_the_flood_pool_chance_counts_members():
    chance = pool_tiles("ISAC1")[-1]  # 500 cfs for five days releases 5.0 TAF: a member needs more than 15.0
    assert (chance["label"], chance["value"], chance["flag"]) == (
        "Chance of reaching the flood pool, 5 days",
        "67%",
        "warn",
    )
    assert chance["note"] == (
        "2 of 3 HEFS members bring more than the 10.0 TAF of space and the 5.0 TAF released at 500 cfs"
        " · a raw count of members at a constant outflow, not scored"
    )
    roomy = pool_tiles("ISAC1", storage=96_000)[-1]  # 14 TAF of space: only the 19.8 TAF member fills it
    assert (roomy["value"], roomy["flag"]) == ("33%", None) and roomy["note"].startswith("1 of 3 HEFS members")
    assert pool_tiles("ISAC1", outflow=2000.0)[-1]["value"] == "0%"  # the release outruns every member


def test_no_chance_where_hefs_is_another_flow():
    has = lambda tiles: any(t["label"].startswith("Chance of reaching the flood pool") for t in tiles)
    assert has(pool_tiles("ISAC1"))
    assert not has(pool_tiles("FOLC1"))  # HEFS forecasts a flow nearer full natural flow there
    assert not has(pool_tiles("NBBC1"))  # neither set: not measured
    assert not has(pool_tiles("ISAC1", storage=120_000))  # above top of conservation: the storage tile says so
    assert not has(pool_tiles("ISAC1", outflow=None)) and not has(pool_tiles("ISAC1", top=None))


def test_a_reservoir_without_the_sensors_has_no_flag(tmp_path):
    make_fixture(tmp_path)
    ops_file(tmp_path, "SHDC1", [None, None], [None, None], top=3_000_000)  # a top of conservation and nothing else
    site.build(tmp_path, datetime(2026, 11, 15, tzinfo=UTC))
    page = lambda lid: json.loads((tmp_path / "site" / "points" / f"{lid}.json").read_text())
    fol = page("FOLC1")  # no operation file, and a HEFS file too short for a five-day volume
    assert [t["label"].split(" ")[0] for t in fol["tiles"]] == ["Observed", "HEFS"] and fol["lines"] == []
    assert all(t["flag"] is None for t in fol["tiles"])
    assert page("SHDC1")["tiles"] == [] and page("SHDC1")["lines"] == []
    assert site.ops_tiles(None, None, "FOLC1") == []


def test_a_gauge_wears_the_category_its_official_forecast_reaches(tmp_path):
    official_peak(tmp_path, "GUEC1", 33.0)  # above minor (32 ft), below moderate (37 ft)
    official_peak(tmp_path, "HOPC1", 28.0)  # below action (29 ft)
    status = lambda now: {p["lid"]: p["status"] for p in site.build(tmp_path, now)["points"]}
    before = status(datetime(2026, 11, 18, 4, tzinfo=UTC))
    assert before["GUEC1"] == {"label": "Minor", "colour": "#ff9d2e", "shape": "circle", "faint": False}
    assert before["HOPC1"]["label"] == "No flood forecast"
    assert before["HEAC1"]["label"] == "No flood forecast"  # a gauge with no official forecast at all
    assert json.loads((tmp_path / "site" / "points" / "GUEC1.json").read_text())["status"]["label"] == "Minor"
    assert status(datetime(2026, 11, 18, 7, tzinfo=UTC))["GUEC1"]["label"] == "No flood forecast"  # the peak is past


def test_a_reservoir_has_the_neutral_status(tmp_path):
    index = site.build(tmp_path, datetime(2026, 11, 18, 4, tzinfo=UTC))
    reservoirs = {p["lid"]: p for p in index["points"] if p["kind"] == "reservoir"}
    first = index["legend"]["items"][0]
    assert first["label"] == "Reservoir" and first["shape"] == "square"
    assert all(p["status"] == {**first, "faint": not p["scored"]} for p in reservoirs.values())
    assert not reservoirs["LAMC1"]["status"]["faint"] and any(p["status"]["faint"] for p in reservoirs.values())


def test_the_map_legend_lists_each_status_once_in_order(tmp_path):
    official_peak(tmp_path, "GUEC1", 45.0)  # above major
    index = site.build(tmp_path, datetime(2026, 11, 18, 4, tzinfo=UTC))
    items = index["legend"]["items"]
    assert [i["label"] for i in items] == ["Reservoir", "No flood forecast", "Action", "Minor", "Moderate", "Major"]
    assert [i["label"].lower() for i in items[2:]] == site.CATEGORIES  # a category added in live.py needs a colour here
    assert len({i["colour"] for i in items}) == len(items) and all(i["shape"] in ("square", "circle") for i in items)
    assert "official forecast" in index["legend"]["note"]
    worn = [{k: v for k, v in p["status"].items() if k != "faint"} for p in index["points"]]
    assert all(w in items for w in worn) and items[5] in worn


def test_a_gauge_hefs_fan_is_hourly_and_starts_after_the_build(tmp_path):
    now = datetime(2026, 11, 18, 5, tzinfo=UTC)
    at = lambda **ahead: f"{now + timedelta(**ahead):%Y-%m-%d %H:%M:%S}"
    rows = [f"{at(hours=h)},1.0,2.0,3.0,-999,5.0" for h in (-1, 0, 1, 2)]  # kcfs, one member missing
    rows += [
        f"{at(hours=3)},-999,-999,-999,-999,-999",
        f"{at(days=15)},1.0,1.0,1.0,1.0,1.0",
        f"{at(days=15, hours=1)},9,9,9,9,9",
    ]
    hourly_hefs(tmp_path, "GUEC1", "20261118T034000Z", rows)
    fan = site.hefs_hourly_latest(tmp_path, "GUEC1", now)
    # the hour of the build and the one before are past; an hour with no member is absent; day 15 is the last
    assert fan["dates"] == ["2026-11-18T06:00Z", "2026-11-18T07:00Z", "2026-12-03T05:00Z"]
    assert [fan[k][0] for k in ("p05", "p25", "p50", "p75", "p95")] == site.percentiles([1000, 2000, 3000, 5000])
    assert fan["p50"] == [3000, 3000, 1000] and fan["issued"] == "20261118T034000Z"
    assert site.hefs_hourly_latest(tmp_path, "HOPC1", now) is None  # no file
    assert site.hefs_hourly_latest(tmp_path, "GUEC1", now + timedelta(days=30)) is None  # no hour ahead


def test_the_fans_of_a_gauge_share_no_hour(tmp_path):
    now, model = datetime(2026, 11, 18, 7, tzinfo=UTC), "quantile_flow_hourly_v2_s0"
    hourly_hefs(tmp_path, "GUEC1", "20261118T034000Z", [f"2026-11-18 {h:02d}:00:00,0.5,1.0,1.5" for h in range(3, 12)])
    d = tmp_path / "forecasts" / model / "GUEC1"
    d.mkdir(parents=True)
    for issue in (4, 6):
        rows = "".join(f"2026-11-18T{issue + k:02d}:00Z,{k},1,2,3,4,5\n" for k in range(1, 6))
        (d / f"2026-11-18T{issue:02d}Z.csv").write_text("time,lead,q05,q25,q50,q75,q95\n" + rows)
    site.build(tmp_path, now)
    point = json.loads((tmp_path / "site" / "points" / "GUEC1.json").read_text())
    current = {"HEFS": point["hefs"]["dates"], model: point["models"][model]["dates"]}
    assert {f["product"] for f in point["past"]["fans"]} == set(current)
    for f in point["past"]["fans"]:
        assert f["times"][-1] == "2026-11-18T07:00Z" < current[f["product"]][0] == "2026-11-18T08:00Z"


def test_a_reservoir_keeps_its_daily_hefs_fan(tmp_path):
    make_fixture(tmp_path)
    hourly_hefs(tmp_path, "FOLC1", "20261114T174000Z", ["2026-11-15 05:00:00,9.0,9.0"])  # not read at a reservoir
    site.build(tmp_path, datetime(2026, 11, 15, tzinfo=UTC))
    fol = json.loads((tmp_path / "site" / "points" / "FOLC1.json").read_text())
    assert fol["hefs"]["dates"] == ["2026-11-14", "2026-11-15"] and fol["hefs"]["p50"] == [700, 1000]


def test_the_hefs_tile_of_a_reservoir_is_day_one(tmp_path):
    make_fixture(tmp_path)
    site.build(tmp_path, datetime(2026, 11, 15, tzinfo=UTC))
    fol = json.loads((tmp_path / "site" / "points" / "FOLC1.json").read_text())
    tile, h = fol["tiles"][-1], fol["hefs"]
    assert (tile["label"], tile["value"], tile["flag"]) == ("HEFS median, day 1", "1,000 cfs", None)
    assert tile["note"] == f"5-95%: {h['p05'][1]:,} to {h['p95'][1]:,} · issued {h['issued'][:8]}"
    assert site.hefs_tile(None) is None and site.hefs_tile({**h, "dates": h["dates"][:1]}) is None  # no day 1
    assert [site.flow_text(v) for v in (9_999, 19_740, 123_400)] == ["9,999", "19.7K", "123K"]


def test_the_hefs_tile_of_a_gauge_is_the_ensemble_peak(tmp_path):
    now = datetime(2026, 11, 18, 4, tzinfo=UTC)
    hourly_hefs(
        tmp_path,
        "GUEC1",
        "20261118T034000Z",
        [
            "2026-11-18 03:00:00,9.0,9.0,9.0,9.0,9.0",  # an hour already past is no peak
            "2026-11-18 04:00:00,0.1,0.2,0.3,0.4,0.5",
            "2026-11-18 05:00:00,0.1,0.1,3.0,0.1,0.1",  # the third member peaks here, the others the hour before
            "2026-11-24 05:00:00,7.0,7.0,7.0,7.0,7.0",  # past the five days counted
        ],
    )
    tile = site.hefs_tile(None, site.member_peaks(tmp_path, "GUEC1", now))
    assert (tile["label"], tile["value"]) == ("HEFS peak, next 5 days", "400 cfs")  # peaks 100, 200, 3,000, 400, 500
    assert (
        tile["note"]
        == "5-95% of 5 members' peaks: 100 to 3,000 · each at its own hour, by Nov 18 05Z (Nov 17, 9 pm PST)"
    )
    # the chance of flood counts the same peaks: one of the five is above minor flood, 1,000 cfs
    assert site.flood_chance(tmp_path, "GUEC1", ALERTS, now)["sentence"].startswith("1 of 5 HEFS ensemble members")
    site.build(tmp_path, now)
    point = json.loads((tmp_path / "site" / "points" / "GUEC1.json").read_text())
    assert point["tiles"] == [tile] and point["hefs"]["dates"] == ["2026-11-18T05:00Z", "2026-11-24T05:00Z"]
    assert site.member_peaks(tmp_path, "HOPC1", now) is None and site.hefs_tile(None, None) is None


def official_file(folder: Path, lid: str, archived: datetime, issued: datetime, peak_ft: float):
    """One file of the hourly archive of a gauge's official forecast: the issue in force when it was fetched."""
    (folder / "nwps_forecast" / lid).mkdir(parents=True, exist_ok=True)
    body = {
        "issuedTime": f"{issued:%Y-%m-%dT%H:%M:%SZ}",
        "data": [{"validTime": "2026-12-20T00:00:00Z", "primary": peak_ft, "secondary": peak_ft * 100}],
    }
    (folder / "nwps_forecast" / lid / f"{archived:%Y%m%dT%H%M%SZ}.gz").write_bytes(
        gzip.compress(json.dumps(body).encode())
    )


def test_official_history_keeps_one_trace_per_issue(tmp_path):
    first, second = datetime(2026, 12, 1, 3, tzinfo=UTC), datetime(2026, 12, 1, 9, tzinfo=UTC)
    for h in range(4, 9):  # five hourly files of the first issue, then two of the second
        official_file(tmp_path, "GUEC1", datetime(2026, 12, 1, h, 40, tzinfo=UTC), first, 20.0)
    for h in (9, 10):
        official_file(tmp_path, "GUEC1", datetime(2026, 12, 1, h, 40, tzinfo=UTC), second, 25.0)
    history = site.official_history(tmp_path, "GUEC1", NOON)
    assert [(t["issued"], t["stage_ft"], t["flow_cfs"]) for t in history] == [
        ("2026-12-01T03:00:00Z", [20.0], [2000]),
        ("2026-12-01T09:00:00Z", [25.0], [2500]),
    ]
    assert history[1]["label"] == "Official, issued Dec 1 09Z (1 am PST)"
    assert site.official_history(tmp_path, "HOPC1", NOON) == []  # nothing archived


def test_official_history_keeps_the_newest_twelve_oldest_first(tmp_path):
    for k in range(14):  # 14 issues, six hours apart, each archived 40 minutes after it was issued
        issued = datetime(2026, 11, 27, tzinfo=UTC) + timedelta(hours=6 * k)
        official_file(tmp_path, "GUEC1", issued + timedelta(minutes=40), issued, 10.0 + k)
    now = datetime(2026, 11, 30, 12, tzinfo=UTC)
    history = site.official_history(tmp_path, "GUEC1", now)
    assert [t["stage_ft"][0] for t in history] == [12.0 + k for k in range(12)]  # the two oldest are dropped
    light = [sum(int(t["colour"][i : i + 2], 16) for i in (1, 3, 5)) for t in history]
    assert light == sorted(light) and len(set(light)) == 12  # one hue, darker the older
    latest = site.official_latest(tmp_path, "GUEC1")
    assert {k: history[-1][k] for k in latest} == latest
    one = site.official_history(tmp_path, "GUEC1", datetime(2026, 12, 6, 23, tzinfo=UTC))
    assert len(one) == 2 and one[0]["colour"] != one[1]["colour"]


def test_official_history_reads_the_last_seven_days(tmp_path):
    old = NOON - timedelta(days=8)
    official_file(tmp_path, "GUEC1", old, old, 20.0)
    official_file(tmp_path, "GUEC1", NOON - timedelta(days=6), NOON - timedelta(days=6), 25.0)
    assert [t["stage_ft"] for t in site.official_history(tmp_path, "GUEC1", NOON)] == [[25.0]]
    site.build(tmp_path, NOON)
    point = json.loads((tmp_path / "site" / "points" / "GUEC1.json").read_text())
    assert [t["stage_ft"] for t in point["official_history"]] == [[25.0]]


def test_the_chart_note_counts_the_revisions_a_gauge_can_draw(tmp_path):
    for k in range(3):
        issued = NOON - timedelta(hours=6 * k)
        official_file(tmp_path, "GUEC1", issued, issued, 20.0 + k)
    official_file(tmp_path, "HOPC1", NOON, NOON, 20.0)
    site.build(tmp_path, NOON)
    note = lambda lid: json.loads((tmp_path / "site" / "points" / f"{lid}.json").read_text())["chart_note"]
    assert "Revisions draws the 3 newest issues" in note("GUEC1")
    assert "Revisions" not in note("HOPC1")  # one issue: nothing to compare, and the page hides the button
    assert "rating curve" not in note("SHDC1")  # a reservoir has no flood stages
    assert "rating curve" in site.chart_note(False, True, 0) and "Before now" in site.chart_note(True, False, 0)


def test_an_hour_is_given_in_pacific_time_beside_utc():
    assert site.both_times(datetime(2027, 1, 6, 12, tzinfo=UTC)) == "Jan 6 12Z (4 am PST)"
    assert site.both_times(datetime(2027, 7, 6, 12, tzinfo=UTC)) == "Jul 6 12Z (5 am PDT)"
    assert site.both_times(datetime(2027, 1, 2, 4, tzinfo=UTC)) == "Jan 2 04Z (Jan 1, 8 pm PST)"  # the day before there
    assert site.both_times(datetime(2027, 1, 1, 20, 45, tzinfo=UTC)) == "Jan 1 20:45Z (12:45 pm PST)"


def test_a_model_has_a_display_label():
    assert site.model_label("quantile_inflow_v2_s0") == "caudal daily inflow v2"
    assert site.model_label("quantile_flow_hourly_v2_s0") == "caudal hourly flow v2"
    assert site.model_label("someone_elses_model") == "someone_elses_model"


def test_a_point_file_and_the_lab_carry_the_label(tmp_path):
    d = tmp_path / "forecasts" / "quantile_inflow_v2_s0" / "FOLC1"
    d.mkdir(parents=True)
    (d / "2026-11-30.csv").write_text("date,lead,q05,q50,q95\n2026-12-01,1,1,2,3\n")
    assert site.models_latest(tmp_path, "FOLC1", NOON)["quantile_inflow_v2_s0"]["label"] == "caudal daily inflow v2"
    rows = [(p, "EXQC1", "2026-11-30", 1, 10, 20, 1) for p in ("hefs", "quantile_inflow_v2_s0")]
    ledger(tmp_path, rows, {"quantile_inflow_v2_s0": "2026-11-30"})
    scores = site.scorecards(tmp_path, NOON)
    assert scores["labels"] == {"hefs": "HEFS", "quantile_inflow_v2_s0": "caudal daily inflow v2"}
    assert scores["headline"].endswith("caudal daily inflow v2 shares 1 of them.")
    assert scores["versus"][0]["label"].startswith("HEFS against caudal daily inflow v2")


def test_summary_of_a_gauge_below_action(tmp_path):
    official_peak(tmp_path, "HEAC1", 28.0, now_ft=20.5, falls=False)
    hourly_hefs(tmp_path, "HEAC1", "20261118T034000Z", ["2026-11-18 05:00:00,1.5,0.1"])
    site.build(tmp_path, datetime(2026, 11, 18, 4, tzinfo=UTC))
    assert json.loads((tmp_path / "site" / "points" / "HEAC1.json").read_text())["summary"] == (
        "The river was at 20.5 ft (450 cfs) at Nov 18 02:45Z (Nov 17, 6:45 pm PST), below action stage. "
        "The official forecast peaks at 28.0 ft (2,800 cfs) on Nov 18 06Z (Nov 17, 10 pm PST), below action stage, "
        "and is still rising at its last hour. "
        "1 of 2 HEFS ensemble members reaches minor flood by Nov 18 05Z (Nov 17, 9 pm PST)."
    )


def test_summary_of_a_gauge_above_major(tmp_path):
    official_peak(tmp_path, "GUEC1", 45.0)  # no reading and no ensemble file
    site.build(tmp_path, datetime(2026, 11, 18, 4, tzinfo=UTC))
    point = lambda lid: json.loads((tmp_path / "site" / "points" / f"{lid}.json").read_text())
    assert point("GUEC1")["summary"] == (
        "The official forecast peaks at 45.0 ft (4,500 cfs) on Nov 18 06Z (Nov 17, 10 pm PST), above major flood stage."
    )
    assert point("HOPC1")["summary"] is None and "summary" not in point("LAMC1")  # nothing to say; a reservoir


def test_the_chance_tile_says_it_is_a_raw_count(tmp_path):
    hourly_hefs(tmp_path, "GUEC1", "20261118T034000Z", ["2026-11-18 05:00:00,1.5,0.1"])
    flood = site.flood_chance(tmp_path, "GUEC1", ALERTS, datetime(2026, 11, 18, 4, tzinfo=UTC))
    assert flood["tiles"][0]["note"].endswith(
        "moderate 0 of 2. A raw count of ensemble members. The page gave 11 to 50% on 0 gauge-days so far, too few to test."
    )
    assert flood["sentence"] == "1 of 2 HEFS ensemble members reaches minor flood by Nov 18 05Z (Nov 17, 9 pm PST)."


def test_the_board_lists_gauges_nearest_to_flooding_first(tmp_path):
    now = datetime(2026, 11, 18, 4, tzinfo=UTC)
    official_peak(tmp_path, "NVRC1", 28.0)  # no category, no ensemble: left out
    official_peak(tmp_path, "HEAC1", 28.0)  # no category, but one of two members reaches minor
    hourly_hefs(tmp_path, "HEAC1", "20261118T034000Z", ["2026-11-18 05:00:00,1.5,0.1"])
    official_peak(tmp_path, "HOPC1", 30.0)  # action
    official_peak(tmp_path, "GUEC1", 33.0)  # minor
    index = site.build(tmp_path, now)
    table = index["board"]["table"]
    assert [r["lid"] for r in table["rows"]] == ["GUEC1", "HOPC1", "HEAC1"] and index["featured"] == "GUEC1"
    assert f"{len(site.GAUGES) - 3} of {len(site.GAUGES)} gauges are not listed" in table["note"]
    assert all(len(r["cells"]) == len(table["columns"]) for r in table["rows"])
    official_peak(tmp_path, "HOPC1", 33.0)  # both reach minor: the higher chance goes first
    hourly_hefs(tmp_path, "HOPC1", "20261118T034000Z", ["2026-11-18 05:00:00,1.5,0.1"])
    index = site.build(tmp_path, now)
    assert [r["lid"] for r in index["board"]["table"]["rows"]] == ["HOPC1", "GUEC1", "HEAC1"] and index[
        "featured"
    ] == "HOPC1"


def test_the_board_sentence_counts_its_rows(tmp_path):
    now, n = datetime(2026, 11, 18, 4, tzinfo=UTC), len(site.GAUGES)
    quiet = site.build(tmp_path, now)["board"]
    assert quiet["sentence"] == f"None of the {n} gauges is forecast to reach action stage." and quiet["table"] is None
    assert quiet["label"] == "Gauges nearest to flooding"
    official_peak(tmp_path, "HOPC1", 30.0)
    assert (
        site.build(tmp_path, now)["board"]["sentence"]
        == f"1 of {n} gauges is forecast to reach action stage, none higher."
    )
    official_peak(tmp_path, "FTSC1", 30.0)
    official_peak(tmp_path, "GUEC1", 33.0)
    official_peak(tmp_path, "HEAC1", 45.0)
    both = site.build(tmp_path, now)["board"]
    assert (
        both["sentence"] == f"2 of {n} gauges are forecast to reach minor flood or higher, 2 more reach action stage."
    )
    assert [r["cells"][5] for r in both["table"]["rows"]] == ["Major", "Minor", "Action", "Action"]


def test_a_board_row_gives_the_peak_its_stage_and_hour(tmp_path):
    official_peak(tmp_path, "GUEC1", 33.0, now_ft=30.5)
    hourly_hefs(tmp_path, "GUEC1", "20261118T034000Z", ["2026-11-18 05:00:00,1.5,0.1"])
    official_peak(tmp_path, "HOPC1", 30.0, falls=False)  # no reading, no ensemble, still rising at the last hour
    rows = site.build(tmp_path, datetime(2026, 11, 18, 4, tzinfo=UTC))["board"]["table"]["rows"]
    assert rows[0]["cells"] == [
        site.GAUGES["GUEC1"][0],
        "30.5",
        "33.0",
        "Nov 18 06Z (Nov 17, 10 pm PST)",
        "no rating curve",
        "Minor",
        "50% minor",
    ]
    assert rows[1]["cells"] == [
        site.GAUGES["HOPC1"][0],
        "no reading",
        "30.0",
        "Nov 18 06Z (Nov 17, 10 pm PST), rising",
        "no ensemble",
        "Action",
        "no ensemble",
    ]


def test_featured_is_the_gauge_nearest_to_flooding(tmp_path):
    gauge = lambda lid, peak_ft: official_peak(tmp_path, lid, peak_ft)
    now = datetime(2026, 11, 18, 4, tzinfo=UTC)
    gauge("GUEC1", 28.0)
    assert site.build(tmp_path, now)["featured"] is None  # no category reached, no chance
    gauge("HOPC1", 30.0)  # reaches action
    assert site.build(tmp_path, now)["featured"] == "HOPC1"
    gauge("GUEC1", 32.0)  # reaches minor
    assert site.build(tmp_path, now)["featured"] == "GUEC1"
    gauge("HOPC1", 33.0)  # both reach minor: the higher chance of flood wins
    hourly_hefs(tmp_path, "HOPC1", "20261118T034000Z", ["2026-11-18 05:00:00,1.5,0.1"])
    assert site.build(tmp_path, now)["featured"] == "HOPC1"
    assert json.loads((tmp_path / "site" / "points" / "HOPC1.json").read_text())["flood"]["tiles"][0]["value"] == "50%"
    assert site.build(tmp_path, datetime(2026, 11, 18, 7, tzinfo=UTC))["featured"] is None  # every peak is past


NOON = datetime(2026, 12, 1, 12, tzinfo=UTC)


def ledger(folder: Path, rows: list[tuple], issuing: dict[str, str]):
    """Write a score ledger of (product, lid, issue, lead, qs, qs_climatology, in90) rows, and for each product
    of `issuing` a forecast file named for its newest issue day, which is what says whether it still issues."""
    (folder / "scores").mkdir(exist_ok=True)
    head = "product,lid,issue,lead,obs_cfs,crps,crps_persistence,crps_climatology,in90,qs,qs_climatology\n"
    lines = [f"{p},{lid},{issue},{lead},100,1,1,1,{in90},{qs},{clim}\n" for p, lid, issue, lead, qs, clim, in90 in rows]
    (folder / "scores" / "inflow_daily.csv").write_text(head + "".join(lines))
    for product, day in issuing.items():
        (folder / "forecasts" / product / "EXQC1").mkdir(parents=True, exist_ok=True)
        (folder / "forecasts" / product / "EXQC1" / f"{day}.csv").write_text("")


def tables(versus: dict) -> dict:
    return {t["label"]: t for t in versus["tables"]}


def test_versus_scores_only_shared_forecast_days(tmp_path):
    rows = [
        ("hefs", "EXQC1", "2026-11-01", 1, 10, 20, 1),
        ("hefs", "EXQC1", "2026-11-02", 1, 30, 20, 0),
        ("hefs", "EXQC1", "2026-11-03", 1, 1000, 20, 0),  # the model has no forecast of this day
        ("model", "EXQC1", "2026-11-01", 1, 5, 20, 1),
        ("model", "EXQC1", "2026-11-02", 1, 15, 20, 1),
    ]
    ledger(tmp_path, rows, {"model": "2026-12-01"})
    [versus] = site.scorecards(tmp_path, NOON)["versus"]
    table = tables(versus)["By lead, like-for-like points"]
    assert table["columns"][:3] == ["Lead (days)", "Issue days", "Forecast-days"] and len(table["columns"]) == 10
    # lead, issue days, forecast-days, QS of each, model over HEFS, skill of each against climatology, coverage of each
    assert [r["cells"] for r in table["rows"]] == [["1", "2", "2", "20.0", "10.0", "0.50", "0%", "50%", "50%", "100%"]]
    assert versus["product"] == "model" and versus["x"] == list(range(1, 15))
    hefs, model = versus["chart"]["series"]
    assert hefs["values"][:2] == [0.0, None] and model["values"][:2] == [50.0, None]  # skill in %, by lead


def test_versus_is_thin_under_twenty_issue_days(tmp_path):
    def rows(days: int):
        return [
            (product, lid, f"2026-11-{day:02d}", 1, 10, 20, 1)
            for product in ("hefs", "model")
            for lid in ("EXQC1", "ISAC1", "TMDC1")
            for day in range(1, days + 1)
        ]

    ledger(tmp_path, rows(19), {"model": "2026-12-01"})
    [row] = tables(site.scorecards(tmp_path, NOON)["versus"][0])["By lead, like-for-like points"]["rows"]
    assert row["cells"][1:3] == ["19", "57"] and row["thin"]  # 57 forecast-days, yet 19 issue days
    ledger(tmp_path, rows(20), {"model": "2026-12-01"})
    [row] = tables(site.scorecards(tmp_path, NOON)["versus"][0])["By lead, like-for-like points"]["rows"]
    assert row["cells"][1:3] == ["20", "60"] and not row["thin"]


def test_versus_marks_the_points_where_hefs_forecasts_another_flow(tmp_path):
    rows = [(p, lid, "2026-11-01", 1, 10, 20, 1) for p in ("hefs", "model") for lid in ("EXQC1", "FOLC1", "LAMC1")]
    ledger(tmp_path, rows, {"model": "2026-12-01"})
    by = tables(site.scorecards(tmp_path, NOON)["versus"][0])
    assert by["By lead, like-for-like points"]["rows"][0]["cells"][2] == "1"  # McClure alone
    assert by["By lead, all points"]["rows"][0]["cells"][2] == "3" and "Folsom" in by["By lead, all points"]["note"]
    points = {r["lid"]: r["cells"][:2] for r in by["By point, leads 1 to 14 pooled"]["rows"]}
    assert points == {
        "EXQC1": ["McClure · EXQC1", "the scored inflow"],
        "FOLC1": ["Folsom · FOLC1", "another flow (#30)"],
        "LAMC1": ["Lake Mendocino · LAMC1", "not measured"],
    }


def test_a_product_that_stopped_issuing_leaves_the_lab(tmp_path):
    rows = [(p, "EXQC1", "2026-11-01", 1, 10, 20, 1) for p in ("hefs", "model", "late", "old", "gone")]
    # on 2026-12-01: "late" missed two days, "old" last issued 15 days ago, "gone" has no forecast file at all
    ledger(tmp_path, rows, {"model": "2026-12-01", "late": "2026-11-28", "old": "2026-11-16"})
    scores = site.scorecards(tmp_path, NOON)
    shown = ["hefs", "late", "model"]
    assert sorted(c["product"] for c in scores["by_lead"]) == shown
    assert sorted(c["product"] for c in scores["by_point"]) == shown
    assert [v["product"] for v in scores["versus"]] == ["late", "model"] and "old" not in scores["headline"]


def test_headline_counts_hefs_days_once(tmp_path):
    rows = [("hefs", "EXQC1", f"2026-11-0{d}", 1, 10, 20, 1) for d in (1, 2, 3)]
    rows += [("model", "EXQC1", f"2026-11-0{d}", 1, 10, 20, 1) for d in (1, 2)]
    ledger(tmp_path, rows, {"model": "2026-12-01"})
    headline = site.scorecards(tmp_path, NOON)["headline"]
    assert headline == "3 lead-1 forecast-days scored for HEFS so far; model shares 2 of them."
    (tmp_path / "scores" / "inflow_daily.csv").unlink()
    assert site.scorecards(tmp_path, NOON)["headline"].startswith("No forecast-day has an observation yet")
