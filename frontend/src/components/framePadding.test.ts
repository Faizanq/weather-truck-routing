import { describe, expect, it } from 'vitest'
import { framePadding } from './TripMap'

describe('framePadding', () => {
  it('keeps the bottom clear for the floating slider on wide screens', () => {
    expect(framePadding(1400).bottom).toBe(120)
  })
  it('uses the whole map on phones, where the slider sits below it', () => {
    const p = framePadding(390)
    expect(p.bottom).toBeLessThan(60)
    expect(p.right).toBeGreaterThan(p.left)
  })
})
