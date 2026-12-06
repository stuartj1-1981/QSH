import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { CutoverGateStatusGrid } from '../forecast/CutoverGateStatusGrid'
import type { CutoverGateResult, CutoverGatesResponse } from '../../types/api'

const _gate = (overrides: Partial<CutoverGateResult> = {}): CutoverGateResult => ({
  prediction_error_p95_c: 0.5,
  prediction_error_p95_threshold_c: 1.0,
  prediction_error_gate_pass: true,
  comfort_excursions_attributable: 0,
  comfort_gate_pass: true,
  comfort_gate_measured: true,
  c_maturity: 0.9,
  c_maturity_threshold: 0.7,
  c_historical_min_observed: 0.6,
  c_historical_threshold: 0.5,
  composite_confidence_gate_pass: true,
  twin_drift_flagged: false,
  twin_gate_pass: true,
  all_gates_pass: true,
  hold_s: 604800,
  hold_required_s: 604800,
  pipeline_fresh: true,
  cutover_eligible: true,
  rationale: 'all good',
  ...overrides,
})

const _resp = (
  gate: CutoverGateResult,
  overrides: Partial<CutoverGatesResponse> = {},
): CutoverGatesResponse => ({
  evaluated_at: 1764849600,
  window_s: 604800,
  hold_required_s: 604800,
  act_held: false,
  pipeline_fresh: true,
  gates: {
    rl: { _global: gate },
  },
  reconciliation_counts: {},
  ...overrides,
})

describe('CutoverGateStatusGrid', () => {
  it('renders per-controller per-scope rows', () => {
    render(
      <CutoverGateStatusGrid data={_resp(_gate())} loading={false} error={null} />,
    )
    expect(screen.getByText('rl')).toBeInTheDocument()
    expect(screen.getByText('_global')).toBeInTheDocument()
  })

  it('renders ELIGIBLE badge when cutover_eligible', () => {
    render(
      <CutoverGateStatusGrid data={_resp(_gate())} loading={false} error={null} />,
    )
    expect(screen.getByText('ELIGIBLE')).toBeInTheDocument()
  })

  it('no ELIGIBLE badge when ineligible', () => {
    render(
      <CutoverGateStatusGrid
        data={_resp(_gate({ cutover_eligible: false }))}
        loading={false}
        error={null}
      />,
    )
    expect(screen.queryByText('ELIGIBLE')).toBeNull()
  })

  it('loading + error states', () => {
    const { rerender } = render(
      <CutoverGateStatusGrid data={null} loading={true} error={null} />,
    )
    expect(screen.getByText(/Loading cutover gates/)).toBeInTheDocument()
    rerender(<CutoverGateStatusGrid data={null} loading={false} error="oops" />)
    expect(screen.getByRole('alert')).toHaveTextContent('oops')
  })

  it('shows the err cell as no data when prediction_error_p95_c is null', () => {
    render(
      <CutoverGateStatusGrid
        data={_resp(_gate({
          prediction_error_p95_c: null,
          prediction_error_gate_pass: false,
          cutover_eligible: false,
        }))}
        loading={false}
        error={null}
      />,
    )
    expect(screen.getByTitle('err: no data')).toBeInTheDocument()
  })

  it('shows the hold and the window as durations (664G)', () => {
    render(
      <CutoverGateStatusGrid
        data={_resp(_gate({ hold_s: 36000, cutover_eligible: false }))}
        loading={false}
        error={null}
      />,
    )
    expect(screen.getByText('10.0 h / 168.0 h')).toBeInTheDocument()
    expect(screen.getByText(/Window: 7\.0 days\. Required hold: 168\.0 h\./)).toBeInTheDocument()
  })

  it('shows that no evaluation has run yet', () => {
    render(
      <CutoverGateStatusGrid data={_resp(_gate(), { evaluated_at: null, gates: {} })} loading={false} error={null} />,
    )
    expect(screen.getByText(/Not yet evaluated\./)).toBeInTheDocument()
  })

  it('shows the reconciliation counts', () => {
    render(
      <CutoverGateStatusGrid
        data={_resp(_gate(), { reconciliation_counts: { reconciled: 3, dropped_premise: 1 } })}
        loading={false}
        error={null}
      />,
    )
    expect(screen.getByTestId('reconciliation-counts')).toHaveTextContent(
      'Predictions checked: dropped premise 1, reconciled 3.',
    )
  })

  it('says that ELIGIBLE does not act by itself', () => {
    render(<CutoverGateStatusGrid data={_resp(_gate())} loading={false} error={null} />)
    expect(screen.getByText(/it changes nothing by itself/)).toBeInTheDocument()
  })

  it('shows comfort as not measured while the act path is held (664-R6)', () => {
    render(
      <CutoverGateStatusGrid
        data={_resp(
          _gate({ comfort_gate_measured: false, comfort_gate_pass: null, comfort_excursions_attributable: null }),
          { act_held: true },
        )}
        loading={false}
        error={null}
      />,
    )
    expect(screen.getByTitle('cmf: not measured while Forecast Acts is off')).toBeInTheDocument()
    expect(screen.getByTestId('comfort-not-measured')).toBeInTheDocument()
  })

  it('says that the hold does not grow without a control cycle', () => {
    render(
      <CutoverGateStatusGrid data={_resp(_gate(), { pipeline_fresh: false })} loading={false} error={null} />,
    )
    expect(screen.getByRole('status')).toHaveTextContent('the hold does not grow')
  })

  it('no no-data mark when prediction_error_p95_c is a number', () => {
    render(
      <CutoverGateStatusGrid data={_resp(_gate())} loading={false} error={null} />,
    )
    expect(screen.queryByTitle('err: no data')).toBeNull()
  })
})
