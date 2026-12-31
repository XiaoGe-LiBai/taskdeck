import { useCallback, useEffect, useRef, useState } from 'react'
import { issueSseTicket } from '@/lib/api/sdk.gen'
import { unwrapOrThrow } from '@/lib/apiClient'

export type SseConnectionState =
  | 'idle'
  | 'connecting'
  | 'open'
  | 'paused'
  | 'reconnecting'
  | 'closed'

export type SseHandlers = Record<string, (data: unknown, rawEvent: MessageEvent) => void>

export interface UseEventSourceOptions {
  url: string | null
  enabled?: boolean
  handlers: SseHandlers
  maxRetries?: number
  retryBaseMs?: number
  useTicket?: boolean
  initialLastEventId?: string | number | null
}

export interface UseEventSourceResult {
  state: SseConnectionState
  retryCount: number
  lastEventId: string | null
  reconnect: () => void
}

/**
 * Multi-event SSE hook designed to sync cleanly with TanStack Query cache.
 * Supports Last-Event-ID tracking, immediate close-on-error (no stale single-use
 * ticket reuse), fresh ticket re-acquisition when `useTicket` is enabled,
 * exponential-backoff reconnect, and Page Visibility pause/resume.
 */
export function useEventSource({
  url,
  enabled = true,
  handlers,
  maxRetries = 12,
  retryBaseMs = 1000,
  useTicket = false,
  initialLastEventId = null,
}: UseEventSourceOptions): UseEventSourceResult {
  const initialId = initialLastEventId != null ? String(initialLastEventId) : null
  const [state, setState] = useState<SseConnectionState>('idle')
  const [retryCount, setRetryCount] = useState(0)
  const [lastEventId, setLastEventId] = useState<string | null>(initialId)
  const [reconnectEpoch, setReconnectEpoch] = useState(0)
  const reconnect = useCallback(() => {
    setRetryCount(0)
    setReconnectEpoch((n) => n + 1)
  }, [])
  const lastEventIdRef = useRef<string | null>(initialId)
  const prevUrlRef = useRef<string | null>(url)
  const connectSeqRef = useRef(0)
  const handlersRef = useRef(handlers)
  handlersRef.current = handlers
  const eventNamesKey = Object.keys(handlers).sort().join(',')

  useEffect(() => {
    if (prevUrlRef.current !== url) {
      prevUrlRef.current = url
      lastEventIdRef.current = initialId
      setLastEventId(initialId)
    }
  }, [url, initialId])

  useEffect(() => {
    const nextInitial = initialLastEventId != null ? String(initialLastEventId) : null
    if (nextInitial !== null && lastEventIdRef.current === null) {
      lastEventIdRef.current = nextInitial
      setLastEventId(nextInitial)
    }
  }, [initialLastEventId])

  useEffect(() => {
    if (!url || !enabled) {
      setState('idle')
      return
    }

    let es: EventSource | null = null
    let timer: number | null = null
    let attempts = 0
    let disposed = false

    const clearTimer = () => {
      if (timer !== null) {
        window.clearTimeout(timer)
        timer = null
      }
    }

    const closeStream = () => {
      connectSeqRef.current += 1
      if (es) {
        es.close()
        es = null
      }
    }

    const scheduleReconnect = () => {
      if (disposed) return
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
        setState('paused')
        return
      }
      if (attempts >= maxRetries) {
        setState('closed')
        return
      }
      attempts += 1
      setRetryCount(attempts)
      setState('reconnecting')
      const delay = Math.min(15000, retryBaseMs * Math.pow(1.6, attempts - 1))
      clearTimer()
      timer = window.setTimeout(() => {
        void connect()
      }, delay)
    }

    const connect = async () => {
      connectSeqRef.current += 1
      const isHidden = typeof document !== 'undefined' && document.visibilityState === 'hidden'
      if (disposed || isHidden) {
        if (isHidden) {
          setState('paused')
        }
        return
      }
      closeStream()
      const seq = ++connectSeqRef.current
      setState(attempts === 0 ? 'connecting' : 'reconnecting')

      let targetUrl: string
      try {
        const parsedUrl = new URL(url, window.location.origin)
        if (lastEventIdRef.current) {
          parsedUrl.searchParams.set('last_event_id', lastEventIdRef.current)
        }
        if (useTicket) {
          const ticketRes = unwrapOrThrow(await issueSseTicket())
          if (
            disposed ||
            seq !== connectSeqRef.current ||
            (typeof document !== 'undefined' && document.visibilityState === 'hidden')
          ) {
            return
          }
          parsedUrl.searchParams.set('ticket', ticketRes.ticket)
        }
        targetUrl = parsedUrl.toString()
      } catch {
        if (disposed || seq !== connectSeqRef.current) return
        scheduleReconnect()
        return
      }

      if (
        disposed ||
        seq !== connectSeqRef.current ||
        (typeof document !== 'undefined' && document.visibilityState === 'hidden')
      ) {
        return
      }

      const source = new EventSource(targetUrl, { withCredentials: true })
      es = source

      source.onopen = () => {
        if (disposed || seq !== connectSeqRef.current) {
          source.close()
          return
        }
        attempts = 0
        setRetryCount(0)
        setState('open')
      }

      const eventNames = eventNamesKey ? eventNamesKey.split(',') : ['message']
      for (const name of eventNames) {
        source.addEventListener(name, (ev: Event) => {
          if (disposed || seq !== connectSeqRef.current) return
          const msg = ev as MessageEvent
          if (msg.lastEventId) {
            lastEventIdRef.current = msg.lastEventId
            setLastEventId(msg.lastEventId)
          }
          try {
            const parsed = JSON.parse(msg.data)
            handlersRef.current[name]?.(parsed, msg)
          } catch {
            // Ignore malformed or heartbeat comments
          }
        })
      }

      source.onerror = () => {
        if (disposed || seq !== connectSeqRef.current) return
        closeStream()
        scheduleReconnect()
      }
    }

    const handleVisibility = () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
        connectSeqRef.current += 1
        clearTimer()
        closeStream()
        setState('paused')
      } else {
        attempts = 0
        clearTimer()
        void connect()
      }
    }

    document.addEventListener('visibilitychange', handleVisibility)
    void connect()

    return () => {
      disposed = true
      connectSeqRef.current += 1
      clearTimer()
      closeStream()
      document.removeEventListener('visibilitychange', handleVisibility)
    }
  }, [url, enabled, eventNamesKey, maxRetries, retryBaseMs, useTicket, reconnectEpoch])

  return { state, retryCount, lastEventId, reconnect }
}
