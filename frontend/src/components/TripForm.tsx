import Button from '@mui/material/Button'
import Stack from '@mui/material/Stack'
import TextField from '@mui/material/TextField'
import ToggleButton from '@mui/material/ToggleButton'
import ToggleButtonGroup from '@mui/material/ToggleButtonGroup'
import Tooltip from '@mui/material/Tooltip'
import Typography from '@mui/material/Typography'
import { useState, type FormEvent, type ReactNode } from 'react'
import type { Place, PlanRequest } from '../api'
import { DateTimePicker } from '@mui/x-date-pickers/DateTimePicker'
import dayjs, { type Dayjs } from 'dayjs'
import PlaceInput from './PlaceInput'

const DEFAULT_ORIGIN: Place = { label: 'Chicago, Illinois, US', lat: 41.8755, lon: -87.6244 }
const DEFAULT_DESTINATION: Place = { label: 'Denver, Colorado, US', lat: 39.7392, lon: -104.9849 }
const MAX_LOAD_LB = 80_000
// Same window the API accepts: from the current hour to 7 days out (the forecast horizon).
const MAX_DAYS_AHEAD = 7

type Props = { loading: boolean; onSubmit: (req: PlanRequest) => void }

export default function TripForm({ loading, onSubmit }: Props) {
  const [origin, setOrigin] = useState<Place | null>(DEFAULT_ORIGIN)
  const [destination, setDestination] = useState<Place | null>(DEFAULT_DESTINATION)
  const [departure, setDeparture] = useState<Dayjs | null>(() => dayjs().add(1, 'hour').startOf('hour'))
  const [departureError, setDepartureError] = useState(false)
  const [load, setLoad] = useState('38000')
  const [intervalMi, setIntervalMi] = useState<10 | 25 | 50>(25)
  const [weather, setWeather] = useState<'live' | 'demo'>('live')

  const loadLb = Number(load)
  const loadError = load === '' || !Number.isFinite(loadLb) || loadLb < 0 || loadLb > MAX_LOAD_LB
  const valid = origin && destination && departure?.isValid() && !departureError && !loadError

  function submit(e: FormEvent) {
    e.preventDefault()
    if (!valid || !departure) return
    onSubmit({
      origin,
      destination,
      departure: departure.toISOString(),
      load_lb: loadLb,
      interval_mi: intervalMi,
      weather,
    })
  }

  return (
    <Stack component="form" spacing={2} onSubmit={submit} noValidate>
      <PlaceInput label="Origin" value={origin} onChange={setOrigin} />
      <PlaceInput label="Destination" value={destination} onChange={setDestination} />
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={{ xs: 2, sm: 1.5 }}>
        <DateTimePicker
          label="Departure"
          value={departure}
          onChange={setDeparture}
          onError={(reason) => setDepartureError(reason != null)}
          minDateTime={dayjs().startOf('hour')}
          maxDateTime={dayjs().add(MAX_DAYS_AHEAD, 'day')}
          timeSteps={{ minutes: 15 }}
          slotProps={{
            textField: {
              required: true,
              size: 'small',
              helperText: departureError ? `Within the next ${MAX_DAYS_AHEAD} days` : undefined,
            },
          }}
          sx={{ flex: 1 }}
        />
        <TextField
          label="Load (lb)"
          type="number"
          value={load}
          onChange={(e) => setLoad(e.target.value)}
          error={loadError}
          helperText={loadError ? `0 to ${MAX_LOAD_LB.toLocaleString()}` : undefined}
          required
          sx={{ flex: { xs: '1 1 auto', sm: '0 0 130px' } }}
          slotProps={{ htmlInput: { min: 0, max: MAX_LOAD_LB, inputMode: 'numeric' } }}
        />
      </Stack>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={{ xs: 2, sm: 1.5 }}>
        <Choice label="Weather every">
          <ToggleButtonGroup
            exclusive
            fullWidth
            size="small"
            color="primary"
            value={intervalMi}
            onChange={(_, v: 10 | 25 | 50 | null) => v && setIntervalMi(v)}
            aria-label="Weather sampling interval"
          >
            {([10, 25, 50] as const).map((n) => (
              <ToggleButton key={n} value={n}>{n} mi</ToggleButton>
            ))}
          </ToggleButtonGroup>
        </Choice>
        <Choice label="Forecast">
          <ToggleButtonGroup
            exclusive
            fullWidth
            size="small"
            color="primary"
            value={weather}
            onChange={(_, v: 'live' | 'demo' | null) => v && setWeather(v)}
            aria-label="Forecast source"
          >
            <ToggleButton value="live">
              <Tooltip title="Open-Meteo hourly forecast"><span>Live</span></Tooltip>
            </ToggleButton>
            <ToggleButton value="demo">
              <Tooltip title="Synthetic storm on the direct line, to show every risk level"><span>Demo storm</span></Tooltip>
            </ToggleButton>
          </ToggleButtonGroup>
        </Choice>
      </Stack>
      <Button type="submit" variant="contained" size="large" disabled={!valid} loading={loading} loadingPosition="start">
        {loading ? 'Planning…' : 'Find safest route'}
      </Button>
    </Stack>
  )
}

function Choice({ label, children }: { label: string; children: ReactNode }) {
  return (
    <Stack spacing={0.5} sx={{ flex: 1, minWidth: 0 }}>
      <Typography variant="caption" color="text.secondary">{label}</Typography>
      {children}
    </Stack>
  )
}
