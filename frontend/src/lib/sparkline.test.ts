import { describe, expect, it } from 'vitest'
import { sparkPaths } from './sparkline'

const x = [0, 900, 1800, 2700, 3600]

describe('sparkPaths', () => {
  it('draws steps scaled to the window, measured apart from the plan', () => {
    const s = sparkPaths(x, [0, 10, 10, 20, null], [0, 3600], 1800, { width: 120, height: 34, pad: 2 })
    expect(s).toEqual({ before: 'M0 32H30V17H60', after: 'M60 17H90V2H120', at: 60 })
  })

  it('cuts to the window and leaves the split out when it is outside', () => {
    const s = sparkPaths(x, [5, 5, 15, 25, null], [900, 2700], 0, { width: 100, height: 20, pad: 0 })
    expect(s).toEqual({ before: '', after: 'M0 20H50V0H100', at: null })
  })

  it('joins a line across the split, and needs two values', () => {
    const s = sparkPaths(x, [0, 50, 100, 100, null], [0, 3600], 1800, { width: 120, height: 30, pad: 0, step: false })
    expect(s?.before).toBe('M0 30L30 15')
    expect(s?.after).toBe('M30 15L60 0L90 0')
    expect(sparkPaths(x, [1, null, null, null, null], [0, 3600], 0, { width: 10, height: 10 })).toBeNull()
  })

  it('keeps a flat series in the middle of the box', () => {
    const s = sparkPaths(x, [7, 7, 7, 7, null], [0, 3600], 3600, { width: 40, height: 20 })
    expect(s?.before).toBe('M0 10H10V10H20V10H30V10H40')
  })
})
