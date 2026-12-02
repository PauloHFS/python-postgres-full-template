import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useRealtimeEvents } from './realtime'

class FakeEventSource {
  static instances: FakeEventSource[] = []
  url: string
  listeners = new Map<string, Array<(e: MessageEvent<string>) => void>>()
  closed = false

  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }

  addEventListener(type: string, cb: (e: MessageEvent<string>) => void) {
    const list = this.listeners.get(type) ?? []
    list.push(cb)
    this.listeners.set(type, list)
  }

  removeEventListener(type: string, cb: (e: MessageEvent<string>) => void) {
    const list = this.listeners.get(type) ?? []
    this.listeners.set(
      type,
      list.filter((fn) => fn !== cb),
    )
  }

  emit(type: string, data: unknown) {
    const ev = { data: JSON.stringify(data) } as MessageEvent<string>
    for (const cb of this.listeners.get(type) ?? []) {
      cb(ev)
    }
  }

  close() {
    this.closed = true
  }
}

describe('useRealtimeEvents', () => {
  afterEach(() => {
    FakeEventSource.instances = []
    vi.unstubAllGlobals()
  })

  it('abre EventSource, invalida queries e fecha no unmount', () => {
    vi.stubGlobal('EventSource', FakeEventSource)
    const client = new QueryClient()
    const invalidateSpy = vi.spyOn(client, 'invalidateQueries')
    const onEvent = vi.fn()

    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children)

    const { unmount } = renderHook(() => useRealtimeEvents({ enabled: true, onEvent }), { wrapper })
    expect(FakeEventSource.instances).toHaveLength(1)
    const instance = FakeEventSource.instances[0]
    expect(instance.url).toBe('/api/v1/events/stream')

    instance.emit('org.member_changed', {
      type: 'org.member_changed',
      ts: '2026-12-02T00:00:00Z',
      org_id: 'org-1',
    })

    expect(onEvent).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'org.member_changed', org_id: 'org-1' }),
    )
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['orgs', 'members'] })

    unmount()
    expect(instance.closed).toBe(true)
  })
})
