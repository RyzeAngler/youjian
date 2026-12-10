import { useState } from 'react'
import { errorMessage } from '../api/client'
import type { Settings } from '../api/types'
import { getBrowserTimezone } from '../shared/format'
import type { UpdateSettings } from './useSettings'
import { VoicePreference } from './VoicePreference'

const mediaPreferences = [
  { field: 'voice_enabled', label: '语音回复', description: '允许她用语音代替文字回复。' },
  { field: 'video_enabled', label: '视频发送', description: '允许她在合适的时候生成并发送视频。' },
] as const
type MediaPreference = (typeof mediaPreferences)[number]['field']
const preferredTimezones = ['Asia/Shanghai', 'Asia/Tokyo', 'Asia/Hong_Kong', 'America/Los_Angeles', 'Europe/London']
const timezones = typeof Intl.supportedValuesOf === 'function' ? Intl.supportedValuesOf('timeZone') : []

interface ChatPreferencesProps {
  active: boolean
  settings: Settings
  ttsRevision: number
  update: UpdateSettings
  showToast: (message: string) => void
}

export function ChatPreferences({ active, settings, ttsRevision, update, showToast }: ChatPreferencesProps) {
  const [pendingMedia, setPendingMedia] = useState<Partial<Record<MediaPreference, boolean>>>({})
  const [pendingTimezone, setPendingTimezone] = useState<string | null>(null)
  const tts = settings.services.tts
  const availableTimezones = [...new Set([...preferredTimezones, getBrowserTimezone(), settings.timezone, ...timezones])]

  async function saveMediaPreference(field: MediaPreference, enabled: boolean) {
    setPendingMedia((current) => ({ ...current, [field]: enabled }))
    try {
      await update({ [field]: enabled })
      showToast('已保存')
    } catch (error) {
      showToast(errorMessage(error, '无法保存开关设置。'))
    } finally {
      setPendingMedia((current) => ({ ...current, [field]: undefined }))
    }
  }

  async function saveTimezone(timezone: string) {
    setPendingTimezone(timezone)
    try {
      await update({ timezone })
      showToast('已保存')
    } catch (error) {
      showToast(errorMessage(error, '无法保存用户时区。'))
    } finally {
      setPendingTimezone(null)
    }
  }

  return (
    <section className="space-y-4" aria-labelledby="preferences-heading">
      <h2 id="preferences-heading" className="text-lg font-semibold t-primary">聊天偏好</h2>
      <div className="card-box px-5">
        {mediaPreferences.map(({ field, label, description }) => {
          const pending = pendingMedia[field]
          const enabled = pending ?? settings[field]
          return (
            <button type="button" key={field} role="switch" aria-checked={enabled}
              aria-disabled={pending !== undefined} aria-labelledby={field + '-label'}
              aria-describedby={field + '-description'}
              className="group flex w-full items-center justify-between gap-4 border-b b-line py-4 text-left last:border-b-0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--accent)] aria-disabled:cursor-wait"
              onClick={() => {
                if (pending === undefined) void saveMediaPreference(field, !enabled)
              }}
            >
              <span>
                <span id={field + '-label'} className="block text-sm font-medium t-primary">{label}</span>
                <span id={field + '-description'} className="mt-1 block text-xs leading-relaxed t-secondary">{description}</span>
              </span>
              <span aria-hidden="true" className="flex h-6 w-11 shrink-0 items-center rounded-full bg-neutral-500 p-0.5 group-aria-checked:bg-[var(--accent)] motion-safe:transition-colors">
                <span className="h-5 w-5 rounded-full bg-white shadow-sm group-aria-checked:translate-x-5 motion-safe:transition-transform" />
              </span>
            </button>
          )
        })}
      </div>
      {active && (
        <VoicePreference key={JSON.stringify([ttsRevision, tts])} config={tts} voiceId={settings.voice_id}
          ttsRevision={ttsRevision} update={update} showToast={showToast} />
      )}
      <div className="card-box p-5 space-y-3">
        <label htmlFor="user-timezone" className="block text-sm font-medium t-primary">用户时区</label>
        <select id="user-timezone" className="input-box w-full sm:w-72 px-3.5 py-2 rounded-xl text-sm"
          value={pendingTimezone ?? settings.timezone}
          disabled={Boolean(pendingTimezone)}
          onChange={(event) => void saveTimezone(event.currentTarget.value)}
        >
          {availableTimezones.map((timezone) => <option value={timezone} key={timezone}>{timezone}</option>)}
        </select>
      </div>
    </section>
  )
}
