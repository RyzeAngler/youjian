import { useCallback, useEffect, useRef, useState } from 'react'

const maxAudioSize = 20 * 1024 * 1024
const recordingFormats = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg', 'audio/wav']
const fileExtensions: Record<string, string> = {
  'audio/webm': 'webm',
  'audio/mp4': 'mp4',
  'audio/ogg': 'ogg',
  'audio/wav': 'wav',
}

type RecorderStatus = 'idle' | 'requesting' | 'recording' | 'stopping'

interface Recording {
  recorder: MediaRecorder
  stream: MediaStream
  chunks: Blob[]
  bytes: number
  timer: number
  startedAt: number
}

function stopTracks(stream: MediaStream) {
  stream.getTracks().forEach((track) => track.stop())
}

function recorderError(error: unknown) {
  if (error instanceof DOMException) {
    if (error.name === 'NotAllowedError') return '麦克风权限未开启。'
    if (error.name === 'NotFoundError') return '未找到可用麦克风。'
  }
  return '无法录音，请检查麦克风后重试。'
}

export function useRecorder(
  enabled: boolean,
  onRecorded: (file: File, seconds: number) => void,
  onError: (message: string) => void,
) {
  const [status, setStatus] = useState<RecorderStatus>('idle')
  const [seconds, setSeconds] = useState(0)
  const active = useRef<Recording | null>(null)
  const permission = useRef<symbol | null>(null)

  const release = useCallback(() => {
    permission.current = null
    const recording = active.current
    if (!recording) return
    active.current = null
    window.clearInterval(recording.timer)
    if (recording.recorder.state !== 'inactive') recording.recorder.stop()
    stopTracks(recording.stream)
  }, [])

  const cancel = useCallback(() => {
    release()
    setStatus('idle')
  }, [release])

  useEffect(() => {
    if (!enabled) cancel()
    return release
  }, [cancel, enabled, release])

  async function start() {
    if (!enabled || permission.current || active.current) return
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      onError('当前浏览器无法使用麦克风。')
      return
    }
    const format = recordingFormats.find((type) => MediaRecorder.isTypeSupported(type))
    if (!format) {
      onError('当前浏览器不支持可发送的录音格式。')
      return
    }

    const request = Symbol()
    permission.current = request
    setStatus('requesting')
    let stream: MediaStream | undefined
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      if (permission.current !== request) {
        stopTracks(stream)
        return
      }
      const recorder = new MediaRecorder(stream, { mimeType: format })
      const recording: Recording = {
        recorder,
        stream,
        chunks: [],
        bytes: 0,
        timer: 0,
        startedAt: performance.now(),
      }
      active.current = recording
      recorder.ondataavailable = ({ data }) => {
        if (active.current !== recording || !data.size) return
        recording.bytes += data.size
        if (recording.bytes > maxAudioSize) {
          cancel()
          onError('录音超过 20 MiB，请缩短后重试。')
          return
        }
        recording.chunks.push(data)
      }
      recorder.onerror = () => {
        if (active.current !== recording) return
        cancel()
        onError('录音中断，请重试。')
      }
      recorder.onstop = () => {
        if (active.current !== recording) return
        cancel()
        const mimeType = (recorder.mimeType || format).split(';')[0]
        const extension = fileExtensions[mimeType]
        if (!recording.bytes || !extension) {
          onError('未能读取录音，请重试。')
          return
        }
        const file = new File(recording.chunks, '录音.' + extension, { type: mimeType })
        const elapsed = Math.max(1, Math.round((performance.now() - recording.startedAt) / 1000))
        onRecorded(file, elapsed)
      }
      recorder.start(1000)
      permission.current = null
      setSeconds(0)
      setStatus('recording')
      recording.timer = window.setInterval(() => {
        setSeconds(Math.floor((performance.now() - recording.startedAt) / 1000))
      }, 250)
    } catch (error) {
      if (stream) stopTracks(stream)
      if (permission.current !== request) return
      cancel()
      onError(recorderError(error))
    }
  }

  function stop() {
    const recording = active.current
    if (!recording || recording.recorder.state === 'inactive') return
    setStatus('stopping')
    recording.recorder.stop()
  }

  return { status, seconds, start, stop, cancel }
}
