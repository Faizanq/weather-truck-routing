import Box from '@mui/material/Box'
import CircularProgress from '@mui/material/CircularProgress'
import Paper from '@mui/material/Paper'
import Typography from '@mui/material/Typography'

/** Dimmed overlay over the map until the base style and its first tiles are in. */
export default function MapLoading() {
  return (
    <Box
      role="status"
      aria-live="polite"
      sx={{ position: 'absolute', inset: 0, zIndex: 2, display: 'grid', placeItems: 'center', bgcolor: 'rgb(10 22 38 / 0.55)', backdropFilter: 'blur(2px)' }}
    >
      <Paper elevation={3} sx={{ px: 2.5, py: 1.5, borderRadius: 5, display: 'flex', gap: 1.5, alignItems: 'center' }}>
        <CircularProgress size={18} />
        <Typography variant="body2">Loading map…</Typography>
      </Paper>
    </Box>
  )
}
