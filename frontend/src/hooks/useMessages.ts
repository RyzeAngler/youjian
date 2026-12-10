import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, errorMessage } from '../api/client'
import type { Conversation, Message, MessageInput, Settings } from '../api/types'

interface Timeline {
  history: Message[]
  accepted: Message[]
  waitingForReply: Map<string, number>
}

interface Cursors {
  id: string
  older: string | null
  newer: string
  hasOlder: boolean
}

interface Visit {
  key: string
  recorded: boolean
  running: boolean
}

const replyIndicatorDuration = 60_000

function mergeMessages(first: Message[], second: Message[]) {
  const merged = new Map(first.map((message) => [message.id, message]))
  for (const message of second) {
    if (!merged.has(message.id)) merged.set(message.id, message)
  }
  return Array.from(merged.values())
}

function addHistory(timeline: Timeline, page: Message[], atStart = false): Timeline {
  const history = atStart ? mergeMessages(page, timeline.history) : mergeMessages(timeline.history, page)
  const fetchedIds = new Set(page.map((message) => message.id))
  const waitingForReply = new Map(timeline.waitingForReply)
  for (const message of page) {
    if (message.role === 'assistant' && message.reply_to_message_id) {
      waitingForReply.delete(message.reply_to_message_id)
    }
  }
  return {
    history,
    waitingForReply,
    accepted: timeline.accepted.filter((message) => !fetchedIds.has(message.id)),
  }
}

export function useMessages(active: boolean, loadSettings: () => Promise<Settings>) {
  const [timeline, setTimeline] = useState<Timeline>({
    history: [],
    accepted: [],
    waitingForReply: new Map(),
  })
  const [conversation, setConversation] = useState<Conversation | null>(null)
  const [ready, setReady] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const conversationRequest = useRef<Promise<Conversation> | null>(null)
  const cursors = useRef<Cursors | null>(null)
  const visit = useRef<Visit | null>(null)
  const entered = useRef(false)
  const newerRequest = useRef<Promise<void> | null>(null)
  const loadingOlder = useRef(false)

  const fetchNewer = useCallback(() => {
    const current = cursors.current
    if (!current) return Promise.resolve()
    if (newerRequest.current) return newerRequest.current

    const read = async () => {
      while (true) {
        const after = current.newer
        const page = await api.listMessages(current.id, { after })
        current.newer = page.newer_cursor
        if (page.items.length) {
          setTimeline((previous) => addHistory(previous, page.items))
        }
        if (!page.has_more || current.newer === after) return
      }
    }

    newerRequest.current = read().finally(() => { newerRequest.current = null })
    return newerRequest.current
  }, [])

  const open = useCallback(async (attempt: Visit) => {
    if (attempt.running) return
    attempt.running = true
    setError(null)
    setReady(false)
    try {
      conversationRequest.current ??= api.getConversations().then(({ items }) => {
        if (!items[0]) throw new Error('还没有可用的会话。')
        return items[0]
      }).catch((failure: unknown) => {
        conversationRequest.current = null
        throw failure
      })
      const current = await conversationRequest.current
      if (visit.current !== attempt) return
      setConversation(current)
      await loadSettings()
      if (visit.current !== attempt) return
      if (!attempt.recorded) {
        await api.visitConversation(current.id, attempt.key)
        attempt.recorded = true
      }
      if (visit.current !== attempt) return
      if (cursors.current) {
        await fetchNewer()
      } else {
        const page = await api.listMessages(current.id)
        if (visit.current !== attempt) return
        cursors.current = {
          id: current.id,
          older: page.older_cursor,
          newer: page.newer_cursor,
          hasOlder: page.has_more,
        }
        setTimeline((previous) => addHistory(previous, page.items))
      }
      if (visit.current === attempt) setReady(true)
    } catch (failure) {
      if (visit.current === attempt) setError(errorMessage(failure, '无法打开会话，请重试。'))
    } finally {
      attempt.running = false
    }
  }, [fetchNewer, loadSettings])

  useEffect(() => {
    if (!active) {
      entered.current = false
      return
    }
    if (entered.current) return
    entered.current = true
    const attempt = { key: crypto.randomUUID(), recorded: false, running: false }
    visit.current = attempt
    void open(attempt)
  }, [active, open])

  const retryOpen = useCallback(() => {
    if (visit.current) void open(visit.current)
  }, [open])

  const waiting = timeline.waitingForReply.size > 0

  useEffect(() => {
    if (!active || !ready) return
    let stopped = false
    let timer: number
    const interval = waiting ? 1500 : 5000

    const poll = async () => {
      try {
        await fetchNewer()
      } catch {
        // Keep the last cursor so the next poll can resume.
      }
      if (stopped) return
      const now = Date.now()
      setTimeline((previous) => {
        if (![...previous.waitingForReply.values()].some((deadline) => deadline <= now)) return previous
        const pending = new Map([...previous.waitingForReply].filter(([, deadline]) => deadline > now))
        return { ...previous, waitingForReply: pending }
      })
      timer = window.setTimeout(poll, interval)
    }

    timer = window.setTimeout(poll, interval)
    return () => {
      stopped = true
      window.clearTimeout(timer)
    }
  }, [active, fetchNewer, ready, waiting])

  const loadOlder = useCallback(async (beforeInsert: () => void) => {
    const current = cursors.current
    if (!current?.hasOlder || !current.older || loadingOlder.current) return
    loadingOlder.current = true
    try {
      const before = current.older
      const page = await api.listMessages(current.id, { before })
      current.older = page.older_cursor
      current.hasOlder = page.has_more && page.older_cursor !== before
      if (page.items.length) {
        beforeInsert()
        setTimeline((previous) => addHistory(previous, page.items, true))
      }
    } finally {
      loadingOlder.current = false
    }
  }, [])

  const send = useCallback(async (input: MessageInput, key: string, beforeInsert: () => void) => {
    const current = cursors.current
    if (!current) return
    const message = await api.sendMessage(current.id, input, key)
    const deadline = Date.now() + replyIndicatorDuration
    beforeInsert()
    setTimeline((previous) => {
      const inHistory = previous.history.some((item) => item.id === message.id)
      const hasReply = previous.history.some((item) => item.reply_to_message_id === message.id && item.role === 'assistant')
      const waitingForReply = new Map(previous.waitingForReply)
      if (!hasReply) waitingForReply.set(message.id, deadline)
      return {
        ...previous,
        accepted: inHistory ? previous.accepted : mergeMessages(previous.accepted, [message]),
        waitingForReply,
      }
    })
    void fetchNewer().catch(() => undefined)
  }, [fetchNewer])

  const messages = useMemo(
    () => (timeline.accepted.length ? [...timeline.history, ...timeline.accepted] : timeline.history),
    [timeline.history, timeline.accepted],
  )

  return { conversation, messages, ready, error, waiting, retryOpen, loadOlder, send }
}
