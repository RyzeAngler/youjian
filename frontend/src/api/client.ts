import type {
  Conversation,
  ConversationVisit,
  ErrorBody,
  MemoryItem,
  Message,
  MessageCursor,
  MessageInput,
  MessagePage,
  ServiceCheckResult,
  ServiceName,
  Settings,
  SettingsPatch,
  VoiceOption,
} from './types'

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

const apiBase = '/api/v1'
const avatarPath = '/settings/persona/avatar'
const providerTimeout = 120_000

async function request(path: string, options: RequestInit = {}, timeout = 15_000) {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), timeout)
  let response: Response
  try {
    response = await fetch(apiBase + path, { ...options, signal: controller.signal })
  } catch {
    if (controller.signal.aborted) {
      throw new ApiError('请求超时，请重试。', 0, 'request_timeout')
    }
    throw new ApiError('暂时无法连接，请重试。', 0, 'network_unavailable')
  } finally {
    window.clearTimeout(timer)
  }

  if (!response.ok) {
    const error = (await response.json().catch(() => null)) as Partial<ErrorBody> | null
    throw new ApiError(
      typeof error?.message === 'string' && error.message
        ? error.message
        : `请求失败（${response.status}），请重试。`,
      response.status,
      typeof error?.code === 'string' ? error.code : 'request_failed',
    )
  }
  return response
}

async function requestJson<T>(path: string, options?: RequestInit, timeout?: number): Promise<T> {
  const response = await request(path, options, timeout)
  try {
    return await response.json() as T
  } catch {
    throw new ApiError('未能读取服务返回的数据，请重试。', response.status, 'invalid_response')
  }
}

const conversationPath = (id: string) => '/conversations/' + encodeURIComponent(id)
const delay = (ms: number) => new Promise<void>((resolve) => window.setTimeout(resolve, ms))

export function canRetrySend(error: unknown) {
  return error instanceof ApiError && (
    [0, 408, 504].includes(error.status) || error.code === 'request_in_progress'
  )
}

async function retryIdempotentRequest<T>(send: () => Promise<T>) {
  for (const interval of [450, 1200]) {
    try {
      return await send()
    } catch (error) {
      if (!canRetrySend(error)) throw error
      await delay(interval)
    }
  }
  return send()
}

export const api = {
  getConversations: () => requestJson<{ items: Conversation[] }>('/conversations'),
  visitConversation(id: string, key: string) {
    return retryIdempotentRequest(() => requestJson<ConversationVisit>(
      conversationPath(id) + '/visits',
      { method: 'POST', headers: { 'Idempotency-Key': key } },
      providerTimeout,
    ))
  },
  listMessages(id: string, cursor?: MessageCursor) {
    const query = cursor ? '?' + new URLSearchParams(cursor).toString() : ''
    return requestJson<MessagePage>(conversationPath(id) + '/messages' + query)
  },
  sendMessage(id: string, input: MessageInput, key: string) {
    const headers = new Headers({ 'Idempotency-Key': key })
    let body: FormData | string
    if ('audio' in input) {
      body = new FormData()
      body.append('audio', input.audio)
    } else {
      headers.set('Content-Type', 'application/json')
      body = JSON.stringify(input)
    }
    return retryIdempotentRequest(() => requestJson<Message>(
      conversationPath(id) + '/messages',
      { method: 'POST', headers, body },
      providerTimeout,
    ))
  },
  getMemories: () => requestJson<{ items: MemoryItem[] }>('/memories'),
  getSettings: () => requestJson<Settings>('/settings'),
  patchSettings: (patch: SettingsPatch) => requestJson<Settings>('/settings', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  }),
  getTtsVoices: () => requestJson<{ items: VoiceOption[] }>('/settings/services/tts/voices', { cache: 'no-store' }),
  checkService: (name: ServiceName) => requestJson<ServiceCheckResult>(
    '/settings/services/' + name + '/checks',
    { method: 'POST' },
    providerTimeout,
  ),
  async getAvatar() {
    const response = await request(avatarPath, { cache: 'no-store' })
    return response.blob()
  },
  async uploadAvatar(file: File) {
    const body = new FormData()
    body.append('file', file)
    await request(avatarPath, { method: 'PUT', body })
  },
}

export function errorMessage(error: unknown, fallback: string) {
  return error instanceof ApiError ? error.message : fallback
}
