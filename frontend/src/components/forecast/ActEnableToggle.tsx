import { useState, useCallback } from 'react'
import { Zap } from 'lucide-react'
import { cn } from '../../lib/utils'
import { apiUrl } from '../../lib/api'

// INSTRUCTION-664H — the act key of the forecast extension (664A, 664G).
// While it is off, every forecast-aware controller records its prediction
// and its confidence, and acts as it acts with no forecast.
interface ActEnableToggleProps {
  value: boolean
  onChange?: () => void
}

export function ActEnableToggle({ value, onChange }: ActEnableToggleProps) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const handleToggle = useCallback(async () => {
    setBusy(true)
    setError(null)
    try {
      const resp = await fetch(
        apiUrl('api/control/forecast-act-enable'),
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled: !value }),
        },
      )
      if (!resp.ok) {
        throw new Error(`POST failed: ${resp.status}`)
      }
      onChange?.()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Toggle failed')
    } finally {
      setBusy(false)
    }
  }, [value, onChange])

  return (
    <div className="flex flex-col sm:flex-row sm:items-center gap-3 p-4 bg-[var(--bg-card)] rounded-lg border border-[var(--border)] w-full sm:w-auto">
      <Zap
        size={24}
        className={cn(value ? 'text-[var(--accent)]' : 'text-[var(--text-muted)]')}
      />
      <div className="flex-1 min-w-0">
        <div className="font-semibold text-[var(--text)]">Forecast Acts</div>
        <div className="text-sm text-[var(--text-muted)]">
          {value
            ? 'Controllers can change their decisions when their forecast confidence is high.'
            : 'Observe only. Predictions are recorded and checked; no decision that scales with forecast confidence changes.'}
        </div>
        {error && (
          <div className="text-sm text-red-500 mt-1" role="alert">
            {error}
          </div>
        )}
      </div>
      <button
        onClick={handleToggle}
        disabled={busy}
        className={cn(
          'px-4 py-2 min-h-[44px] min-w-[64px] rounded font-medium',
          value
            ? 'bg-[var(--accent)] text-white'
            : 'bg-[var(--bg)] text-[var(--text-muted)] border border-[var(--border)]',
          busy && 'opacity-50 cursor-wait',
        )}
        aria-pressed={value}
        aria-label="Forecast acts"
      >
        {busy ? '...' : value ? 'ON' : 'OFF'}
      </button>
    </div>
  )
}
