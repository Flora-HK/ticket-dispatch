import { QueryClient } from "@tanstack/react-query"
import { describe, expect, it, vi } from "vitest"

import type { NotificationPublic } from "@/client"
import {
  clearAllLastEventIds,
  clearLastEventId,
  connectNotificationEventSource,
  createNotificationEventHandler,
  createSseParser,
  lastEventIdStorageKey,
  readLastEventId,
  runNotificationStream,
  streamReconnectDelay,
  writeLastEventId,
} from "./notification-stream"

const notification: NotificationPublic = {
  id: "4e28644c-2f07-46c2-8731-3eeea821baa8",
  notification_type: "ASSIGNMENT_RECEIVED",
  ticket_id: "e673af51-6b70-4e05-b67b-19c644d55887",
  assignment_id: "ec91049d-30ac-45bb-afe5-04c4c1824c10",
  title: "你收到一个新工单",
  message: "工单已派发给你。",
  created_at: "2026-12-05T12:00:00Z",
}

describe("notification SSE parser", () => {
  it("parses chunked CRLF events and ignores heartbeat comments", () => {
    const received: Array<{
      event?: string
      id?: string
      data?: string
    }> = []
    const parser = createSseParser((event) => received.push(event))

    parser.push(": heartbeat 1\r\n\r\nevent: notification\r")
    parser.push('\nid: event-1\r\ndata: {"first":')
    parser.push("true}\r\n\r\n")

    expect(received).toEqual([
      {
        event: "notification",
        id: "event-1",
        data: '{"first":true}',
      },
    ])
  })

  it("joins multiline data and keeps the last event id", () => {
    const received: Array<{
      event?: string
      id?: string
      data?: string
      retry?: number
    }> = []
    const parser = createSseParser((event) => received.push(event))

    parser.push(
      "event: notification\nid: event-2\nretry: 2500\n" +
        "data: first line\ndata: second line\n\n",
    )

    expect(received).toEqual([
      {
        event: "notification",
        id: "event-2",
        data: "first line\nsecond line",
        retry: 2500,
      },
    ])
  })

  it("does not dispatch a truncated event at end of stream", () => {
    const received: Array<{ id?: string; data?: string }> = []
    const parser = createSseParser((event) => received.push(event))

    parser.push('id: truncated\ndata: {"incomplete":')
    parser.finish()

    expect(received).toEqual([])
  })
})

describe("notification stream state", () => {
  it("namespaces persisted last event ids by user", () => {
    expect(lastEventIdStorageKey("user-a")).toBe(
      "notification-stream:last-event-id:user-a",
    )
    expect(lastEventIdStorageKey("user-b")).not.toBe(
      lastEventIdStorageKey("user-a"),
    )

    writeLastEventId("user-a", "event-9")
    expect(readLastEventId("user-a")).toBe("event-9")
    writeLastEventId("user-b", "event-10")
    clearLastEventId("user-a")
    expect(readLastEventId("user-a")).toBeNull()
    expect(readLastEventId("user-b")).toBe("event-10")
    clearAllLastEventIds()
    expect(readLastEventId("user-b")).toBeNull()
  })

  it("uses capped exponential backoff with jitter", () => {
    expect(streamReconnectDelay(1, () => 0)).toBe(1_000)
    expect(streamReconnectDelay(2, () => 0)).toBe(2_000)
    expect(streamReconnectDelay(8, () => 0)).toBe(30_000)
    expect(streamReconnectDelay(1, () => 0.5)).toBe(1_250)
  })

  it("reconnects after transport failure and retries once without a bad cursor", async () => {
    const controller = new AbortController()
    let lastEventId: string | null = "event-1"
    const calls: Array<string | null> = []
    const connect = vi
      .fn()
      .mockImplementationOnce(async (cursor: string | null) => {
        calls.push(cursor)
        return "retry" as const
      })
      .mockImplementationOnce(async (cursor: string | null) => {
        calls.push(cursor)
        return "invalid-cursor" as const
      })
      .mockImplementationOnce(async (cursor: string | null) => {
        calls.push(cursor)
        return "stopped" as const
      })
    const clearLastEventId = vi.fn(() => {
      lastEventId = null
    })
    const onInvalidCursor = vi.fn()

    await runNotificationStream({
      clearLastEventId,
      connect,
      getLastEventId: () => lastEventId,
      onForbidden: vi.fn(),
      onInvalidCursor,
      onUnauthorized: vi.fn(),
      random: () => 0,
      signal: controller.signal,
      wait: async () => undefined,
    })

    expect(calls).toEqual(["event-1", "event-1", null])
    expect(clearLastEventId).toHaveBeenCalledTimes(1)
    expect(onInvalidCursor).toHaveBeenCalledTimes(1)
  })

  it("uses fetch with Bearer and Last-Event-ID headers and reports auth failure", async () => {
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValue(new Response(null, { status: 401 }))
    const controller = new AbortController()

    const outcome = await connectNotificationEventSource({
      fetchImpl,
      lastEventId: "event-7",
      onEvent: vi.fn(),
      signal: controller.signal,
      token: "jwt-token",
      url: "/api/v1/notifications/stream",
    })

    expect(outcome).toBe("unauthorized")
    const init = fetchImpl.mock.calls[0]?.[1]
    const headers = new Headers(init?.headers)
    expect(headers.get("Authorization")).toBe("Bearer jwt-token")
    expect(headers.get("Last-Event-ID")).toBe("event-7")
    expect(
      new URL(fetchImpl.mock.calls[0]?.[0] as string, "http://local").search,
    ).toBe("")
  })

  it("deduplicates events and invalidates the notification cache once", async () => {
    const queryClient = new QueryClient()
    queryClient.setQueryData(["notifications", {}], {
      pages: [{ items: [], next_cursor: null }],
      pageParams: [null],
    })
    const showBadge = vi.fn()
    const handle = createNotificationEventHandler({
      queryClient,
      onNewNotification: showBadge,
    })

    await handle(notification)
    await handle(notification)

    expect(showBadge).toHaveBeenCalledTimes(1)
    expect(
      queryClient.getQueryState(["notifications", {}])?.isInvalidated,
    ).toBe(true)
  })
})
