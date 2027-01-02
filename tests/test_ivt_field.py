import gzip
import json
import struct
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import ivt_field
import weather

REAL = Path(__file__).parent / "fixtures" / "gfs_ugrd_850mb_f006.grb"  # NOAA's answer for one field, 2026-11-17 12Z
# NOAA's answer to the synoptic request, 2027-01-01 18Z, hour 12: six messages for four fields
SYNOPTIC = Path(__file__).parent / "fixtures" / "gfs_synoptic_f012.grb"


def test_messages_decode_a_real_gfs_field():
    (m,) = ivt_field.messages(REAL.read_bytes())
    assert (m["name"], m["level"], m["nx"], m["ny"]) == ("u", 850, 61, 36) and len(m["values"]) == 61 * 36
    assert -40 < min(m["values"]) < 0 < max(m["values"]) < 40  # an eastward wind in m/s
    assert "south_first" not in m  # the rows are turned to run north to south
    assert (m["param"], m["surface"], m["start"]) == ((2, 2), 100, 6)  # a wind on a pressure level, forecast hour 6


def test_a_message_with_another_packing_is_refused():
    body = bytearray(REAL.read_bytes())
    p = 16
    while body[p + 4] != 5:  # walk the sections to the data representation
        p += struct.unpack(">I", body[p : p + 4])[0]
    body[p + 9 : p + 11] = struct.pack(">H", 3)  # complex packing with spatial differencing
    try:
        ivt_field.messages(bytes(body))
    except ValueError as e:
        assert "not simple packing" in str(e)
    else:
        raise AssertionError("a message in complex packing was decoded")


def test_ivt_of_a_uniform_column_matches_the_hand_computed_value():
    # q = 0.01 kg/kg and an eastward wind of 10 m/s from 1000 to 300 hPa: 0.01 * 10 * 70,000 Pa / 9.81 = 713.6 kg/m/s
    east, north = weather.transport([(p * 100, 0.01 * 10, 0.0) for p in weather.LEVELS])
    assert abs(east - 713.56) < 0.01 and north == 0


def test_weather_ivt_is_the_magnitude_of_the_components():
    column = lambda direction, speed: [(p, speed, direction, 80, 10 - (1000 - p) / 20) for p in weather.LEVELS]
    west, south, double = weather.ivt(column(270, 20)), weather.ivt(column(180, 20)), weather.ivt(column(270, 40))
    assert west is not None and south is not None and double is not None
    assert abs(west - south) < 1e-9  # the same from any direction
    assert abs(double - 2 * west) < 1e-9  # and twice the wind is twice the transport


def run(tmp_path, now, posted, calls):
    """Run the script with NOAA replaced: `posted` are the cycle hours (as in the file names) that answer."""

    def get(url):
        calls.append(url)
        return b"GRIB" if any(f"gfs.t{hh}z" in url and f"gfs.{day}" in url for day, hh in posted) else None

    return ivt_field.main(tmp_path, now, get)


def test_a_saved_cycle_is_not_fetched_again(tmp_path, monkeypatch):
    monkeypatch.setattr(ivt_field, "field", lambda body: ([1, 2], [3, 4]))
    days = [("20261118", "00"), ("20261117", "18"), ("20261117", "12"), ("20261117", "06"), ("20261117", "00")]
    posted = days + [("20261116", hh) for hh in ("18", "12", "06", "00")]
    calls = []
    assert run(tmp_path, datetime(2026, 11, 18, 5, tzinfo=UTC), posted, calls) == 0
    assert len(calls) == 1 + len(ivt_field.HOURS) + ivt_field.PAST  # the check, the cycle, the analyses before it
    saved = json.loads(gzip.decompress((tmp_path / "ivt_gfs" / "2026111800.gz").read_bytes()))
    assert (
        saved["hours"] == ivt_field.HOURS and saved["u"][0] == [1, 2] and (saved["west"], saved["east"]) == (-170, -110)
    )
    assert json.loads(gzip.decompress((tmp_path / "ivt_gfs" / "2026111618.gz").read_bytes()))["hours"] == [0]
    run(tmp_path, datetime(2026, 11, 18, 5, tzinfo=UTC), posted, calls)
    assert len(calls) == 1 + len(ivt_field.HOURS) + ivt_field.PAST  # nothing asked: the newest cycle is saved
    run(tmp_path, datetime(2026, 11, 18, 7, tzinfo=UTC), posted, calls)
    assert len(calls) == 2 + len(ivt_field.HOURS) + ivt_field.PAST  # one check for the 06Z cycle, not posted yet


def test_the_synoptic_request_names_four_fields():
    url = ivt_field.synoptic_url(datetime(2027, 1, 1, 18, tzinfo=UTC), 12)
    assert "gfs.20270101%2F18%2Fatmos" in url and "gfs.t18z.pgrb2.1p00.f012" in url
    assert all(f"var_{v}=on" in url for v in ("HGT", "PRMSL", "PWAT", "APCP")) and url.count("var_") == 4
    assert all(f"lev_{lev}=on" in url for lev in ("500_mb", "mean_sea_level", "surface")) and url.count("lev_") == 4
    assert "toplat=55&leftlon=190&rightlon=250&bottomlat=20" in url  # the IVT's box


def test_the_running_rain_total_is_told_from_the_six_hour_one():
    body = SYNOPTIC.read_bytes()
    heights = [max(m["values"]) for m in ivt_field.messages(body) if m["param"] == (3, 5)]
    rains = {m["start"]: max(m["values"]) for m in ivt_field.messages(body) if m["param"] == (1, 8)}
    assert len(heights) == 2 and set(rains) == {0, 6} and rains[0] > rains[6]  # the answer holds two of each
    got = {key: grid or [] for key, grid in ivt_field.synoptic_fields(body, 12).items()}
    assert set(got) == set(ivt_field.SYNOPTIC)
    assert all(len(v) == 61 * 36 for v in got.values())
    assert max(got["rain_mm"]) == round(rains[0], 1)  # the total since hour 0, not the last six hours
    assert 4900 < min(got["z500_m"]) and max(got["z500_m"]) < 6000  # the 500 hPa surface, not the terrain
    assert all(isinstance(v, int) for v in got["z500_m"])  # whole metres
    assert (
        940 < min(got["mslp_hpa"]) and max(got["mslp_hpa"]) < 1050 and 0 <= min(got["pw_mm"]) < max(got["pw_mm"]) < 80
    )
    try:
        ivt_field.synoptic_fields(REAL.read_bytes(), 12)  # an answer with none of the fields
    except ValueError as e:
        assert "lacks" in str(e)
    else:
        raise AssertionError("an answer without the fields was accepted")


def synoptic_run(tmp_path, monkeypatch, now, posted, calls):
    """Run the synoptic archive with NOAA replaced: `posted` are the cycles (as in the file names) that answer.
    Each hour's answer is one value per field, the forecast hour itself, and no rain at hour 0."""

    def get(url):
        calls.append(url)
        up = any(f"gfs.{c[:8]}%2F{c[8:]}" in url for c in posted)
        return b"GRIB" + url.split(".f")[1][:3].encode() if up else None

    def messages(body):
        hour = int(body[4:])
        field = lambda param, surface, start, level=0: {
            "param": param, "surface": surface, "start": start, "level": level, "values": [float(hour * 100)]
        }  # fmt: skip
        rain = [field((1, 8), 1, 0), field((1, 8), 1, max(hour - 6, 0))] if hour else []
        return [field((3, 5), 100, hour, 500), field((3, 1), 101, hour), field((1, 3), 200, hour), *rain]

    monkeypatch.setattr(ivt_field, "messages", messages)
    return ivt_field.synoptic(tmp_path, now, get)


def test_a_synoptic_cycle_has_each_field_at_each_hour(tmp_path, monkeypatch):
    assert synoptic_run(tmp_path, monkeypatch, datetime(2026, 11, 18, 5, tzinfo=UTC), ["2026111800"], []) == 0
    saved = json.loads(gzip.decompress((tmp_path / "synoptic_gfs" / "2026111800.gz").read_bytes()))
    assert saved["cycle"] == "2026-11-18T00:00Z" and saved["hours"] == ivt_field.HOURS
    assert (saved["west"], saved["east"], saved["nx"], saved["ny"]) == (-170, -110, 61, 36)
    assert [grid[0] for grid in saved["z500_m"]] == [h * 100 for h in ivt_field.HOURS]  # metres as given
    assert saved["mslp_hpa"][1] == [6.0] and saved["pw_mm"][2] == [1200.0]  # Pa to hPa; mm as given
    assert saved["rain_mm"][0] is None and saved["rain_mm"][1] == [600.0]  # no rain message at hour 0


def test_a_run_fetches_at_most_four_missing_cycles(tmp_path, monkeypatch):
    posted = [f"202611{16 + k // 4}{k % 4 * 6:02d}" for k in range(10)]  # ten cycles, Nov 16 00Z to Nov 18 06Z
    now = datetime(2026, 11, 18, 11, tzinfo=UTC)
    saved = lambda: sorted(p.stem for p in (tmp_path / "synoptic_gfs").glob("*.gz"))
    assert synoptic_run(tmp_path, monkeypatch, now, posted, []) == 0 and saved() == posted[:4]  # the oldest first
    synoptic_run(tmp_path, monkeypatch, now, posted, [])
    assert saved() == posted[:8]
    synoptic_run(tmp_path, monkeypatch, now, posted, [])
    assert saved() == posted


def test_a_saved_synoptic_cycle_is_not_fetched_again(tmp_path, monkeypatch):
    posted, calls = ["2026111718", "2026111800"], []
    now = datetime(2026, 11, 18, 7, tzinfo=UTC)
    synoptic_run(tmp_path, monkeypatch, now, posted, calls)
    days = ivt_field.SYNOPTIC_DAYS * 4
    assert len(calls) == days + 2 * len(ivt_field.HOURS)  # one check a cycle of the nine days, then the two posted
    first = (tmp_path / "synoptic_gfs" / "2026111800.gz").read_bytes()
    calls.clear()
    synoptic_run(tmp_path, monkeypatch, now, posted, calls)
    assert len(calls) == days - 2  # the saved two are not asked about; the rest get their one check
    assert (tmp_path / "synoptic_gfs" / "2026111800.gz").read_bytes() == first


def test_a_synoptic_request_waits_first(monkeypatch):
    done = []
    monkeypatch.setattr(ivt_field.time, "sleep", lambda s: done.append(("wait", s)))
    monkeypatch.setattr(ivt_field, "get", lambda url: done.append(("ask", url)) or b"GRIB")
    assert ivt_field.paced("u") == b"GRIB" and done == [("wait", ivt_field.PAUSE), ("ask", "u")]
    assert 60 / ivt_field.PAUSE < 120  # NOAA's limit when this was written, requests a minute


def test_a_synoptic_cycle_with_an_unreadable_hour_is_not_saved(tmp_path):
    answers = iter([SYNOPTIC.read_bytes(), b"<html>not yet</html>"])
    assert not ivt_field.fetch_synoptic(tmp_path, datetime(2026, 11, 18, tzinfo=UTC), lambda url: next(answers))
    assert not (tmp_path / "synoptic_gfs").exists()


def test_a_cycle_with_a_missing_hour_is_not_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(ivt_field, "field", lambda body: ([1], [1]))
    answers = iter([b"GRIB", b"GRIB", b"<html>not yet</html>"])
    assert not ivt_field.fetch_cycle(
        tmp_path, datetime(2026, 11, 18, tzinfo=UTC), [0, 6, 12], lambda url: next(answers)
    )
    assert not (tmp_path / "ivt_gfs").exists()
