import gzip
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import live

RATING = [(4.0, 100), (29, 37700), (32, 45000), (35, 53400), (40, 68000), (50, 101000)]


def test_cdec_hourly_is_pst_and_keeps_missing_hours():
    body = (
        b"STATION_ID,DURATION,SENSOR_NUMBER,SENSOR_TYPE,DATE TIME,OBS DATE,VALUE,DATA_FLAG,UNITS\n"
        b"FOL,H,76,INFLOW,20261116 2300,20261116 2300,358, ,CFS\n"
        b"FOL,H,76,INFLOW,20261117 0000,20261117 0000,---, ,CFS\n"
        b"FOL,H,76,INFLOW,20261117 0100,20261117 0100,-12, ,CFS\n"
    )
    assert live.cdec_hourly(body) == (
        ["2026-11-17T07:00Z", "2026-11-17T08:00Z", "2026-11-17T09:00Z"],
        [358.0, None, -12.0],
    )


def test_centred_mean_needs_a_full_window():
    assert live.centred_mean([0, 4, 2, 6, 8, 12], 4) == [None, None, 3, 5, 7, None]  # stamped two hours into its four
    assert live.centred_mean([0, 4, None, None, 8, 10], 4) == [None] * 6  # never three of four valid
    assert live.centred_mean([0, 4, None, 6, 8, 10], 4)[2:5] == [3, 6, 8]


def test_informative_compares_spread_with_the_mean():
    assert live.informative([1000.0, 1200.0] * 24)
    assert not live.informative([1000.0, -900.0, None] * 24)  # swings around a small mean
    assert not live.informative([1000.0, 1200.0] * 12)  # a single day is too short to judge


def test_nwps_observed_scales_kcfs():
    d = {
        "secondaryUnits": "kcfs",
        "data": [
            {"validTime": "2026-11-16T21:00:00Z", "primary": 4.51, "secondary": 0.204},
            {"validTime": "2026-11-16T22:00:00Z", "primary": -999, "secondary": -999},
        ],
    }
    assert live.nwps_observed(d) == {
        "times": ["2026-11-16T21:00:00Z", "2026-11-16T22:00:00Z"],
        "stage_ft": [4.51, None],
        "cfs": [204, None],
    }


def test_alerts_read_flows_off_the_rating_curve():
    gauge = {
        "flood": {
            "categories": {
                "major": {"stage": 40, "flow": 99000},
                "moderate": {"stage": 35, "flow": 50000},
                "minor": {"stage": 33.5, "flow": -9999},
                "action": {"stage": -9999, "flow": -9999},
            }
        }
    }
    assert live.alerts(gauge, RATING) == [  # the curve's flows: NWPS's 50,000 and 99,000 are not used
        {"label": "Minor", "ft": 33.5, "cfs": 49200},
        {"label": "Moderate", "ft": 35, "cfs": 53400},
        {"label": "Major", "ft": 40, "cfs": 68000},
    ]
    high = {"flood": {"categories": {"major": {"stage": 60, "flow": 90000}}}}
    assert live.alerts(high, RATING) == [{"label": "Major", "ft": 60, "cfs": None}]  # above the curve's top
    assert live.alerts({"flood": None}, RATING) == []


def test_a_rating_curve_is_archived_when_it_changes(tmp_path, monkeypatch):
    observed = {"primaryUnits": "ft", "secondaryUnits": "cfs", "data": [
        {"validTime": "2026-11-18T01:00:00Z", "primary": 3.0, "secondary": 250}
    ]}  # fmt: skip
    rating = {"flowUnits": "cfs", "data": [{"stage": 2.0, "flow": 100}, {"stage": 4.0, "flow": 500}]}
    answers = {"/stageflow/observed": observed, "/ratings": rating}
    body = lambda url: next((v for k, v in answers.items() if url.endswith(k)), {"flood": {"categories": {}}})
    monkeypatch.setattr(live, "fetch", lambda url, *a, **k: json.dumps(body(url)).encode())
    monkeypatch.setattr(live, "INFLOW", {})
    monkeypatch.setattr(live, "FLOOD", ["GUEC1"])
    saved = lambda: sorted((tmp_path / "nwps_rating" / "GUEC1").glob("*.gz"))
    for hour in (3, 4):  # the same curve on two runs is one file
        assert live.update_live(tmp_path, datetime(2026, 11, 18, hour, tzinfo=UTC)) == 0
    assert [p.name for p in saved()] == ["20261118T030000Z.gz"]
    assert json.loads(gzip.decompress(saved()[0].read_bytes())) == rating  # as NWS gave it, units and all
    assert "rating" not in json.loads((tmp_path / "live" / "GUEC1.json").read_text())  # the hourly file stays small
    rating["data"][1]["flow"] = 550  # NWS shifts the curve: a second file, the first untouched
    live.update_live(tmp_path, datetime(2026, 11, 18, 5, tzinfo=UTC))
    assert [p.name for p in saved()] == ["20261118T030000Z.gz", "20261118T050000Z.gz"]
    rating["data"] = []  # an answer with no curve is not archived
    live.update_live(tmp_path, datetime(2026, 11, 18, 6, tzinfo=UTC))
    assert len(saved()) == 2


def test_cdec_storage_and_outflow_are_read_per_station(tmp_path, monkeypatch):
    row = lambda sta, sensor, when, value: {"stationId": sta, "SENSOR_NUM": sensor, "date": when, "value": value}
    hourly = [
        row("FOL", 23, "2026-11-17 22:00", 2300),
        row("FOL", 23, "2026-11-17 23:00", -9999),  # CDEC's missing marker
        row("FOL", 15, "2026-11-17 22:00", 438000),
        row("FOL", 15, "2026-11-17 23:00", 438384),
        row("MIL", 15, "2026-11-17 23:00", None),  # a station with no value at all
    ]
    daily = [row("FOL", 94, "2026-11-14 0:00", 560000), row("FOL", 94, "2026-11-15 0:00", 566823)]
    asked = []

    def fetch(url, *a, **k):
        asked.append(url)
        return json.dumps(daily if "dur_code=D" in url else hourly).encode()

    monkeypatch.setattr(live, "fetch", fetch)
    now = datetime(2026, 11, 18, 8, tzinfo=UTC)
    assert live.reservoir_ops(tmp_path, now) == 0 and len(asked) == 2  # two requests serve every station
    assert "Stations=COY,WRS,ORO,SHA,FOL" in asked[0] and "SensorNums=23,15&dur_code=H" in asked[0]
    fol = json.loads((tmp_path / "reservoir_ops" / "FOLC1.json").read_text())
    assert fol["times"] == ["2026-11-18T06:00Z", "2026-11-18T07:00Z"]  # 22:00 and 23:00 PST
    assert fol["outflow_cfs"] == [2300, None] and fol["storage_af"] == [438000, 438384]
    assert (fol["top_af"], fol["top_day"]) == (566823, "2026-11-15")  # the newest day CDEC has posted
    assert sorted(p.name for p in (tmp_path / "reservoir_ops").iterdir()) == ["FOLC1.json"]  # MIL said nothing
    monkeypatch.setattr(live, "fetch", lambda url, *a, **k: None)  # CDEC down: counted, the files left alone
    assert live.reservoir_ops(tmp_path, now) == 1
    assert json.loads((tmp_path / "reservoir_ops" / "FOLC1.json").read_text()) == fol


def test_gauge_record_appends_and_never_shrinks(tmp_path):
    seen = lambda hour: datetime(2026, 11, 30, hour, 41, tzinfo=UTC)
    obs = {"times": ["2026-11-30T21:00:00Z", "2026-11-30T22:00:00Z"], "cfs": [204, 210], "stage_ft": [4.51, 4.6]}
    assert live.record(tmp_path, "GUEC1", obs, seen(22)) == 2
    # an hour later the feed has dropped 21:00, revised 22:00, and serves two new times, one on the next day
    obs = {
        "times": ["2026-11-30T22:00:00Z", "2026-11-30T23:00:00Z", "2026-12-01T00:00:00Z"],
        "cfs": [215, 230, None],
        "stage_ft": [4.6, 4.8, 5.0],
    }
    assert live.record(tmp_path, "GUEC1", obs, seen(23)) == 3
    assert live.record(tmp_path, "GUEC1", obs, seen(23)) == 0  # the same fetch again adds nothing
    d = tmp_path / "gauge_obs" / "GUEC1"
    assert (d / "2026-11-30.csv").read_text().splitlines() == [
        "time,cfs,stage_ft,seen",
        "2026-11-30T21:00:00Z,204,4.51,2026-11-30T22:41Z",  # no longer served, still here
        "2026-11-30T22:00:00Z,210,4.6,2026-11-30T22:41Z",  # the first value published
        "2026-11-30T22:00:00Z,215,4.6,2026-11-30T23:41Z",  # and its revision
        "2026-11-30T23:00:00Z,230,4.8,2026-11-30T23:41Z",
    ]
    assert (d / "2026-12-01.csv").read_text().splitlines() == [
        "time,cfs,stage_ft,seen",
        "2026-12-01T00:00:00Z,,5,2026-11-30T23:41Z",
    ]


def test_since_keeps_the_window():
    d = {"source": "x", "times": ["2026-11-09T00:00Z", "2026-11-10T00:00Z"], "cfs": [1, 2], "stage_ft": None}
    assert live.since(d, "2026-11-09T12:00Z") == {
        "source": "x",
        "times": ["2026-11-10T00:00Z"],
        "cfs": [2],
        "stage_ft": None,
    }
