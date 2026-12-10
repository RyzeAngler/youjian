import { Volume2 } from 'lucide-react'
import { useState } from 'react'
import { api, errorMessage } from '../api/client'
import type { ReplyMode, Settings } from '../api/types'
import { getBrowserTimezone } from '../format'
import { useAudioPreview } from '../hooks/useAudioPreview'
import type { UpdateSettings } from '../hooks/useSettings'

const replyModes: Record<ReplyMode, string> = {
  text: '仅文字', audio: '仅语音', both: '文字和语音',
}
const preferredTimezones = ['Asia/Shanghai', 'Asia/Tokyo', 'Asia/Hong_Kong', 'America/Los_Angeles', 'Europe/London']
const timezones = typeof Intl.supportedValuesOf === 'function' ? Intl.supportedValuesOf('timeZone') : []

interface ChatPreferencesProps {
  settings: Settings
  update: UpdateSettings
  showToast: (message: string) => void
}

export function ChatPreferences({ settings, update, showToast }: ChatPreferencesProps) {
  const [voiceDraft, setVoiceDraft] = useState<string | null>(null)
  const [auditioning, setAuditioning] = useState(false)
  const [manualPreview, setManualPreview] = useState<string | null>(null)
  const [pendingMode, setPendingMode] = useState<ReplyMode | null>(null)
  const [pendingTimezone, setPendingTimezone] = useState<string | null>(null)
  const preview = useAudioPreview()
  const voice = voiceDraft ?? settings.voice_id ?? ''
  const availableTimezones = [...new Set([...preferredTimezones, getBrowserTimezone(), settings.timezone, ...timezones])]

  async function saveMode(mode: ReplyMode) {
    if (pendingMode || settings.reply_mode === mode) return
    setPendingMode(mode)
    try {
      await update({ reply_mode: mode })
      showToast('已保存')
    } catch (error) {
      showToast(errorMessage(error, '无法保存回复方式。'))
    } finally {
      setPendingMode(null)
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

  async function saveVoice(value: string) {
    const voiceId = value.trim() || null
    await update((current) => current.voice_id === voiceId ? undefined : { voice_id: voiceId })
    setVoiceDraft((current) => current === value ? null : current)
  }

  async function audition() {
    if (preview.playing) {
      preview.stop()
      return
    }
    setAuditioning(true)
    let url = manualPreview
    try {
      if (!url) {
        await saveVoice(voice)
        const result = await api.checkService('tts')
        if (result.service !== 'tts') throw new Error('缺少试听音频')
        url = result.sample_audio.url
      }
      await preview.play(url)
      setManualPreview(null)
    } catch (error) {
      if (url && error instanceof DOMException && error.name === 'NotAllowedError') {
        setManualPreview(url)
      } else {
        showToast(errorMessage(error, '无法播放试听音频，请重试。'))
      }
    } finally {
      setAuditioning(false)
    }
  }

  return (
    <section className="space-y-4" aria-labelledby="preferences-heading">
      <h2 id="preferences-heading" className="text-lg font-semibold t-primary">聊天偏好</h2>
      <div className="card-box p-5 space-y-3">
        <p id="reply-mode-label" className="block text-sm font-medium t-primary">回复方式</p>
        <div className="grid grid-cols-3 gap-2.5" role="group" aria-labelledby="reply-mode-label">
          {(Object.keys(replyModes) as ReplyMode[]).map((mode) => {
            const selected = (pendingMode ?? settings.reply_mode) === mode
            return (
              <button type="button" key={mode} onClick={() => void saveMode(mode)} aria-pressed={selected}
                disabled={Boolean(pendingMode)}
                className={'py-2.5 px-2 sm:px-3 rounded-xl text-xs font-medium border transition-all ' + (
                  selected ? 'bg-accent text-white border-transparent' : 'subtle t-primary b-line hover:opacity-85'
                )}
              >
                {replyModes[mode]}
              </button>
            )
          })}
        </div>
      </div>
      <div className="card-box p-5 space-y-3">
        <label htmlFor="voice-id" className="block text-sm font-medium t-primary">角色音色</label>
        <div className="flex flex-col sm:flex-row gap-2.5">
          <input id="voice-id" type="text" value={voice} placeholder="voice_id"
            className="input-box flex-1 min-w-0 px-3.5 py-2 rounded-xl text-sm"
            disabled={auditioning}
            onChange={(event) => {
              setVoiceDraft(event.currentTarget.value)
              setManualPreview(null)
              preview.stop()
            }}
            onBlur={() => {
              if (voiceDraft === null) return
              void saveVoice(voiceDraft).catch((error: unknown) => {
                showToast(errorMessage(error, '无法保存角色音色。'))
              })
            }}
          />
          <button type="button" disabled={auditioning} onClick={() => void audition()}
            className="px-4 py-2 rounded-xl bg-accent-soft t-accent text-xs font-medium inline-flex items-center justify-center gap-1.5 shrink-0 hover:opacity-85 disabled:opacity-60"
          >
            <Volume2 className="w-3.5 h-3.5" />
            <span>{preview.playing ? '播放中...' : auditioning ? '试听中…' : '试听'}</span>
          </button>
        </div>
      </div>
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
