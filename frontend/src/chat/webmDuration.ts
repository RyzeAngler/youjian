import { ApiError } from '../api/client'
import { warnBackgroundFailure } from '../shared/observability'

const headerLimit = 4 * 1024
const tailLimit = 256 * 1024
const cache = new Map<string, number>()

async function readRange(url: string, range: string, maxBytes: number, signal: AbortSignal) {
  const response = await fetch(url, { headers: { Range: 'bytes=' + range }, signal })
  const length = Number(response.headers.get('Content-Length'))
  const partial = response.headers.get('Content-Range')?.match(/^bytes (\d+)-\d+\/\d+$/)
  if (!response.ok) {
    await response.body?.cancel()
    throw new ApiError('无法读取音频时长。', response.status, 'audio_duration_unavailable')
  }
  if (!length || length > maxBytes || (response.status === 206 && !partial)) {
    await response.body?.cancel()
    return null
  }
  return { start: partial ? Number(partial[1]) : 0, bytes: new Uint8Array(await response.arrayBuffer()) }
}

function clusterStart(bytes: Uint8Array) {
  // WebM Cluster element ID. Each cluster preserves its original timestamp.
  return bytes.findIndex((byte, index) => byte === 0x1f && bytes[index + 1] === 0x43
    && bytes[index + 2] === 0xb6 && bytes[index + 3] === 0x75)
}

async function readSample(url: string, signal: AbortSignal) {
  const tail = await readRange(url, '-' + tailLimit, tailLimit, signal)
  if (!tail) return null
  if (!tail.start) return new Blob([tail.bytes], { type: 'audio/webm' })

  const header = await readRange(url, '0-' + (headerLimit - 1), headerLimit, signal)
  if (!header) return null
  const headerEnd = clusterStart(header.bytes)
  const tailStart = clusterStart(tail.bytes)
  if (headerEnd <= 0 || tailStart < 0) return null
  // Keep the container and track headers, then resume at a complete cluster near
  // the end. The native decoder can still determine the absolute end timestamp.
  return new Blob([header.bytes.slice(0, headerEnd), tail.bytes.slice(tailStart)], { type: 'audio/webm' })
}

function readNativeDuration(sample: Blob, signal: AbortSignal) {
  const url = URL.createObjectURL(sample)
  const audio = new Audio()
  audio.preload = 'metadata'

  return new Promise<number | null>((resolve) => {
    const timer = window.setTimeout(() => {
      warnBackgroundFailure('audio.duration.decode_timeout')
      finish(null)
    }, 3000)
    const abort = () => finish(null)

    function finish(duration: number | null) {
      window.clearTimeout(timer)
      signal.removeEventListener('abort', abort)
      audio.onloadedmetadata = audio.onseeked = audio.onerror = null
      audio.removeAttribute('src')
      audio.load()
      URL.revokeObjectURL(url)
      resolve(duration !== null && Number.isFinite(duration) && duration > 0 ? duration : null)
    }

    if (signal.aborted) {
      finish(null)
      return
    }
    signal.addEventListener('abort', abort, { once: true })
    audio.onerror = () => {
      warnBackgroundFailure('audio.duration.decode_failed')
      finish(null)
    }
    audio.onseeked = () => finish(audio.duration)
    audio.onloadedmetadata = () => {
      if (audio.duration !== Infinity) {
        finish(audio.duration)
        return
      }
      // MediaRecorder may omit a declared duration. Seek on the isolated local
      // sample to let the browser determine the endpoint without moving playback.
      try {
        audio.currentTime = 1e9
      } catch (failure) {
        warnBackgroundFailure('audio.duration.seek_failed', failure)
        finish(null)
      }
    }
    audio.src = url
  })
}

export async function readWebmDuration(url: string, signal: AbortSignal) {
  const known = cache.get(url)
  if (known !== undefined) return known
  const sample = await readSample(url, signal)
  if (!sample) return null
  const duration = await readNativeDuration(sample, signal)
  if (duration !== null) cache.set(url, duration)
  return duration
}
