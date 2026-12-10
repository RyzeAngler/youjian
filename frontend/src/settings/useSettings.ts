import { useCallback, useRef, useState } from 'react'
import { api } from '../api/client'
import type { Settings, SettingsPatch } from '../api/types'
import { defaultTimezone, getBrowserTimezone } from '../shared/format'
import { warnBackgroundFailure } from '../shared/observability'

export type UpdateSettings = (
  patch: SettingsPatch | ((settings: Settings, ttsRevision: number) => SettingsPatch | undefined),
) => Promise<Settings>

interface SettingsSnapshot {
  settings: Settings
  ttsRevision: number
}

const timezoneInitializedKey = 'youjian.timezoneInitialized'

async function initializeTimezone(settings: Settings) {
  let result = settings
  try {
    if (localStorage.getItem(timezoneInitializedKey)) return result
    const timezone = getBrowserTimezone()
    if (result.timezone === defaultTimezone && timezone !== defaultTimezone) {
      result = await api.patchSettings({ timezone })
    }
    localStorage.setItem(timezoneInitializedKey, '1')
  } catch (failure) {
    warnBackgroundFailure('settings.timezone.initialize_failed', failure)
  }
  return result
}

export function useSettings() {
  const [snapshot, setSnapshot] = useState<SettingsSnapshot | null>(null)
  const current = useRef<SettingsSnapshot | null>(null)
  const request = useRef<Promise<Settings> | null>(null)
  const writes = useRef<Promise<unknown>>(Promise.resolve())

  const remember = useCallback((value: Settings, updatedTts = false) => {
    // The server masks API keys, so replacing one can leave the public TTS fields identical.
    const ttsRevision = (current.current?.ttsRevision ?? 0) + Number(updatedTts)
    const next = { settings: value, ttsRevision }
    current.current = next
    setSnapshot(next)
    return value
  }, [])

  const load = useCallback(() => {
    if (current.current) return Promise.resolve(current.current.settings)
    request.current ??= api.getSettings()
      .then(initializeTimezone)
      .then(remember)
      .finally(() => { request.current = null })
    return request.current
  }, [remember])

  const update = useCallback<UpdateSettings>((change) => {
    // PATCH returns a full settings snapshot, so commit writes in request order.
    const operation = writes.current.then(async () => {
      const previous = await load()
      const patch = typeof change === 'function' ? change(previous, current.current?.ttsRevision ?? 0) : change
      return patch ? remember(await api.patchSettings(patch), Boolean(patch.services?.tts)) : previous
    })
    writes.current = operation.catch(() => undefined)
    return operation
  }, [load, remember])

  return { settings: snapshot?.settings ?? null, ttsRevision: snapshot?.ttsRevision ?? 0, load, update }
}
