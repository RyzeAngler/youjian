import { ChevronLeft, Cpu, SlidersHorizontal, UserRound } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { errorMessage } from '../api/client'
import { serviceNames } from '../api/types'
import type { ServiceName, Settings } from '../api/types'
import { ChatPreferences } from './ChatPreferences'
import { PersonaForm } from './PersonaForm'
import { ServiceCard } from './ServiceCard'
import type { UpdateSettings } from './useSettings'

const tabs = [
  { id: 'preferences', label: '聊天偏好', icon: SlidersHorizontal },
  { id: 'services', label: 'AI 服务', icon: Cpu },
  { id: 'persona', label: '角色设定', icon: UserRound },
] as const

interface SettingsPageProps {
  settings: Settings | null
  ttsRevision: number
  loadSettings: () => Promise<Settings>
  update: UpdateSettings
  avatar: string
  uploadAvatar: (file: File) => Promise<void>
  showToast: (message: string) => void
}

export function SettingsPage({ settings, ttsRevision, loadSettings, update, avatar, uploadAvatar, showToast }: SettingsPageProps) {
  const [search] = useSearchParams()
  const location = useLocation()
  const tab = tabs.find(({ id }) => id === search.get('tab'))?.id ?? 'preferences'
  const service = (location.state as { service?: ServiceName } | null)?.service
  const scroller = useRef<HTMLElement>(null)
  const loaded = settings !== null
  const [error, setError] = useState<string | null>(null)
  const [loadAttempt, setLoadAttempt] = useState(0)

  useEffect(() => {
    if (loaded) return
    let active = true
    void loadSettings().catch((failure: unknown) => {
      if (active) setError(errorMessage(failure, '无法读取设置，请重试。'))
    })
    return () => { active = false }
  }, [loadSettings, loaded, loadAttempt])

  useEffect(() => {
    if (!scroller.current) return
    scroller.current.scrollTop = 0
    if (!loaded) return
    if (tab === 'services' && service && serviceNames.includes(service)) {
      const target = document.getElementById('service-' + service)
      target?.scrollIntoView({ block: 'start' })
      target?.focus({ preventScroll: true })
    }
    if (tab === 'preferences' && location.hash === '#voice-preference') {
      const target = document.getElementById('voice-preference')
      target?.scrollIntoView({ block: 'start' })
      target?.focus({ preventScroll: true })
    }
  }, [tab, loaded, service, location.hash])

  return (
    <div className="flex-1 flex flex-col min-h-0 app-bg">
      <header className="h-16 px-4 sm:px-8 header-glass border-b b-line flex items-center justify-between shrink-0 z-20">
        <div className="flex items-center gap-3">
          <Link to="/"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium subtle t-primary border b-line hover:opacity-85 transition-opacity"
          >
            <ChevronLeft className="w-4 h-4" />
            <span>返回</span>
          </Link>
          <h1 className="text-base font-semibold t-primary">设置</h1>
        </div>
        <span className="text-xs t-muted tracking-wider">又见</span>
      </header>
      <main className="flex-1 overflow-y-auto thin-scroll" ref={scroller}>
        <div className="max-w-4xl mx-auto px-4 sm:px-8 py-6 sm:py-8 flex flex-col md:flex-row gap-6 sm:gap-8">
          <nav aria-label="设置分类" className="md:w-44 shrink-0">
            <div className="flex md:flex-col gap-1.5 overflow-x-auto pb-1">
              {tabs.map(({ id, label, icon: Icon }) => (
                <Link key={id} replace to={id === 'preferences' ? '/settings' : '/settings?tab=' + id}
                  aria-current={id === tab ? 'page' : undefined}
                  className={'flex items-center gap-2.5 px-3.5 py-2.5 rounded-xl text-sm font-medium shrink-0 text-left transition-colors ' + (
                    id === tab ? 'bg-accent-soft t-accent' : 't-secondary hover:text-primary'
                  )}
                >
                  <Icon className="w-4 h-4" />
                  <span>{label}</span>
                </Link>
              ))}
            </div>
          </nav>
          <div className="flex-1 min-w-0">
            {settings ? (
              <>
                <div hidden={tab !== 'preferences'}>
                  <ChatPreferences active={tab === 'preferences'} settings={settings} ttsRevision={ttsRevision}
                    update={update} showToast={showToast} />
                </div>
                <section hidden={tab !== 'services'} className="space-y-4" aria-labelledby="services-heading">
                  <h2 id="services-heading" className="text-lg font-semibold t-primary">AI 服务</h2>
                  <div className="space-y-3.5">
                    {serviceNames.map((name) => (
                      <ServiceCard key={name} name={name} config={settings.services[name]} update={update} showToast={showToast} />
                    ))}
                  </div>
                </section>
                <div hidden={tab !== 'persona'}>
                  <PersonaForm persona={settings.persona} avatar={avatar} uploadAvatar={uploadAvatar} update={update} showToast={showToast} />
                </div>
              </>
            ) : error ? (
              <div role="alert" className="error-box px-3.5 py-2.5 rounded-xl text-xs flex justify-between gap-2">
                <span>{error}</span>
                <button type="button" className="shrink-0 underline" onClick={() => {
                  setLoadAttempt((current) => current + 1)
                  setError(null)
                }}>重试</button>
              </div>
            ) : <p role="status" className="text-xs t-muted">正在读取设置…</p>}
          </div>
        </div>
      </main>
    </div>
  )
}
