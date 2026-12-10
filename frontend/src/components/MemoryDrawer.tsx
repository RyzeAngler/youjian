import { X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { api, errorMessage } from '../api/client'
import type { MemoryItem } from '../api/types'
import { formatUpdatedAt } from '../format'
import { OverlayDialog } from './OverlayDialog'

const memoryLabels: Record<MemoryItem['kind'], string> = {
  preference: '偏好',
  fact: '事实',
  event: '日程',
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
                : items.length === 0 && <p className="text-xs t-muted">暂无记忆</p>
            )}
            {items?.map((item) => (
              <article className="card-box p-3.5 space-y-1.5" key={item.id}>
                <div className="flex items-center justify-between text-[11px]">
                  <span className="px-2 py-0.5 rounded-md bg-accent-soft t-accent font-medium">{memoryLabels[item.kind]}</span>
                  <time className="t-muted" dateTime={item.updated_at}>{formatUpdatedAt(item.updated_at, timezone)}</time>
                </div>
                <p className="text-sm t-primary leading-relaxed whitespace-pre-wrap break-words">{item.fact}</p>
              </article>
            ))}
          </div>
        </div>
      </div>
    </OverlayDialog>
  )
}
