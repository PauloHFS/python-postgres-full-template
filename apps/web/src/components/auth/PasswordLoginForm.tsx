import type { UseFormReturn } from 'react-hook-form'
import { Link } from 'react-router'

import type { OAuthProviderOut } from '../../api/types'
import { KeyIcon } from './KeyIcon'

export interface CredFormValues {
  email: string
  password: string
}

interface PasswordLoginFormProps {
  form: UseFormReturn<CredFormValues>
  mode: 'password' | 'code'
  busy: boolean
  passkeyBusy: boolean
  lastMethod: string | null
  submitError: string | null
  oauthProviders?: OAuthProviderOut[]
  onSubmit: (values: CredFormValues) => Promise<void>
  onPasswordlessPasskey: () => void
  onToggleMode: () => void
}

function LastUsedBadge() {
  return (
    <span className="absolute -top-2 right-2 rounded-md border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[11px] font-normal text-slate-500">
      Último usado
    </span>
  )
}

export function PasswordLoginForm({
  form,
  mode,
  busy,
  passkeyBusy,
  lastMethod,
  submitError,
  oauthProviders = [],
  onSubmit,
  onPasswordlessPasskey,
  onToggleMode,
}: PasswordLoginFormProps) {
  const emailError = form.formState.errors.email
  const passwordError = form.formState.errors.password
  const submitLabel = mode === 'code' ? 'Enviar código' : 'Entrar'

  return (
    <main className="grid min-h-full place-items-center p-4 sm:p-6">
      <form onSubmit={form.handleSubmit(onSubmit)} className="auth-card">
        <div className="auth-card-body">
          <header className="space-y-1 text-center">
            <h1 className="text-xl font-semibold text-slate-900">Entrar</h1>
            <p className="text-sm text-slate-500">Bem-vindo de volta! Entre para continuar.</p>
          </header>

          <button
            type="button"
            onClick={onPasswordlessPasskey}
            disabled={busy}
            className="btn-ghost relative w-full"
          >
            <KeyIcon />
            {passkeyBusy ? 'Aguardando autenticador…' : 'Entrar com passkey'}
            {lastMethod === 'passkey' && <LastUsedBadge />}
          </button>

          {oauthProviders.length > 0 && (
            <div className="space-y-2">
              {oauthProviders.map((prov) => (
                <a
                  key={prov.slug}
                  href={`/api/v1/auth/oauth/${encodeURIComponent(prov.slug)}/start`}
                  className="btn-ghost w-full"
                >
                  Continuar com {prov.name}
                </a>
              ))}
            </div>
          )}

          <div className="flex items-center gap-3 text-xs text-slate-400">
            <div className="h-px flex-1 bg-slate-200" />
            <span>ou</span>
            <div className="h-px flex-1 bg-slate-200" />
          </div>

          <div className="space-y-1.5">
            <label htmlFor="login-email" className="block text-sm font-medium text-slate-800">
              E-mail
            </label>
            <input
              id="login-email"
              type="email"
              autoComplete="email webauthn"
              placeholder="voce@empresa.com"
              aria-invalid={Boolean(emailError)}
              aria-describedby={emailError ? 'login-email-error' : undefined}
              {...form.register('email')}
              className="input"
            />
            {emailError && (
              <span id="login-email-error" role="alert" className="block text-xs text-red-600">
                {emailError.message}
              </span>
            )}
          </div>

          {mode === 'password' ? (
            <div className="space-y-1.5">
              <div className="flex items-center justify-between">
                <label
                  htmlFor="login-password"
                  className="block text-sm font-medium text-slate-800"
                >
                  Senha
                </label>
                <Link
                  to="/forgot-password"
                  className="text-xs text-slate-500 hover:text-slate-800 hover:underline"
                >
                  Esqueceu a senha?
                </Link>
              </div>
              <input
                id="login-password"
                type="password"
                autoComplete="current-password"
                aria-invalid={Boolean(passwordError)}
                aria-describedby={passwordError ? 'login-password-error' : undefined}
                {...form.register('password')}
                className="input"
              />
              {passwordError && (
                <span id="login-password-error" role="alert" className="block text-xs text-red-600">
                  {passwordError.message}
                </span>
              )}
            </div>
          ) : (
            <p className="rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-600">
              Vamos enviar um código de 6 dígitos para o seu e-mail. Sem senha.
              {lastMethod === 'code' && <span className="ml-1 font-medium">(Último usado)</span>}
            </p>
          )}

          {submitError && (
            <p role="alert" className="text-sm text-red-600">
              {submitError}
            </p>
          )}

          <button type="submit" disabled={busy} className="btn-primary w-full">
            {busy && !passkeyBusy ? 'Aguarde…' : submitLabel}
            {!busy && <span aria-hidden="true">▸</span>}
          </button>

          <button
            type="button"
            onClick={onToggleMode}
            disabled={busy}
            className="block w-full text-center text-sm font-medium text-slate-600 hover:text-slate-900 hover:underline"
          >
            {mode === 'password' ? 'Entrar com código por e-mail' : 'Entrar com senha'}
          </button>
        </div>
        <div className="auth-card-footer">
          Não tem uma conta?{' '}
          <Link to="/register" className="font-medium text-slate-900 hover:underline">
            Criar conta
          </Link>
        </div>
      </form>
    </main>
  )
}
