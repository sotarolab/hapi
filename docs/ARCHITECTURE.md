# Architecture

How hapi is put together and how the data flows through it. Written 2026-11-16 and brought up to the code
on 2027-01-01; it describes what runs, not a plan. The companion package [caudal](https://github.com/sotarolab/caudal) makes the model forecasts.

hapi is the public record. It archives the official river forecasts as they are issued, receives model
forecasts as files, fetches observations and weather, scores the daily inflow forecasts against what happened,
checks its own two rules from the history of its data, and serves the result as a static page. It makes no
forecasts of its own.

## The five rules

**Archive wide, score narrow.** Every product for every point is saved on every run, including points whose
observations are too noisy to score. CNRFC keeps its own dated copies of the 12Z HEFS issues since January
2014; whether the NWS official forecast can be recovered later was not checked.

**Never revise.** A forecast file is written once. A corrected model is a new product with a new name.

**Before the outcome.** A model forecast counts only if it was committed to the `data` branch before the day
it predicts. The commit time is the proof.

**The referee does not import the player.** The scripts use only the Python standard library and never import
caudal. Scores come from this repository's own code, with its own tests.

**Python computes, the page draws.** Every number, label, unit and colour on the page is written by
`site.py`. The page takes its files from one address (`DATA_BASE` in `app/src/api.ts`) and computes nothing
when a visitor opens it.

## The two repositories

```mermaid
flowchart LR
  subgraph caudal [caudal, the models]
    ISSUE["daily issue job, 14:20 UTC"]
    HOURLY["hourly issue job, at :25"]
  end
  subgraph hapi [hapi, the public record]
    JOB["archive job, hourly at :37"]
    PROV["provenance job, daily 06:17 UTC"]
    PAGE["app/, static page"]
  end
  DATA[("hapi data branch")]
  DATA -- "observed inflow, ERA5 forcing, checkpoint" --> ISSUE
  ISSUE -- "forecasts/(model)/(point)/(date).csv" --> DATA
  DATA -- "checkpoint" --> HOURLY
  HOURLY -- "forecasts/(model)/(gauge)/(date)T(hour)Z.csv" --> DATA
  JOB -- "archives, scores, live, site/" --> DATA
  DATA -- "its commit history, read only" --> PROV
  DATA -- "site/*.json over raw.githubusercontent.com" --> PAGE
```

`main` holds code only and deploys the page. `data` holds everything the jobs write and is the only thing
the two repositories share. Caudal reads its inputs from it and commits its forecasts back; hapi never
reads caudal's code. The hourly job takes its weather from Open-Meteo and the gauge's flow from USGS when it
runs, and only its checkpoint from the branch.

The model products on the `data` branch on 2027-01-01:

| Product | Points | Issued | State |
|---|---|---|---|
| `quantile_inflow_v2_s0` | the 11 scored reservoirs | daily since 2026-11-18 | scored, and compared with HEFS in the Lab |
| `quantile_inflow_v1_s0` | the 11 scored reservoirs | daily, 2026-11-15 to 2026-11-18 | stopped; its rows stay in the ledger, the Lab no longer shows it |
| `quantile_flow_hourly_v2_s0` | Hopland, Healdsburg, Guerneville | hourly since 2026-11-19 | drawn on the gauge's chart; scored at its gauges and compared with HEFS in the Lab |
| `quantile_flow_hourly_v1_s0` | Hopland, Healdsburg, Guerneville | hourly, 2026-11-18 to 2026-11-19 | stopped |

## One hourly run

```mermaid
sequenceDiagram
  participant A as archive.py
  participant W as weather.py
  participant F as ivt_field.py
  participant S as score.py
  participant L as live.py
  participant G as score_gauges.py
  participant B as site.py
  participant D as data branch
  A->>D: hefs_daily/, hefs_hourly/, nwps_forecast/, nwm_short_range/, nwm_medium_range/ (new issues only)
  W->>D: weather/ (a point only when its newest file is 5 h old)
  F->>D: ivt_gfs/, synoptic_gfs/ (a forecast cycle only when NOAA has posted a new one)
  S->>D: cdec_inflow/ refreshed, scores/inflow_daily.csv rewritten
  L->>D: live/(point).json rewritten (hourly flow, flood categories), gauge_obs/ appended, nwps_rating/ (a curve only when it changed)
  G->>D: scores/flood_peaks.csv rewritten, scores/flow_hourly/(day).csv for the last 3 days, scores/flood_chance.csv extended (after live.py, so it has the hour's readings)
  B->>D: site/index.json, site/points/(point).json, site/ivt.json rewritten
  Note over A,D: one commit per run; a run that changes nothing commits nothing
```

The archive step fetches eight sources at a time, 20 seconds each, and has six minutes; what it saved by then
is kept. The weather step has its own five-minute timeout and continues on error, so a stalled Open-Meteo hour loses
only the weather. The IVT field step has three minutes and the same rule, and so does the live step: a point
CDEC or the NWS does not answer for loses that point's hour. The page data and the commit run whenever the
run was not cancelled, so what was archived in an hour is committed even when a later script fails. The model job pushes to the same branch,
so a rejected push is tried twice more after a rebase.

## Where the data comes from

```mermaid
flowchart TB
  CNRFC["CNRFC HEFS ensembles<br/>daily for 34 points, hourly for the 17 gauges"] --> archive["archive.py"]
  NWPSF["NWPS official stage and flow forecast<br/>17 gauges"] --> archive
  NWM["National Water Model, short and medium range<br/>the river reach of each of the 17 gauges"] --> archive
  GFS["NOAA GFS on pressure levels, GRIB2<br/>northeast Pacific"] --> ivt["ivt_field.py"]
  OM["Open-Meteo: GFS, ECMWF, ICON, NBM<br/>precip, freezing level, GFS pressure levels for IVT"] --> weather["weather.py"]
  CDECD["CDEC sensor 76, daily<br/>11 scored reservoirs"] --> score["score.py"]
  CDECH["CDEC sensor 76, hourly<br/>15 reservoirs"] --> live["live.py"]
  NWPSO["NWPS observed series, gauge metadata, rating curve<br/>17 gauges"] --> live
  CAUDAL["caudal forecasts<br/>quantile CSV per issue"] --> score
  CAUDAL --> site
  archive --> score
  archive --> site["site.py"]
  weather --> site
  ivt --> site
  score --> site
  live --> gauges["score_gauges.py"]
  archive --> gauges
  CAUDAL --> gauges
  gauges --> site
  live --> site
  site --> page["app/: Forecast, Satellite and Lab tabs"]
```

| Folder on `data` | Written by | Content |
|---|---|---|
| `hefs_daily/`, `hefs_hourly/` | `archive.py` | HEFS ensembles as fetched, one gzip per point and issue |
| `nwps_forecast/` | `archive.py` | The NWS official stage and flow forecast for the gauges |
| `nwm_short_range/`, `nwm_medium_range/` | `archive.py` | The National Water Model at each gauge's river reach: 18 hours hourly, and 10 days with its members |
| `weather/` | `weather.py` | One derived file per point and fetch: hourly series per model, IVT and the rain at each sample point of the point's basin and their mean |
| `ivt_gfs/` | `ivt_field.py` | The GFS IVT field over the northeast Pacific, two components, one file per forecast cycle |
| `synoptic_gfs/` | `ivt_field.py` | GFS 500 hPa height, sea-level pressure, precipitable water and rain since hour 0 on the same box and hours, one file per forecast cycle; not read by the page yet |
| `cdec_inflow/` | `score.py` | Observed daily inflow, full record, refetched every run (CDEC revises) |
| `cdec_inflow_log/` | `score.py` | Each day's inflow as first published and every revision, with the time it was seen; rows are only added |
| `forecasts/<model>/<point>/` | caudal | Model quantile forecasts, one file per issue. 21 files of the 2026-11-18 issue were written twice that day, before their first forecast day; `provenance.py` lists them and fails on any other |
| `forcing/` | caudal | The daily forcing each issue used, extended run by run |
| `models/` | caudal | The checkpoint each model product loads when it issues |
| `scores/` | `score.py`, `score_gauges.py` | `inflow_daily.csv`: one row per scored forecast day, product, point and lead. `flood_peaks.csv`: one row per finished flood at a gauge, product and lead. `flow_hourly/<day>.csv`: one row per gauge, valid hour, lead and product; a day older than 3 days is final. `flood_chance.csv`: one row per gauge and day, the chance of flood the page gave and whether the river flooded; a row is written once |
| `live/` | `live.py` | The week's hourly flow per point and each gauge's flood categories in cfs |
| `gauge_obs/` | `live.py` | The gauges' observed flow and stage for good, one file per gauge and day; each value as first seen and every revision |
| `reservoir_ops/` | `live.py` | The week's hourly outflow and storage and the newest top of conservation per reservoir, from CDEC sensors 23, 15 and 94; rewritten every run, CDEC keeps the history |
| `nwps_rating/` | `live.py` | Each gauge's NWS rating curve (stage in ft against flow in cfs) as NWS gave it, a new file each time it changes; `site.py` turns a forecast flow into a stage with the newest |
| `site/` | `site.py` | The JSON the page reads: `index.json`, `points/<point>.json` and `ivt.json` |

## What the page draws from

```mermaid
flowchart LR
  IDX["site/index.json<br/>points and their flood status, record,<br/>scorecards, the gauge nearest to flooding"] --> MAP["rail: point picker, map and its legend;<br/>the page opens on that gauge"]
  IDX --> LAB["Lab: the record, HEFS against each model<br/>on the forecast-days both scored (chart and tables<br/>worded by site.py), scorecard by lead, by point"]
  PT["site/points/(point).json"] --> TILES["tiles: observed, hourly, HEFS, model, official peak,<br/>chance of flood at a gauge"]
  PT --> CHART["chart card, flow view: observed daily and hourly,<br/>HEFS fan, model fans, official forecast,<br/>flood categories at their flow where the chart reaches them.<br/>Stage view at a gauge: observed and official stage,<br/>flood categories as dashed levels"]
  PT --> WX["weather tiles and card: AR scale, precip, freezing level, IVT"]
  PT --> SKY["sky card: one GOES or radar loop at a time<br/>(images straight from NOAA, nothing built)"]
```

Each pane in `app/src/components/` draws one part of the file and knows nothing about hydrology: the weather
pane, for instance, draws whatever tiles and series `site.py` wrote, with their labels and colours.

## The pieces

| Piece | Holds |
|---|---|
| `points.py` | The 15 reservoirs and 17 gauges: names, coordinates, USGS ids |
| `archive.py` | Feeds (17 reservoir points, 17 gauges and their river reaches) and the fetch and save helpers the other scripts share; CDEC station per reservoir |
| `weather.py` | Open-Meteo fetch, IVT from the pressure levels, the basin rain of each point, the derived file |
| `basins.py` | Run by hand when the points change: the basin above each gauge, and above the USGS gauge below each dam, from the USGS NLDI, its area and up to 9 sample points inside it, written to `basins.json` on `main`, and its outline, thinned, to `outlines.json` for the map |
| `ivt_field.py` | NOAA's GRIB filter for GFS, a decoder for simple-packed GRIB2, the IVT field and the synoptic fields per forecast cycle |
| `ar_scale.py` | The atmospheric river scale of Ralph et al. (2019) on hourly IVT |
| `contract.py` | The rules a model forecast file and its manifest meet, and their check |
| `score.py` | Observations, fair CRPS, one quantile score for every product, 90% coverage, persistence and climatology baselines, leads 1 to 14 |
| `score_gauges.py` | The gauges' observed record as hourly medians, the finished floods in it, and each forecast's peak beside the observed one at 6, 24, 72 and 120 hours ahead; and every product's score hour by hour against persistence, at leads of 1 to 120 hours; and the chance of flood of each day beside what the river did |
| `retro.py` | Past HEFS issues from CNRFC's dated archive into a hindcast folder that `score.py` scores unchanged |
| `live.py` | Hourly flow and flood categories, read off the NWS rating curve; the curve itself, archived when it changes |
| `site.py` | Everything the page shows, as data: the fans, the tiles, a gauge's chance of flood, each point's colour on the map and the legend, the board of gauges nearest to flooding, a gauge's earlier official forecasts (the newest 12 issues of the last 7 days), the gauge the page opens on, the scorecards and HEFS against each model |
| `provenance.py` | The two rules of the record, never revise and before the outcome, checked from the `data` branch's git history |
| `app/` | Vite, React, Leaflet and uPlot; the map, one chart per point, the panes, the scorecards |
| `tests/` | One test file per script; the page has its own Vitest suite |
| `.github/workflows/archive.yml` | The hourly job; commits to `data` |
| `.github/workflows/pages.yml` | Builds and deploys the page on a push to `main` that touches `app/` |
| `.github/workflows/qc.yml` | On every pull request: ruff, pyright and pytest, and the page's tests and build |
| `.github/workflows/provenance.yml` | `provenance.py` once a day, and on a pull request that touches it; it cannot write |

## The contract with caudal

Files, not code. A forecast is `forecasts/<model>/<point>/<issue date>.csv` with columns `date`, `lead`, then
one column per quantile named `qNN` in increasing order (caudal writes `q05` to `q99`), in cfs, one row per
lead day counted from the issue date in the file name. `contract.py` states the rules and checks every file:
`score.py` leaves out one that breaks them and says so, scores the rest beside HEFS with no change to the
code, and `site.py` draws the newest good one beside the HEFS fan. An hourly forecast is the same file named
for its issue hour, `<YYYY-MM-DD>T<HH>Z.csv`, with `time` in place of `date` and one row per lead hour; it is
checked, drawn, and scored at the gauges by `score_gauges.py`. A product may carry
`forecasts/<model>/MODEL.json` naming the model, its commit and its checkpoint; caudal checks the same rules
before it writes, and one real issued file is the fixture that keeps the two checks equal.

## The hindcast

`retro.py` reads CNRFC's dated archive (`<YYYYMMDD>12_<group>_hefs_csv_daily.zip`, one zip per river group
and day, since January 2014) and writes each reservoir point's issue day and 14 leads to
`<folder>/hefs_daily/<point>/<YYYYMMDD>T120000Z.gz`, the layout `archive.py` saves. It reads only the start
of each zip, 32 to 128 KB of 1 to 3 MB. `python score.py <folder>` then scores it with the code that scores
the live record, and a model hindcast under `<folder>/forecasts/` is scored beside it.

The hindcast and the live record are never pooled. A live forecast reached the `data` branch before the day
it predicts; a hindcast has no such proof. The hindcast folder is ignored by git and the page does not read it.

## Limits to know about

- **History size.** Every run that changes something is committed, hourly, and git keeps all of it: about
  350 MB on 2026-12-29, growing about 8 MB a day. If the `data` branch nears 1 GB, the raw archives move to
  file storage and git keeps their checksums (issue #22).
- **A HEFS day is not a Pacific day.** A daily HEFS row stamped 12Z is the mean of the 24 hours before it,
  04:00 to 04:00 Pacific standard time. `score.py` pairs it with the day before its stamp, the Pacific day
  CDEC's value describes, which holds 20 of those 24 hours. Lead 1 is the day after the issue.
- **Observations are revised.** CDEC edits past values, so a score can change after the fact. Forecasts never do.
  The scores use the current values; `cdec_inflow_log/` and `gauge_obs/` keep what was first published and when
  each revision was seen, from 2026-11-18 on.
- **CDEC's hourly inflow is computed** from storage and release and is noisy. The page shows a centred
  24-hour mean, only at reservoirs whose hourly values over the week vary less than their mean (four of
  fifteen on 2026-11-16), and treats zero hours as missing, which is what CDEC writes when a component
  sensor is down. Even there the mean runs up to about 15% off CDEC's daily value.
- **The HEFS fan is hourly at a gauge and daily at a reservoir.** At a gauge it comes from the newest hourly
  file and starts the hour after the build; the hours before it are the past fans', so no hour is drawn twice.
  At a reservoir it is the daily file's 24-hour means, each drawn at 12Z of its day, as observed daily inflow is.
- **A release flag is a rule of thumb.** A reservoir's outflow tile is flagged when the mean of its newest 24
  hours is at least 1.5 times the mean of the 24 before and at least 500 cfs more (`RELEASE_RATIO`,
  `RELEASE_STEP` in `site.py`); means, because hourly outflow swings with power generation (Shasta, 300 to
  3,400 cfs within a day). The two numbers are first guesses, not tuned on past releases. Storage is flagged
  above the top of conservation CDEC publishes, which it posts two or three days late.
- **The chance of reaching the flood pool is a count at a constant outflow.** At McClure, Isabella, Kaweah
  and Success, where HEFS forecasts the flow CDEC measures, a reservoir below its top of conservation gets the
  share of HEFS members whose five-day inflow, less five days at the mean outflow of the newest 24 hours, is
  more than the space left. The operator will not hold the outflow constant, the five days start at the HEFS
  issue day and not now, and the count is not scored.
- **A gauge's chart opens in stage, and its bands there are flows read off the rating curve.** `site.py`
  gives each band of a gauge its quantiles in feet as well, from the newest curve in `nwps_rating/`; a flow
  past an end of the curve has no stage, so a band stops there (Guerneville's curve ends at 50 ft and
  101,000 cfs). The forecasts themselves are flows: nothing is scored in feet.
- **Flood categories are stages.** They are drawn in feet in a gauge's stage view. For the flow view, the
  text that says which category a flow reaches and the chance of flood, each category's flow is read off the
  gauge's NWS rating curve, the curve that
  turns the official stage forecast into flow; a category above the curve's top has no flow. The category
  flows NWPS gives are not used: on 2026-12-29 they differed from the curve by more than 10% at 4 of the 8
  gauges that have them (at SCPC1, 25,000 cfs for the moderate stage, where the curve gives 9,692).
- **HEFS and a model are compared like for like at four points.** The Lab's first table and its chart pool
  McClure, Isabella, Kaweah and Success, where HEFS's analysis matches the scored CDEC inflow. At Folsom,
  Millerton and New Melones, and less so at Oroville and Shasta, HEFS forecasts a flow nearer full natural flow
  (issue #30), so the all-points table says so and the by-point table marks them. Lake Mendocino and New
  Bullards Bar were not measured in that issue. The ratio has no interval yet: a row under 20 issue days is
  dimmed, and that is the only guard.
- **A model that stopped leaves the Lab.** A model with no issue in 14 days, the longest lead, is left out
  of the scorecards, the comparison and the headline. Its forecasts and its rows in the ledger stay.
- **At the gauges the baseline is persistence, and the leads are not like for like in age.** hapi's observed
  record at a gauge starts in October 2026, so there is no climatology to beat. A row takes the newest forecast
  known at least the lead before the hour: HEFS and the official forecast come once or twice a day, so at 1 and
  6 hours theirs is often half a day old, while a model issues every hour. One hour ahead persistence is
  nearly exact on a slow river, so a skill far below zero there says little. The official forecast is one
  value, scored by its absolute error beside the quantile score of the others. The National Water Model is
  archived only.
- **The intervals in the Lab's gauge tables are too narrow.** They resample whole valid days, which keeps the
  hours of one day together, but a storm lasts several days and its days are not independent.
- **No score for high water alone.** Picking hours by what was observed favours the forecast that always says
  high (Lerch et al. 2017, Statistical Science 32, 106-127). The flood peaks are the view of high water.
- **A flood peak error in feet carries the rating curve.** HEFS and the model forecast flow, read as a stage on
  the gauge's NWS rating curve, so their error in feet includes the curve's; the official forecast is issued in
  feet. The curve used is the one archived by the peak hour, and the oldest archived (2027-01-02) for a flood
  before that. The observed peak is the highest hourly median of the readings, which sits a little under the
  highest single reading on a fast river. An hour with one reading keeps it, bad or not. A model's peak is the
  peak of its median line, not the median of its possible peaks, so it has no range. A forecast is counted from
  the time hapi archived it (HEFS, official) or from its issue hour (a model).
- **The chance of flood is a count of HEFS members, not a calibrated probability.** It is the share of the
  newest hourly HEFS file's members that reach a category's flow in the five days after the page was built,
  about the span of the NWS official forecast; the file itself runs thirty days and a new one comes once or
  twice a day. `score_gauges.py` tests it: each day at 12Z the count is set beside whether the river reached the
  stage in the five days, and the Lab gives the share that flooded in each range of the chance. One flood counts
  on each of the five days before it, so those gauge-days are not independent and the table needs many floods
  before it says much. The official forecast beside it covers about 111 hours of the 120. A gauge whose
  categories lie above its rating curve has no chance.
- **Site address.** The page is served under the repository name, so a rename changes it.

## Not built yet

- Scoring HEFS against the flow it forecasts at the regulated basins (issue #30).
- An interval on the reservoirs' ratio of a model's score to HEFS's; the gauges' tables have one.
- The `MODEL.json` manifest itself, which caudal writes; hapi already reads it.
- A meteorology pane: the NWS forecast discussion and the official NWPS and CNRFC plots.
- A licence.
