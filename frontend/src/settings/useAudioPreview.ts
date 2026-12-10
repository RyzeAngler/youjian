import { useCallback, useEffect, useRef, useState } from 'react'
import { playAudio, releaseAudio } from '../shared/mediaPlayback'

export function useAudioPreview() {
  const [playing, setPlaying] = useState(false)
  const player = useRef<HTMLAudioElement | null>(null)

  const dispose = useCallback(() => {
    const audio = player.current
    if (!audio) return
    player.current = null
    audio.onplay = audio.onpause = audio.onended = null
    releaseAudio(audio)
    audio.removeAttribute('src')
    audio.load()
  }, [])

  useEffect(() => dispose, [dispose])

  const stop = useCallback(() => {
    dispose()
    setPlaying(false)
  }, [dispose])

  const play = useCallback(async (url: string) => {
    stop()
    const audio = new Audio(url)
    player.current = audio
    audio.onplay = () => setPlaying(true)
    audio.onpause = audio.onended = () => setPlaying(false)
    try {
      await playAudio(audio)
    } catch (error) {
      if (player.current !== audio) return
      stop()
      throw error
    }
  }, [stop])

  return { playing, play, stop }
}
