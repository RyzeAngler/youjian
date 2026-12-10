import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import defaultAvatar from '../assets/default-avatar.gif'
import { warnBackgroundFailure } from '../shared/observability'

const avatarTypes: Record<string, string> = {
  jpeg: 'image/jpeg',
  jpg: 'image/jpeg',
  png: 'image/png',
  gif: 'image/gif',
  webp: 'image/webp',
}
const maxAvatarSize = 5 * 1024 * 1024

export function validateAvatar(file: File) {
  const extension = file.name.split('.').pop()?.toLowerCase() ?? ''
  const type = file.type || avatarTypes[extension]
  if (!Object.values(avatarTypes).includes(type)) return '请选择 JPEG、PNG、GIF 或 WebP 图片。'
  if (file.size > maxAvatarSize) return '请选择不超过 5 MiB 的头像图片。'
  if (!file.size) return '无法读取头像，请重新选择图片。'
  return null
}

export function useAvatar() {
  const [url, setUrl] = useState(defaultAvatar)
  const started = useRef(false)
  const readVersion = useRef(0)

  const read = useCallback(async () => {
    const version = ++readVersion.current
    const blob = await api.getAvatar()
    if (!blob.size || !Object.values(avatarTypes).includes(blob.type)) {
      throw new Error('无法读取头像。')
    }
    if (readVersion.current === version) setUrl(URL.createObjectURL(blob))
  }, [])

  useEffect(() => {
    if (started.current) return
    started.current = true
    void read().catch((failure: unknown) => warnBackgroundFailure('avatar.load_failed', failure))
  }, [read])

  useEffect(() => () => {
    if (url.startsWith('blob:')) URL.revokeObjectURL(url)
  }, [url])

  const upload = useCallback(async (file: File) => {
    const extension = file.name.split('.').pop()?.toLowerCase() ?? ''
    const image = file.type ? file : new File([file], file.name, { type: avatarTypes[extension] })
    await api.uploadAvatar(image)
    await read()
  }, [read])

  return { url, upload }
}
