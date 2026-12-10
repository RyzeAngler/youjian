import { Camera, X } from 'lucide-react'
import { useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { errorMessage } from '../api/client'
import type { DialogueExample, Persona } from '../api/types'
import { validateAvatar } from './useAvatar'
import type { UpdateSettings } from './useSettings'

interface PersonaFormProps {
  persona: Persona
  avatar: string
  uploadAvatar: (file: File) => Promise<void>
  update: UpdateSettings
  showToast: (message: string) => void
}

type ExampleDraft = DialogueExample & { id: number }

const dialogueFields = [
  { field: 'user', label: '你说的话', placeholder: '你说「今天好累。」' },
  { field: 'assistant', label: '她的回复', placeholder: '她回「我在呢，慢慢说。」' },
] as const

function PersonaIdentity({ avatar, name, upload, showToast, children }: {
  avatar: string
  name: string
  upload: (file: File) => Promise<void>
  showToast: (message: string) => void
  children: ReactNode
}) {
  const chooser = useRef<HTMLInputElement>(null)
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function changeAvatar(file: File) {
    const invalid = validateAvatar(file)
    setError(invalid)
    if (invalid || uploading) return
    setUploading(true)
    try {
      await upload(file)
      showToast('头像已更新')
    } catch (failure) {
      setError(errorMessage(failure, '无法更新头像，请重试。'))
    } finally {
      setUploading(false)
    }
  }

  return (
    <div className="card-box p-5">
      <div className="flex items-center gap-4">
        <button type="button" aria-label="上传头像" disabled={uploading}
          className="relative w-16 h-16 rounded-full overflow-hidden shrink-0 group ring-2 ring-transparent hover:ring-[#0071e3]/40 focus-visible:ring-accent transition-all"
          onClick={() => chooser.current?.click()}
        >
          <img src={avatar} alt={name} className="w-full h-full object-cover" />
          <span className={'absolute inset-0 bg-black/40 flex items-center justify-center text-white transition-opacity ' + (
            uploading ? 'opacity-100' : 'opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100'
          )}>
            {uploading ? <span className="text-[10px]">上传中</span> : <Camera className="w-4 h-4" />}
          </span>
        </button>
        <input ref={chooser} className="hidden" type="file" accept="image/jpeg,image/png,image/gif,image/webp"
          aria-label="头像文件"
          onChange={(event) => {
            const file = event.currentTarget.files?.[0]
            event.currentTarget.value = ''
            if (file) void changeAvatar(file)
          }}
        />
        {children}
      </div>
      {error && <p role="alert" className="text-xs mt-2 text-red-700">{error}</p>}
    </div>
  )
}

export function PersonaForm({ persona, avatar, uploadAvatar, update, showToast }: PersonaFormProps) {
  const [name, setName] = useState(persona.name)
  const [description, setDescription] = useState(persona.description)
  const [examples, setExamples] = useState<ExampleDraft[]>(
    () => persona.dialogue_examples.map((example, id) => ({ ...example, id })),
  )
  const nextId = useRef(examples.length)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  function updateExample(id: number, field: keyof DialogueExample, value: string) {
    setExamples((current) => current.map((example) => example.id === id ? { ...example, [field]: value } : example))
  }

  function addExample() {
    const id = nextId.current++
    setExamples((current) => [...current, { id, user: '', assistant: '' }])
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saving) return
    const nextName = name.trim()
    const nextDescription = description.trim()
    const nextExamples = examples.map(({ user, assistant }) => ({ user: user.trim(), assistant: assistant.trim() }))
    if (!nextName || !nextDescription || nextExamples.some((example) => !example.user || !example.assistant)) {
      setError('请填写名字和相处方式，并补全已添加的示例。')
      return
    }
    setError(null)
    setSaving(true)
    try {
      await update(({ persona: current }) => {
        const patch: Partial<Persona> = {}
        if (current.name !== nextName) patch.name = nextName
        if (current.description !== nextDescription) patch.description = nextDescription
        const previousExamples = current.dialogue_examples
        const examplesChanged = previousExamples.length !== nextExamples.length || nextExamples.some(
          (example, index) => example.user !== previousExamples[index]?.user || example.assistant !== previousExamples[index]?.assistant,
        )
        if (examplesChanged) patch.dialogue_examples = nextExamples
        return Object.keys(patch).length ? { persona: patch } : undefined
      })
      setName(nextName)
      setDescription(nextDescription)
      setExamples(examples.map((example, index) => ({ ...nextExamples[index], id: example.id })))
      showToast('已保存')
    } catch (failure) {
      setError(errorMessage(failure, '无法保存角色设定。'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <section className="space-y-4" aria-labelledby="persona-heading">
      <h2 id="persona-heading" className="text-lg font-semibold t-primary">角色设定</h2>
      <form className="space-y-4" onSubmit={(event) => void save(event)}>
        <PersonaIdentity avatar={avatar} name={persona.name} upload={uploadAvatar} showToast={showToast}>
          <div className="min-w-0 flex-1 max-w-xs">
            <label htmlFor="persona-name" className="block text-xs t-secondary mb-1">她的名字</label>
            <input id="persona-name" type="text" value={name} disabled={saving}
              onChange={(event) => setName(event.currentTarget.value)}
              className="input-box w-full px-3 py-2 rounded-xl text-sm"
            />
          </div>
        </PersonaIdentity>
        <div className="card-box p-5 space-y-2.5">
          <label htmlFor="persona-description" className="block text-sm font-medium t-primary">性格和相处方式</label>
          <p id="persona-description-hint" className="text-xs leading-relaxed t-secondary">
            想让她怎么称呼你？可以写「叫我阿禾，睡前我们会互道晚安。」
          </p>
          <textarea id="persona-description" aria-describedby="persona-description-hint" rows={3}
            value={description} disabled={saving}
            onChange={(event) => setDescription(event.currentTarget.value)}
            className="input-box w-full px-3.5 py-2.5 rounded-xl text-sm leading-relaxed"
          />
        </div>
        <div className="card-box p-5 space-y-3">
          <div className="flex items-center justify-between">
            <span className="text-sm font-medium t-primary">聊天示例</span>
            <button type="button" disabled={saving} onClick={addExample} className="text-xs t-accent font-medium hover:underline">
              + 添加
            </button>
          </div>
          <div className="space-y-2.5">
            {examples.map((example, index) => (
              <div key={example.id} className="flex items-start gap-2 p-3 rounded-xl subtle border b-line">
                <div className="flex-1 min-w-0 space-y-2">
                  {dialogueFields.map(
                    ({ field, label, placeholder }) => (
                      <input key={field} type="text" aria-label={'示例 ' + (index + 1) + ' ' + label}
                        placeholder={placeholder} value={example[field]} disabled={saving}
                        className="surface border b-line w-full px-3 py-1.5 rounded-lg text-xs t-primary focus:outline-none focus:border-accent"
                        onChange={(event) => updateExample(example.id, field, event.currentTarget.value)}
                      />
                    ),
                  )}
                </div>
                <button type="button" aria-label={'删除示例 ' + (index + 1)} disabled={saving}
                  className="p-1.5 rounded-lg t-muted hover:text-primary"
                  onClick={() => setExamples((current) => current.filter((item) => item.id !== example.id))}
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>
            ))}
          </div>
        </div>
        {error && <p role="alert" className="error-box rounded-xl px-3.5 py-2.5 text-xs">{error}</p>}
        <div className="flex justify-end">
          <button type="submit" className="px-5 py-2 rounded-xl bg-accent text-white text-xs font-medium transition-colors disabled:opacity-60"
            disabled={saving}
          >
            {saving ? '保存中…' : '保存'}
          </button>
        </div>
      </form>
    </section>
  )
}
