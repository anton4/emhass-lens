// A sparkline's path: a series on the charts' time grid, cut to a window and drawn into a small box, the part left
// of `split` (measured) apart from the part right of it (the plan), each scaled to the window's own range.

export interface Spark {
  /** SVG path data left of the split and right of it; either may be empty. */
  before: string
  after: string
  /** The split's x in the box, or null when it is outside the window. */
  at: number | null
}

export function sparkPaths(
  x: number[],
  values: (number | null)[],
  window: [number, number],
  split: number,
  box: { width: number; height: number; pad?: number; step?: boolean },
): Spark | null {
  const [from, to] = window
  if (!(to > from)) return null
  const points: { t: number; end: number; v: number }[] = []
  x.forEach((t, i) => {
    const v = values[i]
    const end = x[i + 1] ?? t
    if (v === null || v === undefined || !Number.isFinite(v) || end <= from || t >= to) return
    points.push({ t: Math.max(t, from), end: Math.min(end, to), v })
  })
  if (points.length < 2) return null
  const lo = Math.min(...points.map((p) => p.v))
  const hi = Math.max(...points.map((p) => p.v))
  const pad = box.pad ?? 2
  const px = (t: number) => Number((((t - from) / (to - from)) * box.width).toFixed(1))
  const py = (v: number) =>
    Number((hi > lo ? pad + ((hi - v) / (hi - lo)) * (box.height - 2 * pad) : box.height / 2).toFixed(1))
  const path = (part: typeof points) => {
    let d = ''
    part.forEach((p, i) => {
      const prev = part[i - 1]
      const joined = prev && prev.end === p.t
      if (box.step === false) d += `${joined ? 'L' : 'M'}${px(p.t)} ${py(p.v)}`
      else d += `${joined ? `V${py(p.v)}` : `M${px(p.t)} ${py(p.v)}`}H${px(p.end)}`
    })
    return d
  }
  const before = points.filter((p) => p.t < split)
  const after = points.filter((p) => p.t >= split)
  // a line (not a step) joins the two parts at the split
  const bridge = box.step === false && before.length > 0 && after.length > 0 ? [before[before.length - 1]!] : []
  return {
    before: path(before),
    after: path([...bridge, ...after]),
    at: split > from && split < to ? px(split) : null,
  }
}
