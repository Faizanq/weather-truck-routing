import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import CircularProgress from '@mui/material/CircularProgress'
import Paper from '@mui/material/Paper'
import Typography from '@mui/material/Typography'
import { useCallback, useRef, useState } from 'react'
import { planTrip, type Checkpoint, type Plan, type PlanRequest } from './api'
import RoutePanel from './components/RoutePanel'
import TimeSlider from './components/TimeSlider'
import TripForm from './components/TripForm'
import TripMap from './components/TripMap'

export default function App() {
  const [plan, setPlan] = useState<Plan | null>(null)
  const [selected, setSelected] = useState(0)
  const [hour, setHour] = useState(0)
  // Per-frame truck moves bypass React: the slider calls this, the map fills it in.
  const moveTruck = useRef<((hour: number) => void) | null>(null)
  const [showHeatmap, setShowHeatmap] = useState(true)
  // Wrapped so re-clicking the same checkpoint still re-centres the map.
  const [focus, setFocus] = useState<{ checkpoint: Checkpoint } | null>(null)
  const focusCheckpoint = useCallback((checkpoint: Checkpoint) => setFocus({ checkpoint }), [])
  const [planNo, setPlanNo] = useState(0)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const inflight = useRef<AbortController | null>(null)

  const submit = useCallback(async (req: PlanRequest) => {
    inflight.current?.abort()
    const ctrl = new AbortController()
    inflight.current = ctrl
    setLoading(true)
    setError('')
    // Never leave an old answer on screen next to new inputs, while loading or after a failure.
    setPlan(null)
    try {
      const result = await planTrip(req, ctrl.signal)
      setPlan(result)
      setPlanNo((n) => n + 1)
      setSelected(result.recommended)
      setHour(0)
      setFocus(null)
    } catch (e) {
      if ((e as Error).name !== 'AbortError') setError((e as Error).message)
    } finally {
      if (inflight.current === ctrl) setLoading(false)
    }
  }, [])

  return (
    <Box
      sx={{
        display: 'grid',
        gridTemplateColumns: { xs: '1fr', md: '420px 1fr' },
        // Phones: map and slider on top (they are the answer), form and results below.
        gridTemplateRows: { xs: 'auto auto', md: '100vh' },
        height: { md: '100vh' },
      }}
    >
      <Paper component="aside" square elevation={0} sx={{ order: { xs: 2, md: 1 }, overflowY: 'auto', p: { xs: 2, md: 2.5 }, borderRight: { md: 1 }, borderColor: 'divider' }}>
        <Box component="header" sx={{ mb: 2 }}>
          <Typography variant="h1">Weather-aware truck routing</Typography>
          <Typography variant="body2" color="text.secondary">
            Three route options, weather at the truck's arrival time, safest pick first.
          </Typography>
        </Box>
        <TripForm loading={loading} onSubmit={submit} />
        {error && (
          <Alert severity="error" sx={{ mt: 2 }}>
            {error}
          </Alert>
        )}
        {plan && <RoutePanel plan={plan} selected={selected} onSelect={setSelected} onFocus={focusCheckpoint} />}
      </Paper>
      <Box component="main" sx={{ order: { xs: 1, md: 2 }, position: 'relative', minWidth: 0, height: { md: '100%' } }}>
        <Box sx={{ position: { xs: 'relative', md: 'static' }, height: { xs: '50vh', md: 'auto' } }}>
          <TripMap plan={plan} selected={selected} hour={hour} moveTruckRef={moveTruck} showHeatmap={showHeatmap} onSelectRoute={setSelected} focus={focus} />
        {loading && (
          <Paper
            elevation={3}
            aria-live="polite"
            sx={{ position: 'absolute', top: 16, left: '50%', transform: 'translateX(-50%)', zIndex: 2, px: 2, py: 1, borderRadius: 5, display: 'flex', gap: 1, alignItems: 'center' }}
          >
            <CircularProgress size={16} /> <Typography variant="body2">Finding routes and forecasts…</Typography>
          </Paper>
        )}
        </Box>
        {plan && (
          <TimeSlider
            key={planNo}
            start={plan.heatmap.start}
            hours={plan.heatmap.hours}
            hour={hour}
            onHour={setHour}
            onFrame={(h) => moveTruck.current?.(h)}
            showHeatmap={showHeatmap}
            onToggle={setShowHeatmap}
            arrival={plan.routes[selected].arrival}
            stops={plan.routes[selected].stops}
          />
        )}
      </Box>
    </Box>
  )
}
