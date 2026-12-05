import { useQueryClient } from "@tanstack/react-query"
import { useRouterState } from "@tanstack/react-router"
import {
  createContext,
  type ReactNode,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react"

import type { NotificationPublic } from "@/client"
import useAuth from "@/hooks/useAuth"
import {
  clearLastEventId,
  connectNotificationEventSource,
  createNotificationEventHandler,
  readLastEventId,
  runNotificationStream,
  writeLastEventId,
} from "./notification-stream"

type NotificationStreamState = {
  isConnected: boolean
  newCount: number
}

const NotificationStreamContext = createContext<NotificationStreamState>({
  isConnected: false,
  newCount: 0,
})

function waitForReconnect(milliseconds: number, signal: AbortSignal) {
  return new Promise<void>((resolve) => {
    if (signal.aborted) {
      resolve()
      return
    }
    const finish = () => {
      window.clearTimeout(timer)
      signal.removeEventListener("abort", finish)
      resolve()
    }
    const timer = window.setTimeout(finish, milliseconds)
    signal.addEventListener("abort", finish, { once: true })
  })
}

function notificationStreamUrl(): string {
  const baseUrl = (import.meta.env.VITE_API_URL ?? "").replace(/\/$/, "")
  return `${baseUrl}/api/v1/notifications/stream`
}

export function NotificationStreamProvider({
  children,
}: {
  children: ReactNode
}) {
  const queryClient = useQueryClient()
  const { user } = useAuth()
  const pathname = useRouterState({
    select: (state) => state.location.pathname,
  })
  const [newCount, setNewCount] = useState(0)
  const [isConnected, setIsConnected] = useState(false)
  const notificationsPageOpen = useRef(pathname === "/notifications")
  notificationsPageOpen.current = pathname === "/notifications"

  useEffect(() => {
    if (pathname === "/notifications") setNewCount(0)
  }, [pathname])

  useEffect(() => {
    if (!user) return
    const controller = new AbortController()
    setIsConnected(false)
    let lastEventId = readLastEventId(user.id)
    const handleNotification = createNotificationEventHandler({
      queryClient,
      onNewNotification: (notification: NotificationPublic) => {
        if (!notificationsPageOpen.current) {
          setNewCount((current) => current + 1)
        }
        void notification
      },
    })

    const connect = async (replayFrom: string | null, signal: AbortSignal) => {
      const token = localStorage.getItem("access_token")
      if (!token) return "unauthorized" as const
      setIsConnected(false)
      return connectNotificationEventSource({
        lastEventId: replayFrom,
        onEvent: (notification) => {
          lastEventId = notification.id
          writeLastEventId(user.id, notification.id)
          void handleNotification(notification)
        },
        onOpen: () => setIsConnected(true),
        signal,
        token,
        url: notificationStreamUrl(),
      })
    }

    void runNotificationStream({
      clearLastEventId: () => clearLastEventId(user.id),
      connect,
      getLastEventId: () => lastEventId,
      onForbidden: () => {
        localStorage.removeItem("access_token")
        window.location.assign("/login")
      },
      onInvalidCursor: () => {
        lastEventId = null
        void queryClient.invalidateQueries({ queryKey: ["notifications"] })
      },
      onUnauthorized: () => {
        localStorage.removeItem("access_token")
        window.location.assign("/login")
      },
      signal: controller.signal,
      wait: waitForReconnect,
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) {
        console.warn("Notification stream stopped", error)
      }
    })

    return () => {
      controller.abort()
      setIsConnected(false)
    }
  }, [queryClient, user])

  return (
    <NotificationStreamContext.Provider value={{ isConnected, newCount }}>
      {children}
    </NotificationStreamContext.Provider>
  )
}

export function useNotificationStreamState() {
  return useContext(NotificationStreamContext)
}
