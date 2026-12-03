import { zodResolver } from '@hookform/resolvers/zod'
import { type FormEvent, useEffect, useState } from 'react'
import { useForm } from 'react-hook-form'
import { Navigate, useLocation, useNavigate, useSearchParams } from 'react-router'
import { z } from 'zod'

import { AuthApi, TwoFactorApi } from '../api/endpoints'
import { useAppConfigQuery } from '../api/queries'
import type { PasskeyAuthenticationCredential } from '../api/types'
import { EmailOtpForm } from '../components/auth/EmailOtpForm'
import { type CredFormValues, PasswordLoginForm } from '../components/auth/PasswordLoginForm'
import { type CodeFormValues, TwoFactorChallenge } from '../components/auth/TwoFactorChallenge'
import { useAuth } from '../lib/auth'
import { bytesToBase64Url } from '../lib/base64'
import { humanizeError } from '../lib/errors'
import { toAuthenticationOptions } from '../lib/webauthn'

const LAST_METHOD_KEY = 'app_last_login_method'

function readLastMethod(): string | null {
  try {
    return window.localStorage.getItem(LAST_METHOD_KEY)
  } catch {
    return null
  }
}

function saveLastMethod(method: 'passkey' | 'code' | 'password'): void {
  try {
    window.localStorage.setItem(LAST_METHOD_KEY, method)
  } catch {
    // storage indisponível (modo privado): o badge é só conveniência
  }
}

/**
 * Sem `min` de senha aqui: a política mora no backend (`settings.password_min_length`).
 */
const credSchema = z.object({
  email: z.string().email('e-mail inválido'),
  password: z.string(),
})

/** TOTP (6 dígitos) ou código de recuperação (10 caracteres alfanuméricos). */
const codeSchema = z.object({
  code: z.string().trim().min(6, 'informe o código'),
})

type Pending2fa = {
  token: string
  methods: string[]
}

type Mode = 'password' | 'code'

const OAUTH_ERROR_MESSAGES: Record<string, string> = {
  email_not_verified: 'Seu provedor social não confirmou a verificação do e-mail.',
  user_inactive: 'Sua conta está desativada.',
  csrf_bind_missing: 'Sessão de autenticação expirada. Tente novamente.',
  csrf_bind_mismatch: 'Sessão de autenticação inválida. Tente novamente.',
  invalid_state: 'Autorização expirada. Tente entrar novamente.',
}

export function Login() {
  const navigate = useNavigate()
  const location = useLocation()
  const [searchParams] = useSearchParams()
  const from = destinationOf(location.state)
  const { user, setUser } = useAuth()
  const appConfigQuery = useAppConfigQuery()

  const initialPendingToken = searchParams.get('pending_2fa')
  const initialMethods = (searchParams.get('methods') ?? '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)
  const initialOAuthError = searchParams.get('oauth_error')

  const [step, setStep] = useState<'credentials' | 'email-otp' | 'verify'>(
    initialPendingToken ? 'verify' : 'credentials',
  )
  const [mode, setMode] = useState<Mode>('code')
  const [pending, setPending] = useState<Pending2fa | null>(
    initialPendingToken ? { token: initialPendingToken, methods: initialMethods } : null,
  )
  const [submitError, setSubmitError] = useState<string | null>(
    initialOAuthError
      ? (OAUTH_ERROR_MESSAGES[initialOAuthError] ?? 'Não foi possível concluir o login social.')
      : null,
  )
  const [passkeyBusy, setPasskeyBusy] = useState(false)
  const [lastMethod] = useState<string | null>(() => readLastMethod())

  useEffect(() => {
    if (!initialOAuthError) return
    setSubmitError(
      OAUTH_ERROR_MESSAGES[initialOAuthError] ?? 'Não foi possível concluir o login social.',
    )
  }, [initialOAuthError])

  const [otpEmail, setOtpEmail] = useState('')
  const [otpCode, setOtpCode] = useState('')
  const [otpBusy, setOtpBusy] = useState(false)

  const credForm = useForm<CredFormValues>({
    resolver: zodResolver(credSchema),
    defaultValues: { email: '', password: '' },
  })
  const codeForm = useForm<CodeFormValues>({
    resolver: zodResolver(codeSchema),
    defaultValues: { code: '' },
  })

  function finishLogin(response: {
    requires_2fa?: boolean
    pending_token?: string | null
    methods?: string[]
    user?: Parameters<typeof setUser>[0] | null
  }): void {
    if (response.requires_2fa) {
      setPending({ token: response.pending_token ?? '', methods: response.methods ?? [] })
      setStep('verify')
      return
    }
    if (!response.user) {
      setSubmitError('Sessão inválida. Tente novamente.')
      return
    }
    setUser(response.user)
    void navigate(from, { replace: true })
  }

  async function onSubmitCreds(values: CredFormValues) {
    setSubmitError(null)
    if (mode === 'code') {
      await onSendEmailOtp(values.email)
      return
    }
    if (!values.password) {
      credForm.setError('password', { message: 'informe sua senha' })
      return
    }
    try {
      const response = await AuthApi.login({ email: values.email, password: values.password })
      if (!response.requires_2fa) saveLastMethod('password')
      finishLogin(response)
    } catch (err) {
      setSubmitError(humanizeError(err, 'E-mail ou senha incorretos.'))
    }
  }

  async function onSendEmailOtp(email: string) {
    if (otpBusy) return
    setOtpBusy(true)
    try {
      await AuthApi.requestEmailOtp({ email })
      setOtpEmail(email)
      setOtpCode('')
      setStep('email-otp')
    } catch (err) {
      setSubmitError(humanizeError(err, 'Não foi possível enviar o código por e-mail.'))
    } finally {
      setOtpBusy(false)
    }
  }

  async function onVerifyEmailOtp(e: FormEvent) {
    e.preventDefault()
    if (otpBusy || otpCode.trim().length !== 6) return
    setSubmitError(null)
    setOtpBusy(true)
    try {
      const response = await AuthApi.verifyEmailOtp({ email: otpEmail, code: otpCode.trim() })
      if (!response.requires_2fa) saveLastMethod('code')
      finishLogin(response)
    } catch (err) {
      setSubmitError(humanizeError(err, 'Código inválido ou expirado.'))
      setOtpCode('')
    } finally {
      setOtpBusy(false)
    }
  }

  async function onSubmitCode(values: CodeFormValues) {
    if (!pending) return
    setSubmitError(null)
    try {
      await TwoFactorApi.totpVerify(pending.token, values.code)
      const me = await AuthApi.me()
      setUser(me)
      void navigate(from, { replace: true })
    } catch (err) {
      setSubmitError(humanizeError(err, 'Código inválido ou expirado.'))
      codeForm.reset({ code: '' })
    }
  }

  async function runPasskeyCeremony(
    getOptions: () => Promise<{
      options: Parameters<typeof toAuthenticationOptions>[0]
      challenge: string
    }>,
    verify: (payload: {
      challenge: string
      credential: PasskeyAuthenticationCredential
    }) => Promise<unknown>,
    fallbackError: string,
  ) {
    if (passkeyBusy) return
    setSubmitError(null)
    setPasskeyBusy(true)
    try {
      const { options, challenge } = await getOptions()
      const credential = await navigator.credentials.get({
        publicKey: toAuthenticationOptions(options),
      })
      if (!(credential instanceof PublicKeyCredential)) {
        setSubmitError('Autenticação cancelada.')
        return
      }
      const resp = credential.response
      if (!(resp instanceof AuthenticatorAssertionResponse)) {
        setSubmitError('Resposta inesperada do autenticador.')
        return
      }
      const payload: PasskeyAuthenticationCredential = {
        id: credential.id,
        rawId: bytesToBase64Url(credential.rawId),
        type: 'public-key',
        response: {
          clientDataJSON: bytesToBase64Url(resp.clientDataJSON),
          authenticatorData: bytesToBase64Url(resp.authenticatorData),
          signature: bytesToBase64Url(resp.signature),
          userHandle: resp.userHandle ? bytesToBase64Url(resp.userHandle) : undefined,
        },
      }
      await verify({ challenge, credential: payload })
      saveLastMethod('passkey')
      const me = await AuthApi.me()
      setUser(me)
      void navigate(from, { replace: true })
    } catch (err) {
      if (err instanceof DOMException && err.name === 'NotAllowedError') {
        setSubmitError('Autenticação cancelada pelo usuário.')
      } else {
        setSubmitError(humanizeError(err, fallbackError))
      }
    } finally {
      setPasskeyBusy(false)
    }
  }

  const onUsePasskey = () =>
    pending
      ? runPasskeyCeremony(
          () => TwoFactorApi.passkeyLoginOptions({ pending_token: pending.token }),
          TwoFactorApi.passkeyLoginVerify,
          'Não foi possível autenticar com a passkey.',
        )
      : Promise.resolve()

  const onPasswordlessPasskey = () =>
    runPasskeyCeremony(
      TwoFactorApi.passkeyPasswordlessOptions,
      TwoFactorApi.passkeyPasswordlessVerify,
      'Não foi possível entrar com a passkey.',
    )

  function onCancel2fa() {
    setPending(null)
    setStep('credentials')
    setSubmitError(null)
    codeForm.reset({ code: '' })
  }

  function toggleMode() {
    setSubmitError(null)
    credForm.clearErrors()
    setMode((m) => (m === 'password' ? 'code' : 'password'))
  }

  if (user) return <Navigate to={from} replace />

  if (step === 'email-otp') {
    return (
      <EmailOtpForm
        email={otpEmail}
        code={otpCode}
        busy={otpBusy}
        error={submitError}
        onCodeChange={setOtpCode}
        onSubmit={onVerifyEmailOtp}
        onBack={() => {
          setStep('credentials')
          setSubmitError(null)
        }}
      />
    )
  }

  if (step === 'verify' && pending) {
    return (
      <TwoFactorChallenge
        form={codeForm}
        showPasskey={pending.methods.includes('passkey')}
        passkeyBusy={passkeyBusy}
        submitError={submitError}
        onSubmit={onSubmitCode}
        onUsePasskey={() => void onUsePasskey()}
        onCancel={onCancel2fa}
      />
    )
  }

  const busy = credForm.formState.isSubmitting || passkeyBusy || otpBusy
  return (
    <PasswordLoginForm
      form={credForm}
      mode={mode}
      busy={busy}
      passkeyBusy={passkeyBusy}
      lastMethod={lastMethod}
      submitError={submitError}
      oauthProviders={appConfigQuery.data?.oauth_providers ?? []}
      onSubmit={onSubmitCreds}
      onPasswordlessPasskey={() => void onPasswordlessPasskey()}
      onToggleMode={toggleMode}
    />
  )
}

/** Destino guardado pelo RequireAuth; só aceita caminho interno. */
function destinationOf(state: unknown): string {
  if (state && typeof state === 'object' && 'from' in state) {
    const from = (state as { from: unknown }).from
    if (typeof from === 'string' && from.startsWith('/') && !from.startsWith('/login')) return from
  }
  return '/dashboard'
}
