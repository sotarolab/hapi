"""basins.py: which points are inside an outline, the outline's area, and the file the hourly job reads."""

import json

import basins
from points import BELOW_DAM, GAUGES, RESERVOIRS

SQUARE = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
# An L: the unit square without its upper right quarter.
ELL = [[0.0, 0.0], [1.0, 0.0], [1.0, 0.5], [0.5, 0.5], [0.5, 1.0], [0.0, 1.0]]


def test_a_point_is_inside_or_outside_an_outline():
    assert basins.inside(0.5, 0.5, SQUARE) and not basins.inside(1.5, 0.5, SQUARE)
    assert basins.inside(0.25, 0.75, ELL) and not basins.inside(0.75, 0.75, ELL)  # the second is in the notch


def test_sample_points_lie_inside_the_outline():
    pts = basins.samples([ELL])
    assert len(pts) == 9 and all(basins.inside(lon, lat, ELL) for lat, lon in pts)
    assert len({tuple(p) for p in pts}) == 9 and len(basins.samples([ELL], most=4)) <= 4
    two = basins.samples([SQUARE, [[x + 5, y] for x, y in SQUARE]], most=2)  # a basin in two parts
    assert sorted(lon for _, lon in two) == [0.5, 5.5]
    # A bent strip a millionth of a degree wide: no cell centre of any grid falls in it, so it gets its first corner.
    thin = [[0.0, 0.0], [0.37, 0.3], [1.0, 0.0], [1.0, 1e-6], [0.37, 0.300001], [0.0, 1e-6]]
    assert basins.samples([thin]) == [[0.0, 0.0]]


def test_the_area_of_a_one_degree_square():
    square = [[-123.0, 38.0], [-122.0, 38.0], [-122.0, 39.0], [-123.0, 39.0]]
    assert abs(basins.area_sq_mi([square]) / 3736 - 1) < 0.01
    assert abs(basins.area_sq_mi([square, square]) / 7472 - 1) < 0.01  # parts add up


def test_basins_json_has_every_point():
    saved = json.loads(basins.FILE.read_text())
    assert set(saved) == set(GAUGES) | set(RESERVOIRS) and saved == basins.BASINS
    for lid, b in saved.items():
        assert b["area_sq_mi"] > 0 and 1 <= len(b["samples"]) <= basins.SAMPLES, lid
        assert all(32 < lat < 42.5 and -125 < lon < -114 for lat, lon in b["samples"]), lid  # in California
        assert b.get("usgs") == (BELOW_DAM[lid][0] if lid in RESERVOIRS else None), lid  # a reservoir names its gauge


def test_a_thinned_ring_keeps_its_shape():
    import math

    circle = [[math.cos(2 * math.pi * k / 1000), 40 + math.sin(2 * math.pi * k / 1000)] for k in range(1000)]
    kept = basins.thin(circle)
    assert len(kept) == basins.MOST and kept[0] == circle[0]
    assert abs(basins.area_sq_mi([kept]) / basins.area_sq_mi([circle]) - 1) < 0.01
    assert len(basins.thin(circle + circle[:1])) <= basins.MOST  # one point over the limit halves the ring
    assert basins.thin(SQUARE) == SQUARE  # a ring under the limit comes back as it is


def test_outlines_json_has_every_point():
    saved = json.loads(basins.OUTLINE_FILE.read_text())
    assert set(saved) == set(GAUGES) | set(RESERVOIRS) and saved == basins.OUTLINES
    for lid, rings in saved.items():
        assert all(3 <= len(ring) <= basins.MOST for ring in rings), lid
        assert all(32 < lat < 42.5 and -125 < lon < -114 for ring in rings for lat, lon in ring), lid
        drawn = basins.area_sq_mi([[[lon, lat] for lat, lon in ring] for ring in rings])  # the area takes lon first
        assert abs(drawn / basins.BASINS[lid]["area_sq_mi"] - 1) < 0.03, lid


def test_a_reservoir_basin_is_near_the_published_area():
    # the outline is the gauge's below the dam; Shasta and Isabella come out 7% under what USGS publishes
    assert set(BELOW_DAM) == set(RESERVOIRS)
    for lid in RESERVOIRS:
        b = basins.BASINS[lid]
        assert abs(b["area_sq_mi"] / b["published_sq_mi"] - 1) < 0.10, lid


def test_published_areas_are_read_from_a_usgs_site_file():
    rdb = "# a comment\nagency_cd\tsite_no\tdrain_area_va\n5s\t15s\t8s\nUSGS\t11446220\t1863\nUSGS\t11270000\t1037\n"
    assert basins.published(rdb) == {"11446220": 1863.0, "11270000": 1037.0}
