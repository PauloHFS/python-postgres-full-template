import type { FormEvent } from 'react'

import { evaluatePasswordStrength } from '../../lib/password'
import { Alert } from '../ui/Alert'

interface PasswordSectionProps {
  userEmail: string | undefined
  hasPassword?: boolean
  currentPassword: string
  newPassword: string
  confirmNewPassword: string
  busy: boolean
  error: string | null
  success: string | null
  onCurrentPasswordChange: (value: string) => void
  onNewPasswordChange: (value: string) => void
  onConfirmNewPasswordChange: (value: string) => void
  onSubmit: (e: FormEvent) => void
}

export function PasswordSection({
  userEmail,
  hasPassword = true,
  currentPassword,
  newPassword,
  confirmNewPassword,
  busy,
  error,
  success,
  onCurrentPasswordChange,
  onNewPasswordChange,
  onConfirmNewPasswordChange,
  onSubmit,
}: PasswordSectionProps) {
  return (
    <section className="card space-y-4">
      <header>
        <h2 className="text-base font-semibold">
          {hasPassword ? 'Alterar senha' : 'Definir senha'}
        </h2>
        <p className="text-xs text-slate-500">
          {hasPassword
            ? 'Ao alterar sua senha, outras sessões ativas serão desconectadas.'
            : 'Sua conta usa login social/passkey. Defina uma senha caso queira entrar também por e-mail e senha.'}
        </p>
      </header>
      <form onSubmit={onSubmit} className="space-y-3">
        {hasPassword && (
          <div className="space-y-1">
            <label htmlFor="sec-current-password" className="block text-sm text-slate-700">
              Senha atual
            </label>
            <input
              id="sec-current-password"
              type="password"
              autoComplete="current-password"
              required
              value={currentPassword}
              onChange={(e) => onCurrentPasswordChange(e.target.value)}
              className="input"
            />
          </div>
        )}
        <div className="space-y-1">
          <label htmlFor="sec-new-password" className="block text-sm text-slate-700">
            Nova senha (mínimo 8 caracteres)
          </label>
          <input
            id="sec-new-password"
            type="password"
            autoComplete="new-password"
            minLength={8}
            maxLength={72}
            required
            value={newPassword}
            onChange={(e) => onNewPasswordChange(e.target.value)}
            className="input"
          />
          {newPassword && (
            <div className="space-y-1 pt-1" aria-live="polite">
              <div className="flex gap-1">
                {[1, 2, 3, 4].map((bar) => {
                  const st = evaluatePasswordStrength(newPassword, userEmail)
                  return (
                    <div
                      key={bar}
                      className={`h-1.5 flex-1 rounded-full transition-colors ${
                        st.score >= bar ? st.colorClass : 'bg-slate-200'
                      }`}
                    />
                  )
                })}
              </div>
              <p className="text-xs text-slate-600">
                {evaluatePasswordStrength(newPassword, userEmail).label}
              </p>
            </div>
          )}
        </div>
        <div className="space-y-1">
          <label htmlFor="sec-confirm-new-password" className="block text-sm text-slate-700">
            Confirmar nova senha
          </label>
          <input
            id="sec-confirm-new-password"
            type="password"
            autoComplete="new-password"
            minLength={8}
            maxLength={72}
            required
            value={confirmNewPassword}
            onChange={(e) => onConfirmNewPasswordChange(e.target.value)}
            className="input"
          />
        </div>
        {error && <Alert variant="error">{error}</Alert>}
        {success && <Alert variant="success">{success}</Alert>}
        <button type="submit" disabled={busy} className="btn-primary w-full sm:w-auto">
          {busy ? 'Salvando…' : 'Atualizar senha'}
        </button>
      </form>
    </section>
  )
}
