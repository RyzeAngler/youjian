import { useLayoutEffect, useRef } from 'react'
import type { ReactNode } from 'react'

interface OverlayDialogProps {
  label: string
  onClose: () => void
  children: ReactNode
}

export function OverlayDialog({ label, onClose, children }: OverlayDialogProps) {
  const dialog = useRef<HTMLDialogElement>(null)

  useLayoutEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => element?.close()
  }, [])

  return (
    <dialog
      className="screen-dialog"
      aria-label={label}
      ref={dialog}
      onCancel={(event) => { event.preventDefault(); onClose() }}
    >
      {children}
    </dialog>
  )
}
