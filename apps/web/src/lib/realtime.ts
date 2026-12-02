import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'

import { queryKeys } from '../api/queries'

export interface RealtimePayload {
  type: string
  ts: string
  org_id?: string
  user_id?: string
  entity_id?: string
}

export interface UseRealtimeEventsOptions {
  enabled?: boolean
  onEvent?: (event: RealtimePayload) => void
}

const STREAM_EVENT_TYPES = [
  'org.member_changed',
  'file.uploaded',
  'file.deleted',
  'billing.updated',
] as const

export function useRealtimeEvents({
  enabled = true,
  onEvent,
}: UseRealtimeEventsOptions = {}): void {
  const queryClient = useQueryClient()
  const onEventRef = useRef(onEvent)
  onEventRef.current = onEvent

  useEffect(() => {
    if (!enabled || typeof EventSource === 'undefined') return

    const source = new EventSource('/api/v1/events/stream', { withCredentials: true })

    const handleEvent = (type: string) => (msg: MessageEvent<string>) => {
      let parsed: RealtimePayload | null = null
      try {
        const raw: unknown = JSON.parse(msg.data)
        if (raw && typeof raw === 'object' && 'type' in raw) {
          parsed = raw as RealtimePayload
        }
      } catch {
        parsed = { type, ts: new Date().toISOString() }
      }

      if (type === 'org.member_changed') {
        void queryClient.invalidateQueries({ queryKey: ['orgs', 'members'] })
        void queryClient.invalidateQueries({ queryKey: queryKeys.orgs.list })
      } else if (type === 'file.uploaded' || type === 'file.deleted') {
        void queryClient.invalidateQueries({ queryKey: ['files'] })
      } else if (type === 'billing.updated') {
        void queryClient.invalidateQueries({ queryKey: ['billing'] })
      }

      if (parsed) {
        onEventRef.current?.(parsed)
      }
    }

    const listeners = STREAM_EVENT_TYPES.map((eventType) => {
      const handler = handleEvent(eventType)
      source.addEventListener(eventType, handler)
      return { eventType, handler }
    })

    return () => {
      for (const { eventType, handler } of listeners) {
        source.removeEventListener(eventType, handler)
      }
      source.close()
    }
  }, [enabled, queryClient])
}
