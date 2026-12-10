import { Navigate, useLocation } from 'react-router-dom'
import { useAvatar } from './hooks/useAvatar'
import { useSettings } from './hooks/useSettings'
import { useToast } from './hooks/useToast'
import { ChatPage } from './pages/ChatPage'
import { SettingsPage } from './pages/SettingsPage'

export function App() {
  const { pathname } = useLocation()
  const { settings, load, update } = useSettings()
  const avatar = useAvatar()
  const toast = useToast()
  const isChat = pathname === '/'
  const isSettings = pathname === '/settings'

  if (!isChat && !isSettings) return <Navigate replace to="/" />

  return (
    <div className="app-window w-full overflow-hidden flex flex-col">
      <div aria-live="polite" className="fixed top-5 left-1/2 -translate-x-1/2 z-50 pointer-events-none w-max max-w-[calc(100vw-2rem)]">
        {toast.message && (
          <div className="bg-neutral-900 text-white text-xs font-medium px-4 py-2 rounded-full shadow-lg">
            {toast.message}
          </div>
        )}
      </div>
      <ChatPage active={isChat} avatar={avatar.url} settings={settings} loadSettings={load} showToast={toast.show} />
      {isSettings && (
        <SettingsPage settings={settings} loadSettings={load} update={update} avatar={avatar.url}
          uploadAvatar={avatar.upload} showToast={toast.show}
        />
      )}
    </div>
  )
}
