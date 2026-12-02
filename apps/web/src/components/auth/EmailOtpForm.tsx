import type { FormEvent } from 'react'

interface EmailOtpFormProps {
  email: string
  code: string
  busy: boolean
  error: string | null
  onCodeChange: (value: string) => void
  onSubmit: (e: FormEvent) => void
  onBack: () => void
}

export function EmailOtpForm({
  email,
  code,
  busy,
  error,
  onCodeChange,
  onSubmit,
  onBack,
}: EmailOtpFormProps) {
  return (
    <main className="grid min-h-full place-items-center p-4 sm:p-6">
      <form onSubmit={onSubmit} className="auth-card">
        <div className="auth-card-body">
          <header className="space-y-1 text-center">
            <h1 className="text-xl font-semibold text-slate-900">Verifique seu e-mail</h1>
            <p className="text-sm text-slate-500">
              Enviamos um código de 6 dígitos para{' '}
              <span className="font-medium text-slate-800">{email}</span>.
            </p>
          </header>

          <div className="space-y-1.5">
            <label htmlFor="email-otp-code" className="block text-sm font-medium text-slate-800">
              Código de 6 dígitos
            </label>
            <input
              id="email-otp-code"
              type="text"
              inputMode="numeric"
              pattern="[0-9]{6}"
              maxLength={6}
              autoComplete="one-time-code"
              placeholder="000000"
              required
              value={code}
              onChange={(e) => onCodeChange(e.target.value.replace(/\D/g, ''))}
              className="input text-center font-mono text-lg tracking-[0.5em]"
            />
            <p className="text-xs text-slate-500">Válido por 10 minutos, uso único.</p>
          </div>

          {error && (
            <p role="alert" className="text-sm text-red-600">
              {error}
            </p>
          )}

          <button type="submit" disabled={busy || code.length !== 6} className="btn-primary w-full">
            {busy ? 'Verificando…' : 'Continuar ▸'}
          </button>
        </div>
        <div className="auth-card-footer">
          <button
            type="button"
            onClick={onBack}
            className="font-medium text-slate-700 hover:underline"
          >
            ← Voltar
          </button>
        </div>
      </form>
    </main>
  )
}
