import { Heart, Settings as SettingsIcon } from 'lucide-react'
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { errorMessage } from '../api/client'
import type { MessageInput, Settings } from '../api/types'
import { ChatComposer } from '../components/ChatComposer'
import { Lightbox } from '../components/Lightbox'
import { MemoryDrawer } from '../components/MemoryDrawer'
import { MessageBubble } from '../components/MessageBubble'
import { defaultTimezone } from '../format'
import { useMessages } from '../hooks/useMessages'

interface ChatPageProps {
  active: boolean
  avatar: string
  settings: Settings | null
  loadSettings: () => Promise<Settings>
  showToast: (message: string) => void
}

const headerButton = 'inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium subtle t-primary border b-line hover:opacity-85 transition-opacity'

export function ChatPage({ active, avatar, settings, loadSettings, showToast }: ChatPageProps) {
  const { conversation, messages, ready, error, waiting, retryOpen, loadOlder, send } = useMessages(active, loadSettings)
  const [memoriesOpen, setMemoriesOpen] = useState(false)
  const [image, setImage] = useState<string | null>(null)
  const scrollArea = useRef<HTMLElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const anchor = useRef<{ element: HTMLElement; top: number } | null>(null)
  const nearBottom = useRef(true)

  const name = settings?.persona.name ?? conversation?.character_name ?? '小满'
  const timezone = settings?.timezone ?? defaultTimezone

  const scrollToLatest = useCallback(() => {
    nearBottom.current = true
    const area = scrollArea.current
    if (area) area.scrollTop = area.scrollHeight
  }, [])

  const getOlderMessages = useCallback(() => {
    if (!ready) return
    void loadOlder(() => {
      const area = scrollArea.current
      const first = content.current?.querySelector<HTMLElement>('[data-message-id]')
      if (area?.clientHeight && first) anchor.current = { element: first, top: first.getBoundingClientRect().top }
    }).catch((failure: unknown) => showToast(errorMessage(failure, '暂时无法加载更早的消息。')))
  }, [loadOlder, ready, showToast])

  useLayoutEffect(() => {
    const area = scrollArea.current
    if (!active || !area) return
    const saved = anchor.current
    anchor.current = null
    if (saved?.element.isConnected) {
      area.scrollTop += saved.element.getBoundingClientRect().top - saved.top
      nearBottom.current = area.scrollHeight - area.scrollTop - area.clientHeight < 64
    } else if (nearBottom.current) {
      scrollToLatest()
    }
  }, [active, messages, scrollToLatest])

  useEffect(() => {
    const area = scrollArea.current
    const list = content.current
    if (!area || !list) return
    if (!active) {
      list.querySelectorAll<HTMLMediaElement>('audio, video').forEach((media) => media.pause())
      setMemoriesOpen(false)
      setImage(null)
      return
    }
    const observer = new ResizeObserver(() => {
      if (nearBottom.current) scrollToLatest()
      if (area.scrollHeight <= area.clientHeight && list.childElementCount) getOlderMessages()
    })
    observer.observe(area)
    observer.observe(list)
    return () => observer.disconnect()
  }, [active, getOlderMessages, scrollToLatest])

  function sendToConversation(input: MessageInput, key: string) {
    return send(input, key, () => { nearBottom.current = true })
  }

  return (
    <div className={active ? 'flex-1 flex flex-col min-h-0 app-bg' : 'hidden'}>
      <header className="h-16 px-4 sm:px-8 header-glass border-b b-line flex items-center justify-between gap-2 shrink-0 z-20">
        <div className="flex items-center gap-3 min-w-0">
          <div className="relative shrink-0">
            <img src={avatar} alt={name} className="w-9 h-9 rounded-full object-cover" />
            <span className="absolute bottom-0 right-0 w-2.5 h-2.5 bg-emerald-500 rounded-full ring-2 ring-white" />
          </div>
          <div className="min-w-0">
            <h1 className="font-semibold text-base t-primary truncate leading-tight">{name}</h1>
            <p className="text-[11px] t-muted truncate" role="status">{waiting ? '正在输入...' : '在线'}</p>
          </div>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <button type="button" className={headerButton} onClick={() => setMemoriesOpen(true)}>
            <Heart className="w-3.5 h-3.5 t-accent" />
            <span>她记得的事</span>
          </button>
          <Link to="/settings" className={headerButton}>
            <SettingsIcon className="w-3.5 h-3.5 t-secondary" />
            <span>设置</span>
          </Link>
        </div>
      </header>
      <main ref={scrollArea} aria-label="聊天记录" aria-busy={!ready && !error}
        className="flex-1 overflow-y-auto thin-scroll px-4 sm:px-8 py-6"
        onScroll={(event) => {
          const area = event.currentTarget
          nearBottom.current = area.scrollHeight - area.scrollTop - area.clientHeight < 64
          if (area.scrollTop <= 24) getOlderMessages()
        }}
        onWheel={(event) => {
          if (event.deltaY < 0 && event.currentTarget.scrollTop === 0) getOlderMessages()
        }}
      >
        <div ref={content} className="max-w-2xl mx-auto space-y-5">
          {error && (
            <div role="alert" className="error-box px-3.5 py-2.5 rounded-xl text-xs flex justify-between gap-2">
              <span>{error}</span>
              <button type="button" className="shrink-0 underline" onClick={retryOpen}>重试</button>
            </div>
          )}
          {messages.map((message) => (
            <MessageBubble key={message.id} message={message} avatar={avatar} name={name}
              replyMode={settings?.reply_mode ?? 'text'} timezone={timezone} onPreviewImage={setImage}
              showToast={showToast}
            />
          ))}
        </div>
      </main>
      <ChatComposer enabled={active && ready} send={sendToConversation} showToast={showToast} />
      {active && memoriesOpen && <MemoryDrawer timezone={timezone} onClose={() => setMemoriesOpen(false)} />}
      {active && image && <Lightbox image={image} onClose={() => setImage(null)} />}
    </div>
  )
}
