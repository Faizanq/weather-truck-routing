// Safety invariant: dangerous or unknown conditions are never shown as safe.
// Each test came from an adversarial review and failed before its fix.
import { createExpression } from '@maplibre/maplibre-gl-style-spec'
import { describe, expect, it } from 'vitest'
import type { RouteOption } from './api'
import { HEAT_OPACITY } from './heat'
import { NO_DATA_COLOR, riskBar, truckStateAt } from './risk'

const SPEC = {
  type: 'number',
  'property-type': 'data-driven',
  expression: { interpolated: false, parameters: ['zoom', 'feature', 'feature-state'] },
}

function evalAt(expr: unknown, level: number) {
  const e = createExpression(expr as never, SPEC as never) as { result: string; value: { evaluate: (...a: unknown[]) => unknown } }
  expect(e.result).toBe('success')
  return e.value.evaluate({ zoom: 6 }, { properties: {}, type: 'Point' }, { level })
}

describe('heatmap', () => {
  it('shows no-data cells more strongly than calm ones', () => {
    expect(evalAt(HEAT_OPACITY, -1) as number).toBeGreaterThan(evalAt(HEAT_OPACITY, 0) as number)
  })
})

describe('route card bar', () => {
  it('shows miles without a forecast in grey, so a mostly-unknown route is not solid green', () => {
    const s = { low_mi: 10, moderate_mi: 0, high_mi: 0, severe_mi: 0, no_travel_mi: 0, unknown_mi: 290 } as RouteOption['summary']
    const bar = riskBar(s).filter((b) => b.mi > 0)
    const total = bar.reduce((a, b) => a + b.mi, 0)
    expect(bar.find((b) => b.color === NO_DATA_COLOR)?.mi).toBe(290)
    expect(bar[0].mi / total).toBeLessThan(0.5)
  })
})

describe('truck halo', () => {
  const dep = Date.parse('2026-12-09T14:00:00Z')
  const base = {
    geometry: [[-100, 38], [-100, 38.5], [-100, 39]],
    elapsed_s: [0, 1800, 3600],
    hazards: [],
  }
  it('uses the worse end of the stretch, like the backend', () => {
    const route = {
      ...base,
      checkpoints: [
        { mile: 0, eta: '2026-12-09T14:00:00Z', level: 4 },
        { mile: 50, eta: '2026-12-09T15:00:00Z', level: 0 },
      ],
    } as unknown as RouteOption
    expect(truckStateAt(route, dep, dep + 40 * 60_000).level).toBe(4)
  })
  it('includes a hazard found between the checkpoints', () => {
    const route = {
      ...base,
      checkpoints: [
        { mile: 0, eta: '2026-12-09T14:00:00Z', level: 0 },
        { mile: 50, eta: '2026-12-09T15:00:00Z', level: 0 },
      ],
      hazards: [{ from_mi: 0, to_mi: 50, level: 3, label: 'Severe', reasons: [] }],
    } as unknown as RouteOption
    expect(truckStateAt(route, dep, dep + 20 * 60_000).level).toBe(3)
  })
})
