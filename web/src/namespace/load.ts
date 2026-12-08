import { useCallback, useEffect, useState } from 'react'
import type { ScreenState } from '../ui/types'

/** Loads the data of a tab; `reload` reads it again without the skeleton. */
export function useLoad(read: () => Promise<void>) {
  const [state, setState] = useState<ScreenState>({ kind: 'loading' })
  const [attempt, setAttempt] = useState(0) // a retry after an error reloads
  const load = useCallback(async () => {
    try {
      await read()
      setState({ kind: 'ready' })
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e)
      setState({ kind: 'error', message, onRetry: () => setAttempt((n) => n + 1) })
    }
  }, [read])
  useEffect(() => {
    const first = async () => {
      await load()
    }
    void first()
  }, [load, attempt])
  return { state, reload: load }
}

/** Throws on anything but 200, so `useLoad` shows the error state. */
export function okBody<T>(r: { status: number; body: T }): T {
  if (r.status !== 200) throw new Error(`HTTP ${r.status}`)
  return r.body
}
