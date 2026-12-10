import { ApiError } from '../api/client'

export function warnBackgroundFailure(event: string, failure?: unknown) {
  // Error messages and payloads can contain request or provider data.
  const request = failure instanceof ApiError
    ? { status: failure.status, timeout: failure.code === 'request_timeout' }
    : undefined
  console.warn('[youjian]', { event, ...request })
}
