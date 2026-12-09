import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Card from '@mui/material/Card'
import CardActionArea from '@mui/material/CardActionArea'
import Chip from '@mui/material/Chip'
import Stack from '@mui/material/Stack'
import Table from '@mui/material/Table'
import TableBody from '@mui/material/TableBody'
import TableCell from '@mui/material/TableCell'
import TableHead from '@mui/material/TableHead'
import TableRow from '@mui/material/TableRow'
import Typography from '@mui/material/Typography'
import type { Checkpoint, Plan, RouteOption } from '../api'
import { LEVELS, formatDuration, formatTime, levelColor, levelInk, riskBar } from '../risk'

type Props = {
  plan: Plan
  selected: number
  onSelect: (id: number) => void
  onFocus: (cp: Checkpoint) => void
}

const VERDICT_SEVERITY = { go: 'success', caution: 'warning', delay: 'error', unknown: 'warning' } as const

export default function RoutePanel({ plan, selected, onSelect, onFocus }: Props) {
  const route = plan.routes[selected]
  return (
    <Stack spacing={1.5} sx={{ mt: 2 }}>
      <Alert severity={VERDICT_SEVERITY[plan.verdict.status]} variant="filled">
        {plan.verdict.message}
      </Alert>
      {plan.hold && (
        <Alert severity="info" variant="outlined">
          {plan.hold.message} Depart {formatTime(plan.hold.departure)}
          {plan.hold.high_mi > 0 ? ` (still ${plan.hold.high_mi} mi of High).` : '.'}
        </Alert>
      )}
      {plan.weather_source !== 'open-meteo' && (
        <Alert severity="info" variant="outlined">Demo storm: synthetic weather, not a real forecast.</Alert>
      )}
      {plan.notes.map((note) => (
        <Alert key={note} severity="info" variant="outlined">{note}</Alert>
      ))}
      {!route.recommended && route.summary.worst_level != null && route.summary.worst_level >= 2 && (
        <Alert severity={route.summary.worst_level >= 3 ? 'error' : 'warning'} variant="outlined">
          You are viewing {route.name}, not the recommended route. It has {LEVELS[route.summary.worst_level].label} weather.
        </Alert>
      )}
      {route.hazards.filter((h) => h.level >= 2).map((h) => (
        <Alert key={h.from_mi} severity={h.level >= 3 ? 'error' : 'warning'} variant="outlined">
          {route.name}, between mile {h.from_mi} and {h.to_mi}: {h.label}
          {h.reasons.length > 0 && ` (${h.reasons.join(', ')})`}. Worse than the checkpoints on either side.
        </Alert>
      ))}
      <Stack component="ul" spacing={1} sx={{ listStyle: 'none', p: 0, m: 0 }}>
        {plan.routes.map((r) => (
          <li key={r.id}>
            <RouteCard route={r} active={r.id === selected} onSelect={() => onSelect(r.id)} />
          </li>
        ))}
      </Stack>
      <Typography variant="h2" component="h3" sx={{ pt: 1 }}>
        {route.name} checkpoints{' '}
        <Typography component="span" variant="body2" color="text.secondary">every {plan.interval_mi} mi</Typography>
      </Typography>
      <Box sx={{ overflowX: 'auto', mx: { xs: -2, sm: 0 } }}>
      <Table size="small" aria-label={`${route.name} checkpoints`} sx={{ '& th, & td': { whiteSpace: 'nowrap', px: { xs: 1, sm: 2 } } }}>
        <TableHead>
          <TableRow>
            <TableCell align="right">Mile</TableCell>
            <TableCell>ETA</TableCell>
            <TableCell>Risk</TableCell>
            <TableCell align="right">Wind</TableCell>
            <TableCell align="right">Rain / snow</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {route.checkpoints.map((cp) => (
            <TableRow
              key={cp.mile}
              hover
              tabIndex={0}
              title={cp.reasons.join(', ')}
              onClick={() => onFocus(cp)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault()
                  onFocus(cp)
                }
              }}
              sx={{ cursor: 'pointer', '&:focus-visible': { outline: 2, outlineColor: 'primary.main', outlineOffset: -2 } }}
            >
              <TableCell align="right" sx={{ fontVariantNumeric: 'tabular-nums' }}>{cp.mile}</TableCell>
              <TableCell sx={{ whiteSpace: 'nowrap' }}>{formatTime(cp.eta)}</TableCell>
              <TableCell>
                <RiskChip level={cp.level} label={cp.label} />
                {cp.forecast_offset_mi > 0 && (
                  <Typography component="span" variant="caption" color="text.secondary" sx={{ ml: 0.5 }} title="Forecast read this far from the checkpoint">
                    ±{cp.forecast_offset_mi} mi
                  </Typography>
                )}
              </TableCell>
              <TableCell align="right" sx={{ fontVariantNumeric: 'tabular-nums' }}>
                {cp.wind_mph != null ? `${Math.round(cp.wind_mph)} mph` : '—'}
              </TableCell>
              <TableCell align="right" sx={{ fontVariantNumeric: 'tabular-nums' }}>
                {cp.rain_in_hr != null ? `${cp.rain_in_hr} / ${cp.snow_in_hr} in` : '—'}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      </Box>
    </Stack>
  )
}

export function RiskChip({ level, label }: { level: number | null; label: string }) {
  return (
    <Chip
      label={label}
      size="small"
      sx={{ bgcolor: levelColor(level), color: levelInk(level), fontWeight: 700, height: 20, fontSize: 11 }}
    />
  )
}

function RouteCard({ route, active, onSelect }: { route: RouteOption; active: boolean; onSelect: () => void }) {
  const s = route.summary
  const bar = riskBar(s)
  return (
    <Card
      variant="outlined"
      sx={{ borderColor: active ? 'primary.main' : 'divider', boxShadow: active ? (t) => `0 0 0 1px ${t.palette.primary.main}` : 'none' }}
    >
      <CardActionArea onClick={onSelect} aria-pressed={active} sx={{ p: 1.5 }}>
        <Stack spacing={0.75}>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
            <Typography sx={{ fontWeight: 700 }}>{route.name}</Typography>
            {route.recommended && <Chip label="Recommended" color="primary" size="small" />}
            {route.source !== 'valhalla' && <Chip label="car routing" size="small" variant="outlined" />}
          </Stack>
          <Stack direction="row" sx={{ flexWrap: 'wrap', columnGap: 1.5, rowGap: 0.25, fontVariantNumeric: 'tabular-nums' }}>
            <Typography variant="body2">{route.distance_mi.toLocaleString()} mi</Typography>
            <Typography variant="body2">{formatDuration(route.duration_s)}</Typography>
            <Typography variant="body2">arrive {formatTime(route.arrival)}</Typography>
          </Stack>
          {route.stops.length > 0 && (
            <Typography variant="caption" color="text.secondary" sx={{ fontVariantNumeric: 'tabular-nums' }}>
              {formatDuration(route.driving_s)} driving + {stopSummary(route.stops)}
            </Typography>
          )}
          <Box role="img" aria-label={riskLabel(bar)} sx={{ display: 'flex', height: 8, borderRadius: 1, overflow: 'hidden', bgcolor: 'rgba(255,255,255,0.08)' }}>
            {bar.map((b) => (b.mi > 0 ? <Box key={b.label} sx={{ flexGrow: b.mi, bgcolor: b.color }} /> : null))}
          </Box>
          <Stack direction="row" sx={{ flexWrap: 'wrap', columnGap: 1.5, rowGap: 0.25 }}>
            {[
              `No Travel ${s.no_travel_mi} mi`,
              `Severe ${s.severe_mi} mi`,
              `High ${s.high_mi} mi`,
              ...(s.unknown_mi > 0 ? [`No forecast ${s.unknown_mi} mi`] : []),
              `Avg risk ${s.average_risk.toFixed(2)}`,
            ].map((t) => (
              <Typography key={t} variant="caption" color="text.secondary">{t}</Typography>
            ))}
          </Stack>
        </Stack>
      </CardActionArea>
    </Card>
  )
}

function riskLabel(bar: { mi: number; label: string }[]): string {
  return bar
    .filter((b) => b.mi > 0)
    .map((b) => `${b.label} ${b.mi} mi`)
    .join(', ')
}

/** "6 h weather wait, 10 h rest, 2 × 30 min break" */
function stopSummary(stops: RouteOption['stops']): string {
  const count = (k: string) => stops.filter((x) => x.kind === k).length
  const part = (n: number, what: string) => (n === 0 ? null : n === 1 ? what : `${n} × ${what}`)
  const waitH = stops
    .filter((x) => x.kind === 'weather')
    .reduce((h, x) => h + Math.round((Date.parse(x.weather_until ?? x.end) - Date.parse(x.start)) / 3_600_000), 0)
  const restInWait = stops.some((x) => x.kind === 'weather' && x.weather_until != null && x.weather_until < x.end)
  return [
    waitH ? `${waitH} h weather wait${restInWait ? ' (rest taken there)' : ''}` : null,
    part(count('rest'), '10 h rest'),
    part(count('break'), '30 min break'),
  ]
    .filter(Boolean)
    .join(', ')
}
