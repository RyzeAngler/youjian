import { X } from 'lucide-react'
import { OverlayDialog } from './OverlayDialog'

export function Lightbox({ image, onClose }: { image: string; onClose: () => void }) {
  return (
    <OverlayDialog label="照片预览" onClose={onClose}>
      <div
        className="absolute inset-0 flex items-center justify-center bg-black/80 p-4"
        onClick={(event) => { if (event.target === event.currentTarget) onClose() }}
      >
        <button type="button" className="absolute top-4 right-4 p-2 rounded-full bg-white/15 text-white"
          aria-label="关闭预览" onClick={onClose}
        >
          <X className="w-5 h-5" />
        </button>
        <img src={image} alt="照片" className="max-w-full max-h-[85dvh] rounded-xl object-contain" />
      </div>
    </OverlayDialog>
  )
}
