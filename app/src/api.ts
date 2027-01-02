/** The site data: built by site.py every archive run and committed to the data branch. */
export const DATA_BASE: string =
  import.meta.env.VITE_DATA_BASE ?? 'https://raw.githubusercontent.com/sotarolab/hapi/data/data/site'

/** What a point wears on the map, and one entry of the map's legend: site.py chooses label, colour and shape. */
export interface Status { label: string; colour: string; shape: 'square' | 'circle'; faint?: boolean }
export interface Point {
  lid: string
  kind: 'reservoir' | 'gauge'
  name: string
  lat: number
  lon: number
  cdec?: string | null
  usgs?: string
  scored: boolean
  note?: string | null
  /** Absent in files built before site.py wrote it. */
  status?: Status
}
/** A band's quantiles in feet, for the stage view: each flow read off the gauge's rating curve by site.py
 *  (with_feet), null past an end of the curve. Absent at a reservoir and at a gauge with no curve. */
type Feet<K extends string> = Record<K, (number | null)[]>
export interface Fan { issued: string; dates: string[]; p05: number[]; p25: number[]; p50: number[]; p75: number[]; p95: number[]; ft?: Feet<'p05' | 'p25' | 'p50' | 'p75' | 'p95'> }
/** `dates` holds days for a daily product and hours (ISO, UTC) for an hourly one; `tile` is the model's tile as site.py worded it. */
export interface ModelFan { label?: string; issued: string; dates: string[]; tile?: WeatherTile; q05: number[]; q25: number[]; q50: number[]; q75: number[]; q95: number[]; ft?: Feet<'q05' | 'q25' | 'q50' | 'q75' | 'q95'> }
/** The week's hourly observed flow live.py fetched; stage only at the gauges. */
export interface Live { source: string; times: string[]; cfs: (number | null)[]; stage_ft: (number | null)[] | null }
/** An NWS flood category of a gauge; cfs is null where the rating curve does not reach the stage. */
export interface Alert { label: string; ft: number; cfs: number | null }
export interface Official { issued: string | null; times: string[]; stage_ft: (number | null)[]; flow_cfs: (number | null)[] }
/** The weather panel as site.py wrote it, ready to draw: every label, unit and colour (a CSS token name) is data. */
export interface WeatherTile { label: string; value: string; note: string; flag: 'warn' | 'danger' | null }
export interface WeatherSeries { label: string; colour: string; values: (number | null)[] }
export interface WeatherChart {
  id: string
  /** In view before the reader picks (site.py, weather_latest); absent in files built before it. */
  open?: boolean
  label: string
  unit: string
  digits: number
  series: WeatherSeries[]
  /** Hourly amounts drawn as bars hanging from the top, on their own scale. */
  bars?: WeatherSeries
  /** A reference level drawn across the chart. */
  line?: { value: number; label: string }
}
export interface Weather { issued: string; times: string[]; tiles: WeatherTile[]; charts: WeatherChart[]; note: string }
/** What one product said about the hours already past, at one lead: at each hour, the newest forecast made at
 *  least `lead` hours before it (site.py, past_forecasts). */
export interface PastFan { product: string; label?: string; lead: number; times: string[]; q05: number[]; q25: number[]; q50: number[]; q75: number[]; q95: number[]; ft?: Feet<'q05' | 'q25' | 'q50' | 'q75' | 'q95'> }
export interface Past { leads: { hours: number; label: string }[]; fans: PastFan[] }
export interface PointData extends Point {
  obs: [string, number][]
  /** A reservoir's fan is daily (dates are days); a gauge's is hourly, after the build time (dates are hours). */
  hefs: Fan | null
  /** Lines the flow chart draws beside the observed flow, each labelled and coloured by site.py (a CSS token):
   *  a reservoir's hourly outflow. Absent in files built before it. */
  lines?: { label: string; colour: string; times: string[]; values: (number | null)[] }[]
  /** The point's basin for the map: rings of [lat, lon] and the CSS token of the line (site.py, basin_shape).
   *  Absent in files built before it. */
  basin?: { rings: [number, number][][]; colour: string } | null
  /** The point's flow tiles as site.py worded them (gauge_tiles, reservoir_tiles); absent in files built before it. */
  tiles?: WeatherTile[]
  models: Record<string, ModelFan>
  official: Official | null
  /** Absent in files built before weather.py existed, null when nothing is archived for the point. */
  weather?: Weather | null
  live?: Live | null
  alerts?: Alert[]
  /** Gauges only: the chance of each flood category from the HEFS members, as a tile site.py worded. */
  flood?: { tiles: WeatherTile[] } | null
  /** Gauges only: the page in sentences (site.py, summary); null with nothing to say. */
  summary?: string | null
  /** Gauges only: the official forecast's archived issues, oldest first, each with the label and colour site.py
   *  gave it (official_history), and the sentences under the chart (chart_note). */
  official_history?: (Official & { label: string; colour: string })[]
  chart_note?: string
  /** Gauges only; absent in files built before site.py wrote it. */
  past?: Past | null
  /** Gauges only: its finished floods, each forecast's peak beside the observed one (site.py, floods_table). */
  floods?: WordedTable | null
}
export interface Cell {
  product: string
  lead?: number
  lid?: string
  n: number
  crps: number
  crps_persistence: number
  crps_climatology: number
  cov90: number
  thin: boolean
}
/** A table site.py worded: the page draws the cells as they are. `lid` makes a row's first cell pick its point. */
export interface WordedTable { label: string; note: string; columns: string[]; rows: { cells: string[]; thin: boolean; lid: string | null }[] }
/** HEFS against one model over the forecast-days both scored (site.py, versus); `x` is the chart's axis. */
export interface Versus { product: string; label: string; note: string; tables: WordedTable[]; x: number[]; x_label: string; chart: WeatherChart | null }
export interface Index {
  built: string
  record_start: string | null
  archive_days: number
  leads: number[]
  min_pairs: number
  points: Point[]
  /** The gauge nearest to flooding, where the page opens; null while every gauge is clear. */
  featured?: string | null
  legend?: { items: Status[]; note: string }
  /** Where flooding is nearest: a sentence over every gauge and a table of those near flooding, null while none is. */
  board?: { label: string; sentence: string; table: WordedTable | null }
  /** `versus` and `headline` are absent in files built before site.py wrote them. */
  scores: { by_lead: Cell[]; by_point: Cell[]; versus?: Versus[]; headline?: string; labels?: Record<string, string>; peaks?: WordedTable | null; gauges?: Versus[] }
}

async function getJson<T>(path: string, signal: AbortSignal): Promise<T> {
  const r = await fetch(`${DATA_BASE}/${path}`, { signal, cache: 'no-cache' })
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`)
  return (await r.json()) as T
}
import type { IvtField } from './lib/ivt'

export const api = {
  /** The IVT field for the map; absent until ivt_field.py has saved a forecast cycle. */
  ivt: (signal: AbortSignal) => getJson<IvtField>('ivt.json', signal),
  index: (signal: AbortSignal) => getJson<Index>('index.json', signal),
  point: (lid: string, signal: AbortSignal) => getJson<PointData>(`points/${lid}.json`, signal),
}
