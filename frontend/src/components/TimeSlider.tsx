import PauseRounded from '@mui/icons-material/PauseRounded'
import PlayArrowRounded from '@mui/icons-material/PlayArrowRounded'
import Box from '@mui/material/Box'
import Chip from '@mui/material/Chip'
import FormControlLabel from '@mui/material/FormControlLabel'
import IconButton from '@mui/material/IconButton'
import Paper from '@mui/material/Paper'
import Slider from '@mui/material/Slider'
import Stack from '@mui/material/Stack'
import Switch from '@mui/material/Switch'
import Typography from '@mui/material/Typography'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { Stop } from '../api'
import { LEVELS, NO_DATA_COLOR, formatTime } from '../risk'

type Props = {
  start: string
  hours: number
  hour: number
  onHour: (h: number) => void
  /** Every animation frame while playing, and on every scrub: moves the truck. */
  onFrame: (h: number) => void
  showHeatmap: boolean
  onToggle: (show: boolean) => void
  /** Selected route's arrival time (ISO); past it the truck is parked at the destination. */
  arrival: string
  /** Selected route's driver stops, to say when the truck is resting. */
  stops: Stop[]
}

// Playback speed: simulated hours per real second. Time advances every frame, so the truck
// glides along the road; the heatmap steps once per forecast hour.
const HOURS_PER_SECOND = 2.5
const RENDER_EVERY_MS = 100

export default function TimeSlider({ start, hours, hour, onHour, onFrame, showHeatmap, onToggle, arrival, stops }: Props) {
  const [playing, setPlaying] = useState(false)
  // The timeline is the trip: it ends when the selected route's truck arrives. Weather after
  // that changes nothing for the driver. (Capped by the forecast the plan carries.)
  const arrivalHour = (Date.parse(arrival) - Date.parse(start)) / 3_600_000
  const end = Math.max(0.25, Math.min(hours, arrivalHour))
  const running = playing && hour < end

  // Switching to a shorter route: keep the slider inside its trip.
  useEffect(() => {
    if (hour > end) {
      onHour(end)
      onFrame(end)
    }
  }, [hour, end, onHour, onFrame])

  // Latest values for the animation loop, which runs once per playback, not once per frame.
  const live = useRef({ hour, end, onHour, onFrame })
  useLayoutEffect(() => {
    live.current = { hour, end, onHour, onFrame }
  })

  useEffect(() => {
    if (!running) return
    let last: number | null = null
    let lastRender = 0
    let cur = live.current.hour
    let frame = requestAnimationFrame(function step(now) {
      const { end: stop, onHour: set, onFrame: move } = live.current
      // Frame-to-frame time, so a slow or skipped frame never moves time backwards.
      const dt = last === null ? 0 : Math.max(0, now - last) / 1000
      last = now
      cur = Math.min(stop, cur + dt * HOURS_PER_SECOND)
      move(cur) // the truck, every frame
      const done = cur >= stop
      // The rest of the UI (clock, slider thumb, heatmap) at about 10 Hz is plenty.
      if (done || now - lastRender >= RENDER_EVERY_MS) {
        lastRender = now
        set(cur)
      }
      if (!done) frame = requestAnimationFrame(step)
      else setPlaying(false)
    })
    return () => cancelAnimationFrame(frame)
  }, [running])

  function togglePlay() {
    if (!running && hour >= end) {
      onHour(0)
      onFrame(0)
    }
    setPlaying(!running)
  }

  const tick = end > 72 ? 24 : end > 24 ? 6 : end > 8 ? 2 : 1
  const marks = [
    ...Array.from({ length: Math.floor(end / tick) + 1 }, (_, i) => ({ value: i * tick, label: `${i * tick} h` })).filter(
      (m) => end - m.value >= tick / 2,
    ),
    { value: end, label: 'Arrive' },
  ]
  const nowMs = Date.parse(start) + hour * 3_600_000
  const stop = stops.find((s) => Date.parse(s.start) <= nowMs && nowMs < Date.parse(s.end))

  const at = (h: number) => new Date(Date.parse(start) + h * 3_600_000)
  return (
    <Paper
      elevation={3}
      // Phones: a bar under the map. Wider screens: floats over the bottom of the map.
      sx={{ position: { xs: 'static', md: 'absolute' }, left: 16, right: 16, bottom: 24, zIndex: 2, borderRadius: { xs: 0, md: 2 }, px: { xs: 1.5, md: 2 }, py: 1.25, display: 'flex', gap: { xs: 1.25, md: 2 }, alignItems: 'center' }}
    >
      <IconButton onClick={togglePlay} aria-label={running ? 'Pause' : 'Play'} sx={{ bgcolor: 'primary.main', color: 'primary.contrastText', '&:hover': { bgcolor: 'primary.dark' } }}>
        {running ? <PauseRounded /> : <PlayArrowRounded />}
      </IconButton>
      <Stack sx={{ flex: 1, minWidth: 0 }}>
        <Stack direction="row" sx={{ alignItems: 'baseline', flexWrap: 'wrap', columnGap: 1.25 }}>
          {/* Fixed widths and fixed-width digits: the clock ticks without shifting the chip. */}
          <Typography sx={{ fontWeight: 700, fontVariantNumeric: 'tabular-nums', width: '5.2em', whiteSpace: 'nowrap' }}>
            {formatTime(at(hour))}
          </Typography>
          <Typography variant="body2" color="text.secondary" sx={{ fontVariantNumeric: 'tabular-nums', width: '10.5em', whiteSpace: 'nowrap' }}>
            +{Math.floor(hour)} h from departure
          </Typography>
          {stop && (
            <Chip
              size="small"
              color="info"
              label={stopStatus(stop, nowMs)}
              sx={{ fontWeight: 700 }}
            />
          )}
          {at(hour).getTime() >= Date.parse(arrival) && (
            <Chip size="small" color="success" label={`Arrived ${formatTime(arrival)}`} sx={{ fontWeight: 700 }} />
          )}
          <FormControlLabel
            sx={{ ml: 'auto', mr: 0 }}
            control={<Switch size="small" checked={showHeatmap} onChange={(e) => onToggle(e.target.checked)} />}
            label={<Typography variant="body2">Weather heatmap</Typography>}
          />
        </Stack>
        <Slider
          size="small"
          min={0}
          max={end}
          step={0.25}
          marks={marks}
          value={hour}
          onChange={(_, v) => {
            setPlaying(false)
            onHour(v as number)
            onFrame(v as number)
          }}
          valueLabelDisplay="auto"
          valueLabelFormat={(h) => formatTime(at(h))}
          aria-label="Forecast hour"
          getAriaValueText={(h) => `${h} hours after departure`}
          sx={{ mx: 1, width: 'auto', '& .MuiSlider-markLabel': { fontSize: 11 } }}
        />
        <Stack direction="row" sx={{ flexWrap: 'wrap', columnGap: 1.5, rowGap: 0.25, mt: 1.5 }}>
          {[...LEVELS, { level: -1, label: 'No forecast', color: NO_DATA_COLOR }].map((l) => (
            <Stack key={l.level} direction="row" spacing={0.5} sx={{ alignItems: 'center' }}>
              <Box sx={{ width: 10, height: 10, borderRadius: 0.5, bgcolor: l.color }} />
              <Typography variant="caption" color="text.secondary">{l.label}</Typography>
            </Stack>
          ))}
        </Stack>
      </Stack>
    </Paper>
  )
}

/** What the parked driver is doing right now, and until when. */
function stopStatus(stop: Stop, nowMs: number): string {
  if (stop.kind === 'break')
    return stop.reason === 'weather'
      ? `30-min break, timed so weather ahead passes; back on the road ${formatTime(stop.end)}`
      : `Required 30-min break, back on the road ${formatTime(stop.end)}`
  const near = stop.avoids_mile != null ? `${stop.avoids} near mile ${Math.round(stop.avoids_mile)}` : 'weather ahead'
  if (stop.kind === 'rest') {
    if (stop.reason === 'weather') return `10-h rest taken early: ${near} passes meanwhile; back on the road ${formatTime(stop.end)}`
    if (stop.reason === 'time') return `10-h rest taken early (also covers the break); back on the road ${formatTime(stop.end)}`
    return `Required 10-h rest (11-h driving limit), back on the road ${formatTime(stop.end)}`
  }
  const clears = Date.parse(stop.weather_until ?? stop.end)
  if (nowMs < clears) return `Waiting for ${near} to clear, ${formatTime(new Date(clears).toISOString())}`
  return `Weather has cleared; finishing the required 10-h rest, back on the road ${formatTime(stop.end)}`
}
