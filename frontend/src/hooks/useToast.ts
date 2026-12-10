import { useCallback, useEffect, useRef, useState } from 'react'

export function useToast() {
  const [message, setMessage] = useState('')
  const dismissal = useRef<number>()

  useEffect(() => () => window.clearTimeout(dismissal.current), [])

  const show = useCallback((text: string) => {
    setMessage(text)
    window.clearTimeout(dismissal.current)
    dismissal.current = window.setTimeout(() => setMessage(''), 3500)
  }, [])

  return { message, show }
}
