import { describe, expect, it } from 'vitest'
import type { RouteOption } from './api'
import { LEVELS, NO_DATA_COLOR, formatDuration, levelColor, levelInk, positionAt, truckStateAt } from './risk'

const route = { geometry: [[0, 0], [1, 0], [2, 0]], elapsed_s: [0, 100, 300] } as unknown as RouteOption

describe('positionAt', () => {
  it('clamps before departure and after arrival', () => {
    expect(positionAt(route, 0, -5000)).toEqual([0, 0])
    expect(positionAt(route, 0, 999_000)).toEqual([2, 0])
  })
  it('interpolates within a segment using elapsed time', () => {
    expect(positionAt(route, 0, 50_000)).toEqual([0.5, 0])
    expect(positionAt(route, 0, 200_000)).toEqual([1.5, 0])
  })
})

describe('formatting', () => {
  it('formats durations', () => {
    expect(formatDuration(3 * 3600 + 5 * 60)).toBe('3 h 05 min')
    expect(formatDuration(40 * 60)).toBe('40 min')
  })
  it('falls back to grey for missing levels', () => {
    expect(levelColor(null)).toBe(NO_DATA_COLOR)
    expect(levelColor(-1)).toBe(NO_DATA_COLOR)
    expect(levelColor(3)).toBe(LEVELS[3].color)
    expect(levelInk(null)).toBe('#ffffff')
  })
})

describe('formatDuration', () => {
  it('carries 60 minutes into the hour', () => {
    expect(formatDuration(3599)).toBe('1 h 00 min')
    expect(formatDuration(3 * 3600 + 59 * 60 + 45)).toBe('4 h 00 min')
    expect(formatDuration(1500)).toBe('25 min')
  })
})

describe('truckStateAt', () => {
  it('heads along the segment it is on and takes the worse end of the stretch', () => {
    const r = {
      geometry: [[0, 0], [0, 1], [1, 1]],
      elapsed_s: [0, 100, 200],
      checkpoints: [
        { eta: new Date(0).toISOString(), level: 0 },
        { eta: new Date(200_000).toISOString(), level: 3 },
      ],
    } as unknown as RouteOption
    const north = truckStateAt(r, 0, 50_000)
    expect(north.heading).toBeCloseTo(0, 0)
    expect(north.level).toBe(3)
    const east = truckStateAt(r, 0, 150_000)
    expect(east.heading).toBeGreaterThan(80)
    expect(east.heading).toBeLessThan(100)
    expect(east.level).toBe(3)
    expect(east.arrived).toBe(false)
    expect(truckStateAt(r, 0, 999_000).arrived).toBe(true)
  })
})
