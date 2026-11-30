// Driver-agnostic: this component exposes no HA entity IDs or MQTT topics. Audited INSTRUCTION-88D.
//
// 228B Task 2: Source-selection Settings subsection.
//   * Renders an explainer note when fewer than two heat sources are configured.
//   * Mode selector lists `Auto` plus one `Lock to <name>` option per configured source.
//   * Preference slider with "Pure carbon / Balanced / Pure cost" anchors, left
//     to right. The value is the weight of cost: 0 is pure carbon, 1 is pure
//     cost, as on the Home page (INSTRUCTION-640).
//   * Engineering-gated dwell / deadband / daily-cap inputs.
//   * Daily-cap clamped to 1..48 at the UI level; 48 is the config-load
//     default (INSTRUCTION-388), and the regret integral is the rate limiter
//     (INSTRUCTION-649C).
//   * Dwell clamped to 5..240 minutes at save, the setup wizard's bounds
//     (INSTRUCTION-649C). The dwell and the two warm-up inputs keep the text
//     that is typed, an empty field included; the save reads that text, takes
//     the default for a value that does not parse, and clamps it.
//   * Engineering-gated heat-pump warm-up hold: an enable switch and two
//     minute fields, 0..60 at save, at 10 °C and −3 °C (INSTRUCTION-649C).
import { useState, useEffect } from 'react'
import { Save, Loader2 } from 'lucide-react'
import { usePatchConfig } from '../../hooks/useConfig'
import { HelpTip } from '../HelpTip'
import { SOURCE_SELECTION } from '../../lib/helpText'
import type { SourceSelectionYaml } from '../../types/config'

interface SourceSelectionSettingsProps {
  config?: SourceSelectionYaml
  sourceNames: string[]
  onRefetch: () => void
}

const DAILY_CAP_MIN = 1
const DAILY_CAP_MAX = 48  // INSTRUCTION-649C: the config-load default (INSTRUCTION-388)
const DWELL_MIN = 5       // INSTRUCTION-649C: the setup wizard's dwell bounds
const DWELL_MAX = 240
const WARMUP_MIN = 0      // INSTRUCTION-649C: the backend band (INSTRUCTION-649A)
const WARMUP_MAX = 60
const WARMUP_DEFAULT_MILD = 15
const WARMUP_DEFAULT_COLD = 50
const DEFAULT_CONFIG: SourceSelectionYaml = {
  mode: 'auto',
  preference: 0.7,
  min_dwell_minutes: 30,
  score_deadband_pct: 10.0,
  max_switches_per_day: 48,
}

function clampWarmup(v: number | undefined, fallback: number): number {
  if (v === undefined || !Number.isFinite(v)) return fallback
  return Math.max(WARMUP_MIN, Math.min(WARMUP_MAX, v))
}

// INSTRUCTION-649C — the inputs whose typed text is kept as typed.
type TextKey = 'min_dwell_minutes' | 'hp_warmup_minutes_mild' | 'hp_warmup_minutes_cold'

// The number of a kept text: the current value when nothing was typed, else
// the parsed text, else the fallback (an empty or a non-number field).
function typedNumber(
  text: string | undefined,
  current: number | undefined,
  fallback: number,
  parse: (s: string) => number,
): number | undefined {
  if (text === undefined) return current
  const v = parse(text)
  return Number.isFinite(v) ? v : fallback
}

// Internal mode label form: 'auto' or 'lock:<name>'. Stripped to the
// bare source name at the save boundary because the backend
// (qsh/pipeline/controllers/source_selection.py::_find_source_by_mode)
// expects raw names with no prefix.
function modeToInternal(yamlMode: string): 'auto' | `lock:${string}` {
  return yamlMode === 'auto' ? 'auto' : `lock:${yamlMode}`
}
function internalToYaml(internal: 'auto' | `lock:${string}`): string {
  return internal === 'auto' ? 'auto' : internal.slice('lock:'.length)
}

function isEngineeringEnabled(): boolean {
  try {
    return localStorage.getItem('qsh-engineering') === 'true'
  } catch {
    return false
  }
}

export function SourceSelectionSettings({ config, sourceNames, onRefetch }: SourceSelectionSettingsProps) {
  // 228B Task 2 L7: render explainer for single-source installs.
  if (sourceNames.length < 2) {
    return (
      <div
        data-testid="source-selection-explainer"
        className="p-4 rounded-lg border border-[var(--border)] bg-[var(--bg-card)]"
      >
        <h3 className="text-sm font-bold text-[var(--text)] mb-1">Source Selection</h3>
        <p className="text-xs text-[var(--text-muted)]">
          Hybrid source selection becomes available when two or more heat sources are configured.
        </p>
      </div>
    )
  }

  return (
    <SourceSelectionPanel
      config={config ?? DEFAULT_CONFIG}
      sourceNames={sourceNames}
      onRefetch={onRefetch}
    />
  )
}

interface PanelProps {
  config: SourceSelectionYaml
  sourceNames: string[]
  onRefetch: () => void
}

function SourceSelectionPanel({ config, sourceNames, onRefetch }: PanelProps) {
  const [ss, setSs] = useState<SourceSelectionYaml>(config)
  // The kept texts belong to the config they were typed against: a new
  // config (after a save and refetch) starts with none.
  const [typedState, setTypedState] = useState<{
    of: SourceSelectionYaml
    text: Partial<Record<TextKey, string>>
  }>({ of: config, text: {} })
  const typed = typedState.of === config ? typedState.text : {}
  const { patch, saving } = usePatchConfig()
  const [engineering, setEngineering] = useState<boolean>(isEngineeringEnabled())

  useEffect(() => { setSs(config) }, [config])

  const setText = (key: TextKey, text: string) => {
    setTypedState(prev => ({
      of: config,
      text: { ...(prev.of === config ? prev.text : {}), [key]: text },
    }))
  }

  // The engineering flag lives in localStorage and is set elsewhere. Re-read
  // it on focus / storage events so toggling Engineering from another tab
  // (or another mounted view) is reflected here without a manual refresh.
  useEffect(() => {
    const sync = () => setEngineering(isEngineeringEnabled())
    window.addEventListener('storage', sync)
    window.addEventListener('focus', sync)
    return () => {
      window.removeEventListener('storage', sync)
      window.removeEventListener('focus', sync)
    }
  }, [])

  const update = (changes: Partial<SourceSelectionYaml>) => {
    setSs(prev => ({ ...prev, ...changes }))
  }

  const save = async () => {
    // Clamp daily cap defensively in case state went out of bounds via direct
    // input. The render layer already clamps min/max on the <input>; this
    // ensures the wire payload is bounded even on edge inputs.
    const dwell = typedNumber(
      typed.min_dwell_minutes, ss.min_dwell_minutes, DEFAULT_CONFIG.min_dwell_minutes,
      (s) => parseInt(s, 10),
    ) ?? DEFAULT_CONFIG.min_dwell_minutes
    const mild = typedNumber(
      typed.hp_warmup_minutes_mild, ss.hp_warmup_minutes_mild, WARMUP_DEFAULT_MILD, parseFloat,
    )
    const cold = typedNumber(
      typed.hp_warmup_minutes_cold, ss.hp_warmup_minutes_cold, WARMUP_DEFAULT_COLD, parseFloat,
    )
    const clamped: SourceSelectionYaml = {
      ...ss,
      min_dwell_minutes: Math.max(
        DWELL_MIN,
        Math.min(DWELL_MAX, Math.round(dwell)),
      ),
      max_switches_per_day: Math.max(
        DAILY_CAP_MIN,
        Math.min(DAILY_CAP_MAX, Math.round(ss.max_switches_per_day)),
      ),
      preference: Math.max(0, Math.min(1, ss.preference)),
    }
    // INSTRUCTION-649C — the warm-up keys are written only once the user has
    // set one of them, so a save leaves an install that never set them on
    // the backend defaults.
    if (mild !== undefined) {
      clamped.hp_warmup_minutes_mild = clampWarmup(mild, WARMUP_DEFAULT_MILD)
    }
    if (cold !== undefined) {
      clamped.hp_warmup_minutes_cold = clampWarmup(cold, WARMUP_DEFAULT_COLD)
    }
    const result = await patch('source_selection', clamped)
    if (result) onRefetch()
  }

  const internalMode = modeToInternal(ss.mode)
  const setMode = (next: 'auto' | `lock:${string}`) => {
    update({ mode: internalToYaml(next) })
  }

  const preferencePct = Math.round(ss.preference * 100)
  const preferenceAnchor =
    preferencePct === 0 ? 'Pure carbon'
      : preferencePct === 100 ? 'Pure cost'
        : preferencePct === 50 ? 'Balanced'
          : `${preferencePct}%`

  return (
    <div
      data-testid="source-selection-panel"
      className="space-y-4 p-4 rounded-lg border border-[var(--border)] bg-[var(--bg-card)]"
    >
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-bold text-[var(--text)]">Source Selection</h3>
        <button
          onClick={save}
          disabled={saving}
          className="flex items-center gap-2 px-3 py-1.5 rounded-lg bg-[var(--accent)] text-white text-xs font-medium hover:opacity-90 disabled:opacity-50"
        >
          {saving ? <Loader2 size={12} className="animate-spin" /> : <Save size={12} />}
          Save
        </button>
      </div>

      <div>
        <label className="flex items-center gap-1 text-xs font-medium text-[var(--text)] mb-1">
          Mode <HelpTip text={SOURCE_SELECTION.mode} size={12} />
        </label>
        <div role="radiogroup" aria-label="Source selection mode" className="flex flex-col gap-1">
          <label className="inline-flex items-center gap-2 text-sm text-[var(--text)]">
            <input
              type="radio"
              name="source-mode"
              value="auto"
              checked={internalMode === 'auto'}
              onChange={() => setMode('auto')}
              className="accent-[var(--accent)]"
            />
            Auto
          </label>
          {sourceNames.map((name) => {
            const lockValue: `lock:${string}` = `lock:${name}`
            return (
              <label key={name} className="inline-flex items-center gap-2 text-sm text-[var(--text)]">
                <input
                  type="radio"
                  name="source-mode"
                  value={lockValue}
                  checked={internalMode === lockValue}
                  onChange={() => setMode(lockValue)}
                  className="accent-[var(--accent)]"
                />
                Lock to {name}
              </label>
            )
          })}
        </div>
      </div>

      <div>
        <label className="flex items-center gap-1 text-xs font-medium text-[var(--text)] mb-1">
          Carbon / Cost Preference <HelpTip text={SOURCE_SELECTION.preference} size={12} />
        </label>
        <div className="flex items-center gap-2">
          <span className="text-xs text-[var(--text-muted)]">Pure carbon</span>
          <input
            type="range"
            min={0}
            max={100}
            step={5}
            value={preferencePct}
            onChange={(e) => update({ preference: parseInt(e.target.value, 10) / 100 })}
            className="flex-1 accent-[var(--accent)]"
            data-testid="source-selection-preference"
          />
          <span className="text-xs text-[var(--text-muted)]">Pure cost</span>
        </div>
        <div className="text-xs text-[var(--text-muted)] mt-1 text-center" data-testid="source-selection-preference-anchor">
          {preferenceAnchor}
        </div>
      </div>

      {engineering && (
        <div
          data-testid="source-selection-engineering"
          className="grid grid-cols-3 gap-4 pt-2 border-t border-[var(--border)]"
        >
          <div>
            <label className="flex items-center gap-1 text-xs font-medium text-[var(--text)] mb-1">
              Min Dwell (min) <HelpTip text={SOURCE_SELECTION.dwell} size={12} />
            </label>
            <input
              type="number"
              min={DWELL_MIN}
              max={DWELL_MAX}
              value={typed.min_dwell_minutes ?? String(ss.min_dwell_minutes)}
              onChange={(e) => setText('min_dwell_minutes', e.target.value)}
              className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
              data-testid="source-selection-dwell"
            />
          </div>
          <div>
            <label className="flex items-center gap-1 text-xs font-medium text-[var(--text)] mb-1">
              Deadband (%) <HelpTip text={SOURCE_SELECTION.deadband} size={12} />
            </label>
            <input
              type="number"
              min={0}
              step={0.5}
              value={ss.score_deadband_pct}
              onChange={(e) => update({ score_deadband_pct: parseFloat(e.target.value) || 10.0 })}
              className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
              data-testid="source-selection-deadband"
            />
          </div>
          <div>
            <label className="flex items-center gap-1 text-xs font-medium text-[var(--text)] mb-1">
              Max Switches/Day <HelpTip text={SOURCE_SELECTION.maxSwitches} size={12} />
            </label>
            <input
              type="number"
              min={DAILY_CAP_MIN}
              max={DAILY_CAP_MAX}
              value={ss.max_switches_per_day}
              onChange={(e) => {
                const raw = parseInt(e.target.value, 10)
                const next = Number.isFinite(raw)
                  ? Math.max(DAILY_CAP_MIN, Math.min(DAILY_CAP_MAX, raw))
                  : 48
                update({ max_switches_per_day: next })
              }}
              className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)]"
              data-testid="source-selection-daily-cap"
            />
          </div>
        </div>
      )}

      {engineering && (
        <div
          data-testid="source-selection-warmup"
          className="grid grid-cols-3 gap-4 pt-2 border-t border-[var(--border)]"
        >
          <div>
            <label className="flex items-center gap-1 text-xs font-medium text-[var(--text)] mb-1">
              <input
                type="checkbox"
                checked={ss.hp_warmup_enabled === true}
                onChange={(e) => update({ hp_warmup_enabled: e.target.checked })}
                data-testid="source-selection-warmup-enabled"
              />
              HP warm-up hold <HelpTip text={SOURCE_SELECTION.warmupEnabled} size={12} />
            </label>
            <div className="text-xs text-[var(--text-muted)] flex items-center gap-1">
              External time <HelpTip text={SOURCE_SELECTION.warmupExternal} size={12} />
            </div>
          </div>
          <div>
            <label className="flex items-center gap-1 text-xs font-medium text-[var(--text)] mb-1">
              Warm-up at 10 °C (min) <HelpTip text={SOURCE_SELECTION.warmupMild} size={12} />
            </label>
            <input
              type="number"
              min={WARMUP_MIN}
              max={WARMUP_MAX}
              value={typed.hp_warmup_minutes_mild ?? String(ss.hp_warmup_minutes_mild ?? WARMUP_DEFAULT_MILD)}
              disabled={ss.hp_warmup_enabled !== true}
              onChange={(e) => setText('hp_warmup_minutes_mild', e.target.value)}
              className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)] disabled:opacity-50"
              data-testid="source-selection-warmup-mild"
            />
          </div>
          <div>
            <label className="flex items-center gap-1 text-xs font-medium text-[var(--text)] mb-1">
              Warm-up at −3 °C (min) <HelpTip text={SOURCE_SELECTION.warmupCold} size={12} />
            </label>
            <input
              type="number"
              min={WARMUP_MIN}
              max={WARMUP_MAX}
              value={typed.hp_warmup_minutes_cold ?? String(ss.hp_warmup_minutes_cold ?? WARMUP_DEFAULT_COLD)}
              disabled={ss.hp_warmup_enabled !== true}
              onChange={(e) => setText('hp_warmup_minutes_cold', e.target.value)}
              className="w-full px-2 py-1.5 rounded border border-[var(--border)] bg-[var(--bg)] text-sm text-[var(--text)] disabled:opacity-50"
              data-testid="source-selection-warmup-cold"
            />
          </div>
        </div>
      )}
    </div>
  )
}
