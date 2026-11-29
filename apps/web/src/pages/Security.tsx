import { useMutation, useQueryClient } from '@tanstack/react-query'
import QRCode from 'qrcode'
import type { FormEvent } from 'react'
import { useState } from 'react'
import { Link, useNavigate } from 'react-router'

import { ApiError } from '../api/client'
import { AuthApi, TwoFactorApi, UsersApi } from '../api/endpoints'
import {
  queryKeys,
  useAppConfigQuery,
  useSessionsQuery,
  useTwoFactorStatusQuery,
} from '../api/queries'
import type { PasskeyRegisterIn } from '../api/types'
import { Alert } from '../components/ui/Alert'
import { Badge } from '../components/ui/Badge'
import { ConfirmDialog } from '../components/ui/ConfirmDialog'
import { PasswordConfirmModal } from '../components/ui/PasswordConfirmModal'
import { useAuth } from '../lib/auth'
import { bytesToBase64Url } from '../lib/base64'
import { humanizeError } from '../lib/errors'
import { evaluatePasswordStrength, validateNistPasswordClient } from '../lib/password'
import { toRegistrationOptions } from '../lib/webauthn'

type Stage = 'idle' | 'scanning' | 'enabled'
type CopyStatus = 'idle' | 'copied' | 'failed'
type StepUpAction =
  | { kind: 'totp-disable' }
  | { kind: 'totp-regenerate' }
  | { kind: 'totp-reconfigure' }
  | { kind: 'passkey-delete'; id: string; name: string }
  | { kind: 'delete-account' }
  | null

/**
 * Página de Segurança:
 * - Status e gestão de TOTP (ativar, desativar, regenerar recovery codes)
 * - Registro, listagem e remoção de Passkeys (WebAuthn)
 * - Gestão de sessões ativas
 * - Alteração de senha
 * - Exclusão da própria conta
 */
export function Security() {
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  const queryClient = useQueryClient()

  const statusQuery = useTwoFactorStatusQuery(Boolean(user))
  const sessionsQuery = useSessionsQuery(Boolean(user))
  const appConfigQuery = useAppConfigQuery()

  const totpEnabled = statusQuery.data?.totp_enabled ?? false
  const recoveryRemaining = statusQuery.data?.recovery_codes_remaining ?? 0
  const passkeys = statusQuery.data?.passkeys ?? []
  const sessions = sessionsQuery.data ?? []

  const [scanning, setScanning] = useState(false)
  const [passkeyName, setPasskeyName] = useState('')
  const [secret, setSecret] = useState<string>('')
  const [qrDataUrl, setQrDataUrl] = useState<string>('')
  const [code, setCode] = useState('')
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([])
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [copyStatus, setCopyStatus] = useState<CopyStatus>('idle')
  const [savedCodes, setSavedCodes] = useState(false)

  // Modais acessíveis (step-up auth e confirmações destrutivas)
  const [stepUpAction, setStepUpAction] = useState<StepUpAction>(null)
  const [stepUpError, setStepUpError] = useState<string | null>(null)
  const [stepUpBusy, setStepUpBusy] = useState(false)
  const [confirmRevokeOthers, setConfirmRevokeOthers] = useState(false)
  const [exportBusy, setExportBusy] = useState(false)

  // Troca de senha
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmNewPassword, setConfirmNewPassword] = useState('')
  const [pwdBusy, setPwdBusy] = useState(false)
  const [pwdError, setPwdError] = useState<string | null>(null)
  const [pwdSuccess, setPwdSuccess] = useState<string | null>(null)

  const stage: Stage = scanning ? 'scanning' : totpEnabled ? 'enabled' : 'idle'

  const revokeSessionMutation = useMutation({
    mutationFn: (sessionId: string) => AuthApi.revokeSession(sessionId),
    onSuccess: async () => {
      setError(null)
      setSuccess('Sessão encerrada.')
      await queryClient.invalidateQueries({ queryKey: queryKeys.auth.sessions })
    },
    onError: (err) => {
      setError(humanizeError(err, 'Não foi possível encerrar a sessão.'))
    },
  })

  const revokeOthersMutation = useMutation({
    mutationFn: () => AuthApi.revokeOtherSessions(),
    onSuccess: async (out) => {
      setConfirmRevokeOthers(false)
      setError(null)
      setSuccess(`${out.revoked} outra(s) sessão(ões) encerrada(s).`)
      await queryClient.invalidateQueries({ queryKey: queryKeys.auth.sessions })
    },
    onError: (err) => {
      setConfirmRevokeOthers(false)
      setError(humanizeError(err, 'Não foi possível encerrar as outras sessões.'))
    },
  })

  async function startTotp(currentPwd?: string) {
    setError(null)
    setSuccess(null)
    setBusy(true)
    try {
      const body = currentPwd ? { current_password: currentPwd } : undefined
      const { secret: s, otpauth_uri } = await TwoFactorApi.totpSetup(body)
      setSecret(s)
      const dataUrl = await QRCode.toDataURL(otpauth_uri, { width: 240 })
      setQrDataUrl(dataUrl)
      setScanning(true)
    } catch (err) {
      setError(humanizeError(err))
    } finally {
      setBusy(false)
    }
  }

  async function confirmTotp(e: FormEvent) {
    e.preventDefault()
    if (busy) return
    setError(null)
    setSuccess(null)
    setBusy(true)
    try {
      const out = await TwoFactorApi.totpConfirm(code)
      if (!out.enabled) {
        setError('Código inválido ou expirado.')
        return
      }
      setRecoveryCodes(out.recovery_codes)
      setCopyStatus('idle')
      setSavedCodes(false)
      setScanning(false)
      setCode('')
      setSuccess('2FA ativado. Guarde os códigos de recuperação abaixo.')
      await queryClient.invalidateQueries({ queryKey: queryKeys.twofa.status })
    } catch (err) {
      if (err instanceof ApiError && [400, 401, 422].includes(err.status)) {
        setError('Código inválido ou expirado.')
      } else {
        setError(humanizeError(err))
      }
    } finally {
      setBusy(false)
    }
  }

  async function handleStepUpConfirm(password: string) {
    if (!stepUpAction || stepUpBusy) return
    setStepUpError(null)
    setError(null)
    setSuccess(null)
    setStepUpBusy(true)
    try {
      if (stepUpAction.kind === 'totp-disable') {
        await TwoFactorApi.totpDisable({ current_password: password })
        setRecoveryCodes([])
        setCode('')
        setScanning(false)
        setSuccess('Autenticador TOTP desativado.')
        await queryClient.invalidateQueries({ queryKey: queryKeys.twofa.status })
      } else if (stepUpAction.kind === 'totp-regenerate') {
        const out = await TwoFactorApi.totpRegenerateRecoveryCodes({ current_password: password })
        setRecoveryCodes(out.recovery_codes)
        setCopyStatus('idle')
        setSavedCodes(false)
        setSuccess('Novos códigos de recuperação gerados. Os anteriores foram invalidados.')
        await queryClient.invalidateQueries({ queryKey: queryKeys.twofa.status })
      } else if (stepUpAction.kind === 'totp-reconfigure') {
        await startTotp(password)
      } else if (stepUpAction.kind === 'passkey-delete') {
        await AuthApi.reauth({ current_password: password })
        await TwoFactorApi.passkeyDelete(stepUpAction.id)
        setSuccess('Passkey removida.')
        await queryClient.invalidateQueries({ queryKey: queryKeys.twofa.status })
      } else if (stepUpAction.kind === 'delete-account') {
        if (!user) return
        await AuthApi.reauth({ current_password: password })
        await UsersApi.delete(user.id)
        setStepUpAction(null)
        await logout()
        navigate('/login', { replace: true })
        return
      }
      setStepUpAction(null)
    } catch (err) {
      setStepUpError(humanizeError(err, 'Senha incorreta ou operação não autorizada.'))
    } finally {
      setStepUpBusy(false)
    }
  }

  async function registerPasskey() {
    if (busy) return
    setError(null)
    setSuccess(null)
    setBusy(true)
    try {
      const { options, challenge } = await TwoFactorApi.passkeyRegisterOptions()
      const credential = await navigator.credentials.create({
        publicKey: toRegistrationOptions(options),
      })

      if (!(credential instanceof PublicKeyCredential)) {
        setError('Registro cancelado.')
        return
      }

      const resp = credential.response
      if (!(resp instanceof AuthenticatorAttestationResponse)) {
        setError('Resposta inesperada do autenticador.')
        return
      }

      const payload: PasskeyRegisterIn = {
        challenge,
        name: passkeyName.trim() ? passkeyName.trim() : undefined,
        credential: {
          id: credential.id,
          rawId: bytesToBase64Url(credential.rawId),
          type: 'public-key',
          response: {
            clientDataJSON: bytesToBase64Url(resp.clientDataJSON),
            attestationObject: bytesToBase64Url(resp.attestationObject),
            transports: resp.getTransports?.(),
          },
        },
      }
      await TwoFactorApi.passkeyRegisterVerify(payload)
      setPasskeyName('')
      setSuccess('Passkey registrada. Use-a no login direto ou como segundo fator.')
      await queryClient.invalidateQueries({ queryKey: queryKeys.twofa.status })
    } catch (err) {
      if (err instanceof DOMException && err.name === 'NotAllowedError') {
        setError('Registro cancelado pelo usuário.')
      } else {
        setError(humanizeError(err, 'Não foi possível registrar a passkey.'))
      }
    } finally {
      setBusy(false)
    }
  }

  async function handleChangePassword(e: FormEvent) {
    e.preventDefault()
    if (pwdBusy) return
    setPwdError(null)
    setPwdSuccess(null)
    const nistErr = validateNistPasswordClient(newPassword, user?.email)
    if (nistErr) {
      setPwdError(nistErr)
      return
    }
    if (newPassword !== confirmNewPassword) {
      setPwdError('A confirmação de senha não coincide com a nova senha.')
      return
    }
    setPwdBusy(true)
    try {
      await AuthApi.changePassword({
        current_password: currentPassword,
        new_password: newPassword,
      })
      setCurrentPassword('')
      setNewPassword('')
      setConfirmNewPassword('')
      setPwdSuccess('Senha alterada com sucesso.')
      await queryClient.invalidateQueries({ queryKey: queryKeys.auth.sessions })
    } catch (err) {
      setPwdError(humanizeError(err, 'Senha atual incorreta.'))
    } finally {
      setPwdBusy(false)
    }
  }

  async function handleExportMyData() {
    if (exportBusy) return
    setError(null)
    setSuccess(null)
    setExportBusy(true)
    try {
      const data = await UsersApi.exportMe()
      const blob = new Blob([JSON.stringify(data, null, 2)], {
        type: 'application/json;charset=utf-8',
      })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = 'meus-dados-lgpd.json'
      link.click()
      URL.revokeObjectURL(url)
      setSuccess('Seus dados pessoais foram exportados.')
    } catch (err) {
      setError(humanizeError(err, 'Não foi possível exportar seus dados.'))
    } finally {
      setExportBusy(false)
    }
  }

  async function copyRecoveryCodes() {
    try {
      await navigator.clipboard.writeText(recoveryCodes.join('\n'))
      setCopyStatus('copied')
    } catch {
      setCopyStatus('failed')
    }
  }

  function downloadRecoveryCodes() {
    const appName = appConfigQuery.data?.app_name ?? 'Aplicação'
    const content = [
      `Códigos de recuperação — ${appName}`,
      '',
      ...recoveryCodes,
      '',
      'Cada código serve uma única vez.',
    ].join('\n')
    const blob = new Blob([content], { type: 'text/plain;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = 'codigos-de-recuperacao.txt'
    link.click()
    URL.revokeObjectURL(url)
  }

  const stepUpMeta = (() => {
    if (!stepUpAction) {
      return { title: '', description: '', confirmLabel: 'Confirmar' }
    }
    if (stepUpAction.kind === 'totp-disable') {
      return {
        title: 'Desativar autenticador TOTP',
        description: 'Confirme sua senha atual para remover a exigência de TOTP da sua conta.',
        confirmLabel: 'Desativar TOTP',
      }
    }
    if (stepUpAction.kind === 'totp-regenerate') {
      return {
        title: 'Gerar novos códigos de recuperação',
        description:
          'Todos os códigos de recuperação atuais serão invalidados após confirmar sua senha.',
        confirmLabel: 'Gerar novos códigos',
      }
    }
    if (stepUpAction.kind === 'totp-reconfigure') {
      return {
        title: 'Reconfigurar autenticador TOTP',
        description: 'Confirme sua senha atual para gerar um novo segredo TOTP.',
        confirmLabel: 'Continuar',
      }
    }
    if (stepUpAction.kind === 'delete-account') {
      return {
        title: 'Excluir sua conta permanentemente',
        description:
          'Esta ação remove permanentemente seus dados pessoais e encerra todas as sessões. Confirme sua senha atual para prosseguir.',
        confirmLabel: 'Excluir permanentemente',
      }
    }
    return {
      title: 'Remover passkey',
      description: `Confirme sua senha atual para remover "${stepUpAction.name}".`,
      confirmLabel: 'Remover passkey',
    }
  })()

  const otherSessionsCount = sessions.filter((s) => !s.is_current).length

  return (
    <main className="mx-auto max-w-2xl space-y-8 p-4 sm:p-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold sm:text-2xl">Segurança</h1>
          <p className="text-sm text-slate-500">Adicione uma segunda camada além da senha.</p>
        </div>
        <Link to="/dashboard" className="btn-ghost">
          ← Dashboard
        </Link>
      </header>

      <section className="card space-y-4">
        <header className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-semibold">Autenticador (TOTP)</h2>
          {(stage === 'enabled' || totpEnabled) && <Badge variant="success">Ativado ✓</Badge>}
        </header>

        {stage === 'idle' && (
          <button
            type="button"
            onClick={() => void startTotp()}
            disabled={busy}
            className="btn-primary w-full sm:w-auto"
          >
            {busy ? 'Gerando…' : 'Configurar TOTP'}
          </button>
        )}

        {stage === 'scanning' && (
          <div className="space-y-4">
            <p className="text-sm text-slate-600">
              Escaneie o QR no app (Google Authenticator, 1Password, etc).
            </p>
            <div className="flex flex-col items-center gap-3">
              {qrDataUrl && (
                <img
                  src={qrDataUrl}
                  alt="QR code para configurar o autenticador"
                  width={240}
                  height={240}
                  className="h-auto w-full max-w-[240px] rounded border"
                />
              )}
              <details className="w-full text-xs text-slate-500">
                <summary className="min-h-12 cursor-pointer py-3">
                  Não consegue escanear? Digite manualmente.
                </summary>
                <code className="mt-2 block break-all rounded bg-slate-100 p-2">{secret}</code>
              </details>
            </div>
            <form onSubmit={confirmTotp} className="flex flex-col gap-2 sm:flex-row">
              <div className="space-y-1 sm:flex-1">
                <label htmlFor="totp-code" className="block text-sm text-slate-700">
                  Código de verificação
                </label>
                <input
                  id="totp-code"
                  type="text"
                  inputMode="numeric"
                  pattern="[0-9]{6}"
                  maxLength={6}
                  autoComplete="one-time-code"
                  placeholder="123456"
                  required
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  aria-invalid={error !== null}
                  aria-describedby={error ? 'totp-code-hint page-error' : 'totp-code-hint'}
                  className="input"
                />
                <p id="totp-code-hint" className="text-xs text-slate-500">
                  Digite o código de 6 dígitos gerado pelo app.
                </p>
              </div>
              <button
                type="submit"
                disabled={busy || code.length !== 6}
                className="btn-primary self-end sm:self-auto"
              >
                Ativar
              </button>
            </form>
          </div>
        )}

        {stage === 'enabled' && (
          <div className="space-y-4">
            <p className="text-sm text-slate-600">
              Códigos de recuperação disponíveis:{' '}
              <span className="font-semibold text-slate-900">{recoveryRemaining}</span>
            </p>

            {recoveryCodes.length > 0 && (
              <div className="space-y-3">
                <p className="text-sm text-slate-600">
                  Estes códigos serão exibidos apenas uma vez. Baixe ou copie antes de sair desta
                  página. Cada um serve uma única vez.
                </p>
                <p className="text-sm font-medium">Seus códigos de recuperação</p>
                <pre className="grid grid-cols-1 gap-1 rounded bg-slate-100 p-3 font-mono text-xs sm:grid-cols-2">
                  {recoveryCodes.map((c) => (
                    <code key={c} className="break-all">
                      {c}
                    </code>
                  ))}
                </pre>
                <div className="flex flex-col gap-2 sm:flex-row">
                  <button
                    type="button"
                    onClick={() => void copyRecoveryCodes()}
                    className="btn-ghost w-full sm:w-auto"
                  >
                    Copiar códigos
                  </button>
                  <button
                    type="button"
                    onClick={downloadRecoveryCodes}
                    className="btn-ghost w-full sm:w-auto"
                  >
                    Baixar .txt
                  </button>
                </div>
                {copyStatus === 'copied' && <Alert variant="success">Códigos copiados.</Alert>}
                {copyStatus === 'failed' && (
                  <Alert variant="error">Não foi possível copiar. Use “Baixar .txt”.</Alert>
                )}
                <label className="flex min-h-12 items-center gap-2 text-sm text-slate-700">
                  <input
                    type="checkbox"
                    checked={savedCodes}
                    onChange={(e) => setSavedCodes(e.target.checked)}
                    className="h-5 w-5 rounded border-slate-300"
                  />
                  <span>Salvei os códigos em um local seguro.</span>
                </label>
                {savedCodes && (
                  <Alert variant="success">Tudo certo. Você pode fechar esta página.</Alert>
                )}
              </div>
            )}

            <div className="flex flex-wrap gap-2 pt-2">
              <button
                type="button"
                onClick={() => {
                  setStepUpError(null)
                  setStepUpAction({ kind: 'totp-regenerate' })
                }}
                disabled={busy}
                className="btn-ghost"
              >
                Gerar novos códigos
              </button>
              <button
                type="button"
                onClick={() => {
                  setStepUpError(null)
                  setStepUpAction({ kind: 'totp-reconfigure' })
                }}
                disabled={busy}
                className="btn-ghost"
              >
                Reconfigurar TOTP
              </button>
              <button
                type="button"
                onClick={() => {
                  setStepUpError(null)
                  setStepUpAction({ kind: 'totp-disable' })
                }}
                disabled={busy}
                className="btn-ghost text-red-600 hover:bg-red-50"
              >
                Desativar TOTP
              </button>
            </div>
          </div>
        )}
      </section>

      <section className="card space-y-4">
        <header>
          <h2 className="text-base font-semibold">Passkey (sem senha)</h2>
          <p className="text-xs text-slate-500">
            Use sua digital, face ou chave física para entrar direto ou como segundo fator.
          </p>
        </header>

        {passkeys.length > 0 && (
          <ul className="divide-y divide-slate-200 rounded-md border border-slate-200">
            {passkeys.map((pk) => (
              <li
                key={pk.id}
                className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm"
              >
                <div>
                  <p className="font-medium text-slate-800">{pk.name}</p>
                  <p className="text-xs text-slate-500">
                    Criada em {new Date(pk.created_at).toLocaleDateString('pt-BR')}
                    {pk.last_used_at
                      ? ` · Último uso: ${new Date(pk.last_used_at).toLocaleString('pt-BR')}`
                      : ' · Nunca usada'}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => {
                    setStepUpError(null)
                    setStepUpAction({ kind: 'passkey-delete', id: pk.id, name: pk.name })
                  }}
                  disabled={busy}
                  className="btn-ghost text-xs text-red-600 hover:bg-red-50"
                >
                  Remover
                </button>
              </li>
            ))}
          </ul>
        )}

        <div className="flex flex-col gap-2 sm:flex-row">
          <input
            type="text"
            placeholder="Nome do dispositivo (ex.: MacBook, iPhone)"
            maxLength={100}
            value={passkeyName}
            onChange={(e) => setPasskeyName(e.target.value)}
            aria-label="Nome da passkey"
            className="input sm:flex-1"
          />
          <button
            type="button"
            onClick={() => void registerPasskey()}
            disabled={busy}
            className="btn-primary w-full sm:w-auto"
          >
            {busy ? 'Aguardando autenticador…' : 'Registrar passkey'}
          </button>
        </div>
      </section>

      <section className="card space-y-4">
        <header className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold">Sessões ativas</h2>
            <p className="text-xs text-slate-500">Dispositivos com sessão ativa na sua conta.</p>
          </div>
          {otherSessionsCount > 0 && (
            <button
              type="button"
              disabled={revokeOthersMutation.isPending}
              onClick={() => setConfirmRevokeOthers(true)}
              className="btn-ghost text-xs text-red-600 hover:bg-red-50"
            >
              Encerrar outras sessões
            </button>
          )}
        </header>

        {sessionsQuery.isLoading ? (
          <p role="status" className="text-sm text-slate-500">
            Carregando sessões…
          </p>
        ) : sessions.length === 0 ? (
          <p className="text-sm text-slate-500">Nenhuma sessão ativa listada.</p>
        ) : (
          <ul className="divide-y divide-slate-200 rounded-md border border-slate-200">
            {sessions.map((s) => (
              <li
                key={s.id}
                className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm"
              >
                <div className="min-w-0 flex-1 space-y-0.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="truncate font-medium text-slate-800">
                      {s.user_agent || 'Navegador desconhecido'}
                    </span>
                    {s.is_current && <Badge variant="brand">Atual</Badge>}
                  </div>
                  <p className="text-xs text-slate-500">
                    IP: {s.ip ?? '—'} · Última atividade:{' '}
                    {new Date(s.last_seen).toLocaleString('pt-BR')}
                  </p>
                </div>
                {!s.is_current && (
                  <button
                    type="button"
                    disabled={revokeSessionMutation.isPending}
                    onClick={() => revokeSessionMutation.mutate(s.id)}
                    className="btn-ghost text-xs text-red-600 hover:bg-red-50"
                  >
                    Revogar
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {success && <Alert variant="success">{success}</Alert>}
      {error && (
        <div id="page-error">
          <Alert variant="error">{error}</Alert>
        </div>
      )}

      <section className="card space-y-4">
        <header>
          <h2 className="text-base font-semibold">Alterar senha</h2>
          <p className="text-xs text-slate-500">
            Ao alterar sua senha, outras sessões ativas serão desconectadas.
          </p>
        </header>
        <form onSubmit={handleChangePassword} className="space-y-3">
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
              onChange={(e) => setCurrentPassword(e.target.value)}
              className="input"
            />
          </div>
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
              onChange={(e) => setNewPassword(e.target.value)}
              className="input"
            />
            {newPassword && (
              <div className="space-y-1 pt-1" aria-live="polite">
                <div className="flex gap-1">
                  {[1, 2, 3, 4].map((bar) => {
                    const st = evaluatePasswordStrength(newPassword, user?.email)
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
                  {evaluatePasswordStrength(newPassword, user?.email).label}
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
              onChange={(e) => setConfirmNewPassword(e.target.value)}
              className="input"
            />
          </div>
          {pwdError && <Alert variant="error">{pwdError}</Alert>}
          {pwdSuccess && <Alert variant="success">{pwdSuccess}</Alert>}
          <button type="submit" disabled={pwdBusy} className="btn-primary w-full sm:w-auto">
            {pwdBusy ? 'Salvando…' : 'Atualizar senha'}
          </button>
        </form>
      </section>

      <section className="card space-y-3">
        <header>
          <h2 className="text-base font-semibold">Privacidade e dados (LGPD)</h2>
          <p className="text-xs text-slate-500">
            Baixe uma cópia estruturada em JSON dos seus dados de perfil, organizações, sessões e
            passkeys.
          </p>
        </header>
        <button
          type="button"
          onClick={() => void handleExportMyData()}
          disabled={exportBusy}
          className="btn-ghost"
        >
          {exportBusy ? 'Exportando…' : 'Exportar meus dados (JSON)'}
        </button>
      </section>

      <section className="card space-y-3 border-red-200">
        <header>
          <h2 className="text-base font-semibold text-red-700">Zona de perigo</h2>
          <p className="text-xs text-slate-500">
            Exclui permanentemente seus dados pessoais, sessões e credenciais 2FA (exige confirmação
            de senha).
          </p>
        </header>
        <button
          type="button"
          onClick={() => setStepUpAction({ kind: 'delete-account' })}
          disabled={busy || stepUpBusy}
          className="btn-ghost text-red-600 ring-red-200 hover:bg-red-50"
        >
          Excluir minha conta
        </button>
      </section>

      <PasswordConfirmModal
        open={stepUpAction !== null}
        title={stepUpMeta.title}
        description={stepUpMeta.description}
        confirmLabel={stepUpMeta.confirmLabel}
        loading={stepUpBusy}
        error={stepUpError}
        onCancel={() => {
          setStepUpError(null)
          setStepUpAction(null)
        }}
        onConfirm={handleStepUpConfirm}
      />

      <ConfirmDialog
        open={confirmRevokeOthers}
        title="Encerrar outras sessões"
        description={`Isso desconectará ${otherSessionsCount} outro(s) dispositivo(s), mantendo apenas esta sessão ativa.`}
        confirmLabel="Encerrar outras sessões"
        destructive
        loading={revokeOthersMutation.isPending}
        onCancel={() => setConfirmRevokeOthers(false)}
        onConfirm={() => revokeOthersMutation.mutate()}
      />
    </main>
  )
}
