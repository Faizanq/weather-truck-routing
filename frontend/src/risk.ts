import type { RouteOption } from './api'

// Tuned for the dark navy theme: Low uses the green the Spotter Lens app uses for "good",
// Severe its coral, and No Travel a violet bright enough to read on navy.
export const LEVELS = [
  { level: 0, label: 'Low', color: '#14d29b', ink: '#061830' },
  { level: 1, label: 'Moderate', color: '#f2c94c', ink: '#061830' },
  { level: 2, label: 'High', color: '#f2994a', ink: '#061830' },
  { level: 3, label: 'Severe', color: '#f84960', ink: '#ffffff' },
  { level: 4, label: 'No Travel', color: '#b45cf0', ink: '#ffffff' },
] as const

export const NO_DATA_COLOR = '#6f8796'

export function levelColor(level: number | null | undefined): string {
  return level == null || level < 0 ? NO_DATA_COLOR : LEVELS[level].color
}

/** Text colour that stays readable on `levelColor(level)`. */
export function levelInk(level: number | null | undefined): string {
  return level == null || level < 0 ? '#ffffff' : LEVELS[level].ink
}

export function formatDuration(seconds: number): string {
  const total = Math.round(seconds / 60)
  const h = Math.floor(total / 60)
  const m = total % 60
  return h ? `${h} h ${m.toString().padStart(2, '0')} min` : `${m} min`
}

const timeFmt = new Intl.DateTimeFormat(undefined, { weekday: 'short', hour: 'numeric', minute: '2-digit' })

export function formatTime(iso: string | Date): string {
  return timeFmt.format(typeof iso === 'string' ? new Date(iso) : iso)
}

/** Route-card bar segments: the five levels, then miles with no forecast in grey. */
export function riskBar(s: RouteOption['summary']): { mi: number; color: string; label: string }[] {
  const miles = [s.low_mi, s.moderate_mi, s.high_mi, s.severe_mi, s.no_travel_mi]
  return [
    ...miles.map((mi, level) => ({ mi, color: LEVELS[level].color, label: LEVELS[level].label })),
    { mi: s.unknown_mi, color: NO_DATA_COLOR, label: 'No forecast' },
  ]
}

/** Where a truck on `route` is at epoch-ms `when`, clamped to the trip. */
export function positionAt(route: RouteOption, departureMs: number, when: number): [number, number] {
  return truckStateAt(route, departureMs, when).position
}

export type TruckState = {
  position: [number, number]
  /** Compass heading in degrees, 0 = north, clockwise. */
  heading: number
  /** Risk level of the checkpoint whose ETA is closest to `when`; null for no forecast. */
  level: number | null
  /** True once `when` is at or past the arrival time. */
  arrived: boolean
}

// Heading is measured across this much road on each side of the truck, so short
// kinks (ramps, last turns into a city) don't spin it.
const HEADING_SPAN_KM = 10

/** Position, heading and local risk of the truck at epoch-ms `when`, clamped to the trip. */
export function truckStateAt(route: RouteOption, departureMs: number, when: number): TruckState {
  const { geometry, elapsed_s: elapsed } = route
  const last = elapsed.length - 1
  const raw = (when - departureMs) / 1000
  const t = Math.min(Math.max(raw, 0), elapsed[last])
  let lo = 0
  let hi = last
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1
    if (elapsed[mid] <= t) lo = mid
    else hi = mid
  }
  const f = Math.min(Math.max((t - elapsed[lo]) / (elapsed[hi] - elapsed[lo] || 1), 0), 1)
  const [ax, ay] = geometry[lo]
  const [bx, by] = geometry[hi]
  const position: [number, number] = [ax + (bx - ax) * f, ay + (by - ay) * f]
  let back = lo
  while (back > 0 && distanceKm(geometry[back], position) < HEADING_SPAN_KM) back--
  let ahead = hi
  while (ahead < last && distanceKm(position, geometry[ahead]) < HEADING_SPAN_KM) ahead++
  return {
    position,
    heading: bearing(geometry[back], geometry[ahead]),
    level: stretchLevel(route, departureMs + t * 1000),
    arrived: raw >= elapsed[last],
  }
}

function distanceKm([lon1, lat1]: [number, number], [lon2, lat2]: [number, number]): number {
  const rad = Math.PI / 180
  const x = (lon2 - lon1) * rad * Math.cos(((lat1 + lat2) / 2) * rad)
  const y = (lat2 - lat1) * rad
  return Math.hypot(x, y) * 6371
}

export function bearing([lon1, lat1]: [number, number], [lon2, lat2]: [number, number]): number {
  const rad = Math.PI / 180
  const dLon = (lon2 - lon1) * rad
  const y = Math.sin(dLon) * Math.cos(lat2 * rad)
  const x = Math.cos(lat1 * rad) * Math.sin(lat2 * rad) - Math.sin(lat1 * rad) * Math.cos(lat2 * rad) * Math.cos(dLon)
  return (Math.atan2(y, x) / rad + 360) % 360
}

/**
 * Risk of the stretch the truck is on at `when`, scored the way the backend scores it:
 * the worse of the two checkpoints around it and any hazard found between them.
 * null only when nothing about the stretch is known.
 */
export function stretchLevel(route: RouteOption, when: number): number | null {
  const cps = route.checkpoints ?? []
  if (!cps.length) return null
  let i = 0
  while (i < cps.length - 1 && Date.parse(cps[i + 1].eta) <= when) i++
  const ends = i < cps.length - 1 && Date.parse(cps[i].eta) <= when ? [cps[i], cps[i + 1]] : [cps[i]]
  const known = ends.map((cp) => cp.level).filter((l): l is number => l != null)
  const hazard = (route.hazards ?? []).find((h) => h.from_mi === ends[0].mile && ends.length === 2)
  if (hazard) known.push(hazard.level)
  return known.length ? Math.max(...known) : null
}
