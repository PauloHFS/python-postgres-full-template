import { Toaster as SonnerToaster, toast } from 'sonner'

export { toast }

export function Toaster() {
  return (
    <SonnerToaster
      position="bottom-right"
      richColors
      closeButton
      toastOptions={{
        classNames: {
          toast:
            'rounded-xl border border-slate-200 bg-white text-slate-900 shadow-lg font-sans text-sm',
        },
      }}
    />
  )
}
