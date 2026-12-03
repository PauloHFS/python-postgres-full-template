import { useMutation, useQueryClient } from '@tanstack/react-query'
import QRCode from 'qrcode'
import type { FormEvent } from 'react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate } from 'react-router'

import { ApiError } from '../api/client'
import { AuthApi, TwoFactorApi, UsersApi } from '../api/endpoints'
import {
  queryKeys,
  useAppConfigQuery,
  useIdentitiesQuery,
  useSessionsQuery,
  useTwoFactorStatusQuery,
} from '../api/queries'
import type { PasskeyRegisterIn } from '../api/types'
import { ConnectedAccountsSection } from '../components/security/ConnectedAccountsSection'
import { PasskeysSection } from '../components/security/PasskeysSection'
import { PasswordSection } from '../components/security/PasswordSection'
import { PrivacyDangerZone } from '../components/security/PrivacyDangerZone'
import { SessionsSection } from '../components/security/SessionsSection'
import { TotpSection } from '../components/security/TotpSection'
import { Alert } from '../components/ui/Alert'
import { ConfirmDialog } from '../components/ui/ConfirmDialog'
import { LocaleSwitcher } from '../components/ui/LocaleSwitcher'
import { PasswordConfirmModal } from '../components/ui/PasswordConfirmModal'
import { useAuth } from '../lib/auth'
import { bytesToBase64Url } from '../lib/base64'
import { humanizeError } from '../lib/errors'
import { validateNistPasswordClient } from '../lib/password'
import { toRegistrationOptions } from '../lib/webauthn'

type Stage = 'idle' | 'scanning' | 'enabled'
type CopyStatus = 'idle' | 'copied' | 'failed'
type StepUpAction =
  | { kind: 'totp-disable' }
  | { kind: 'totp-regenerate' }
  | { kind: 'totp-reconfigure' }
  | { kind: 'passkey-delete'; id: string; name: string }
  | { kind: 'identity-unlink'; id: string; provider: string }
  | { kind: 'delete-account' }
  | null

function resolveStepUpMeta(action: StepUpAction) {
  if (!action) return { title: '', description: '', confirmLabel: 'Confirmar' }
  if (action.kind === 'totp-disable') {
    return {
      title: 'Desativar autenticador TOTP',
      description: 'Confirme sua senha atual para remover a exigência de TOTP da sua conta.',
      confirmLabel: 'Desativar TOTP',
    }
  }
  if (action.kind === 'totp-regenerate') {
    return {
      title: 'Gerar novos códigos de recuperação',
      description:
        'Todos os códigos de recuperação atuais serão invalidados após confirmar sua senha.',
      confirmLabel: 'Gerar novos códigos',
    }
  }
  if (action.kind === 'totp-reconfigure') {
    return {
      title: 'Reconfigurar autenticador TOTP',
      description: 'Confirme sua senha atual para gerar um novo segredo TOTP.',
      confirmLabel: 'Continuar',
    }
  }
  if (action.kind === 'delete-account') {
    return {
      title: 'Excluir sua conta permanentemente',
      description:
        'Esta ação remove permanentemente seus dados pessoais e encerra todas as sessões. Confirme sua senha atual para prosseguir.',
      confirmLabel: 'Excluir permanentemente',
    }
  }
  if (action.kind === 'identity-unlink') {
    return {
      title: 'Desvincular conta externa',
      description: `Confirme sua senha atual para desvincular ${action.provider}.`,
      confirmLabel: 'Desvincular',
    }
  }
  return {
    title: 'Remover passkey',
    description: `Confirme sua senha atual para remover "${action.name}".`,
    confirmLabel: 'Remover passkey',
  }
}

export function Security() {
  const { t } = useTranslation()
  const { user, logout, refresh: refreshAuth } = useAuth()
  const navigate = useNavigate()
  const queryClient = useQueryClient()

  const statusQuery = useTwoFactorStatusQuery(Boolean(user))
  const sessionsQuery = useSessionsQuery(Boolean(user))
  const identitiesQuery = useIdentitiesQuery(Boolean(user))
  const appConfigQuery = useAppConfigQuery()

  const totpEnabled = statusQuery.data?.totp_enabled ?? false
  const recoveryRemaining = statusQuery.data?.recovery_codes_remaining ?? 0
  const passkeys = statusQuery.data?.passkeys ?? []
  const sessions = sessionsQuery.data ?? []
  const identities = identitiesQuery.data ?? []
  const oauthProviders = appConfigQuery.data?.oauth_providers ?? []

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

  const [stepUpAction, setStepUpAction] = useState<StepUpAction>(null)
  const [stepUpError, setStepUpError] = useState<string | null>(null)
  const [stepUpBusy, setStepUpBusy] = useState(false)
  const [confirmRevokeOthers, setConfirmRevokeOthers] = useState(false)
  const [exportBusy, setExportBusy] = useState(false)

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
      } else if (stepUpAction.kind === 'identity-unlink') {
        await AuthApi.reauth({ current_password: password })
        await AuthApi.unlinkIdentity(stepUpAction.id)
        setSuccess('Conta externa desvinculada.')
        await queryClient.invalidateQueries({ queryKey: queryKeys.auth.identities })
      } else if (stepUpAction.kind === 'delete-account') {
        if (!user) return
        await AuthApi.reauth({ current_password: password })
        await UsersApi.delete(user.id)
        setStepUpAction(null)
        await logout()
        void navigate('/login', { replace: true })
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
        current_password: user?.has_password === false ? null : currentPassword,
        new_password: newPassword,
      })
      setCurrentPassword('')
      setNewPassword('')
      setConfirmNewPassword('')
      setPwdSuccess(
        user?.has_password === false
          ? 'Senha definida com sucesso.'
          : 'Senha alterada com sucesso.',
      )
      await Promise.all([
        refreshAuth(),
        queryClient.invalidateQueries({ queryKey: queryKeys.auth.sessions }),
      ])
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

  const stepUpMeta = resolveStepUpMeta(stepUpAction)
  const otherSessionsCount = sessions.filter((s) => !s.is_current).length

  return (
    <main className="mx-auto max-w-2xl space-y-8 p-4 sm:p-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold sm:text-2xl">{t('security.title')}</h1>
          <p className="text-sm text-slate-500">{t('security.subtitle')}</p>
        </div>
        <div className="flex items-center gap-2">
          <LocaleSwitcher />
          <Link to="/dashboard" className="btn-ghost">
            {t('common.backToDashboard')}
          </Link>
        </div>
      </header>

      <TotpSection
        stage={stage}
        totpEnabled={totpEnabled}
        busy={busy}
        secret={secret}
        qrDataUrl={qrDataUrl}
        code={code}
        error={error}
        recoveryRemaining={recoveryRemaining}
        recoveryCodes={recoveryCodes}
        copyStatus={copyStatus}
        savedCodes={savedCodes}
        onCodeChange={setCode}
        onStartTotp={() => void startTotp()}
        onConfirmTotp={confirmTotp}
        onCopyCodes={() => void copyRecoveryCodes()}
        onDownloadCodes={downloadRecoveryCodes}
        onSavedCodesChange={setSavedCodes}
        onRequestRegenerate={() => {
          setStepUpError(null)
          setStepUpAction({ kind: 'totp-regenerate' })
        }}
        onRequestReconfigure={() => {
          setStepUpError(null)
          setStepUpAction({ kind: 'totp-reconfigure' })
        }}
        onRequestDisable={() => {
          setStepUpError(null)
          setStepUpAction({ kind: 'totp-disable' })
        }}
      />

      <PasskeysSection
        passkeys={passkeys}
        passkeyName={passkeyName}
        busy={busy}
        onPasskeyNameChange={setPasskeyName}
        onRegisterPasskey={() => void registerPasskey()}
        onRequestDeletePasskey={(id, name) => {
          setStepUpError(null)
          setStepUpAction({ kind: 'passkey-delete', id, name })
        }}
      />

      <SessionsSection
        sessions={sessions}
        isLoading={sessionsQuery.isLoading}
        otherSessionsCount={otherSessionsCount}
        revokePending={revokeSessionMutation.isPending}
        revokeOthersPending={revokeOthersMutation.isPending}
        onRevokeSession={(id) => revokeSessionMutation.mutate(id)}
        onRequestRevokeOthers={() => setConfirmRevokeOthers(true)}
      />

      {success && <Alert variant="success">{success}</Alert>}
      {error && (
        <div id="page-error">
          <Alert variant="error">{error}</Alert>
        </div>
      )}

      <ConnectedAccountsSection
        identities={identities}
        availableProviders={oauthProviders}
        busy={busy || stepUpBusy}
        onUnlink={(identity) => {
          setStepUpError(null)
          setError(null)
          if (user?.has_password === false) {
            void AuthApi.unlinkIdentity(identity.id)
              .then(async () => {
                setSuccess('Conta externa desvinculada.')
                await queryClient.invalidateQueries({ queryKey: queryKeys.auth.identities })
              })
              .catch((err) => {
                setError(humanizeError(err, 'Não foi possível desvincular a conta.'))
              })
            return
          }
          setStepUpAction({
            kind: 'identity-unlink',
            id: identity.id,
            provider: identity.provider,
          })
        }}
      />

      <PasswordSection
        userEmail={user?.email}
        hasPassword={user?.has_password ?? true}
        currentPassword={currentPassword}
        newPassword={newPassword}
        confirmNewPassword={confirmNewPassword}
        busy={pwdBusy}
        error={pwdError}
        success={pwdSuccess}
        onCurrentPasswordChange={setCurrentPassword}
        onNewPasswordChange={setNewPassword}
        onConfirmNewPasswordChange={setConfirmNewPassword}
        onSubmit={handleChangePassword}
      />

      <PrivacyDangerZone
        exportBusy={exportBusy}
        deleteDisabled={busy || stepUpBusy}
        onExportMyData={() => void handleExportMyData()}
        onRequestDeleteAccount={() => setStepUpAction({ kind: 'delete-account' })}
      />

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
