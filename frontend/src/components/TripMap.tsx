import Alert from '@mui/material/Alert'
import {
  LngLatBounds,
  Map as MapLibreMap,
  Marker,
  Popup,
  type ExpressionSpecification,
  type GeoJSONSource,
  type IControl,
  type LngLatLike,
  type MapLayerMouseEvent,
  setWorkerUrl,
} from 'maplibre-gl'
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url'
import type { FeatureCollection } from 'geojson'
import 'maplibre-gl/dist/maplibre-gl.css'
import { type MutableRefObject, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { Checkpoint, Plan, RouteOption, Stop } from '../api'
import { HEAT_COLOR, HEAT_OPACITY } from '../heat'
import { bearing, formatTime, levelColor, levelInk, truckStateAt } from '../risk'

// Vite's dependency bundling breaks MapLibre's default worker path; point it at the shipped file.
setWorkerUrl(workerUrl)

// Dark blue basemap, to sit with the navy UI.
const STYLE_URL = 'https://tiles.openfreemap.org/styles/fiord'
/** Where `route` leaves `pin`'s box on screen (grown by half the truck), walking from the
 * origin (`fromStart`) or back from the destination: the point, the travel heading there, and
 * the trip clock (s) when the truck passes it. Null if the pin is not on the map yet. */
function exitFrom(m: MapLibreMap, route: RouteOption, pin: Marker | undefined, fromStart: boolean) {
  if (!pin) return null
  const box = pin.getElement().getBoundingClientRect()
  const origin = m.getContainer().getBoundingClientRect()
  const left = box.left - origin.left - TRUCK_HALF_PX
  const right = box.right - origin.left + TRUCK_HALF_PX
  const top = box.top - origin.top - TRUCK_HALF_PX
  const bottom = box.bottom - origin.top + TRUCK_HALF_PX
  const outside = (c: [number, number]) => {
    const q = m.project(c)
    return q.x < left || q.x > right || q.y < top || q.y > bottom
  }
  const g = route.geometry
  const clock = route.elapsed_s
  const n = g.length
  const at = (i: number) => (fromStart ? i : n - 1 - i)
  for (let k = 1; k < n; k++) {
    const ia = at(k - 1)
    const ib = at(k)
    const a = g[ia] as [number, number]
    const b = g[ib] as [number, number]
    if (!outside(b)) continue
    let f = 0
    if (!outside(a)) {
      // Bisect for the exit point on this segment.
      let lo = 0
      let hi = 1
      for (let it = 0; it < 20; it++) {
        const mid = (lo + hi) / 2
        if (outside([a[0] + (b[0] - a[0]) * mid, a[1] + (b[1] - a[1]) * mid])) hi = mid
        else lo = mid
      }
      f = hi
    }
    const position: [number, number] = [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f]
    return {
      position,
      heading: fromStart ? bearing(a, b) : bearing(b, a),
      t: clock[ia] + (clock[ib] - clock[ia]) * f,
    }
  }
  return null // the whole route is under the pin
}

/** Half the truck icon's length: how far its centre must stay from a pin's box. */
const TRUCK_HALF_PX = 22

/** +/- buttons that zoom around a point we choose (the truck), styled like MapLibre's own. */
class TruckZoomControl implements IControl {
  private box?: HTMLDivElement
  private zoomBy: (delta: number) => void
  constructor(zoomBy: (delta: number) => void) {
    this.zoomBy = zoomBy
  }
  onAdd(): HTMLElement {
    this.box = document.createElement('div')
    this.box.className = 'maplibregl-ctrl maplibregl-ctrl-group'
    for (const [cls, label, delta] of [['maplibregl-ctrl-zoom-in', 'Zoom in', 1], ['maplibregl-ctrl-zoom-out', 'Zoom out', -1]] as const) {
      const b = document.createElement('button')
      b.type = 'button'
      b.className = cls
      b.title = label
      b.setAttribute('aria-label', label)
      b.innerHTML = '<span class="maplibregl-ctrl-icon" aria-hidden="true"></span>'
      b.addEventListener('click', () => this.zoomBy(delta))
      this.box.appendChild(b)
    }
    return this.box
  }
  onRemove(): void {
    this.box?.remove()
  }
}

const EMPTY: FeatureCollection = { type: 'FeatureCollection', features: [] }

type Props = {
  plan: Plan | null
  selected: number
  hour: number
  /** Filled in by the map: places the truck at an hour, synchronously, for 60 fps playback. */
  moveTruckRef: MutableRefObject<((hour: number) => void) | null>
  showHeatmap: boolean
  onSelectRoute: (id: number) => void
  focus: { checkpoint: Checkpoint } | null
}

export default function TripMap({ plan, selected, hour, moveTruckRef, showHeatmap, onSelectRoute, focus }: Props) {
  // The forecast is hourly: the heatmap changes once per hour even while the truck glides.
  const heatHour = Math.min(Math.floor(hour), plan ? plan.heatmap.hours : 0)
  const stopMarkers = useRef<Marker[]>([])
  const container = useRef<HTMLDivElement>(null)
  const map = useRef<MapLibreMap | null>(null)
  const ready = useRef<Promise<void> | null>(null)
  const truck = useRef<Marker | null>(null)
  const zoomAnchor = useRef<LngLatLike | null>(null)
  const endpoints = useRef<Marker[]>([])
  const selectRef = useRef(onSelectRoute)
  const [mapError, setMapError] = useState('')
  useEffect(() => {
    selectRef.current = onSelectRoute
  }, [onSelectRoute])

  // Create the map once.
  useEffect(() => {
    const m = new MapLibreMap({
      container: container.current!,
      style: STYLE_URL,
      center: [-96, 38.5],
      zoom: 3.6,
      attributionControl: { compact: true },
    })
    // Zoom (buttons and wheel) around the truck once there is one, so it stays in view;
    // around the map centre or the pointer before a plan exists.
    const around = (fallback: LngLatLike) => zoomAnchor.current ?? fallback
    m.addControl(new TruckZoomControl((delta) => m.easeTo({ zoom: m.getZoom() + delta, around: around(m.getCenter()) })), 'top-right')
    m.scrollZoom.disable()
    m.getCanvasContainer().addEventListener(
      'wheel',
      (e) => {
        e.preventDefault()
        const px = e.deltaMode === 1 ? e.deltaY * 40 : e.deltaY // lines to pixels
        const zoom = Math.min(m.getMaxZoom(), Math.max(m.getMinZoom(), m.getZoom() - px / 300))
        m.easeTo({ zoom, around: around(m.unproject([e.offsetX, e.offsetY])), duration: 0 })
      },
      { passive: false },
    )
    map.current = m
    let loaded = false
    m.on('error', () => {
      if (!loaded) setMapError('The base map could not load. Routes and results are still listed on the left.')
    })
    ready.current = new Promise((resolve) =>
      m.on('load', () => {
        loaded = true
        setMapError('')
        addLayers(m, selectRef)
        resolve()
      }),
    )
    return () => m.remove()
  }, [])

  // New plan: load data, fit to it.
  useEffect(() => {
    const m = map.current
    if (!m || !ready.current) return
    ready.current.then(() => {
      const heat = m.getSource('heat') as GeoJSONSource
      m.removeFeatureState({ source: 'heat' })
      endpoints.current.forEach((mk) => mk.remove())
      endpoints.current = []
      if (!plan) {
        heat.setData(EMPTY)
        ;(m.getSource('routes') as GeoJSONSource).setData(EMPTY)
        ;(m.getSource('checkpoints') as GeoJSONSource).setData(EMPTY)
        return
      }
      heat.setData(heatFeatures(plan))
      m.setPaintProperty('heat', 'circle-radius', heatRadius(plan))
      for (const [place, kind] of [[plan.origin, 'origin'], [plan.destination, 'destination']] as const) {
        endpoints.current.push(
          new Marker({ element: pinElement(place.label, kind), anchor: 'bottom' })
            .setLngLat([place.lon, place.lat])
            .setPopup(new Popup({ offset: 30 }).setText(place.label))
            .addTo(m),
        )
      }
      const bounds = new LngLatBounds()
      plan.routes.forEach((r) => r.geometry.forEach((c) => bounds.extend(c)))
      m.fitBounds(bounds, { padding: { top: 60, bottom: 120, left: 60, right: 60 }, duration: 800 })
    })
  }, [plan])

  // Route selection: restyle lines and swap checkpoints.
  useEffect(() => {
    const m = map.current
    if (!m || !ready.current || !plan) return
    ready.current.then(() => {
      ;(m.getSource('routes') as GeoJSONSource).setData(routeFeatures(plan, selected))
      ;(m.getSource('checkpoints') as GeoJSONSource).setData(checkpointFeatures(plan, selected))
    })
  }, [plan, selected])

  // Slider, heatmap: one feature-state write per cell, no data reload.
  useEffect(() => {
    const m = map.current
    if (!m || !ready.current) return
    ready.current.then(() => {
      m.setLayoutProperty('heat', 'visibility', showHeatmap && plan ? 'visible' : 'none')
      if (!plan || !showHeatmap) return
      plan.heatmap.risk.forEach((row, id) => m.setFeatureState({ source: 'heat', id }, { level: row[heatHour] }))
    })
  }, [plan, heatHour, showHeatmap])

  // Driver stops on the selected route.
  useEffect(() => {
    const m = map.current
    if (!m || !ready.current) return
    ready.current.then(() => {
      stopMarkers.current.forEach((mk) => mk.remove())
      stopMarkers.current = (plan?.routes[selected].stops ?? []).map((s) =>
        new Marker({ element: stopElement(s), anchor: 'bottom', offset: [0, -8] })
          .setLngLat([s.lon, s.lat])
          .setPopup(
            new Popup({ offset: 40 }).setText(
              stopDetail(s),
            ),
          )
          .addTo(m),
      )
    })
  }, [plan, selected])

  // Slider, truck: where the truck on the selected route is at that hour. Playback calls
  // this every animation frame through `moveTruck`, without a React render in between.
  const loaded = useRef(false)
  const latest = useRef({ plan, selected, hour })
  useLayoutEffect(() => {
    latest.current = { plan, selected, hour }
  })
  const placeTruck = useCallback((h: number) => {
    const m = map.current
    const { plan: p, selected: sel } = latest.current
    if (!m || !loaded.current) return
    if (!p) {
      truck.current?.remove()
      truck.current = null
      return
    }
    const when = Date.parse(p.heatmap.start) + h * 3_600_000
    const state = truckStateAt(p.routes[sel], Date.parse(p.departure), when)
    if (!truck.current) {
      // 'map' alignment: the truck turns with the road and stays aligned when the map rotates.
      // Sub-pixel positioning: without it the marker snaps to whole pixels and stutters.
      truck.current = new Marker({ element: truckElement(), rotationAlignment: 'map', pitchAlignment: 'map', subpixelPositioning: true })
        .setLngLat(state.position)
        .addTo(m)
    }
    // Near either end the pin covers the road. While the truck is on the stretch of road
    // under a pin (parked at the origin, waiting there, just leaving, arriving, arrived), show
    // it where that stretch leaves the pin's box, facing along the road. It then leaves from
    // there and stops there, with no jump. Recomputed when the view changes (see below).
    let position = state.position
    let heading = state.heading
    const route = p.routes[sel]
    const t = (when - Date.parse(p.departure)) / 1000
    const atStart = exitFrom(m, route, endpoints.current[0], true)
    const atEnd = exitFrom(m, route, endpoints.current[1], false)
    // Zoom anchor: the truck while it drives; the pin while it is parked at one, since its
    // spot there depends on zoom and zooming around it would slide it off the pin.
    zoomAnchor.current = state.position
    if (atStart && atEnd && atStart.t >= atEnd.t) {
      // The whole route fits under the pins at this zoom: nothing to slide to.
    } else if (atStart && t <= atStart.t) {
      ;({ position, heading } = atStart)
      zoomAnchor.current = [p.origin.lon, p.origin.lat]
    } else if (atEnd && t >= atEnd.t) {
      ;({ position, heading } = atEnd)
      zoomAnchor.current = [p.destination.lon, p.destination.lat]
    }
    truck.current.setLngLat(position).setRotation(heading)
    const el = truck.current.getElement()
    el.style.setProperty('--risk', levelColor(state.level))
    el.classList.toggle('truck-arrived', state.arrived)
    el.setAttribute('aria-label', state.arrived ? 'Truck arrived at the destination' : 'Truck position at the selected hour')
  }, [])
  // Parked at a pin, the truck's spot depends on zoom: re-place it when the view changes.
  useEffect(() => {
    const m = map.current
    if (!m) return
    const onZoom = () => placeTruck(latest.current.hour)
    m.on('moveend', onZoom)
    return () => {
      m.off('moveend', onZoom)
    }
  }, [placeTruck])

  useEffect(() => {
    moveTruckRef.current = placeTruck
    return () => {
      moveTruckRef.current = null
    }
  }, [moveTruckRef, placeTruck])
  // New plan or route: put the truck where the slider is. (During playback the slider moves it.)
  useEffect(() => {
    ready.current?.then(() => {
      loaded.current = true
      placeTruck(latest.current.hour)
    })
  }, [plan, selected, placeTruck])

  useEffect(() => {
    const m = map.current
    if (!focus || !m) return
    const { lon, lat } = focus.checkpoint
    m.easeTo({ center: [lon, lat], zoom: Math.max(m.getZoom(), 8) })
  }, [focus])

  return (
    <>
      <div ref={container} className="map" />
      {mapError && (
        <Alert severity="error" sx={{ position: 'absolute', top: 16, left: 16, right: 16, zIndex: 2 }}>
          {mapError}
        </Alert>
      )}
    </>
  )
}

function addLayers(m: MapLibreMap, selectRef: { current: (id: number) => void }) {
  m.addSource('heat', { type: 'geojson', data: EMPTY })
  m.addSource('routes', { type: 'geojson', data: EMPTY })
  m.addSource('checkpoints', { type: 'geojson', data: EMPTY })

  // The heatmap sits below the basemap's labels so place names stay readable over it.
  const firstLabel = m.getStyle().layers.find((l: { type: string }) => l.type === 'symbol')?.id

  m.addLayer(
    {
      id: 'heat', type: 'circle', source: 'heat',
      paint: { 'circle-blur': 0.6, 'circle-radius': 10, 'circle-color': HEAT_COLOR, 'circle-opacity': HEAT_OPACITY },
    },
    firstLabel,
  )
  m.addLayer({
    id: 'route-casing', type: 'line', source: 'routes',
    layout: { 'line-cap': 'round', 'line-join': 'round', 'line-sort-key': ['get', 'order'] },
    paint: { 'line-color': '#061830', 'line-width': ['case', ['get', 'selected'], 9, 6] },
  })
  m.addLayer({
    id: 'route-line', type: 'line', source: 'routes',
    layout: { 'line-cap': 'round', 'line-join': 'round', 'line-sort-key': ['get', 'order'] },
    paint: {
      'line-color': ['case', ['get', 'selected'], '#40e0d0', '#7d97a6'],
      'line-width': ['case', ['get', 'selected'], 5, 3],
      'line-opacity': ['case', ['get', 'selected'], 1, 0.75],
    },
  })
  m.addLayer({
    id: 'checkpoints', type: 'circle', source: 'checkpoints',
    paint: {
      'circle-radius': ['interpolate', ['linear'], ['zoom'], 4, 4, 10, 8],
      'circle-color': ['get', 'color'],
      'circle-stroke-color': '#061830',
      'circle-stroke-width': 1.5,
    },
  })

  m.on('click', 'route-line', (e: MapLayerMouseEvent) => {
    const id = e.features?.[0]?.properties?.id
    if (typeof id === 'number') selectRef.current(id)
  })
  for (const layer of ['route-line', 'checkpoints']) {
    m.on('mouseenter', layer, () => (m.getCanvas().style.cursor = 'pointer'))
    m.on('mouseleave', layer, () => (m.getCanvas().style.cursor = ''))
  }

  // Hover shows details on desktop; a tap pins them, which is the only option on touch screens.
  const hover = new Popup({ closeButton: false, offset: 10, maxWidth: '260px' })
  const pinned = new Popup({ offset: 10, maxWidth: '260px' })
  const checkpointAt = (e: MapLayerMouseEvent) => {
    const f = e.features?.[0]
    return f ? (JSON.parse(f.properties.data as string) as Checkpoint) : null
  }
  // A stop badge sits on the road over a checkpoint dot; its own popup wins there.
  const onStop = (e: MapLayerMouseEvent) => (e.originalEvent.target as Element | null)?.closest?.('.stop') != null
  m.on('mousemove', 'checkpoints', (e: MapLayerMouseEvent) => {
    if (onStop(e)) return void hover.remove()
    const cp = checkpointAt(e)
    if (cp && !pinned.isOpen()) hover.setLngLat([cp.lon, cp.lat]).setDOMContent(checkpointPopup(cp)).addTo(m)
  })
  m.on('mouseleave', 'checkpoints', () => hover.remove())
  m.on('click', 'checkpoints', (e: MapLayerMouseEvent) => {
    const cp = checkpointAt(e)
    if (!cp || onStop(e)) return
    hover.remove()
    pinned.setLngLat([cp.lon, cp.lat]).setDOMContent(checkpointPopup(cp)).addTo(m)
  })
}

const PIN_SVG =
  '<svg viewBox="0 0 24 32" width="28" height="37" aria-hidden="true">' +
  '<path d="M12 31s10-11.2 10-19A10 10 0 0 0 2 12c0 7.8 10 19 10 19z" fill="currentColor" stroke="#061830" stroke-width="1.5"/>' +
  '<circle cx="12" cy="12" r="4.2" fill="#fff"/></svg>'

// Top-down tractor-trailer, nose pointing north; the marker rotates it to the road heading.
const TRUCK_SVG =
  '<svg viewBox="0 0 24 64" width="18" height="48" aria-hidden="true">' +
  // trailer: brushed-aluminium box with roof ribs
  '<defs><linearGradient id="trailer" x1="0" x2="1"><stop offset="0" stop-color="#9fb3bf"/><stop offset=".5" stop-color="#eef4f6"/><stop offset="1" stop-color="#9fb3bf"/></linearGradient>' +
  '<linearGradient id="cab" x1="0" x2="1"><stop offset="0" stop-color="#20b2aa"/><stop offset=".5" stop-color="#5ff0e0"/><stop offset="1" stop-color="#20b2aa"/></linearGradient></defs>' +
  '<rect x="3" y="21" width="18" height="41" rx="1.5" fill="url(#trailer)" stroke="#061830" stroke-width="1"/>' +
  '<path d="M5 27h14M5 33h14M5 39h14M5 45h14M5 51h14M5 57h14" stroke="#7d97a6" stroke-width=".6"/>' +
  // fifth-wheel coupling
  '<rect x="10" y="17.5" width="4" height="4" fill="#061830"/>' +
  // cab: turquoise body, dark windscreen, mirrors
  '<path d="M4.5 6.5Q4.5 2 9 2h6q4.5 0 4.5 4.5V18H4.5z" fill="url(#cab)" stroke="#061830" stroke-width="1"/>' +
  '<path d="M6.5 5.2Q7 3.6 9 3.6h6q2 0 2.5 1.6l-.6 3.2H7.1z" fill="#0d1e2d"/>' +
  '<rect x="1.6" y="6.5" width="2.4" height="1.4" rx=".5" fill="#061830"/><rect x="20" y="6.5" width="2.4" height="1.4" rx=".5" fill="#061830"/>' +
  // headlights
  '<rect x="5.6" y="1.6" width="2.6" height="1" rx=".4" fill="#fff6c2"/><rect x="15.8" y="1.6" width="2.6" height="1" rx=".4" fill="#fff6c2"/>' +
  '</svg>'

/** Map pin with a short place name beside it: green at the origin, coral at the destination. */
function pinElement(label: string, kind: 'origin' | 'destination'): HTMLElement {
  const el = document.createElement('div')
  el.className = `pin pin-${kind}`
  const body = document.createElement('div')
  body.className = 'pin-body'
  body.innerHTML = PIN_SVG
  const name = document.createElement('span')
  name.className = 'pin-label'
  name.textContent = label.split(',')[0]
  body.append(name)
  el.append(body)
  return el
}

/** The truck, with a halo in the risk colour of the weather it is driving through. */
const MOON_SVG =
  '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="currentColor" d="M20.5 14.6A8.5 8.5 0 0 1 9.4 3.5a8.5 8.5 0 1 0 11.1 11.1Z"/></svg>'
const CUP_SVG =
  '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="currentColor" d="M4 8h12v6a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5V8Zm12 1h1.5a2.5 2.5 0 0 1 0 5H16v-2h1.5a.5.5 0 0 0 0-1H16V9ZM3 20h14v1.5H3V20ZM8 2.5c.8.9.8 2 0 3M11 2.5c.8.9.8 2 0 3" stroke="currentColor" stroke-width="1.2"/></svg>'

const CLOUD_SVG =
  '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="currentColor" d="M7 18a5 5 0 0 1-.6-9.96A6 6 0 0 1 18 9a4.5 4.5 0 0 1-.5 9H7Z"/><path stroke="currentColor" stroke-width="1.8" stroke-linecap="round" d="M9 20.5l-1 2M13 20.5l-1 2"/></svg>'

const hoursBetween = (a: string, b: string) => Math.round((Date.parse(b) - Date.parse(a)) / 3_600_000)

/** What a stop is, in a few words: "Rest 10 h", "Break 30 min", "Weather 7 h + rest". */
function stopLabel(s: Stop): string {
  if (s.kind === 'break') return s.reason === 'weather' ? 'Break 30 min · weather' : 'Break 30 min'
  if (s.kind === 'rest') {
    if (s.reason === 'weather') return 'Rest 10 h · sits out weather'
    return s.reason === 'time' ? 'Rest 10 h · early' : 'Rest 10 h'
  }
  const weather = hoursBetween(s.start, s.weather_until ?? s.end)
  return s.weather_until && s.weather_until < s.end ? `Weather ${weather} h + rest` : `Weather wait ${weather} h`
}

/** Popup text: why the truck stops there and until when. */
function stopDetail(s: Stop): string {
  const at = `Mile ${s.mile}, ${formatTime(s.start)}`
  if (s.kind === 'break')
    return s.reason === 'weather'
      ? `${at}: 30-minute break, taken here so No Travel weather ahead passes first. Back on the road ${formatTime(s.end)}.`
      : `${at}: 30-minute break, required after 8 h of driving. Back on the road ${formatTime(s.end)}.`
  if (s.kind === 'rest')
    return s.reason === 'weather'
      ? `${at}: the required 10-hour rest, taken here before the 11-hour limit: driving on would meet ${avoided(s)}, which passes while the driver sleeps. Back on the road ${formatTime(s.end)}.`
      : s.reason === 'time'
        ? `${at}: the required 10-hour rest, taken before the 11-hour limit so it also counts as the 30-minute break, which gets the trip in sooner. Not for weather. Back on the road ${formatTime(s.end)}.`
        : `${at}: the required 10-hour rest (11-hour driving limit), not for weather. Back on the road ${formatTime(s.end)}.`
  const clears = s.weather_until ?? s.end
  const rest = clears < s.end ? ` Already stopped, the driver takes the 10-hour rest here too.` : ''
  return `${at}: waiting for ${avoided(s)} to clear (${formatTime(clears)}).${rest} Back on the road ${formatTime(s.end)}.`
}

/** "High weather near mile 640": what a weather stop keeps the truck out of. */
function avoided(s: Stop): string {
  if (s.avoids_mile == null) return 'weather ahead'
  const what = s.avoids === 'no forecast' ? 'a stretch with no forecast' : `${s.avoids} weather`
  return `${what} near mile ${Math.round(s.avoids_mile)}`
}

/** Labelled callout for a driver stop, standing just above the road so the checkpoint stays visible. */
function stopElement(s: Stop): HTMLElement {
  const el = document.createElement('div')
  el.className = `stop stop-${s.kind}`
  el.setAttribute('role', 'img')
  el.setAttribute('aria-label', stopLabel(s))
  const body = document.createElement('div')
  body.className = 'stop-body'
  const icon = s.kind === 'rest' ? MOON_SVG : s.kind === 'break' ? CUP_SVG : CLOUD_SVG
  body.innerHTML = `${icon}<span>${stopLabel(s)}</span>`
  el.append(body)
  return el
}

function truckElement(): HTMLElement {
  const el = document.createElement('div')
  el.className = 'truck'
  el.innerHTML = '<div class="truck-body"><span class="truck-halo"></span>' + TRUCK_SVG + '</div>'
  el.setAttribute('role', 'img')
  el.setAttribute('aria-label', 'Truck position at the selected hour')
  return el
}

function checkpointPopup(cp: Checkpoint): HTMLElement {
  const el = document.createElement('div')
  el.className = 'cp-popup'
  const title = document.createElement('strong')
  title.textContent = `Mile ${cp.mile} · ${formatTime(cp.eta)}`
  const chip = document.createElement('span')
  chip.className = 'chip'
  chip.style.background = levelColor(cp.level)
  chip.style.color = levelInk(cp.level)
  chip.textContent = cp.label
  el.append(title, chip)
  if (cp.level != null) {
    const rows = [
      `Wind ${cp.wind_mph} mph${cp.gust_mph != null ? ` (gusts ${cp.gust_mph})` : ''}`,
      `Rain ${cp.rain_in_hr} in/hr · Snow ${cp.snow_in_hr} in/hr`,
      ...cp.reasons,
    ]
    for (const text of rows) {
      const p = document.createElement('div')
      p.textContent = text
      el.append(p)
    }
  }
  return el
}

function heatFeatures(plan: Plan): FeatureCollection {
  return {
    type: 'FeatureCollection',
    features: plan.heatmap.points.map((coord, i) => ({
      type: 'Feature',
      id: i,
      geometry: { type: 'Point', coordinates: coord },
      properties: {},
    })),
  }
}

/**
 * Radius that just covers one grid cell (half its diagonal) at every zoom.
 * Pixels per metre double with each zoom level, hence the base-2 exponential.
 */
function heatRadius(plan: Plan): ExpressionSpecification {
  const lats = [...new Set(plan.heatmap.points.map((p) => p[1]))].sort((a, b) => a - b)
  let step = Infinity
  for (let i = 1; i < lats.length; i++) step = Math.min(step, lats[i] - lats[i - 1])
  if (!Number.isFinite(step)) step = 0.2
  // Half the cell diagonal, a little more so blurred edges meet.
  const meters = step * 111_320 * 0.8
  const midLat = lats[Math.floor(lats.length / 2)] ?? 40
  // MapLibre's world is 512 px wide at zoom 0.
  const metersPerPixelZ0 = 78_271.52 * Math.cos((midLat * Math.PI) / 180)
  const r0 = meters / metersPerPixelZ0
  return ['interpolate', ['exponential', 2], ['zoom'], 0, r0, 22, r0 * 2 ** 22]
}

function routeFeatures(plan: Plan, selected: number): FeatureCollection {
  return {
    type: 'FeatureCollection',
    features: plan.routes.map((r) => ({
      type: 'Feature',
      geometry: { type: 'LineString', coordinates: r.geometry },
      properties: { id: r.id, selected: r.id === selected, order: r.id === selected ? 1 : 0 },
    })),
  }
}

function checkpointFeatures(plan: Plan, selected: number): FeatureCollection {
  return {
    type: 'FeatureCollection',
    features: plan.routes[selected].checkpoints.map((cp) => ({
      type: 'Feature',
      geometry: { type: 'Point', coordinates: [cp.lon, cp.lat] },
      properties: { color: levelColor(cp.level), data: JSON.stringify(cp) },
    })),
  }
}
