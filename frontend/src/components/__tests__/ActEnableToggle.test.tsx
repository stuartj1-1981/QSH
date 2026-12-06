import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { ActEnableToggle } from '../forecast/ActEnableToggle'

describe('ActEnableToggle', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders OFF and the observe-only text when value=false', () => {
    render(<ActEnableToggle value={false} />)
    expect(screen.getByRole('button')).toHaveTextContent('OFF')
    expect(screen.getByRole('button')).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByText(/Observe only/)).toBeInTheDocument()
  })

  it('renders ON when value=true', () => {
    render(<ActEnableToggle value={true} />)
    expect(screen.getByRole('button')).toHaveTextContent('ON')
    expect(screen.getByRole('button')).toHaveAttribute('aria-pressed', 'true')
  })

  it('click posts the opposite value to the act route', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
      ok: true, json: async () => ({}),
    } as Response)
    const onChange = vi.fn()
    render(<ActEnableToggle value={false} onChange={onChange} />)
    fireEvent.click(screen.getByRole('button'))
    await waitFor(() => expect(fetchSpy).toHaveBeenCalled())
    expect(fetchSpy.mock.calls[0][0]).toMatch(/\/api\/control\/forecast-act-enable$/)
    expect(fetchSpy.mock.calls[0][1]?.method).toBe('POST')
    expect(fetchSpy.mock.calls[0][1]?.body).toBe(JSON.stringify({ enabled: true }))
    await waitFor(() => expect(onChange).toHaveBeenCalled())
  })

  it('shows an alert when the POST fails', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce({
      ok: false, status: 500, json: async () => ({}),
    } as Response)
    render(<ActEnableToggle value={false} />)
    fireEvent.click(screen.getByRole('button'))
    await waitFor(() => expect(screen.getByRole('alert')).toBeInTheDocument())
  })
})
