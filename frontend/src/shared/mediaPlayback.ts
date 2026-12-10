let activeAudio: HTMLAudioElement | null = null

export async function playAudio(audio: HTMLAudioElement) {
  if (activeAudio !== audio) activeAudio?.pause()
  activeAudio = audio
  try {
    await audio.play()
  } catch (error) {
    if (activeAudio === audio) activeAudio = null
    throw error
  }
}

export function releaseAudio(audio: HTMLAudioElement) {
  if (activeAudio === audio) activeAudio = null
  audio.pause()
}
