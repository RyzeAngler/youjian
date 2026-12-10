import { Volume2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, errorMessage } from '../api/client'
import type { ServiceConfigView, VoiceOption } from '../api/types'
import { useAudioPreview } from './useAudioPreview'
import type { UpdateSettings } from './useSettings'

interface VoicePreferenceProps {
  config: ServiceConfigView
  voiceId: string | null
  ttsRevision: number
  update: UpdateSettings
  showToast: (message: string) => void
}

type VoiceCatalog = { items: VoiceOption[]; error?: string }
type SaveError = { value: string; message: string }

function sameService(first: ServiceConfigView, second: ServiceConfigView) {
  return first.base_url === second.base_url && first.model === second.model
    && first.has_api_key === second.has_api_key
}

export function VoicePreference({ config, voiceId, ttsRevision, update, showToast }: VoicePreferenceProps) {
  const configured = Boolean(config.base_url && config.model && config.has_api_key)
  const [catalog, setCatalog] = useState<VoiceCatalog | null>(null)
  const [loadAttempt, setLoadAttempt] = useState(0)
  const [pendingVoice, setPendingVoice] = useState<string | null>(null)
  const [saveError, setSaveError] = useState<SaveError | null>(null)
  const [auditioning, setAuditioning] = useState(false)
  const [manualPreview, setManualPreview] = useState<string | null>(null)
  const auditionRequest = useRef(0)
  const preview = useAudioPreview()
  const saving = pendingVoice !== null
  const loading = catalog === null
  const voices = catalog?.items ?? []
  const savedVoice = voiceId ?? ''
  const customVoice = savedVoice !== '' && !voices.some(({ id }) => id === savedVoice)

  useEffect(() => {
    if (!configured) return
    let active = true
    void api.getTtsVoices().then(({ items }) => {
      if (active) setCatalog({ items })
    }).catch((failure: unknown) => {
      if (active) setCatalog({ items: [], error: errorMessage(failure, '无法读取可用音色。') })
    })
    return () => { active = false }
  }, [configured, loadAttempt])

  useEffect(() => () => { auditionRequest.current += 1 }, [])

  async function saveVoice(value: string) {
    auditionRequest.current += 1
    setAuditioning(false)
    setManualPreview(null)
    preview.stop()
    setSaveError(null)
    setPendingVoice(value)
    try {
      const selected = value || null
      let wroteSelection = false
      const result = await update((current, currentRevision) => {
        if (currentRevision !== ttsRevision || !sameService(config, current.services.tts)
          || current.voice_id === selected) return
        wroteSelection = true
        return { voice_id: selected }
      })
      if (wroteSelection && sameService(config, result.services.tts) && result.voice_id === selected) {
        showToast('已保存')
      }
    } catch (failure) {
      setSaveError({ value, message: errorMessage(failure, '无法保存角色音色。') })
    } finally {
      setPendingVoice(null)
    }
  }

  async function audition() {
    if (preview.playing) {
      preview.stop()
      return
    }
    const request = ++auditionRequest.current
    setAuditioning(true)
    let url = manualPreview
    try {
      if (!url) {
        const result = await api.checkService('tts')
        if (result.service !== 'tts') throw new Error('缺少试听音频')
        url = result.sample_audio.url
      }
      if (request !== auditionRequest.current) return
      await preview.play(url)
      if (request === auditionRequest.current) setManualPreview(null)
    } catch (failure) {
      if (request !== auditionRequest.current) return
      if (url && failure instanceof DOMException && failure.name === 'NotAllowedError') {
        setManualPreview(url)
      } else {
        showToast(errorMessage(failure, '无法播放试听音频，请重试。'))
      }
    } finally {
      if (request === auditionRequest.current) setAuditioning(false)
    }
  }

  if (!configured) {
    return (
      <section id="voice-preference" aria-labelledby="voice-preference-heading" tabIndex={-1}
        className="card-box p-5 space-y-3 scroll-mt-6"
      >
        <p id="voice-preference-heading" className="text-sm font-medium t-primary">角色音色</p>
        <Link to="/settings?tab=services" state={{ service: 'tts' }} replace
          className="inline-block text-sm t-accent hover:underline"
        >
          先配置语音合成
        </Link>
      </section>
    )
  }

  return (
    <section id="voice-preference" aria-labelledby="voice-preference-heading" tabIndex={-1}
      className="card-box p-5 space-y-3 scroll-mt-6"
    >
      <label id="voice-preference-heading" htmlFor="voice-id" className="block text-sm font-medium t-primary">角色音色</label>
      <p id="voice-model" className="text-xs t-secondary break-words">语音合成模型 <span className="font-medium t-primary">{config.model}</span></p>
      <div className="flex flex-col sm:flex-row gap-2.5">
        <select id="voice-id" aria-describedby="voice-model" value={pendingVoice ?? savedVoice} disabled={loading || saving}
          className="input-box flex-1 min-w-0 px-3.5 py-2 rounded-xl text-sm"
          onChange={(event) => void saveVoice(event.currentTarget.value)}
        >
          <option value="">自动（模型默认）</option>
          {voices.map(({ id, label }) => <option value={id} key={id}>{label}</option>)}
          {customVoice && <option value={savedVoice}>已保存 · {savedVoice}</option>}
        </select>
        <button type="button" disabled={loading || saving || auditioning} onClick={() => void audition()}
          className="px-4 py-2 rounded-xl bg-accent-soft t-accent text-xs font-medium inline-flex items-center justify-center gap-1.5 shrink-0 hover:opacity-85 disabled:opacity-60"
        >
          <Volume2 className="w-3.5 h-3.5" />
          <span>{preview.playing ? '停止试听' : auditioning ? '试听中…' : '试听'}</span>
        </button>
      </div>
      {loading && <p role="status" className="text-xs t-muted">正在读取音色…</p>}
      {catalog && !catalog.error && catalog.items.length === 0 && (
        <p role="status" className="text-xs t-secondary">当前模型暂无收录的预设音色。</p>
      )}
      {saving && <p role="status" className="text-xs t-muted">正在保存音色…</p>}
      {catalog?.error && (
        <div role="alert" className="error-box text-xs px-3 py-2 rounded-xl flex justify-between gap-2">
          <span>{catalog.error}</span>
          <button type="button" className="shrink-0 underline" disabled={saving} onClick={() => {
            setCatalog(null)
            setLoadAttempt((current) => current + 1)
          }}>重试读取</button>
        </div>
      )}
      {saveError && (
        <div role="alert" className="error-box text-xs px-3 py-2 rounded-xl flex justify-between gap-2">
          <span>{saveError.message}</span>
          <button type="button" className="shrink-0 underline" disabled={loading}
            onClick={() => void saveVoice(saveError.value)}
          >重试保存</button>
        </div>
      )}
    </section>
  )
}
