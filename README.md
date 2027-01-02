# hapi

A public, timestamped record of river-flow and reservoir-inflow forecasts for California. Every official
forecast and every model forecast is saved before its outcome exists, and the daily inflow forecasts are
scored against what was observed. The page shows the forecasts, the flood levels they reach and the scores.

Live at https://sotarolab.github.io/hapi/. How it fits together: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

[![provenance](https://github.com/sotarolab/hapi/actions/workflows/provenance.yml/badge.svg)](https://github.com/sotarolab/hapi/actions/workflows/provenance.yml)

![The page on 2027-01-01](docs/page.png)

The page on 2027-01-01 at 18:44 UTC. It opened on the Mojave River near Victorville, the gauge whose official
forecast reached the highest flood category that hour: 19.07 ft, above major flood stage (19 ft).

## The record so far

Read on 2027-01-01, day 48 of the record, from the ledger the 17:41 UTC run wrote: 10,950 scored
forecast-days since 2026-11-15. HEFS and the daily model `quantile_inflow_v2_s0` share 5,012 of them, over 43
issue days at 11 reservoirs. The score is the quantile score (QS, in cfs, lower is better). The ratio is the
model's mean QS over HEFS's, so under 1 the model scored better. Skill is 1 minus QS over the QS of day-of-year
climatology on the same forecast-days.

| Lead (days) | Like-for-like points: model / HEFS | Skill, HEFS | Skill, model | All points: model / HEFS | Skill, HEFS | Skill, model |
|---|---|---|---|---|---|---|
| 1 | 0.34 | -128% | 22% | 0.82 | 36% | 48% |
| 4 | 0.45 | -108% | 7% | 0.83 | 16% | 30% |
| 7 | 0.90 | -66% | -49% | 1.01 | 24% | 24% |
| 10 | 0.64 | -72% | -10% | 1.61 | 26% | -19% |
| 14 | 1.02 | -44% | -46% | 1.65 | 4% | -59% |

- On the like-for-like points (McClure, Isabella, Kaweah, Success, where HEFS forecasts the flow it is scored
  against) the model scores better than HEFS at 11 of 14 leads and beats climatology at leads 1 to 5. HEFS is
  behind climatology at every lead there.
- Over all 11 points the model scores better than HEFS at leads 1 to 5 and worse from lead 6, and by lead 10 it
  is behind climatology.
- At lead 1 on the like-for-like points, HEFS's 5 to 95% band held the observation on 13% of forecast-days and
  the model's on 88%. A calibrated band holds it on 90%.

Three limits travel with these numbers. At Folsom, Millerton and New Melones, and less so at Oroville and
Shasta, HEFS forecasts a flow nearer full natural flow than the scored inflow
([#30](https://github.com/sotarolab/hapi/issues/30)), so the all-points columns are not a like-for-like
contest. The ratio has no interval, and four points over 43 issue days is a small sample. The record covers one
wet season. The flood gauges have their own scores, in flow hour by hour and in feet at each flood peak
(below), and the chance of flood the page shows is tested against what the river did.

Today's numbers are in the [Lab](https://sotarolab.github.io/hapi/#lab).

## How it works

Step 1: `archive.py` saves the official products as they are issued:
the CNRFC HEFS ensembles (17 reservoir inflow points, 17 flood gauges), the NWS official
forecast for the flood gauges, and the National Water Model's short-range and medium-range forecasts at
each gauge's river reach. The hourly workflow runs it and commits to the `data` branch.

Of the 17 reservoir points archived, 15 are on the page and 11 are scored.

Step 2: `score.py` fetches observed daily reservoir inflow from CDEC (sensor 76) for the 11 points with
clean records and scores every archived HEFS daily ensemble at leads 1-14 days: fair CRPS, 90% coverage,
and the CRPS of two baselines, persistence (last observed day) and day-of-year climatology (all prior
years as an ensemble). Every product also gets one quantile score (`qs`): twice the mean pinball loss at its
5, 25, 50, 75 and 95% quantiles, an ensemble's percentiles or a model's own columns. It is the measure to compare
products on, because a model's quantiles are not equally likely members and its CRPS column treats them as such.
A daily HEFS row stamped 12Z is the mean of the 24 hours before it, so it is paired
with the day before its stamp; lead 1 is the day after the issue, read from the row stamped two days after
it. One row per forecast-day in `data/scores/inflow_daily.csv`; the pooled table
is printed. Model forecasts dropped under `data/forecasts/<model>/<point>/<issue date>.csv` (columns
`date,lead,q05,...`) are scored the same way, as an ensemble of their quantiles. An hourly product is named for
its issue hour (`<date>T<HH>Z.csv`, columns `time,lead,q05,...`); `site.py` draws its newest forecast on the
point's chart and `score_gauges.py` scores it at the gauges.

Flood peaks: `score_gauges.py` reads each gauge's observed record as hourly values, the median of the readings
in each hour, so one bad reading does not make a flood. A flood is a rise to the gauge's lowest flood stage or
above, and it is written once the river has been below that stage for 24 hours. For each flood, each product
(HEFS hourly, the NWS official forecast, an hourly model) and each lead of 6, 24, 72 and 120 hours before the
observed peak, `data/scores/flood_peaks.csv` has one row: the newest forecast known at least that long before
the peak, its highest hour within 24 hours of the observed peak, and the error in feet and in hours. HEFS
gives the median of its members' peaks with their 5 to 95% range; a model gives the peak of its median line.
A gauge's page lists its floods and the Lab pools them; a row with under 10 floods is marked thin.

Gauges hour by hour: the same script writes `data/scores/flow_hourly/<day>.csv`, one file per valid day. For
each gauge, valid hour (00, 06, 12, 18Z) and lead (1, 6, 24, 72, 120 hours) every product has one row from the
newest forecast known at least the lead before: the quantile score on the five quantiles (the absolute error
for the official forecast, which is one value), whether the observed flow fell in the 5 to 95% band, how many
of the five quantiles lie below it, and the absolute error of persistence, the flow observed the lead before.
A run writes the days that have no file and the last 3 days; an older day's file is final. The Lab compares
HEFS with the official forecast, and with each hourly model at that model's gauges, on the hours both scored:
by lead, the two scores, their ratio and each one's skill against persistence with the 5 to 95% range of 1,000
resamples of whole days, the 90% coverage, and a calibration chart. There is no climatology baseline at a
gauge: hapi's observed record there starts in October 2026.

Chance of flood, tested: `data/scores/flood_chance.csv` has one row per gauge and day at 12Z, written once the
5 days after it have been observed: how many members of the newest hourly HEFS file known by then peak at or
above minor flood in those days (the number the page's tile showed), whether the newest official forecast
known by then reaches the stage, and whether the observed stage did. A row is written once and kept. The Lab
shows how often the river flooded in each range of the chance, the Brier score beside that of always giving
the overall share, and what followed the official forecast's yes and no; a gauge's tile quotes the record of
its range once that range has 10 gauge-days. One flood counts on each of the 5 days before it, so the
gauge-days are not independent.

Hindcast: CNRFC keeps every 12Z HEFS issue since January 2014 as dated zips. `retro.py` fetches the issue day
and the 14 leads of each one for the reservoir points into a separate folder with the same layout, and
`score.py` scores that folder unchanged. A hindcast is weaker evidence than the live record, because nobody
can show when a hindcast forecast was made. The folder is not read by the page and never goes to the `data`
branch.

Model products: all four come from the [caudal](https://github.com/sotarolab/caudal) package, whose own jobs
commit them to the `data` branch. `quantile_inflow_v2_s0` issues 14-day forecasts for the 11 scored reservoirs
every day at 14:20 UTC since 2026-11-18; it is scored, and the Lab compares it with HEFS.
`quantile_inflow_v1_s0` issued from 2026-11-15 to 2026-11-18 and stopped: its forecasts and scores stay in the
record, and the Lab shows only models that issued in the last 14 days. `quantile_flow_hourly_v2_s0` issues a
120-hour flow forecast every hour for three Russian River gauges (Hopland, Healdsburg, Guerneville) since
2026-11-19; it is drawn and not scored yet. `quantile_flow_hourly_v1_s0` issued on 2026-11-18 and 2026-11-19
and stopped. Each model's retrospective skill is in that package; the live score is this ledger.

    python archive.py          # writes data/<product>/<point>/<UTC time>.gz, skipping unchanged files
    python weather.py          # writes data/weather/<point>/<UTC time>.gz: the weather forecast at each point
    python ivt_field.py        # writes data/ivt_gfs/<cycle>.gz and data/synoptic_gfs/<cycle>.gz, once per forecast cycle
    python score.py            # refreshes data/cdec_inflow/<station>.csv, writes data/scores/inflow_daily.csv
    python live.py             # writes data/live/ and data/reservoir_ops/, appends to data/gauge_obs/, keeps data/nwps_rating/
    python score_gauges.py     # writes data/scores/flood_peaks.csv, flow_hourly/<day>.csv and flood_chance.csv: the gauges' scores
    python site.py             # writes data/site/: what the page reads
    python provenance.py <clone of the data branch>   # checks the two rules from its commit history
    python retro.py hindcast 2015-10-01 2025-09-30 && python score.py hindcast   # past HEFS issues, scored apart
    make qc PY=.venv/bin/python   # ruff, pyright and pytest: what the qc workflow runs on every pull request
    jupyter lab notebooks/ledger.ipynb   # observed inflow with the newest HEFS fan per reservoir, and the score table

Weather: `weather.py` runs with the archive, refetching a point once its newest file is 5 hours old, and saves the forecast at every point from Open-Meteo: hourly
precipitation and freezing level from GFS, ECMWF IFS, ICON and NBM, and integrated vapor transport (IVT)
computed from GFS winds and humidity on pressure levels. `ar_scale.py` grades the IVT on the atmospheric river
scale of Ralph et al. (2019). The rain on the page is the mean over the point's basin: `basins.py` (run by hand when
the points change) takes each basin's outline from the USGS NLDI and writes its area and up to 9 points inside
it to `basins.json`, and `weather.py` asks for the rain at those points. A reservoir's basin is that of the USGS
gauge below its dam (`BELOW_DAM` in `points.py`), since the NLDI has no outline for a dam; the page names the
gauge and sets the outline's area beside the drainage area USGS publishes there. The two agree within 2% at 13
reservoirs; the outline is 7% smaller at Shasta and at Isabella. The other weather panels are at the point.
`basins.py` also writes each outline to `outlines.json`, thinned to at most 200 points a ring, and the map draws
the outline of the selected point.
A gauge's page has three weather charts, basin rain, IVT and soil moisture, and the freezing level where its
lowest value of the next 72 hours is below the highest of the basin's points; a reservoir has all seven.

IVT field: `ivt_field.py` runs with the archive and saves the GFS forecast of IVT over the northeast Pacific
(20 to 55 N, 170 to 110 W, 1 degree) as two components, one file per forecast cycle under `data/ivt_gfs/`:
hours 0 to 120 every 6 hours. It reads NOAA's GRIB filter and decodes the simple-packed GRIB2 messages itself,
with the standard library. `site.py` writes `data/site/ivt.json` from it for the map: the past two days and
the forecast, with the legend.

Synoptic fields: the same script saves, for the same box and hours, the fields that describe the pattern around
a storm, one file per forecast cycle under `data/synoptic_gfs/`: 500 hPa height (m), sea-level pressure (hPa),
precipitable water (mm) and the rain since the cycle's hour 0 (mm). NOAA's filter keeps a cycle under nine days,
so a run saves up to 4 cycles it lacks among those of the last 9 days, the oldest first. Nothing on the page
reads them yet.

Live: `live.py` rewrites `data/live/<lid>.json` every run with the week's hourly observed flow at each point
(at the reservoirs a centred 24-hour mean of CDEC's hourly computed inflow, written only where the hourly values vary less than their mean; at the gauges the NWS observed series) and each gauge's NWS flood
categories in cfs, read off the gauge's NWS rating curve. The curve itself is kept under
`data/nwps_rating/<gauge>/`, a new file each time NWS changes it; `site.py` reads the newest to give a forecast
flow as a stage in feet on a gauge's tiles.

Reservoir operation: `live.py` also rewrites `data/reservoir_ops/<point>.json` from CDEC every run: the week's
hourly outflow (sensor 23) and storage (sensor 15) and the newest daily top of conservation storage (sensor 94),
above which a reservoir is in its flood pool. The page gives storage against it, the mean outflow of the newest
24 hours against the 24 before (flagged at 1.5 times and 500 cfs more) and the volume HEFS expects over five days.

Observations as published: the feeds revise their values, so two logs keep what was first published. `score.py`
appends to `data/cdec_inflow_log/<station>.csv` each day's inflow the first time it appears and each time it
changes (`date,cfs,seen`), and `live.py` does the same for the gauges' observed flow and stage in
`data/gauge_obs/<gauge>/<day>.csv` (`time,cfs,stage_ft,seen`). Rows are only added.

Provenance: `provenance.py` checks the record's two rules from the commit history of the `data` branch, and
`.github/workflows/provenance.yml` runs it once a day. Never revise: a forecast file is added once and not changed.
Before the outcome: a model forecast is committed before the first time it predicts. On 2026-12-29 the history
held 17,035 official forecast files, none changed after it was added, and 3,372 model forecast files, none
committed at or after the first time it predicts. 21 model files were changed once: the 2026-11-18 issue of the
two daily products, issued at 04:26Z and again at 16:17Z, before its first forecast day. They are listed in the
script and stay scored.

Step 3: `site.py` digests the archive into `data/site/` (points, the newest fans, the scorecards, the weather
panel) and `app/` is the page that reads it, in three tabs: Forecast, Satellite and Lab. It opens on the gauge
whose official forecast reaches the highest flood category, when one does. It has a map of the points with radar
and satellite overlays, where a gauge is coloured by the highest flood category its official forecast reaches
(the legend is under the map), a board of the gauges nearest to flooding, at a gauge a summary in sentences with its hours in
Pacific time beside UTC, each point's
observed inflow with the HEFS fan (daily at a reservoir, hourly at a gauge from the hour after the build), the
model fans and the NWS official forecast (at a gauge a "revisions" button
draws its earlier issues of the last 7 days, 12 at most), at a gauge the chance of flood
from the HEFS members and the flood categories, its weather and AR scale, satellite and radar loops, and a Lab
tab with the record, HEFS against each model on the forecast-days both scored, and each product's scorecards.
Every number, label and unit on the weather panel and in the Lab's comparison is written by `site.py`; the page
only draws it. It is static (Vite + React, Leaflet, uPlot),
deployed to GitHub Pages by `.github/workflows/pages.yml`, and reads the data branch directly.

    cd app && npm ci && npm test && npm run build
    (cd data/site && python -m http.server 8070) &   # then, for the dev server against local data (SITEDATA=http://localhost:<port> if 8070 is busy):
    VITE_DATA_BASE=/sitedata npm run dev

The archive and scores live on the `data` branch (github.com/sotarolab/hapi/tree/data).
