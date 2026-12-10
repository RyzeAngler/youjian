export const defaultTimezone = 'Asia/Shanghai'

export function getBrowserTimezone() {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || defaultTimezone
}

export function formatTime(value: string, timeZone: string) {
  return new Intl.DateTimeFormat('en-GB', {
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone,
  }).format(new Date(value))
}

export function formatUpdatedAt(value: string, timeZone: string) {
  const parts = new Intl.DateTimeFormat('en-GB', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone,
  }).formatToParts(new Date(value))
  const { month, day, hour, minute } = Object.fromEntries(parts.map(({ type, value }) => [type, value]))
  return `${month}-${day} ${hour}:${minute}`
}

export function formatDuration(seconds: number) {
  const minutes = Math.floor(seconds / 60)
  const remainder = seconds % 60
  return String(minutes).padStart(2, '0') + ':' + String(remainder).padStart(2, '0')
}
