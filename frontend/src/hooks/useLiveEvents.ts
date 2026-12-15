import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { wsEventsUrl } from '../api/client'
import type { LiveEvent } from '../types/api'

/** Query-cache key each event type updates; pages read the same keys with useQuery. */
export function liveQueryKey(event: Pick<LiveEvent, 'type' | 'id'>): readonly unknown[] {
  switch (event.type) {
    case 'scan':
      return ['scan', event.id]
    case 'auto_setup':
      return ['auto-setup', event.id]
    case 'session':
      return ['acquisition-session-record', event.id]
    case 'build':
      return ['build-job', event.id]
  }
}

const RETRY_MIN_MS = 1000
const RETRY_MAX_MS = 10_000

/**
 * Live scan, auto-setup, session and build state from /ws/events.
 *
 * Each event carries the same object the REST endpoint returns, so it is
 * written straight into the TanStack Query cache under liveQueryKey(). Pages
 * keep their REST queries; while `connected` is true they can poll rarely
 * (the events keep the cache fresh), and after a reconnect one refetch
 * catches up whatever was missed.
 */
export function useLiveEvents(enabled = true): { connected: boolean } {
  const queryClient = useQueryClient()
  const [connected, setConnected] = useState(false)

  useEffect(() => {
    if (!enabled) return undefined
    let socket: WebSocket | null = null
    let retryTimer: ReturnType<typeof setTimeout> | undefined
    let retryMs = RETRY_MIN_MS
    let closed = false

    const connect = () => {
      socket = new WebSocket(wsEventsUrl())
      socket.onopen = () => {
        retryMs = RETRY_MIN_MS
        setConnected(true)
        // Events sent while disconnected are lost: re-read live state once.
        void queryClient.invalidateQueries({
          predicate: (query) => ['scan', 'auto-setup', 'acquisition-session-record', 'build-job'].includes(String(query.queryKey[0])),
        })
      }
      socket.onmessage = (message) => {
        let event: LiveEvent
        try {
          event = JSON.parse(String(message.data)) as LiveEvent
        } catch {
          return
        }
        queryClient.setQueryData(liveQueryKey(event), event.data)
      }
      socket.onclose = () => {
        setConnected(false)
        if (closed) return
        retryTimer = setTimeout(connect, retryMs)
        retryMs = Math.min(retryMs * 2, RETRY_MAX_MS)
      }
    }

    connect()
    return () => {
      closed = true
      clearTimeout(retryTimer)
      socket?.close()
      setConnected(false)
    }
  }, [enabled, queryClient])

  return { connected }
}
