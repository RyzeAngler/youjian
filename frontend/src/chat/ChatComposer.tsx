import { ArrowUp, Mic, Square } from 'lucide-react'
import { useLayoutEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { errorMessage } from '../api/client'
import type { MessageInput } from '../api/types'
import { formatDuration } from '../shared/format'
import { useRecorder } from './useRecorder'

interface ChatComposerProps {
  enabled: boolean
  send: (input: MessageInput, key: string) => Promise<void>
  showToast: (message: string) => void
}

interface RecordedDraft {
  audio: File
  seconds: number
  key: string
}

export function ChatComposer({ enabled, send, showToast }: ChatComposerProps) {
  const [text, setText] = useState('')
  const [recordedDraft, setRecordedDraft] = useState<RecordedDraft | null>(null)
  const [sending, setSending] = useState(false)
  const textarea = useRef<HTMLTextAreaElement>(null)
  const inFlight = useRef(false)
  const textAttempt = useRef<{ value: string; key: string } | null>(null)

  async function deliver(input: MessageInput, key: string) {
    if (!enabled || inFlight.current) return false
    inFlight.current = true
    setSending(true)
    try {
      await send(input, key)
      return true
    } catch (error) {
      showToast(errorMessage(error, '发送失败，请重试。'))
      return false
    } finally {
      inFlight.current = false
      setSending(false)
    }
  }

  async function sendRecording(draft: RecordedDraft) {
    if (await deliver({ audio: draft.audio }, draft.key)) setRecordedDraft(null)
  }

  const recorder = useRecorder(enabled, (audio, seconds) => {
    const draft = { audio, seconds, key: crypto.randomUUID() }
    setRecordedDraft(draft)
    void sendRecording(draft)
  }, showToast)
  const recording = recorder.status === 'recording' || recorder.status === 'stopping'

  useLayoutEffect(() => {
    const element = textarea.current
    if (!element || !enabled) return
    element.style.height = '0px'
    element.style.height = Math.min(element.scrollHeight, 112) + 'px'
  }, [enabled, text])

  async function submitText(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const value = text.trim()
    if (!value || !enabled || inFlight.current || recorder.status !== 'idle') return
    if (textAttempt.current?.value !== value) textAttempt.current = { value, key: crypto.randomUUID() }
    if (await deliver({ text: value }, textAttempt.current.key)) {
      textAttempt.current = null
      setText((current) => current.trim() === value ? '' : current)
    }
  }

  const MicIcon = recording ? Square : Mic

  return (
    <footer className="chat-footer header-glass border-t b-line px-4 sm:px-8 py-3.5 shrink-0">
      <div className="max-w-2xl mx-auto">
        {recording && (
          <div className="mb-2.5 px-3.5 py-2 rounded-xl bg-accent-soft t-accent text-xs flex items-center justify-between">
            <span className="flex items-center gap-2">
              <span className="w-2 h-2 rounded-full bg-current animate-pulse" />
              <span>{formatDuration(recorder.seconds)}</span>
            </span>
            <button type="button" onClick={recorder.cancel} className="underline">取消</button>
          </div>
        )}
        {recordedDraft && !recording && (
          <div className="mb-2.5 px-3.5 py-2 rounded-xl bg-accent-soft t-accent text-xs flex items-center justify-between">
            <span>{formatDuration(recordedDraft.seconds)}</span>
            {sending ? <span role="status">发送中…</span> : (
              <div className="flex gap-3">
                <button type="button" className="underline" disabled={!enabled}
                  onClick={() => void sendRecording(recordedDraft)}
                >重试</button>
                <button type="button" className="underline" onClick={() => setRecordedDraft(null)}>取消</button>
              </div>
            )}
          </div>
        )}
        <form onSubmit={(event) => void submitText(event)} className="flex items-end gap-2.5" aria-busy={sending}>
          <button type="button"
            className="w-10 h-10 rounded-full subtle border b-line t-secondary hover:text-primary flex items-center justify-center shrink-0 transition-colors disabled:opacity-60"
            aria-label={recording ? '结束并发送录音' : '语音输入'}
            aria-pressed={recording}
            disabled={!enabled || sending || Boolean(recordedDraft) || recorder.status === 'requesting' || recorder.status === 'stopping'}
            onClick={() => { if (recording) recorder.stop(); else void recorder.start() }}
          >
            <MicIcon className="w-4 h-4" />
          </button>
          <div className="flex-1 min-w-0 input-box rounded-2xl px-4 py-2 focus-within:border-accent">
            <textarea
              ref={textarea}
              rows={1}
              aria-label="发给她的消息"
              placeholder="想跟她说什么？"
              className="w-full bg-transparent text-sm t-primary placeholder:text-[#98989f] focus:outline-none resize-none leading-6 max-h-28 thin-scroll"
              value={text}
              onChange={(event) => setText(event.currentTarget.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.keyCode !== 229) {
                  event.preventDefault()
                  event.currentTarget.form?.requestSubmit()
                }
              }}
            />
          </div>
          <button type="submit" aria-label="发送"
            className="w-10 h-10 rounded-full bg-accent text-white flex items-center justify-center shrink-0 transition-colors disabled:opacity-60"
            disabled={!enabled || sending || recorder.status !== 'idle'}
          >
            <ArrowUp className="w-4 h-4" />
          </button>
        </form>
      </div>
    </footer>
  )
}
