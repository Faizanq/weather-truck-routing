export type Place = { label: string; lat: number; lon: number }

export type Checkpoint = {
  mile: number
  lat: number
  lon: number
  eta: string
  level: number | null
  label: string
  wind_mph?: number
  gust_mph?: number | null
  rain_in_hr?: number
  snow_in_hr?: number
  reasons: string[]
  /** Miles between the checkpoint and where its forecast was read; 0 when read on the spot. */
  forecast_offset_mi: number
}

export type RouteSummary = {
  no_travel_mi: number
  severe_mi: number
  high_mi: number
  moderate_mi: number
  low_mi: number
  unknown_mi: number
  average_risk: number
  /** null when nothing on the route has a forecast. */
  worst_level: number | null
}

/** Weather between two checkpoints that is worse than both of them. */
export type Hazard = { from_mi: number; to_mi: number; level: number; label: string; reasons: string[] }

export type RouteOption = {
  id: number
  name: string
  source: string
  distance_mi: number
  duration_s: number
  arrival: string
  recommended: boolean
  summary: RouteSummary
  geometry: [number, number][]
  elapsed_s: number[]
  checkpoints: Checkpoint[]
  hazards: Hazard[]
  /** Pure driving time; duration_s adds the driver's required stops. */
  driving_s: number
  stops: Stop[]
}

/** A driver stop: legal 30-min break or 10-h rest, or waiting for No Travel ahead to clear. */
export type Stop = {
  kind: 'break' | 'rest' | 'weather'
  mile: number
  lat: number
  lon: number
  start: string
  end: string
  /** Weather stops: when No Travel ahead clears. A later `end` means the driver rests on after it. */
  weather_until: string | null
  /** 'law': required here by the driving clocks. 'weather': placed or lengthened so the truck
   * misses the weather in `avoids`. 'time': a rest taken early because it then also covers the
   * 30-min break, for an earlier arrival. */
  reason: 'law' | 'weather' | 'time'
  /** Weather stops: where driving on instead would meet it, and what it is. */
  avoids_mile: number | null
  avoids: 'No Travel' | 'Severe' | 'no forecast' | 'High' | null
}

/** A later departure that avoids Severe and No Travel weather, if one exists within 24 h. */
export type Hold = { delay_h: number; departure: string; route: number; high_mi: number; message: string }

export type Heatmap = {
  start: string
  hours: number
  points: [number, number][]
  risk: number[][]
}

export type Plan = {
  origin: Place
  destination: Place
  departure: string
  load_lb: number
  interval_mi: number
  weather_source: string
  recommended: number
  verdict: { status: 'go' | 'caution' | 'delay' | 'unknown'; message: string }
  notes: string[]
  hold: Hold | null
  routes: RouteOption[]
  heatmap: Heatmap
}

export type PlanRequest = {
  origin: Place
  destination: Place
  departure: string
  load_lb: number
  interval_mi: 10 | 25 | 50
  weather: 'live' | 'demo'
}

const BASE = import.meta.env.VITE_API_BASE ?? ''

async function parse<T>(resp: Response): Promise<T> {
  const body: unknown = await resp.json().catch(() => undefined)
  if (!resp.ok) throw new Error(errorMessage(body) || `Request failed (${resp.status})`)
  if (body === undefined) throw new Error(`Unexpected response from the server (${resp.status})`)
  return body as T
}

function errorMessage(body: unknown): string {
  if (!body || typeof body !== 'object') return ''
  const record = body as Record<string, unknown>
  if (typeof record.detail === 'string') return record.detail
  return Object.entries(record)
    .map(([field, value]) => `${field.replace('_', ' ')}: ${Array.isArray(value) ? value.join(' ') : JSON.stringify(value)}`)
    .join('; ')
}

export async function searchPlaces(q: string, signal?: AbortSignal): Promise<Place[]> {
  const resp = await fetch(`${BASE}/api/geocode?q=${encodeURIComponent(q)}`, { signal })
  return (await parse<{ results: Place[] }>(resp)).results
}

const PLAN_TIMEOUT_MS = 70_000

export async function planTrip(req: PlanRequest, signal?: AbortSignal): Promise<Plan> {
  const timeout = AbortSignal.timeout(PLAN_TIMEOUT_MS)
  try {
    const resp = await fetch(`${BASE}/api/plan`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(req),
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    })
    return await parse<Plan>(resp)
  } catch (e) {
    if (timeout.aborted) throw new Error('The routing services took too long to answer. Try again in a minute.')
    throw e
  }
}
