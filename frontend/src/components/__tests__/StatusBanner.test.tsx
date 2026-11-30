import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { StatusBanner, SETUP_MODE_NAV_TARGET } from '../StatusBanner'

const baseProps = {
  operatingState: 'Winter (Heating)',
  controlEnabled: true,
  appliedFlow: 40,
  appliedMode: 'winter',
  outdoorTemp: 5.0,
  heatSource: {
    type: 'heat_pump' as const,
    input_power_kw: 3.5,
    thermal_output_kw: 11.2,
    thermal_output_source: 'measured' as const,
    performance: { value: 3.2, source: 'live' as const },
    flow_temp: 40,
    return_temp: 35,
    delta_t: 5,
    flow_rate: 0.38,
  },
}

const baseRoom = {
  temp: 20.0,
  target: 21.0,
  valve: 50,
  occupancy: 'occupied',
  status: 'heating',
  facing: 0.5,
  area_m2: 20,
  ceiling_m: 2.4,
}

describe('StatusBanner sensor fallback warning', () => {
  it('renders fallback warning when rooms have unavailable sensors', () => {
    render(
      <StatusBanner
        {...baseProps}
        rooms={{
          lounge: { ...baseRoom, occupancy_source: 'schedule (sensor unavailable)' },
          bedroom: { ...baseRoom, occupancy_source: 'sensor' },
        }}
      />
    )
    expect(screen.getByText(/Occupancy sensor unavailable/)).toBeDefined()
    expect(screen.getByText(/lounge/)).toBeDefined()
  })

  it('does not render fallback warning when all sensors healthy', () => {
    render(
      <StatusBanner
        {...baseProps}
        rooms={{
          lounge: { ...baseRoom, occupancy_source: 'sensor' },
          bedroom: { ...baseRoom, occupancy_source: 'schedule' },
        }}
      />
    )
    expect(screen.queryByText(/Occupancy sensor unavailable/)).toBeNull()
  })

  it('does not render fallback warning when no rooms provided', () => {
    render(<StatusBanner {...baseProps} />)
    expect(screen.queryByText(/Occupancy sensor unavailable/)).toBeNull()
  })

  it('shows multiple room names when multiple sensors unavailable', () => {
    render(
      <StatusBanner
        {...baseProps}
        rooms={{
          lounge: { ...baseRoom, occupancy_source: 'schedule (sensor unavailable)' },
          bedroom: { ...baseRoom, occupancy_source: 'last_known (sensor unavailable)' },
        }}
      />
    )
    expect(screen.getByText(/lounge/)).toBeDefined()
    expect(screen.getByText(/bedroom/)).toBeDefined()
  })
})

describe('StatusBanner readback mismatch alarm', () => {
  it('does not render alarm when count is 0 and threshold is 5', () => {
    render(
      <StatusBanner
        {...baseProps}
        readbackMismatchCount={0}
        readbackMismatchThreshold={5}
      />
    )
    expect(screen.queryByTestId('readback-mismatch-alarm')).toBeNull()
  })

  it('does not render alarm when count is 4 (below threshold of 5)', () => {
    render(
      <StatusBanner
        {...baseProps}
        readbackMismatchCount={4}
        readbackMismatchThreshold={5}
      />
    )
    expect(screen.queryByTestId('readback-mismatch-alarm')).toBeNull()
  })

  it('renders alarm at count=5 threshold=5 without "First alarmed at" when time is 0', () => {
    render(
      <StatusBanner
        {...baseProps}
        readbackMismatchCount={5}
        readbackMismatchThreshold={5}
        lastReadbackMismatchAlarmTime={0}
      />
    )
    const alarm = screen.getByTestId('readback-mismatch-alarm')
    expect(alarm).toBeDefined()
    expect(alarm.getAttribute('role')).toBe('alert')
    expect(alarm.textContent).toMatch(/5 cycles/)
    expect(alarm.textContent).not.toMatch(/First alarmed at/)
  })

  it('renders alarm at count=12 with "First alarmed at" time when timestamp is non-zero', () => {
    render(
      <StatusBanner
        {...baseProps}
        readbackMismatchCount={12}
        readbackMismatchThreshold={5}
        lastReadbackMismatchAlarmTime={1745236800}
      />
    )
    const alarm = screen.getByTestId('readback-mismatch-alarm')
    expect(alarm).toBeDefined()
    expect(alarm.textContent).toMatch(/12 cycles/)
    expect(alarm.textContent).toMatch(/First alarmed at/)
    // The time string body must be non-empty — toLocaleTimeString() renders
    // locale-specific HH:MM:SS; we assert presence rather than an exact match.
    const match = alarm.textContent?.match(/First alarmed at (.+)\./)
    expect(match).not.toBeNull()
    expect(match?.[1]?.length ?? 0).toBeGreaterThan(0)
  })

  // INSTRUCTION-150E Task 7e: source-aware readback alarm label.
  it('readback alarm uses "HP" short name for heat_pump source', () => {
    render(
      <StatusBanner
        {...baseProps}
        readbackMismatchCount={5}
        readbackMismatchThreshold={5}
      />,
    )
    const alarm = screen.getByTestId('readback-mismatch-alarm')
    expect(alarm.textContent).toMatch(/HP not responding/)
    expect(alarm.textContent).toMatch(/Check Octopus API status/)
  })

  it('readback alarm uses "Gas" short name and generic advice for gas_boiler source (V2 E-M2)', () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSource={{
          ...baseProps.heatSource,
          type: 'gas_boiler',
          performance: { value: 0.85, source: 'config' },
          input_power_kw: 8,
          thermal_output_kw: 6.8,
        }}
        readbackMismatchCount={5}
        readbackMismatchThreshold={5}
      />,
    )
    const alarm = screen.getByTestId('readback-mismatch-alarm')
    expect(alarm.textContent).toMatch(/Gas not responding/)
    // Octopus API advice is HP-specific; non-HP sources get generic copy.
    expect(alarm.textContent).not.toMatch(/Check Octopus API status/)
    expect(alarm.textContent).toMatch(/Check the heat source/)
  })

  it('readback alarm uses "Oil" short name for oil_boiler source', () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSource={{
          ...baseProps.heatSource,
          type: 'oil_boiler',
          performance: { value: 0.82, source: 'config' },
        }}
        readbackMismatchCount={5}
        readbackMismatchThreshold={5}
      />,
    )
    const alarm = screen.getByTestId('readback-mismatch-alarm')
    expect(alarm.textContent).toMatch(/Oil not responding/)
  })

  it('does not render alarm when count is 6 but threshold is 10 (configurable threshold)', () => {
    render(
      <StatusBanner
        {...baseProps}
        readbackMismatchCount={6}
        readbackMismatchThreshold={10}
      />
    )
    expect(screen.queryByTestId('readback-mismatch-alarm')).toBeNull()
  })
})

// INSTRUCTION-119 Task 8: HP COP gate on performance.source + thermal
// output "0.0 kW" rendering when HP is off.
describe('StatusBanner HP COP gate and off-state rendering', () => {
  it('suppresses COP label when HP off with fallback baseline (source="config")', () => {
    // 0 kW input after 5-cycle hold lapse: resolver emits
    // HeatSourcePerformance(value=2.5, source="config"). The banner must
    // not render this as a live COP value.
    render(
      <StatusBanner
        {...baseProps}
        heatSource={{
          type: 'heat_pump',
          input_power_kw: 0,
          thermal_output_kw: 0,
          thermal_output_source: 'computed',
          performance: { value: 2.5, source: 'config' },
          flow_temp: 30,
          return_temp: 30,
          delta_t: 0,
          flow_rate: 0,
        }}
      />
    )
    expect(screen.queryByText(/COP/)).toBeNull()
  })

  it('renders "0.0 kW in" and "0.0 kW out" when HP is off (not "-- in" or "-- out")', () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSource={{
          type: 'heat_pump',
          input_power_kw: 0,
          thermal_output_kw: 0,
          thermal_output_source: 'computed',
          performance: { value: 2.5, source: 'config' },
          flow_temp: 30,
          return_temp: 30,
          delta_t: 0,
          flow_rate: 0,
        }}
      />
    )
    // Both "0.0 kW in" and "0.0 kW out" (with "≈ " computed prefix) should
    // render. Narrow negative assertions to the specific "-- in" / "-- out"
    // strings this fix targets, per V2 L2.
    expect(screen.getByText(/0\.0 kW in/)).toBeDefined()
    expect(screen.getByText(/0\.0 kW out/)).toBeDefined()
    expect(screen.queryByText(/-- out/)).toBeNull()
    expect(screen.queryByText(/-- in/)).toBeNull()
  })

  it('renders COP label when HP is running with live performance', () => {
    // baseProps already has live performance with value=3.2. Sanity-check
    // that the gate change does not regress the running case.
    render(<StatusBanner {...baseProps} />)
    expect(screen.getByText(/COP 3\.2/)).toBeDefined()
  })

  // INSTRUCTION-120C Task 7 fixture: hp_running_sensor_loss_fallback.
  // HP is drawing power (hp_power > 0) but the live-COP sensor has failed
  // and the 5-cycle hold has lapsed, so resolver emits
  // HeatSourcePerformance(value=2.5, source="config"). Bug B's post-
  // cache-flush scenario. The gate must not render the fallback baseline
  // as a live COP value.
  it('suppresses COP label when HP is running but performance is in fallback', () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSource={{
          type: 'heat_pump',
          input_power_kw: 1.2,
          thermal_output_kw: 3.0,
          thermal_output_source: 'computed',
          performance: { value: 2.5, source: 'config' },
          flow_temp: 38,
          return_temp: 33,
          delta_t: 5,
          flow_rate: 0.3,
        }}
      />
    )
    expect(screen.queryByText(/COP/)).toBeNull()
  })
})

describe('StatusBanner performance label gating', () => {
  const hpBaseProps = {
    ...baseProps,
    heatSource: {
      ...baseProps.heatSource,
      type: 'heat_pump' as const,
    },
  }

  const boilerBaseProps = {
    ...baseProps,
    heatSource: {
      type: 'gas_boiler' as const,
      input_power_kw: 8.0,
      thermal_output_kw: 6.8,
      thermal_output_source: 'computed' as const,
      performance: { value: 0.85, source: 'config' as const },
      flow_temp: 65,
      return_temp: 50,
      delta_t: 15,
      flow_rate: 0.4,
    },
  }

  it('HP running live: renders COP label', () => {
    render(
      <StatusBanner
        {...hpBaseProps}
        heatSource={{
          ...hpBaseProps.heatSource,
          input_power_kw: 2.1,
          performance: { value: 3.6, source: 'live' },
        }}
      />
    )
    expect(screen.getByText(/COP 3\.6/)).toBeDefined()
  })

  it('HP off (post-128A fix): suppresses COP label', () => {
    render(
      <StatusBanner
        {...hpBaseProps}
        heatSource={{
          ...hpBaseProps.heatSource,
          input_power_kw: 0.0,
          performance: { value: 2.5, source: 'config' },
        }}
      />
    )
    expect(screen.queryByText(/COP/)).toBeNull()
  })

  it('HP sensor-loss fallback: suppresses COP label', () => {
    render(
      <StatusBanner
        {...hpBaseProps}
        heatSource={{
          ...hpBaseProps.heatSource,
          input_power_kw: 2.1,
          performance: { value: 2.5, source: 'config' },
        }}
      />
    )
    expect(screen.queryByText(/COP/)).toBeNull()
  })

  it('Boiler running: renders η label', () => {
    render(<StatusBanner {...boilerBaseProps} />)
    expect(screen.getByText(/η 0\.85/)).toBeDefined()
  })

  it('Boiler off (input below 0.5 kW threshold): suppresses η label — 128B Finding 4', () => {
    render(
      <StatusBanner
        {...boilerBaseProps}
        heatSource={{
          ...boilerBaseProps.heatSource,
          input_power_kw: 0.0,
        }}
      />
    )
    expect(screen.queryByText(/η/)).toBeNull()
  })

  it('Boiler just above off threshold (0.5 kW): renders η label', () => {
    render(
      <StatusBanner
        {...boilerBaseProps}
        heatSource={{
          ...boilerBaseProps.heatSource,
          input_power_kw: 0.5,
        }}
      />
    )
    expect(screen.getByText(/η 0\.85/)).toBeDefined()
  })

  it('Boiler just below off threshold (0.49 kW): suppresses η label', () => {
    render(
      <StatusBanner
        {...boilerBaseProps}
        heatSource={{
          ...boilerBaseProps.heatSource,
          input_power_kw: 0.49,
        }}
      />
    )
    expect(screen.queryByText(/η/)).toBeNull()
  })
})

// INSTRUCTION-135: setup-mode banner — Tasks 4a/4b/4c.
describe('StatusBanner setup-mode banner', () => {
  it('renders setup-mode banner when setup_mode is true', () => {
    render(<StatusBanner {...baseProps} setupMode={true} onNavigate={() => {}} />)
    const alert = screen.getByTestId('setup-mode-banner')
    expect(alert).toBeDefined()
    expect(alert.getAttribute('role')).toBe('alert')
    expect(alert.textContent).toMatch(/Setup mode/)
    expect(alert.textContent).toMatch(/complete the Setup Wizard to begin heating control/)
    // Open wizard button is a child of the alert region.
    const button = screen.getByRole('button', { name: /Open wizard/ })
    expect(alert.contains(button)).toBe(true)
  })

  it('does not render setup-mode banner when setup_mode is false or undefined', () => {
    const { rerender } = render(<StatusBanner {...baseProps} setupMode={false} />)
    expect(screen.queryByTestId('setup-mode-banner')).toBeNull()

    rerender(<StatusBanner {...baseProps} />)
    expect(screen.queryByTestId('setup-mode-banner')).toBeNull()
  })

  it('Open wizard button calls onNavigate with SETUP_MODE_NAV_TARGET', () => {
    const onNavigate = vi.fn()
    render(<StatusBanner {...baseProps} setupMode={true} onNavigate={onNavigate} />)
    fireEvent.click(screen.getByRole('button', { name: /Open wizard/ }))
    expect(onNavigate).toHaveBeenCalledTimes(1)
    expect(onNavigate).toHaveBeenCalledWith(SETUP_MODE_NAV_TARGET)
    // SETUP_MODE_NAV_TARGET is the runtime literal — type-checked against
    // App.tsx's Page union at the StatusBanner module level.
    expect(SETUP_MODE_NAV_TARGET).toBe('wizard')
  })
})

// INSTRUCTION-182: tariff strategy moved into the status banner subtitle.
describe('Tariff strategy', () => {
  it('renders "Tariff: Optimise" by default when tariffMode is undefined and summerMonitoring is false', () => {
    render(<StatusBanner {...baseProps} summerMonitoring={false} />)
    const tariff = screen.getByTestId('status-banner-tariff')
    expect(tariff).toBeDefined()
    expect(tariff.textContent).toMatch(/Optimise/)
  })

  it('renders "Tariff: Comfort" when tariffMode="comfort"', () => {
    render(<StatusBanner {...baseProps} tariffMode="comfort" summerMonitoring={false} />)
    const tariff = screen.getByTestId('status-banner-tariff')
    expect(tariff.textContent).toMatch(/Comfort/)
  })

  it('renders "Tariff: Aggressive" when tariffMode="aggressive"', () => {
    render(<StatusBanner {...baseProps} tariffMode="aggressive" summerMonitoring={false} />)
    const tariff = screen.getByTestId('status-banner-tariff')
    expect(tariff.textContent).toMatch(/Aggressive/)
  })

  it('does not render the tariff segment when summerMonitoring is true', () => {
    render(<StatusBanner {...baseProps} tariffMode="optimise" summerMonitoring={true} />)
    expect(screen.queryByTestId('status-banner-tariff')).toBeNull()
  })

  it('does not render the tariff segment when summerMonitoring is true regardless of tariffMode', () => {
    const { rerender } = render(<StatusBanner {...baseProps} tariffMode="comfort" summerMonitoring={true} />)
    expect(screen.queryByTestId('status-banner-tariff')).toBeNull()
    rerender(<StatusBanner {...baseProps} tariffMode="aggressive" summerMonitoring={true} />)
    expect(screen.queryByTestId('status-banner-tariff')).toBeNull()
    rerender(<StatusBanner {...baseProps} summerMonitoring={true} />)
    expect(screen.queryByTestId('status-banner-tariff')).toBeNull()
  })

  it('tariff segment sits within the subtitle (·-separated) line, not as a separate block', () => {
    render(<StatusBanner {...baseProps} tariffMode="optimise" summerMonitoring={false} />)
    const tariff = screen.getByTestId('status-banner-tariff')
    const subtitle = screen.getByTestId('status-banner-subtitle')
    expect(tariff.parentElement).toBe(subtitle)
  })
})

// 228B Task 3: Active-source provenance badge.
describe('StatusBanner active-source badge', () => {
  const sourceSelection = {
    active_source: 'heat_pump',
    reason: 'cost' as const,
    detail: 'heat_pump 0.062 < lpg_boiler 0.073 £/kWh-equiv',
    blocked_switches: [],
    failover_active: false,
  }

  it('renders the active-source badge when heat_sources.length >= 2', () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSourceCount={2}
        sourceSelection={sourceSelection}
      />,
    )
    const badge = screen.getByTestId('active-source-badge')
    expect(badge).toBeDefined()
    expect(screen.getByTestId('active-source-name').textContent).toBe('heat_pump')
    expect(screen.getByTestId('active-source-reason-chip').textContent).toBe('Cost')
  })

  it('hides the badge when heat_sources.length < 2', () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSourceCount={1}
        sourceSelection={sourceSelection}
      />,
    )
    expect(screen.queryByTestId('active-source-badge')).toBeNull()
  })

  it('hides the badge when heatSourceCount is undefined (defensive default)', () => {
    render(<StatusBanner {...baseProps} sourceSelection={sourceSelection} />)
    expect(screen.queryByTestId('active-source-badge')).toBeNull()
  })

  it("hides the badge when reason === 'single_source'", () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSourceCount={2}
        sourceSelection={{ ...sourceSelection, reason: 'single_source' }}
      />,
    )
    expect(screen.queryByTestId('active-source-badge')).toBeNull()
  })

  it('hides the badge when sourceSelection is undefined', () => {
    render(<StatusBanner {...baseProps} heatSourceCount={2} />)
    expect(screen.queryByTestId('active-source-badge')).toBeNull()
  })

  // Parametrised — one chip text per Literal value.
  const chipTextCases: Array<[string, string]> = [
    ['cost',           'Cost'],
    ['carbon',         'Carbon'],
    ['manual_lock',    'Locked'],
    ['failover',       'Failover'],
    ['dwell_hold',     'Hold (dwell)'],
    ['deadband_hold',  'Hold (close)'],
    ['daily_cap_hold', 'Hold (cap)'],
    ['warmup_hold',    'Hold (warm-up)'],
  ]
  it.each(chipTextCases)(
    'renders chip text %s -> %s exactly',
    (reason, expected) => {
      render(
        <StatusBanner
          {...baseProps}
          heatSourceCount={2}
          sourceSelection={{
            ...sourceSelection,
            reason: reason as typeof sourceSelection.reason,
          }}
        />,
      )
      const chip = screen.getByTestId('active-source-reason-chip')
      expect(chip.textContent).toBe(expected)
    },
  )

  it("does not render a chip when reason === 'single_source' (badge hidden entirely)", () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSourceCount={2}
        sourceSelection={{ ...sourceSelection, reason: 'single_source' }}
      />,
    )
    expect(screen.queryByTestId('active-source-reason-chip')).toBeNull()
  })

  it("applies failover styling when reason === 'failover'", () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSourceCount={2}
        sourceSelection={{ ...sourceSelection, reason: 'failover', failover_active: true }}
      />,
    )
    const badge = screen.getByTestId('active-source-badge')
    expect(badge.className).toMatch(/amber/)
    expect(badge.getAttribute('data-source-reason')).toBe('failover')
  })

  it('tooltip surfaces the detail field', () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSourceCount={2}
        sourceSelection={{
          ...sourceSelection,
          detail: 'dwell 1240s of 1800s',
        }}
      />,
    )
    const badge = screen.getByTestId('active-source-badge')
    expect(badge.getAttribute('title')).toMatch(/dwell 1240s of 1800s/)
  })

  it("tooltip lists blocked_switches when reason is not 'failover'", () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSourceCount={2}
        sourceSelection={{
          ...sourceSelection,
          reason: 'dwell_hold',
          detail: 'dwell 1240s of 1800s',
          blocked_switches: [{ to: 'lpg_boiler', reason: 'dwell' }],
        }}
      />,
    )
    const badge = screen.getByTestId('active-source-badge')
    const title = badge.getAttribute('title') ?? ''
    expect(title).toMatch(/dwell 1240s of 1800s/)
    expect(title).toMatch(/lpg_boiler held back by dwell/)
  })

  it("tooltip omits blocked_switches under failover (per parent Decision 4)", () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSourceCount={2}
        sourceSelection={{
          ...sourceSelection,
          reason: 'failover',
          failover_active: true,
          detail: 'heat_pump unavailable for 3 cycles; switched to lpg_boiler',
          blocked_switches: [{ to: 'heat_pump', reason: 'dwell' }],
        }}
      />,
    )
    const badge = screen.getByTestId('active-source-badge')
    const title = badge.getAttribute('title') ?? ''
    expect(title).toMatch(/heat_pump unavailable for 3 cycles/)
    expect(title).not.toMatch(/held back by/)
  })

  it('renders the heat-pump icon when active source type is heat_pump', () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSourceCount={2}
        sourceSelection={sourceSelection}
      />,
    )
    // The icon is rendered inside the badge — assert presence by data-testid.
    expect(screen.getByTestId('active-source-icon')).toBeDefined()
  })

  it('renders the boiler icon when active source type is a boiler', () => {
    render(
      <StatusBanner
        {...baseProps}
        heatSource={{
          ...baseProps.heatSource,
          type: 'gas_boiler',
          performance: { value: 0.85, source: 'config' },
        }}
        heatSourceCount={2}
        sourceSelection={sourceSelection}
      />,
    )
    expect(screen.getByTestId('active-source-icon')).toBeDefined()
  })
})

// INSTRUCTION-186: active control-method diagnostic badge.
describe('StatusBanner control-method badge', () => {
  it('renders the badge when controlMethod is a known value', () => {
    render(<StatusBanner {...baseProps} controlMethod="octopus_api" />)
    const badge = screen.getByTestId('control-method-badge')
    expect(badge).toBeDefined()
    expect(badge.getAttribute('data-control-method')).toBe('octopus_api')
    expect(badge.textContent).toBe('Octopus API')
  })

  it('hides the badge when controlMethod is unknown, pending, or undefined', () => {
    const { rerender } = render(<StatusBanner {...baseProps} controlMethod="unknown" />)
    expect(screen.queryByTestId('control-method-badge')).toBeNull()

    rerender(<StatusBanner {...baseProps} controlMethod="pending" />)
    expect(screen.queryByTestId('control-method-badge')).toBeNull()

    rerender(<StatusBanner {...baseProps} />)
    expect(screen.queryByTestId('control-method-badge')).toBeNull()

    rerender(<StatusBanner {...baseProps} controlMethod="" />)
    expect(screen.queryByTestId('control-method-badge')).toBeNull()
  })

  it('renders unmapped methods using the raw value (forward-compat for fleet upgrade lag)', () => {
    render(<StatusBanner {...baseProps} controlMethod="future_method" />)
    const badge = screen.getByTestId('control-method-badge')
    expect(badge).toBeDefined()
    expect(badge.getAttribute('data-control-method')).toBe('future_method')
    expect(badge.textContent).toBe('future_method')
  })
})

// INSTRUCTION-322B — dormancy banner + pre-shutdown countdown + precedence.
const apoptosisBase = {
  known: true,
  hormesis: false,
  armed: false,
  suspended: false,
  enabled: true,
  trigger_a: false,
  trigger_b: false,
  trigger_c: false,
}

describe('StatusBanner dormancy + pre-shutdown (INSTRUCTION-322B)', () => {
  it('renders the dormancy banner when dormant is true', () => {
    render(
      <StatusBanner
        {...baseProps}
        apoptosis={{ ...apoptosisBase, dormant: true }}
      />
    )
    expect(screen.getByTestId('dormancy-banner')).toBeDefined()
    expect(screen.getByText(/released to native control/i)).toBeDefined()
  })

  it('dormancy banner suppresses the self-suspension and hormesis banners', () => {
    render(
      <StatusBanner
        {...baseProps}
        apoptosis={{ ...apoptosisBase, dormant: true, suspended: true, hormesis: true }}
      />
    )
    expect(screen.getByTestId('dormancy-banner')).toBeDefined()
    expect(screen.queryByTestId('apoptosis-banner')).toBeNull()
    expect(screen.queryByTestId('hormesis-banner')).toBeNull()
  })

  it('renders the pre-shutdown countdown with remaining hours', () => {
    render(
      <StatusBanner
        {...baseProps}
        apoptosis={{
          ...apoptosisBase,
          pre_shutdown_active: true,
          pre_shutdown_remaining_hours: 6,
        }}
      />
    )
    expect(screen.getByTestId('pre-shutdown-banner')).toBeDefined()
    expect(screen.getByText(/6 hours remaining/i)).toBeDefined()
  })

  it('pre-shutdown banner is suppressed once dormant', () => {
    render(
      <StatusBanner
        {...baseProps}
        apoptosis={{ ...apoptosisBase, pre_shutdown_active: true, dormant: true }}
      />
    )
    expect(screen.queryByTestId('pre-shutdown-banner')).toBeNull()
    expect(screen.getByTestId('dormancy-banner')).toBeDefined()
  })

  it('renders neither dormancy nor pre-shutdown banner on the happy path', () => {
    render(<StatusBanner {...baseProps} apoptosis={apoptosisBase} />)
    expect(screen.queryByTestId('dormancy-banner')).toBeNull()
    expect(screen.queryByTestId('pre-shutdown-banner')).toBeNull()
  })
})
