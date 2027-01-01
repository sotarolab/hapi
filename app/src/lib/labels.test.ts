import { describe, expect, it } from 'vitest'
import { labelEnds } from './labels'

describe('flood category labels', () => {
  it('moves a label that would sit on the one under it to that one\'s left', () => {
    // minor 5 px above action: too close for a 12 px label, so it ends where action's label starts, less the gap
    expect(labelEnds([300, 295], [60, 50], 900, 12, 10)).toEqual([900, 830])
  })
  it('returns to the right edge once there is room, and steps left again for the next close pair', () => {
    // the flow view on a log axis: action and minor close, moderate clear of minor, major close to moderate
    expect(labelEnds([300, 295, 250, 244], [60, 50, 70, 55], 900, 12, 10)).toEqual([900, 830, 900, 820])
  })
  it('keeps every label at the edge when the levels are far apart, as in the stage view', () => {
    expect(labelEnds([300, 200, 100], [60, 50, 70], 900, 12, 10)).toEqual([900, 900, 900])
  })
  it('stacks three close labels side by side', () => {
    expect(labelEnds([300, 296, 292], [60, 50, 70], 900, 12, 10)).toEqual([900, 830, 770])
  })
})
