import '@fontsource/dm-sans/400.css'
import '@fontsource/dm-sans/500.css'
import '@fontsource/dm-sans/700.css'
import { createTheme } from '@mui/material/styles'

/**
 * Dark navy theme after Spotter's own products (spotter.ai, Lens): navy surfaces, turquoise
 * accent, DM Sans. One place for colour, type and spacing, on MUI's 8 px grid.
 */
const NAVY = { page: '#0d1e2d', panel: '#04283c', raised: '#043344', field: '#265e6e', ink: '#061830' }
const TEAL = { main: '#40e0d0', dark: '#20b2aa', deep: '#008080' }

export const theme = createTheme({
  palette: {
    mode: 'dark',
    primary: { main: TEAL.main, dark: TEAL.dark, contrastText: NAVY.ink },
    secondary: { main: '#f84960' },
    success: { main: '#14d29b', contrastText: NAVY.ink },
    error: { main: '#ff7979' },
    warning: { main: '#f2c94c', contrastText: NAVY.ink },
    info: { main: TEAL.main },
    background: { default: NAVY.page, paper: NAVY.panel },
    text: { primary: '#f4f7f8', secondary: '#d0dade' },
    divider: 'rgba(255, 255, 255, 0.08)',
  },
  shape: { borderRadius: 8 },
  typography: {
    fontFamily: "'DM Sans', system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif",
    fontSize: 14,
    h1: { fontSize: 20, fontWeight: 700, letterSpacing: '-0.01em' },
    h2: { fontSize: 15, fontWeight: 700 },
    button: { textTransform: 'none', fontWeight: 700 },
  },
  components: {
    MuiPaper: { styleOverrides: { root: { backgroundImage: 'none' } } },
    MuiTextField: { defaultProps: { size: 'small', fullWidth: true } },
    MuiOutlinedInput: {
      styleOverrides: {
        root: { backgroundColor: 'rgba(38, 94, 110, 0.35)' },
        notchedOutline: { borderColor: 'rgba(255, 255, 255, 0.12)' },
      },
    },
    MuiToggleButton: {
      styleOverrides: {
        root: {
          paddingBlock: 5,
          paddingInline: 10,
          whiteSpace: 'nowrap',
          color: '#e6edf0',
          borderColor: 'rgba(255, 255, 255, 0.2)',
          // Selected = solid turquoise with navy text (about 11:1 contrast), not tinted text on a tint.
          '&.Mui-selected, &.Mui-selected:hover': { backgroundColor: TEAL.main, color: NAVY.ink },
        },
      },
    },
    MuiInputLabel: { styleOverrides: { root: { color: '#d5dfe4' } } },
    MuiFormHelperText: { styleOverrides: { root: { color: '#d5dfe4' } } },
    MuiCard: { styleOverrides: { root: { backgroundColor: NAVY.raised } } },
    MuiTableCell: {
      styleOverrides: {
        root: { paddingBlock: 6, paddingInline: 8, borderColor: 'rgba(255, 255, 255, 0.08)' },
        head: { backgroundColor: NAVY.panel, color: '#f4f7f8', fontWeight: 700 },
      },
    },
    MuiAlert: { styleOverrides: { filled: { fontWeight: 600 } } },
  },
})
