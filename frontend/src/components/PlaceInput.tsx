import Autocomplete from '@mui/material/Autocomplete'
import TextField from '@mui/material/TextField'
import { useEffect, useState } from 'react'
import { searchPlaces, type Place } from '../api'

type Props = {
  label: string
  value: Place | null
  onChange: (place: Place | null) => void
}

const MIN_CHARS = 3

/** Place search with debounced suggestions. A place counts only once picked from the list. */
export default function PlaceInput({ label, value, onChange }: Props) {
  const [text, setText] = useState(value?.label ?? '')
  const [options, setOptions] = useState<Place[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    const q = text.trim()
    if (q.length < MIN_CHARS || q === value?.label) return
    const ctrl = new AbortController()
    const timer = setTimeout(() => {
      setLoading(true)
      searchPlaces(q, ctrl.signal)
        .then((results) => {
          setOptions(results)
          setError('')
        })
        .catch((e: Error) => {
          if (e.name !== 'AbortError') setError(e.message)
        })
        .finally(() => {
          if (!ctrl.signal.aborted) setLoading(false)
        })
    }, 300)
    return () => {
      clearTimeout(timer)
      ctrl.abort()
    }
  }, [text, value?.label])

  return (
    <Autocomplete
      value={value}
      inputValue={text}
      options={value && !options.includes(value) ? [value, ...options] : options}
      loading={loading}
      // The server already ranks matches; don't filter them again by the typed text.
      filterOptions={(x) => x}
      getOptionLabel={(p) => p.label}
      getOptionKey={(p) => `${p.lat},${p.lon}`}
      isOptionEqualToValue={(a, b) => a.lat === b.lat && a.lon === b.lon}
      noOptionsText={text.trim().length < MIN_CHARS ? `Type at least ${MIN_CHARS} letters` : 'No matches'}
      onChange={(_, place) => onChange(place)}
      onInputChange={(_, next, reason) => {
        setText(next)
        // Drop old suggestions at once, so Enter can't pick one from the previous query.
        if (reason === 'input') {
          setOptions([])
          setError('')
          if (value) onChange(null)
        }
      }}
      renderInput={(params) => (
        <TextField
          {...params}
          label={label}
          placeholder="City, address or lat, lon"
          error={Boolean(error)}
          helperText={error || undefined}
        />
      )}
    />
  )
}
