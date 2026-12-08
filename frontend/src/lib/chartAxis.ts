/**
 * Y-axis helpers for the trend charts (INSTRUCTION-670).
 *
 * Every visible Recharts <YAxis> in the frontend uses width="auto", which
 * measures the rendered labels in the browser's own font, and, where it has
 * no formatter of its own, formatAxisTick. A fixed pixel width cut off the
 * left of a label with decimals ("0.75 kW") where the browser font is wider
 * (Safari, the Home Assistant app).
 */

/**
 * Significant digits that a tick label keeps. A label shows the value of its
 * tick, and the labels of a set of ticks are distinct, when no tick needs
 * more than this number of significant digits. The limit removes binary
 * noise such as 0.30000000000000004.
 */
export const AXIS_TICK_SIGNIFICANT_DIGITS = 6

/** Formats one Y-axis tick value. The axis `unit`, if any, is appended by Recharts. */
export function formatAxisTick(value: unknown): string {
  if (typeof value !== 'number') return value == null ? '' : String(value)
  if (!Number.isFinite(value)) return ''
  const rounded = Number(value.toPrecision(AXIS_TICK_SIGNIFICANT_DIGITS))
  // `rounded === 0` is true for -0 as well, so a tick at -0 reads "0".
  return rounded === 0 ? '0' : String(rounded)
}

/** Recharts' default tick size and tick margin of an axis (CartesianAxis defaultCartesianAxisProps). */
export const Y_AXIS_TICK_SIZE = 6
export const Y_AXIS_TICK_MARGIN = 2

/**
 * The Y-axis tick labels of a chart. Recharts 3 draws the tick labels of an
 * axis in a group of class `recharts-<axisType>-tick-labels`, through a portal
 * into a z-index layer of the chart, not inside the axis group
 * `recharts-yAxis`; so the labels are selected by that group.
 */
export const Y_AXIS_TICK_LABEL_SELECTOR = '.recharts-yAxis-tick-labels .recharts-cartesian-axis-tick-value'

/**
 * The width that Recharts gives a Y axis with width="auto": the widest tick
 * label (its unit included) plus the tick size and the tick margin, rounded
 * as Recharts rounds it (YAxisUtils getCalculatedYAxisWidth). 0 when the
 * root holds no Y-axis tick label.
 */
export function measureYAxisNeed(root: ParentNode): number {
  const labels = root.querySelectorAll(Y_AXIS_TICK_LABEL_SELECTOR)
  if (labels.length === 0) return 0
  let widest = 0
  labels.forEach((label) => {
    const w = label.getBoundingClientRect().width
    if (w > widest) widest = w
  })
  return Math.round(widest + Y_AXIS_TICK_SIZE + Y_AXIS_TICK_MARGIN)
}

/**
 * The extra left margin that starts a chart's plot area at the same x as the
 * plot area of the widest Y axis of its group. 0 when the group has no width
 * yet or the chart has not measured its own axis.
 */
export function alignMarginLeft(groupWidth: number | undefined, own: number): number {
  if (groupWidth === undefined || own <= 0) return 0
  return Math.max(0, groupWidth - own)
}
