import type { QueryClient } from "@tanstack/react-query"

import type { NotificationPublic } from "@/client"

export type ParsedServerEvent = {
  event?: string
  id?: string
  data?: string
  retry?: number
}

export type NotificationStreamOutcome =
  | "retry"
  | "invalid-cursor"
  | "unauthorized"
  | "forbidden"
  | "stopped"

type NotificationEventSourceOptions = {
  fetchImpl?: typeof fetch
  lastEventId?: string | null
  onEvent: (notification: NotificationPublic) => void
  onOpen?: () => void
  signal: AbortSignal
  token: string
  url: string
}

export function createSseParser(onEvent: (event: ParsedServerEvent) => void) {
  let buffer = ""

  const dispatch = (block: string) => {
    let event: string | undefined
    let id: string | undefined
    let retry: number | undefined
    const dataLines: string[] = []
    let hasField = false

    for (const line of block.split("\n")) {
      if (!line || line.startsWith(":")) continue
      const separator = line.indexOf(":")
      const field = separator === -1 ? line : line.slice(0, separator)
      const value =
        separator === -1 ? "" : line.slice(separator + 1).replace(/^ /, "")

      if (field === "event") {
        event = value
        hasField = true
      } else if (field === "id") {
        id = value
        hasField = true
      } else if (field === "data") {
        dataLines.push(value)
        hasField = true
      } else if (field === "retry") {
        const parsed = Number.parseInt(value, 10)
        if (!Number.isNaN(parsed)) {
          retry = parsed
          hasField = true
        }
      }
    }

    if (hasField) {
      onEvent({
        event,
        id,
        data: dataLines.length ? dataLines.join("\n") : undefined,
        retry,
      })
    }
  }

  return {
    push(chunk: string) {
      buffer += chunk
      const trailingCarriageReturn = buffer.endsWith("\r")
      buffer = buffer.slice(0, trailingCarriageReturn ? -1 : undefined)
      buffer = buffer.replace(/\r\n?/g, "\n")
      if (trailingCarriageReturn) buffer += "\r"

      const blocks = buffer.split("\n\n")
      buffer = blocks.pop() ?? ""
      for (const block of blocks) dispatch(block)
    },
    finish() {
      buffer = ""
    },
  }
}

export function lastEventIdStorageKey(userId: string): string {
  return `notification-stream:last-event-id:${userId}`
}

export function readLastEventId(userId: string): string | null {
  return localStorage.getItem(lastEventIdStorageKey(userId))
}

export function writeLastEventId(userId: string, lastEventId: string): void {
  localStorage.setItem(lastEventIdStorageKey(userId), lastEventId)
}

export function clearLastEventId(userId: string): void {
  localStorage.removeItem(lastEventIdStorageKey(userId))
}

export function clearAllLastEventIds(): void {
  const keys = Array.from({ length: localStorage.length }, (_, index) =>
    localStorage.key(index),
  ).filter((key): key is string => key !== null)
  for (const key of keys) {
    if (key.startsWith("notification-stream:last-event-id:")) {
      localStorage.removeItem(key)
    }
  }
}

export function streamReconnectDelay(
  attempt: number,
  random: () => number = Math.random,
): number {
  const base = Math.min(1_000 * 2 ** Math.max(0, attempt - 1), 30_000)
  return Math.round(base * (1 + Math.max(0, Math.min(1, random())) * 0.5))
}

export function createNotificationEventHandler({
  queryClient,
  onNewNotification,
}: {
  queryClient: QueryClient
  onNewNotification: (notification: NotificationPublic) => void
}) {
  const seen = new Set<string>()

  return async (notification: NotificationPublic) => {
    if (seen.has(notification.id)) return false
    seen.add(notification.id)
    await queryClient.invalidateQueries({ queryKey: ["notifications"] })
    onNewNotification(notification)
    return true
  }
}

export async function connectNotificationEventSource({
  fetchImpl = globalThis.fetch,
  lastEventId,
  onEvent,
  onOpen,
  signal,
  token,
  url,
}: NotificationEventSourceOptions): Promise<NotificationStreamOutcome> {
  const headers = new Headers({
    Accept: "text/event-stream",
    Authorization: `Bearer ${token}`,
  })
  if (lastEventId) headers.set("Last-Event-ID", lastEventId)

  let response: Response
  try {
    response = await fetchImpl(url, {
      headers,
      method: "GET",
      signal,
    })
  } catch (error) {
    if (
      signal.aborted ||
      (error instanceof DOMException && error.name === "AbortError")
    ) {
      return "stopped"
    }
    return "retry"
  }

  if (response.status === 401) return "unauthorized"
  if (response.status === 403) return "forbidden"
  if (response.status === 422) return "invalid-cursor"
  if (!response.ok || !response.body) return "retry"
  onOpen?.()

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  const parser = createSseParser((event) => {
    if (event.event !== "notification" || !event.id || !event.data) return
    try {
      const payload = JSON.parse(event.data) as NotificationPublic
      if (typeof payload.id !== "string" || payload.id !== event.id) return
      onEvent(payload)
    } catch {
      // Ignore malformed events; a later reconnect can replay from the last id.
    }
  })

  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read()
      if (done) break
      parser.push(decoder.decode(value, { stream: true }))
    }
    parser.push(decoder.decode())
    parser.finish()
  } catch (error) {
    if (!signal.aborted) {
      if (error instanceof DOMException && error.name === "AbortError") {
        return "stopped"
      }
      return "retry"
    }
  } finally {
    reader.releaseLock()
  }

  return signal.aborted ? "stopped" : "retry"
}

export async function runNotificationStream({
  clearLastEventId,
  connect,
  getLastEventId,
  onForbidden,
  onInvalidCursor,
  onUnauthorized,
  random = Math.random,
  signal,
  wait,
}: {
  clearLastEventId: () => void
  connect: (
    lastEventId: string | null,
    signal: AbortSignal,
  ) => Promise<NotificationStreamOutcome>
  getLastEventId: () => string | null
  onForbidden: () => void
  onInvalidCursor: () => void
  onUnauthorized: () => void
  random?: () => number
  signal: AbortSignal
  wait: (milliseconds: number, signal: AbortSignal) => Promise<void>
}) {
  let attempt = 0
  while (!signal.aborted) {
    const outcome = await connect(getLastEventId(), signal)
    if (outcome === "stopped" || signal.aborted) return
    if (outcome === "unauthorized") {
      onUnauthorized()
      return
    }
    if (outcome === "forbidden") {
      onForbidden()
      return
    }
    if (outcome === "invalid-cursor") {
      clearLastEventId()
      onInvalidCursor()
      attempt = 0
      continue
    }
    attempt += 1
    await wait(streamReconnectDelay(attempt, random), signal)
  }
}
