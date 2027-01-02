"""Find the basin above each point and the points inside it where weather.py asks for rain.
The outline comes from the USGS Network Linked Data Index (NLDI): by the gauge's USGS id, or by the gauge's
position when it has none. A reservoir's basin is that of the USGS gauge below its dam (points.BELOW_DAM):
NLDI has no outline for a dam, and a dam's position snaps to the wrong stream (Folsom came back as 2 square
miles). Writes basins.json beside this script: per point, the outline's area and up to SAMPLES points inside
it, and for a reservoir the gauge's id and the drainage area USGS publishes for it, which the page sets beside
the outline's. Writes outlines.json as well: each basin's rings, thinned, for the map to draw. Run by hand when
points.py changes; the hourly job reads the files and never calls NLDI.

Run: python basins.py
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from urllib.parse import quote

from archive import fetch
from points import BELOW_DAM, GAUGES, RESERVOIRS

NLDI = "https://api.water.usgs.gov/nldi/linked-data"
SITES = "https://waterservices.usgs.gov/nwis/site/?format=rdb&siteOutput=expanded&sites="
FILE = Path(__file__).parent / "basins.json"
# lid -> {"area_sq_mi", "samples": [[lat, lon]]}, and at a reservoir {"usgs", "published_sq_mi"} as well
BASINS: dict = json.loads(FILE.read_text()) if FILE.exists() else {}
OUTLINE_FILE = Path(__file__).parent / "outlines.json"
OUTLINES: dict = json.loads(OUTLINE_FILE.read_text()) if OUTLINE_FILE.exists() else {}  # lid -> rings of [lat, lon]
MOST = 200  # the points a ring keeps for the map: the NLDI's simplified outlines have 137 to 1,640
SAMPLES = 9  # one Open-Meteo request per gauge and cycle carries this many locations
FINEST = 8  # the finest grid tried, cells a side
EARTH_KM = 6371.0
KM2_PER_SQ_MI = 2.58999

Ring = list[list[float]]  # a closed outline as [lon, lat] pairs, the order GeoJSON uses


def inside(lon: float, lat: float, ring: Ring) -> bool:
    """True when the point is inside the ring: a line east from it crosses the ring an odd number of times."""
    hit = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > lat) != (y2 > lat) and lon < x1 + (lat - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


def area_sq_mi(rings: list[Ring]) -> float:
    """The area the rings enclose, on a sphere flattened at each ring's middle latitude: within 1% at basin size."""
    total = 0.0
    for ring in rings:
        k = math.cos(math.radians(sum(lat for _, lat in ring) / len(ring)))
        xy = [(math.radians(lon) * EARTH_KM * k, math.radians(lat) * EARTH_KM) for lon, lat in ring]
        total += abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(xy, xy[1:] + xy[:1]))) / 2
    return total / KM2_PER_SQ_MI


def samples(rings: list[Ring], most: int = SAMPLES) -> list[list[float]]:
    """Up to `most` [lat, lon] points inside the outline, evenly spread: the cell centres of a grid over its
    bounding box. Of the grids up to FINEST cells a side, the one that puts the most centres inside without
    passing `most` is kept and, between equals, the one with the squarest cells on the ground. An outline too
    thin for any centre gets its first corner, so every basin has a point."""
    lons, lats = ([p[k] for ring in rings for p in ring] for k in (0, 1))
    west, south, wide, tall = min(lons), min(lats), max(lons) - min(lons), max(lats) - min(lats)
    ground = wide * math.cos(math.radians(south + tall / 2))  # the box's width in degrees of latitude
    best, rank = [[round(rings[0][0][1], 3), round(rings[0][0][0], 3)]], (0, 0.0)
    for kx in range(1, FINEST + 1):
        for ky in range(1, FINEST + 1):
            centres = [
                (south + tall * (j + 0.5) / ky, west + wide * (i + 0.5) / kx) for j in range(ky) for i in range(kx)
            ]
            pts = [[round(lat, 3), round(lon, 3)] for lat, lon in centres if any(inside(lon, lat, r) for r in rings)]
            square = -abs(math.log((ground / kx) / (tall / ky))) if ground and tall else 0.0
            if 0 < len(pts) <= most and (len(pts), square) > rank:
                best, rank = pts, (len(pts), square)
    return best


def thin(ring: Ring, most: int = MOST) -> Ring:
    """Every k-th point of a ring, k the least that leaves at most `most`: enough for a basin on a map of the state."""
    return ring[:: -(-len(ring) // most)]


def outline(lat: float, lon: float, usgs: str) -> list[Ring]:
    """The basin above a gauge as NLDI draws it: the outer ring of each of its parts.
    shortcut: holes in an outline are ignored, upgrade if a basin encloses a closed lake basin that matters."""
    if usgs:
        url = f"{NLDI}/nwissite/USGS-{usgs}/basin?simplified=true"
    else:
        at = json.loads(fetch(f"{NLDI}/comid/position?coords={quote(f'POINT({lon} {lat})')}") or b"")
        url = f"{NLDI}/comid/{at['features'][0]['properties']['comid']}/basin?simplified=true"
    shape = json.loads(fetch(url) or b"")["features"][0]["geometry"]
    return [shape["coordinates"][0]] if shape["type"] == "Polygon" else [part[0] for part in shape["coordinates"]]


def published(rdb: str) -> dict[str, float]:
    """{site: drainage area in square miles} from a USGS site file in its tab-separated form."""
    rows = [line.split("\t") for line in rdb.splitlines() if line and not line.startswith("#")]
    sites = [dict(zip(rows[0], row)) for row in rows[2:]]  # the second row gives the column widths
    return {s["site_no"]: float(s["drain_area_va"]) for s in sites}


def main() -> int:
    basins, outlines = {}, {}
    points = dict(GAUGES) | {lid: (*row, BELOW_DAM[lid][0]) for lid, row in RESERVOIRS.items()}
    areas = published((fetch(SITES + ",".join(usgs for usgs, _ in BELOW_DAM.values())) or b"").decode())
    for lid, (name, lat, lon, usgs) in points.items():
        rings = outline(lat, lon, usgs)  # a failed fetch stops the run: the file is written whole or not at all
        basins[lid] = {"area_sq_mi": round(area_sq_mi(rings)), "samples": samples(rings)}
        if lid in BELOW_DAM:
            basins[lid] |= {"usgs": usgs, "published_sq_mi": round(areas[usgs])}
        # GeoJSON repeats a ring's first point at its end and puts longitude first; the map wants neither
        outlines[lid] = [[[round(y, 3), round(x, 3)] for x, y in thin(ring[:-1])] for ring in rings]
        print(f"{lid} {name}: {basins[lid]['area_sq_mi']:,} sq mi, {len(basins[lid]['samples'])} points")
    FILE.write_text(json.dumps(basins, indent=1) + "\n")
    OUTLINE_FILE.write_text(json.dumps(outlines, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
