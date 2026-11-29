import { useEffect, useId, useRef } from 'react'

export interface ConfirmDialogProps {
  open: boolean
  title: string
  description: string
  confirmLabel?: string
  cancelLabel?: string
  destructive?: boolean
  loading?: boolean
  onConfirm: () => void | Promise<void>
  onCancel: () => void
}

export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = 'Confirmar',
  cancelLabel = 'Cancelar',
  destructive = false,
  loading = false,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const descId = useId()

  useEffect(() => {
    const el = dialogRef.current
    if (!el) return
    if (open && !el.open) {
      el.showModal()
    } else if (!open && el.open) {
      el.close()
    }
  }, [open])

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      aria-describedby={descId}
      onCancel={(e) => {
        e.preventDefault()
        if (!loading) onCancel()
      }}
      className="m-auto w-full max-w-md rounded-xl border border-slate-200 bg-white p-6 text-left shadow-lg backdrop:bg-slate-900/40"
    >
      <h2 id={titleId} className="text-base font-semibold text-slate-900">
        {title}
      </h2>
      <p id={descId} className="mt-2 text-sm text-slate-600">
        {description}
      </p>
      <div className="mt-6 flex justify-end gap-2">
        <button type="button" className="btn btn-ghost" disabled={loading} onClick={onCancel}>
          {cancelLabel}
        </button>
        <button
          type="button"
          className={
            destructive
              ? 'btn bg-red-600 text-white hover:bg-red-700 focus-visible:outline-red-600'
              : 'btn btn-primary'
          }
          disabled={loading}
          onClick={() => {
            void onConfirm()
          }}
        >
          {loading ? 'Processando...' : confirmLabel}
        </button>
      </div>
    </dialog>
  )
}
