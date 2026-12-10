import { Pause, Play } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { MediaRef } from '../api/types'
import { playAudio, releaseAudio } from '../shared/mediaPlayback'
import { warnBackgroundFailure } from '../shared/observability'
import { readWebmDuration } from './webmDuration'

export function AudioBubble({ media, skin, showToast }: {
  media: MediaRef
  skin: 'bubble-user' | 'bubble-ai'
  showToast: (message: string) => void
}) {
  const player = useRef<HTMLAudioElement>(null)
  const control = useRef<HTMLButtonElement>(null)
  const [playing, setPlaying] = useState(false)
  const [duration, setDuration] = useState(0)
  const [visible, setVisible] = useState(false)
  const isWebm = media.mime_type === 'audio/webm'

  useEffect(() => {
    const audio = player.current
    return () => { if (audio) releaseAudio(audio) }
  }, [])

  useEffect(() => {
    if (!control.current) return
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return
      setVisible(true)
      observer.disconnect()
    })
    observer.observe(control.current)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (!visible || !isWebm) return
    const controller = new AbortController()
    const deadline = window.setTimeout(() => {
      warnBackgroundFailure('audio.duration.timed_out')
      controller.abort()
    }, 5000)
    void readWebmDuration(media.url, controller.signal).then((value) => {
      if (value && !controller.signal.aborted) {
        setDuration((current) => current || Math.max(1, Math.round(value)))
      }
    }).catch((failure: unknown) => {
      if (!controller.signal.aborted) warnBackgroundFailure('audio.duration.read_failed', failure)
    }).finally(() => window.clearTimeout(deadline))
    return () => {
      window.clearTimeout(deadline)
      controller.abort()
    }
  }, [isWebm, media.url, visible])

  function readDuration() {
    const value = player.current?.duration
    if (value !== undefined && Number.isFinite(value) && value > 0) {
      setDuration(Math.max(1, Math.round(value)))
    }
  }

  function togglePlayback() {
    const audio = player.current
    if (!audio) return
    if (!audio.paused) {
      audio.pause()
      return
    }
    void playAudio(audio).catch((error: unknown) => {
      if (!(error instanceof DOMException && error.name === 'AbortError')) {
        showToast('无法播放语音，请重试。')
      }
    })
  }

  const Icon = playing ? Pause : Play
  return (
    <>
      <audio
        ref={player}
        src={media.url}
        preload={visible && !isWebm ? 'metadata' : 'none'}
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onEnded={() => setPlaying(false)}
        onLoadedMetadata={readDuration}
        onDurationChange={readDuration}
      />
      <button ref={control} type="button" aria-label={playing ? '暂停语音' : '播放语音'} onClick={togglePlayback}
        className={'flex items-center gap-2.5 px-3.5 py-2 min-w-[128px] mb-1.5 ' + skin}
      >
        <Icon className="w-3.5 h-3.5 shrink-0" />
        <span aria-hidden="true" className={'flex items-center gap-0.5 h-3.5 ' + (playing ? 'voice-playing' : '')}>
          <span className="w-0.5 h-2 bg-current opacity-60 rounded-full" />
          <span className="w-0.5 h-3.5 bg-current rounded-full" />
          <span className="w-0.5 h-2.5 bg-current opacity-75 rounded-full" />
          <span className="w-0.5 h-3 bg-current rounded-full" />
        </span>
        <span className="text-xs ml-auto opacity-85">{duration ? duration + '"' : '—'}</span>
      </button>
    </>
  )
}
