import { useEffect, useId, useRef, useState } from 'react'

import { Alert } from './Alert'

export interface PasswordConfirmModalProps {
  open: boolean
  title: string
  description: string
  confirmLabel?: string
  loading?: boolean
  error?: string | null
  onConfirm: (currentPassword: string) => void | Promise<void>
  onCancel: () => void
}

export function PasswordConfirmModal({
  open,
  title,
  description,
  confirmLabel = 'Confirmar',
  loading = false,
  error = null,
  onConfirm,
  onCancel,
}: PasswordConfirmModalProps) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const descId = useId()
  const inputId = useId()
  const [password, setPassword] = useState('')

  useEffect(() => {
    const el = dialogRef.current
    if (!el) return
    if (open) {
      setPassword('')
      if (!el.open) el.showModal()
    } else if (el.open) {
      el.close()
    }
  }, [open])

  function handleSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (!password) return
    void onConfirm(password)
  }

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

      <form className="mt-4 space-y-4" onSubmit={handleSubmit}>
        <div>
          <label htmlFor={inputId} className="block text-sm font-medium text-slate-700">
            Senha atual
          </label>
          <input
            id={inputId}
            type="password"
            required
            autoComplete="current-password"
            className="input mt-1"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            disabled={loading}
          />
        </div>

        {error && <Alert variant="error">{error}</Alert>}

        <div className="flex justify-end gap-2">
          <button type="button" className="btn btn-ghost" disabled={loading} onClick={onCancel}>
            Cancelar
          </button>
          <button type="submit" className="btn btn-primary" disabled={loading || !password}>
            {loading ? 'Confirmando...' : confirmLabel}
          </button>
        </div>
      </form>
    </dialog>
  )
}
