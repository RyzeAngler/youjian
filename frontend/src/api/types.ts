export interface Conversation {
  id: string
  character_name: string
}

export interface ConversationVisit {
  id: string
  created_at: string
  greeting_message_id: string | null
}

export const serviceNames = ['llm', 'stt', 'tts', 'image', 'video'] as const
export type ServiceName = (typeof serviceNames)[number]

export interface MediaRef {
  id: string
  url: string
  mime_type: string
}

export interface ErrorBody {
  code: string
  message: string
  service?: ServiceName
}

type MediaPart = {
  [Kind in 'audio' | 'image' | 'video']: { type: Kind; media: MediaRef }
}['audio' | 'image' | 'video']

export type MessagePart =
  | { type: 'text'; text: string }
  | MediaPart
  | { type: 'error'; error: ErrorBody }

export interface Message {
  id: string
  role: 'user' | 'assistant'
  created_at: string
  reply_to_message_id: string | null
  parts: MessagePart[]
}

export type MessageInput = { text: string } | { audio: File }

export interface MessagePage {
  items: Message[]
  older_cursor: string | null
  newer_cursor: string
  has_more: boolean
}

export type MessageCursor = { before: string } | { after: string }

export interface MemoryItem {
  id: string
  kind: 'preference' | 'fact' | 'event'
  fact: string
  updated_at: string
  event_at?: string | null
  follow_up_after?: string | null
  status?: 'pending' | 'followed_up' | null
}

export interface ServiceConfigView {
  base_url: string | null
  model: string | null
  has_api_key: boolean
}

export interface ServiceConfigPatch {
  base_url?: string | null
  model?: string | null
  api_key?: string | null
}

export interface VoiceOption {
  id: string
  label: string
}

export interface DialogueExample {
  user: string
  assistant: string
}

export interface Persona {
  name: string
  description: string
  dialogue_examples: DialogueExample[]
}

export interface Settings {
  voice_enabled: boolean
  video_enabled: boolean
  voice_id: string | null
  timezone: string
  persona: Persona
  services: Record<ServiceName, ServiceConfigView>
}

export interface SettingsPatch {
  voice_enabled?: boolean
  video_enabled?: boolean
  voice_id?: string | null
  timezone?: string
  persona?: Partial<Persona>
  services?: Partial<Record<ServiceName, ServiceConfigPatch>>
}

export type ServiceCheckResult =
  | { service: 'tts'; status: 'ok'; sample_audio: MediaRef }
  | { service: Exclude<ServiceName, 'tts'>; status: 'ok' }
