import { useEffect, useRef, useState } from 'react'

/** Connects to the backend WebSocket, reconnecting with back-off. */
export function useLive(onMessage) {
  const [connected, setConnected] = useState(false)
  const handler = useRef(onMessage)
  handler.current = onMessage

  useEffect(() => {
    let ws, timer, closed = false, delay = 1000
    const connect = () => {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      ws = new WebSocket(`${proto}://${location.host}/ws`)
      ws.onopen = () => { setConnected(true); delay = 1000 }
      ws.onmessage = (e) => { try { handler.current(JSON.parse(e.data)) } catch { /* ignore */ } }
      ws.onclose = () => {
        setConnected(false)
        if (!closed) timer = setTimeout(connect, delay = Math.min(delay * 2, 10000))
      }
    }
    connect()
    const ping = setInterval(() => ws?.readyState === 1 && ws.send('ping'), 20000)
    return () => { closed = true; clearTimeout(timer); clearInterval(ping); ws?.close() }
  }, [])

  return connected
}
