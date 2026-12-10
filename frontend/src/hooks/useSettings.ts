import { useCallback, useRef, useState } from 'react'
import { api } from '../api/client'
import type { Settings, SettingsPatch } from '../api/types'
import { defaultTimezone, getBrowserTimezone } from '../format'

export type UpdateSettings = (
  patch: SettingsPatch | ((settings: Settings) => SettingsPatch | undefined),
) => Promise<Settings>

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
  } catch {
    // The app can continue using the time zone already saved by the server.
  }
  return result
}

export function useSettings() {
  const [settings, setSettings] = useState<Settings | null>(null)
  const current = useRef<Settings | null>(null)
  const request = useRef<Promise<Settings> | null>(null)
  const writes = useRef<Promise<unknown>>(Promise.resolve())

  const remember = useCallback((value: Settings) => {
    current.current = value
    setSettings(value)
    return value
  }, [])

  const load = useCallback(() => {
    if (current.current) return Promise.resolve(current.current)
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
      const patch = typeof change === 'function' ? change(previous) : change
      return patch ? remember(await api.patchSettings(patch)) : previous
    })
    writes.current = operation.catch(() => undefined)
    return operation
  }, [load, remember])

  return { settings, load, update }
}
