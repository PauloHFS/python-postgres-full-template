import type { UseFormReturn } from 'react-hook-form'

import { KeyIcon } from './KeyIcon'

export interface CodeFormValues {
  code: string
}

interface TwoFactorChallengeProps {
  form: UseFormReturn<CodeFormValues>
  showPasskey: boolean
  passkeyBusy: boolean
  submitError: string | null
  onSubmit: (values: CodeFormValues) => Promise<void>
  onUsePasskey: () => void
  onCancel: () => void
}

export function TwoFactorChallenge({
  form,
  showPasskey,
  passkeyBusy,
  submitError,
  onSubmit,
  onUsePasskey,
  onCancel,
}: TwoFactorChallengeProps) {
  const codeError = form.formState.errors.code

  return (
    <main className="grid min-h-full place-items-center p-4 sm:p-6">
      <form onSubmit={form.handleSubmit(onSubmit)} className="auth-card">
        <div className="auth-card-body">
          <header className="space-y-1 text-center">
            <h1 className="text-xl font-semibold text-slate-900">Verificação em duas etapas</h1>
            <p className="text-sm text-slate-500">Confirme o acesso com seu segundo fator.</p>
          </header>

          <div className="space-y-1.5">
            <label htmlFor="login-code" className="block text-sm font-medium text-slate-800">
              Código
            </label>
            <input
              id="login-code"
              type="text"
              autoComplete="one-time-code"
              autoCapitalize="none"
              spellCheck={false}
              aria-invalid={Boolean(codeError)}
              aria-describedby={codeError ? 'login-code-hint login-code-error' : 'login-code-hint'}
              {...form.register('code')}
              className="input"
            />
            <p id="login-code-hint" className="text-xs text-slate-500">
              Use o código de 6 dígitos do app autenticador ou um código de recuperação.
            </p>
            {codeError && (
              <span id="login-code-error" role="alert" className="block text-xs text-red-600">
                {codeError.message}
              </span>
            )}
          </div>

          {submitError && (
            <p role="alert" className="text-sm text-red-600">
              {submitError}
            </p>
          )}

          <button
            type="submit"
            disabled={form.formState.isSubmitting || passkeyBusy}
            className="btn-primary w-full"
          >
            {form.formState.isSubmitting ? 'Verificando…' : 'Verificar'}
          </button>

          {showPasskey && (
            <button
              type="button"
              onClick={onUsePasskey}
              disabled={passkeyBusy || form.formState.isSubmitting}
              className="btn-ghost w-full"
            >
              <KeyIcon />
              {passkeyBusy ? 'Aguardando autenticador…' : 'Usar passkey'}
            </button>
          )}
        </div>
        <div className="auth-card-footer">
          <button
            type="button"
            onClick={onCancel}
            className="font-medium text-slate-700 hover:underline"
          >
            Cancelar
          </button>
        </div>
      </form>
    </main>
  )
}
