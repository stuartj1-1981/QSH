import { useState, useEffect, useCallback } from 'react'
import { apiUrl } from '../lib/api'
import type { ForecastActEnableResponse } from '../types/api'

// INSTRUCTION-664H — the act key of the forecast extension (664A, 664G).
interface UseForecastActEnableResult {
  value: boolean
  loading: boolean
  error: string | null
  refetch: () => void
}

export function useForecastActEnable(): UseForecastActEnableResult {
  const [value, setValue] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [trigger, setTrigger] = useState(0)

  const refetch = useCallback(() => setTrigger((n) => n + 1), [])

  useEffect(() => {
    const controller = new AbortController()
    queueMicrotask(() => setLoading(true))
    fetch(apiUrl('api/control/forecast-act-enable'), { signal: controller.signal })
      .then((r) => {
        if (!r.ok) throw new Error(`GET /api/control/forecast-act-enable failed: ${r.status}`)
        return r.json()
      })
      .then((json: ForecastActEnableResponse) => {
        setValue(json.forecast_extension_act_enable === true)
        setError(null)
        setLoading(false)
      })
      .catch((e) => {
        if (e instanceof DOMException && e.name === 'AbortError') return
        setError(e instanceof Error ? e.message : 'Fetch failed')
        setLoading(false)
      })
    return () => controller.abort()
  }, [trigger])

  return { value, loading, error, refetch }
}
