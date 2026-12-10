import { X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { api, errorMessage } from '../api/client'
import type { MemoryItem } from '../api/types'
import { formatUpdatedAt } from '../shared/format'
import { OverlayDialog } from './OverlayDialog'

const sections = [
  { kind: 'fact', title: '关于你' },
  { kind: 'preference', title: '喜好和习惯' },
  { kind: 'event', title: '近况和约定' },
] as const

function MemorySection({ kind, title, items, timezone }: {
  kind: MemoryItem['kind']; title: string; items: MemoryItem[]; timezone: string
}) {
  const entries = items.filter((item) => item.kind === kind)
  if (!entries.length) return null

  return (
    <section aria-label={title} className="mb-6">
      <h3 className="text-xs font-semibold t-muted mb-2.5">{title}</h3>
      {kind === 'preference' ? (
        <ul className="flex flex-wrap gap-2">
          {entries.map((item) => <li key={item.id} className="px-3 py-1.5 text-sm rounded-full bg-accent-soft t-accent">{item.fact}</li>)}
        </ul>
      ) : kind === 'event' ? (
        <ol className="border-l b-line ml-1 pl-4 space-y-4">
          {entries.sort((a, b) => Date.parse(a.event_at ?? a.updated_at) - Date.parse(b.event_at ?? b.updated_at)).map((item) => (
            <li key={item.id}>
              <div className="text-xs t-muted flex gap-2">
                {item.event_at && <time dateTime={item.event_at}>{formatUpdatedAt(item.event_at, timezone)}</time>}
                {item.status && <span>{item.status === 'pending' ? '找机会问问' : '不用再问'}</span>}
              </div>
              <p className="text-sm t-primary mt-1 break-words">{item.fact}</p>
            </li>
          ))}
        </ol>
      ) : (
        <ul className="card-box px-3.5 divide-y divide-black/5">
          {entries.map((item) => <li key={item.id} className="py-2.5 text-sm t-primary break-words">{item.fact}</li>)}
        </ul>
      )}
    </section>
  )
}

export function MemoryDrawer({ timezone, onClose }: { timezone: string; onClose: () => void }) {
  const [items, setItems] = useState<MemoryItem[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const activeRequest = useRef<{ attempt: number; promise: ReturnType<typeof api.getMemories> }>()

  useEffect(() => {
    if (activeRequest.current?.attempt !== attempt) {
      activeRequest.current = { attempt, promise: api.getMemories() }
    }
    let active = true
    activeRequest.current.promise.then(({ items }) => {
      if (active) setItems([...items].sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at)))
    }).catch((failure: unknown) => {
      if (active) setError(errorMessage(failure, '无法读取记忆，请重试。'))
    })
    return () => { active = false }
  }, [attempt])

  return (
    <OverlayDialog label="她记得的事" onClose={onClose}>
      <div
        className="absolute inset-0 overflow-hidden bg-black/25 backdrop-blur-[2px]"
        onClick={(event) => { if (event.target === event.currentTarget) onClose() }}
      >
        <div className="memory-panel absolute inset-y-0 right-0 w-full max-w-sm surface border-l b-line shadow-2xl flex flex-col">
          <div className="h-16 px-5 border-b b-line flex items-center justify-between shrink-0">
            <h2 className="text-base font-semibold t-primary">她记得的事</h2>
            <button type="button" aria-label="关闭记忆" className="p-1.5 rounded-lg t-secondary hover:opacity-75"
              onClick={onClose}
            >
              <X className="w-4 h-4" />
            </button>
          </div>
          <div className="flex-1 overflow-y-auto thin-scroll p-4 space-y-2.5">
            {error ? (
              <div role="alert" className="error-box px-3.5 py-2.5 rounded-xl text-xs flex justify-between gap-2">
                <span>{error}</span>
                <button type="button" className="shrink-0 underline" onClick={() => {
                  setError(null)
                  setAttempt((current) => current + 1)
                }}>重试</button>
              </div>
            ) : (
              items === null
                ? <p role="status" className="text-xs t-muted">正在读取…</p>
                : items.length === 0 && <p className="text-xs t-secondary">她记下的喜好和约定会出现在这里。</p>
            )}
            {items && sections.map(({ kind, title }) => (
              <MemorySection key={kind} kind={kind} title={title} timezone={timezone} items={items} />
            ))}
          </div>
        </div>
      </div>
    </OverlayDialog>
  )
}
