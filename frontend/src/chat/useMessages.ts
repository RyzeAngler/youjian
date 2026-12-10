import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, errorMessage } from '../api/client'
import type { Conversation, Message, MessageInput, Settings } from '../api/types'
import { warnBackgroundFailure } from '../shared/observability'

interface Timeline {
  history: Message[]
  accepted: Message[]
  waitingForReply: Map<string, number>
  typingUntil: number
  fastPollUntil: number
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
const burstIndicatorDuration = 1_800
const fastPollDuration = 15_000
const fastPollInterval = 1_000
const idlePollInterval = 12_000

function mergeMessages(first: Message[], second: Message[]) {
  const merged = new Map(first.map((message) => [message.id, message]))
  for (const message of second) {
    if (!merged.has(message.id)) merged.set(message.id, message)
  }
  return Array.from(merged.values())
}

function addHistory(timeline: Timeline, page: Message[], receivedAt: number, atStart = false): Timeline {
  const history = atStart ? mergeMessages(page, timeline.history) : mergeMessages(timeline.history, page)
  const fetchedIds = new Set(page.map((message) => message.id))
  const waitingForReply = new Map(timeline.waitingForReply)
  let typingUntil = timeline.typingUntil
  for (const message of page) {
    if (message.role === 'assistant' && message.reply_to_message_id) {
      const firstReply = waitingForReply.delete(message.reply_to_message_id)
      const hasReplyContent = message.parts.some((part) => part.type !== 'error')
      if (firstReply && !atStart && receivedAt < timeline.fastPollUntil && hasReplyContent) {
        typingUntil = receivedAt + burstIndicatorDuration
      }
    }
  }
  return {
    ...timeline,
    history,
    waitingForReply,
    typingUntil,
    accepted: timeline.accepted.filter((message) => !fetchedIds.has(message.id)),
  }
}

export function useMessages(active: boolean, loadSettings: () => Promise<Settings>) {
  const [timeline, setTimeline] = useState<Timeline>({
    history: [],
    accepted: [],
    waitingForReply: new Map(),
    typingUntil: 0,
    fastPollUntil: 0,
  })
  const [conversation, setConversation] = useState<Conversation | null>(null)
  const [ready, setReady] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const conversationRequest = useRef<Promise<Conversation> | null>(null)
  const cursors = useRef<Cursors | null>(null)
  const visit = useRef<Visit | null>(null)
  const entered = useRef(false)
  const newerRequest = useRef<Promise<void> | null>(null)
  const newerFailureReported = useRef(false)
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
          const receivedAt = Date.now()
          setTimeline((previous) => addHistory(previous, page.items, receivedAt))
        }
        if (!page.has_more || current.newer === after) break
      }
      newerFailureReported.current = false
    }

    newerRequest.current = read().finally(() => { newerRequest.current = null })
    return newerRequest.current
  }, [])

  const refreshInBackground = useCallback(async () => {
    try {
      await fetchNewer()
    } catch (failure) {
      if (newerFailureReported.current) return
      newerFailureReported.current = true
      warnBackgroundFailure('messages.poll.failed', failure)
    }
  }, [fetchNewer])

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
        const receivedAt = Date.now()
        setTimeline((previous) => addHistory(previous, page.items, receivedAt))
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

  const waiting = timeline.waitingForReply.size > 0 || timeline.typingUntil > 0
  const indicatorExpiry = Math.min(timeline.typingUntil || Infinity, ...timeline.waitingForReply.values())
  const { fastPollUntil } = timeline

  useEffect(() => {
    if (!Number.isFinite(indicatorExpiry)) return
    const timer = window.setTimeout(() => {
      const now = Math.max(indicatorExpiry, Date.now())
      setTimeline((previous) => ({
        ...previous,
        waitingForReply: new Map([...previous.waitingForReply].filter(([, deadline]) => deadline > now)),
        typingUntil: previous.typingUntil > now ? previous.typingUntil : 0,
      }))
    }, Math.max(0, indicatorExpiry - Date.now()))
    return () => window.clearTimeout(timer)
  }, [indicatorExpiry])

  useEffect(() => {
    if (!active || !ready) return
    let stopped = false
    let polling = false
    let timer: number
    const canPoll = () => !stopped && document.visibilityState === 'visible'

    function schedule() {
      if (!canPoll()) return
      const interval = Date.now() + fastPollInterval <= fastPollUntil ? fastPollInterval : idlePollInterval
      timer = window.setTimeout(poll, interval)
    }

    async function poll() {
      if (!canPoll() || polling) return
      polling = true
      await refreshInBackground()
      polling = false
      schedule()
    }

    function syncVisibility() {
      window.clearTimeout(timer)
      if (canPoll()) void poll()
    }

    document.addEventListener('visibilitychange', syncVisibility)
    schedule()
    return () => {
      stopped = true
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', syncVisibility)
    }
  }, [active, ready, refreshInBackground, fastPollUntil])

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
        const receivedAt = Date.now()
        setTimeline((previous) => addHistory(previous, page.items, receivedAt, true))
      }
    } finally {
      loadingOlder.current = false
    }
  }, [])

  const send = useCallback(async (input: MessageInput, key: string, beforeInsert: () => void) => {
    const current = cursors.current
    if (!current) return
    const message = await api.sendMessage(current.id, input, key)
    const acceptedAt = Date.now()
    beforeInsert()
    setTimeline((previous) => {
      const inHistory = previous.history.some((item) => item.id === message.id)
      const hasReply = previous.history.some((item) => item.reply_to_message_id === message.id && item.role === 'assistant')
      const waitingForReply = new Map(previous.waitingForReply)
      if (!hasReply) waitingForReply.set(message.id, acceptedAt + replyIndicatorDuration)
      return {
        ...previous,
        accepted: inHistory ? previous.accepted : mergeMessages(previous.accepted, [message]),
        waitingForReply,
        fastPollUntil: acceptedAt + fastPollDuration,
      }
    })
  }, [])

  const messages = useMemo(
    () => (timeline.accepted.length ? [...timeline.history, ...timeline.accepted] : timeline.history),
    [timeline.history, timeline.accepted],
  )

  return { conversation, messages, ready, error, waiting, retryOpen, loadOlder, send }
}
