// INSTRUCTION-670 — every visible Recharts <YAxis> sizes itself to its labels.
//
// A fixed pixel width cut off the left of a tick label with decimals where
// the browser font is wider than the font the width was chosen for (desktop
// Safari, the Home Assistant app). This test reads every non-test .tsx file
// under src/ and checks each <YAxis ... /> element that is not hidden: it
// must carry width="auto" and a tickFormatter.

/// <reference types="node" />
// The node types reference is scoped to this test: the suite runs under
// vitest (node runtime) and reads repo files — app code never does.

import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const testDir = dirname(fileURLToPath(import.meta.url))
// frontend/src/lib/__tests__ → up 2 = frontend/src
const srcRoot = resolve(testDir, '../..')

function sourceFiles(dir: string): string[] {
  const out: string[] = []
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) {
      if (name === '__tests__') continue
      out.push(...sourceFiles(p))
    } else if (name.endsWith('.tsx') && !name.includes('.test.')) {
      out.push(p)
    }
  }
  return out
}

interface Site {
  file: string
  text: string
}

// One element runs from `<YAxis` to the first `/>` after it. Two forms are
// refused, because the read could take props that are not the axis's own: a
// file with a closing tag (`</YAxis>`, with or without space before `>`),
// and an element whose read holds a nested `<` (a prop that holds a JSX
// element, `tick={<MyTick />}`).
function yAxisSites(): Site[] {
  const sites: Site[] = []
  for (const file of sourceFiles(srcRoot)) {
    const src = readFileSync(file, 'utf-8')
    expect(/<\/YAxis\s*>/.test(src), `${file}: <YAxis> with a closing tag`).toBe(false)
    let from = 0
    for (;;) {
      const start = src.indexOf('<YAxis', from)
      if (start < 0) break
      const end = src.indexOf('/>', start)
      expect(end, `${file}: <YAxis with no /> after it`).toBeGreaterThan(start)
      const text = src.slice(start, end + 2)
      expect(text.slice(1).includes('<'), `${file}: <YAxis> with a JSX element in a prop`).toBe(false)
      sites.push({ file: relative(srcRoot, file), text })
      from = end + 2
    }
  }
  return sites
}

// Hidden only when `hide` is a bare attribute or `hide={true}`. Any other
// value (`hide={false}`, `hide={compact}`) can draw the axis, so the axis must
// conform. String literals are removed first, so a word `hide` in a string
// prop (`name="tap to hide axis"`) is not read as the attribute.
const withoutStrings = (text: string) => text.replace(/"[^"]*"|'[^']*'/g, '""')
const isHidden = (s: Site) =>
  /\shide(?=\s|\/>)|\shide=\{\s*true\s*\}/.test(withoutStrings(s.text))

describe('Y-axis sites', () => {
  const sites = yAxisSites()

  it('finds the sites, the TrendChart axis and the hidden SCOP axis among them', () => {
    const files = new Set(sites.map((s) => s.file))
    expect(files.has(join('components', 'TrendChart.tsx'))).toBe(true)
    expect(sites.some((s) => s.file === join('pages', 'Scop.tsx') && isHidden(s))).toBe(true)
    expect(sites.filter((s) => !isHidden(s)).length).toBeGreaterThan(0)
  })

  it('gives every visible Y axis width="auto"', () => {
    const fixed = sites.filter((s) => !isHidden(s) && !s.text.includes('width="auto"'))
    expect(fixed.map((s) => s.file)).toEqual([])
  })

  it('gives every visible Y axis a tickFormatter', () => {
    const raw = sites.filter((s) => !isHidden(s) && !s.text.includes('tickFormatter='))
    expect(raw.map((s) => s.file)).toEqual([])
  })
})
