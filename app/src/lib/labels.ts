/** Where each flood category label ends (its right edge, in canvas pixels), for levels given from the lowest
 *  up, so `ys` falls. A label closer than `height` to the one under it goes to that one's left; one with room
 *  returns to the chart's right `edge`. The rule is the same in the flow view and the stage view. */
export function labelEnds(ys: number[], widths: number[], edge: number, height: number, gap: number): number[] {
  let below = Infinity, right = edge
  return ys.map((y, i) => {
    right = below - y < height ? right : edge
    const end = right
    below = y
    right -= widths[i] + gap
    return end
  })
}
