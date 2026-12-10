import { CircleAlert } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { Message, ReplyMode } from '../api/types'
import { formatTime } from '../format'
import { AudioBubble } from './AudioBubble'

interface MessageBubbleProps {
  message: Message
  avatar: string
  name: string
  replyMode: ReplyMode
  timezone: string
  onPreviewImage: (url: string) => void
  showToast: (message: string) => void
}

export function MessageBubble({
  message, avatar, name, replyMode, timezone, onPreviewImage, showToast,
}: MessageBubbleProps) {
  const [showTranscript, setShowTranscript] = useState(false)
  const isUser = message.role === 'user'
  const skin = isUser ? 'bubble-user' : 'bubble-ai'
  const hidesTranscript = (isUser || replyMode === 'audio') && message.parts.some((part) => part.type === 'audio')

  return (
    <div data-message-id={message.id} className={'flex items-start gap-3 ' + (isUser ? 'justify-end' : 'justify-start')}>
      {!isUser && <img src={avatar} alt={name} className="w-8 h-8 rounded-full object-cover shrink-0 mt-0.5" />}
      <div className={'min-w-0 flex flex-col max-w-[80%] sm:max-w-[70%] ' + (isUser ? 'items-end' : 'items-start')}>
        {message.parts.map((part, index) => {
          switch (part.type) {
            case 'text':
              if (hidesTranscript && !showTranscript) {
                return (
                  <button type="button" key={index} onClick={() => setShowTranscript(true)}
                    className="text-[11px] t-muted hover:text-primary px-1 mb-1"
                  >
                    {isUser ? '查看转写' : '转文字'}
                  </button>
                )
              }
              if (hidesTranscript && isUser) {
                return (
                  <div className="px-3.5 py-2 text-xs surface border b-line rounded-xl t-secondary mb-1 whitespace-pre-wrap break-words max-w-full" key={index}>
                    {part.text}
                  </div>
                )
              }
              return (
                <div className={'px-4 py-2.5 text-sm leading-relaxed mb-1.5 whitespace-pre-wrap break-words max-w-full ' + skin} key={index}>
                  {part.text}
                </div>
              )
            case 'audio':
              return <AudioBubble key={index} media={part.media} skin={skin} showToast={showToast} />
            case 'image':
              return (
                <button type="button" key={index} onClick={() => onPreviewImage(part.media.url)}
                  className="overflow-hidden rounded-2xl border b-line max-w-[min(260px,100%)] sm:max-w-[min(300px,100%)] mb-1.5 cursor-zoom-in"
                  aria-label="放大照片"
                >
                  <img src={part.media.url} alt="照片" className="w-full h-auto object-cover" />
                </button>
              )
            case 'video':
              return (
                <video key={index} controls playsInline preload="metadata" src={part.media.url}
                  aria-label="视频"
                  className="rounded-2xl border b-line max-w-[min(260px,100%)] sm:max-w-[min(300px,100%)] mb-1.5"
                />
              )
            case 'error':
              return (
                <div key={index} className="error-box px-3.5 py-2.5 rounded-xl text-xs flex items-center gap-2.5 mb-1.5 max-w-full">
                  <CircleAlert className="w-4 h-4 shrink-0" />
                  <span className="min-w-0 break-words">{part.error.message}</span>
                  {part.error.service && (
                    <Link to="/settings?tab=services" state={{ service: part.error.service }}
                      className="underline font-medium shrink-0"
                    >
                      去设置
                    </Link>
                  )}
                </div>
              )
          }
        })}
        <time className="text-[10px] t-muted px-1" dateTime={message.created_at}>
          {formatTime(message.created_at, timezone)}
        </time>
      </div>
    </div>
  )
}
