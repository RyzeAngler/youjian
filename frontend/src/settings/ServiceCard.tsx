import { Pause, Play } from 'lucide-react'
import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, errorMessage } from '../api/client'
import type { ServiceConfigPatch, ServiceConfigView, ServiceName } from '../api/types'
import { useAudioPreview } from './useAudioPreview'
import type { UpdateSettings } from './useSettings'

const serviceLabels: Record<ServiceName, string> = {
  llm: '对话模型', stt: '语音识别', tts: '语音合成', image: '图像生成', video: '视频生成',
}
const editableFields = ['base_url', 'model'] as const
const fieldLabels = { base_url: '接口地址', model: '模型名' }
type EditableField = (typeof editableFields)[number]
type FieldDraft = Partial<Record<EditableField, string>>
type Feedback = { ok: true; sample?: string } | { ok: false; message: string }
type Action = 'test' | 'save' | 'clear'

interface ServiceCardProps {
  name: ServiceName
  config: ServiceConfigView
  update: UpdateSettings
  showToast: (message: string) => void
}

export function ServiceCard({ name, config, update, showToast }: ServiceCardProps) {
  const [draft, setDraft] = useState<FieldDraft>({})
  const [editingKey, setEditingKey] = useState(false)
  const [keyDraft, setKeyDraft] = useState('')
  const [action, setAction] = useState<Action | null>(null)
  const [feedback, setFeedback] = useState<Feedback | null>(null)
  const actionLock = useRef(false)
  const preview = useAudioPreview()
  const label = serviceLabels[name]
  const generationCheck = name === 'image' || name === 'video'
  const configured = Boolean(config.base_url && config.model && config.has_api_key)
  const showKeyStatus = config.has_api_key && !editingKey

  async function save(fields: readonly EditableField[], apiKey?: string | null) {
    await update((settings) => {
      const patch: ServiceConfigPatch = {}
      for (const field of fields) {
        if (draft[field] === undefined) continue
        const value = draft[field].trim() || null
        if (value !== settings.services[name][field]) patch[field] = value
      }
      if (apiKey !== undefined) patch.api_key = apiKey
      return Object.keys(patch).length ? { services: { [name]: patch } } : undefined
    })
    setDraft((current) => {
      const next = { ...current }
      for (const field of fields) {
        if (next[field] === draft[field]) delete next[field]
      }
      return next
    })
  }

  function saveField(field: EditableField) {
    if (draft[field] === undefined) return
    void save([field]).catch((error: unknown) => {
      setFeedback({ ok: false, message: errorMessage(error, '无法保存服务设置。') })
    })
  }

  async function run(next: Action) {
    if (actionLock.current) return
    const key = keyDraft.trim()
    if (next === 'save' && !key) {
      setFeedback({ ok: false, message: '请输入 API Key。' })
      return
    }
    actionLock.current = true
    setAction(next)
    setFeedback(null)
    preview.stop()

    try {
      if (next === 'clear') {
        await save([], null)
      } else {
        await save(editableFields, key || undefined)
      }
      if (next === 'clear' || key) {
        setKeyDraft('')
        setEditingKey(false)
      }
      if (next === 'test') {
        const result = await api.checkService(name)
        setFeedback({ ok: true, sample: result.service === 'tts' ? result.sample_audio.url : undefined })
      } else {
        showToast('已保存')
      }
    } catch (error) {
      setFeedback({ ok: false, message: errorMessage(error, next === 'test' ? '测试失败，请重试。' : '无法保存服务设置。') })
    } finally {
      actionLock.current = false
      setAction(null)
    }
  }

  async function togglePreview(url: string) {
    if (preview.playing) {
      preview.stop()
      return
    }
    try {
      await preview.play(url)
    } catch {
      showToast('无法播放试听音频，请重试。')
    }
  }

  const PreviewIcon = preview.playing ? Pause : Play
  const sample = feedback?.ok ? feedback.sample : undefined

  return (
    <article className="card-box p-5 space-y-3.5 scroll-mt-6" id={'service-' + name} tabIndex={-1}
      aria-labelledby={'service-heading-' + name}
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2.5">
          <h3 id={'service-heading-' + name} className="text-sm font-semibold t-primary">{label}</h3>
          <span className={'px-2 py-0.5 rounded-full text-[11px] font-medium ' + (configured ? 'badge-ok' : 'badge-warn')}>
            {configured ? '已配置' : '未配置'}
          </span>
        </div>
        <div className="relative group shrink-0">
          <button type="button" disabled={Boolean(action)} onClick={() => void run('test')}
            aria-describedby={generationCheck ? 'test-cost-' + name : undefined}
            className="px-3 py-1.5 rounded-lg subtle border b-line text-xs font-medium t-primary hover:opacity-85 disabled:opacity-60"
          >
            {action === 'test' ? '测试中…' : '测试'}
          </button>
          {generationCheck && (
            <span id={'test-cost-' + name}
              className="hidden group-hover:block group-focus-within:block pointer-events-none absolute z-10 right-0 top-full mt-1 whitespace-nowrap rounded-lg bg-neutral-900 text-white px-2.5 py-1.5 text-[11px]"
            >
              测试可能产生费用
            </span>
          )}
        </div>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        {editableFields.map((field) => (
          <input type="text" key={field} autoComplete="off" spellCheck={false}
            aria-label={label + ' ' + fieldLabels[field]} placeholder={fieldLabels[field]}
            className="input-box min-w-0 px-3.5 py-2 rounded-xl text-sm"
            value={draft[field] ?? config[field] ?? ''}
            disabled={Boolean(action)}
            onChange={(event) => {
              const value = event.currentTarget.value
              setDraft((current) => ({ ...current, [field]: value }))
              setFeedback(null)
            }}
            onBlur={() => saveField(field)}
          />
        ))}
      </div>
      {showKeyStatus ? (
        <div className="flex items-center justify-between px-3.5 py-2 rounded-xl subtle border b-line text-xs">
          <span className="t-primary font-medium">API Key 已设置</span>
          <div className="flex items-center gap-3">
            <button type="button" className="t-secondary hover:text-primary" disabled={Boolean(action)}
              onClick={() => { setEditingKey(true); setFeedback(null) }}
            >替换</button>
            <button type="button" className="text-red-500 hover:underline" disabled={Boolean(action)}
              onClick={() => void run('clear')}
            >清除</button>
          </div>
        </div>
      ) : (
        <form className="flex gap-2" onSubmit={(event) => { event.preventDefault(); void run('save') }}>
          <input type="password" autoComplete="new-password" spellCheck={false} placeholder="API Key"
            value={keyDraft} disabled={Boolean(action)} aria-label={label + ' API Key'}
            className="input-box flex-1 min-w-0 px-3.5 py-2 rounded-xl text-sm"
            onChange={(event) => setKeyDraft(event.currentTarget.value)}
          />
          <button type="submit" disabled={Boolean(action)}
            className="px-4 py-2 rounded-xl bg-accent text-white text-xs font-medium shrink-0 disabled:opacity-60"
          >
            {action === 'save' ? '保存中…' : '保存'}
          </button>
        </form>
      )}
      {name === 'tts' && configured && (
        <Link to="/settings#voice-preference" replace className="inline-block text-sm t-accent hover:underline">
          选择角色音色
        </Link>
      )}
      {feedback && (
        feedback.ok ? (
          <div role="status" className="badge-ok text-xs px-3 py-2 rounded-xl flex items-center justify-between gap-2">
            <span>{generationCheck ? '生成请求已接受' : sample ? '连接正常，试听音频已就绪' : '连接正常'}</span>
            {sample && (
              <button type="button" className="inline-flex items-center gap-1.5 font-medium shrink-0 hover:underline"
                onClick={() => void togglePreview(sample)}
              >
                <PreviewIcon className="w-3.5 h-3.5" />
                {preview.playing ? '暂停' : '试听'}
              </button>
            )}
          </div>
        ) : <div role="alert" className="error-box text-xs px-3 py-2 rounded-xl">{feedback.message}</div>
      )}
    </article>
  )
}
