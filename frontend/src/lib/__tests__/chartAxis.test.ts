import { describe, it, expect } from 'vitest'
import { createElement as h } from 'react'
import { render } from '@testing-library/react'
import { LineChart, Line, XAxis, YAxis } from 'recharts'
import {
  alignMarginLeft, formatAxisTick, measureYAxisNeed, Y_AXIS_TICK_MARGIN, Y_AXIS_TICK_SIZE,
} from '../chartAxis'

describe('formatAxisTick', () => {
  it('keeps the decimals of a tick value', () => {
    expect(formatAxisTick(0.75)).toBe('0.75')
    expect(formatAxisTick(2.25)).toBe('2.25')
    expect(formatAxisTick(12.5)).toBe('12.5')
    expect(formatAxisTick(-12.5)).toBe('-12.5')
  })

  it('shows a whole number with no decimal point', () => {
    expect(formatAxisTick(3)).toBe('3')
    expect(formatAxisTick(45)).toBe('45')
  })

  it('removes binary noise', () => {
    expect(formatAxisTick(0.1 + 0.2)).toBe('0.3')
  })

  it('gives each tick of a small range its own label', () => {
    const ticks = [0, 0.00125, 0.0025, 0.00375, 0.005]
    const labels = ticks.map(formatAxisTick)
    expect(labels).toEqual(['0', '0.00125', '0.0025', '0.00375', '0.005'])
    expect(new Set(labels).size).toBe(ticks.length)
  })

  it('reads -0 as 0', () => {
    expect(formatAxisTick(-0)).toBe('0')
  })

  it('gives an empty label for a value that is not a finite number', () => {
    expect(formatAxisTick(NaN)).toBe('')
    expect(formatAxisTick(Infinity)).toBe('')
    expect(formatAxisTick(null)).toBe('')
    expect(formatAxisTick(undefined)).toBe('')
  })

  it('passes a category label through', () => {
    expect(formatAxisTick('Mon')).toBe('Mon')
  })
})

function label(parent: Element, width: number): void {
  const el = document.createElement('span')
  el.className = 'recharts-cartesian-axis-tick-value'
  el.getBoundingClientRect = () => ({ width } as DOMRect)
  parent.appendChild(el)
}

// The shape that Recharts 3 draws: the axis group and, apart from it in a
// z-index layer, the labels group of each axis.
function chartRoot(): { root: Element; yLabels: Element; xLabels: Element } {
  const root = document.createElement('div')
  const yAxis = document.createElement('div')
  yAxis.className = 'recharts-cartesian-axis recharts-yAxis yAxis'
  const layer = document.createElement('div')
  layer.className = 'recharts-zIndex-layer_2000'
  const yLabels = document.createElement('div')
  yLabels.className = 'recharts-cartesian-axis-tick-labels recharts-yAxis-tick-labels'
  const xLabels = document.createElement('div')
  xLabels.className = 'recharts-cartesian-axis-tick-labels recharts-xAxis-tick-labels'
  layer.append(yLabels, xLabels)
  root.append(yAxis, layer)
  return { root, yLabels, xLabels }
}

describe('measureYAxisNeed', () => {
  it('takes the widest Y-axis label plus the tick size and margin, rounded', () => {
    const { root, yLabels } = chartRoot()
    label(yLabels, 20)
    label(yLabels, 31.4)
    label(yLabels, 25)
    expect(measureYAxisNeed(root)).toBe(39)
  })

  it('reads no X-axis label', () => {
    const { root, xLabels } = chartRoot()
    label(xLabels, 100)
    expect(measureYAxisNeed(root)).toBe(0)
  })

  it('finds the Y-axis labels that Recharts draws, and no X-axis label', () => {
    // jsdom lays out no text: each label measures 0, so a found label gives
    // the tick size plus the tick margin and no label gives 0.
    const data = [{ t: 1, v: 0.6 }, { t: 2, v: 2.2 }]
    const shown = render(
      h(LineChart, { width: 400, height: 160, data },
        h(XAxis, { dataKey: 't' }), h(YAxis, { width: 'auto', unit: ' kW' }), h(Line, { dataKey: 'v' })),
    )
    expect(measureYAxisNeed(shown.container)).toBe(Y_AXIS_TICK_SIZE + Y_AXIS_TICK_MARGIN)
    const hidden = render(
      h(LineChart, { width: 400, height: 160, data },
        h(XAxis, { dataKey: 't' }), h(YAxis, { hide: true }), h(Line, { dataKey: 'v' })),
    )
    expect(measureYAxisNeed(hidden.container)).toBe(0)
  })
})

describe('alignMarginLeft', () => {
  it('gives the difference to the group width', () => {
    expect(alignMarginLeft(52, 40)).toBe(12)
  })

  it('gives 0 to the widest chart, before the group has a width, and before the chart has measured', () => {
    expect(alignMarginLeft(52, 52)).toBe(0)
    expect(alignMarginLeft(undefined, 40)).toBe(0)
    expect(alignMarginLeft(52, 0)).toBe(0)
  })
})
