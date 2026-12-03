import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate } from 'react-router'

import { AuthApi, OrgsApi, TwoFactorApi, UsersApi } from '../api/endpoints'
import {
  queryKeys,
  useHealthQuery,
  useOrgsQuery,
  useTwoFactorStatusQuery,
  useUsersQuery,
} from '../api/queries'
import type { EnqueueEmailOut, PasskeyRegisterIn, UserOut } from '../api/types'
import { Alert } from '../components/ui/Alert'
import { Badge } from '../components/ui/Badge'
import { ConfirmDialog } from '../components/ui/ConfirmDialog'
import { DataTable, type DataTableColumn } from '../components/ui/DataTable'
import { LocaleSwitcher } from '../components/ui/LocaleSwitcher'
import { toast } from '../components/ui/Toaster'
import { useAuth } from '../lib/auth'
import { bytesToBase64Url } from '../lib/base64'
import { humanizeError } from '../lib/errors'
import { Can, usePermissions } from '../lib/permissions'
import { useRealtimeEvents } from '../lib/realtime'
import { toRegistrationOptions } from '../lib/webauthn'

export function Dashboard() {
  const { t } = useTranslation()
  const { user, logout, refresh: refreshAuth } = useAuth()
  useRealtimeEvents({ enabled: Boolean(user) })
  const { can, canClass, refresh: refreshPermissions } = usePermissions()
  const navigate = useNavigate()
  const queryClient = useQueryClient()

  const USERS_PAGE_SIZE = 20
  const [usersOffset, setUsersOffset] = useState(0)

  const canListUsers = canClass('list', 'user')
  const healthQuery = useHealthQuery()
  const twoFaQuery = useTwoFactorStatusQuery(Boolean(user))
  const usersQuery = useUsersQuery(Boolean(user) && canListUsers, USERS_PAGE_SIZE, usersOffset)
  const orgsQuery = useOrgsQuery(Boolean(user))

  const [enqueueError, setEnqueueError] = useState<string | null>(null)
  const [lastJob, setLastJob] = useState<EnqueueEmailOut | null>(null)

  const [usersError, setUsersError] = useState<string | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<{ id: string; email: string } | null>(null)

  const [passkeyPromptDismissed, setPasskeyPromptDismissed] = useState(false)
  const [passkeyPromptMsg, setPasskeyPromptMsg] = useState<string | null>(null)
  const [verifyFeedback, setVerifyFeedback] = useState<string | null>(null)
  const [verifyError, setVerifyError] = useState<string | null>(null)

  const enqueueMutation = useMutation({
    mutationFn: (email: string) =>
      UsersApi.enqueueEmail({
        to: email,
        subject: 'Olá do worker',
        body: 'Job de exemplo — confirme que o worker processou.',
      }),
    onSuccess: (job) => {
      setEnqueueError(null)
      setLastJob(job)
      toast.success(`Job #${job.job_id} enfileirado.`)
    },
    onError: (err) => {
      const msg = humanizeError(err, 'Sua sessão expirou. Entre novamente.')
      setEnqueueError(msg)
      toast.error(msg)
    },
  })

  const deleteUserMutation = useMutation({
    mutationFn: (targetId: string) => UsersApi.delete(targetId),
    onSuccess: async () => {
      setDeleteTarget(null)
      setUsersError(null)
      toast.success('Usuário removido.')
      await queryClient.invalidateQueries({ queryKey: queryKeys.users.all })
    },
    onError: (err) => {
      setDeleteTarget(null)
      const msg = humanizeError(err, 'Não foi possível remover o usuário.')
      setUsersError(msg)
      toast.error(msg)
    },
  })

  const resendVerifyMutation = useMutation({
    mutationFn: () => AuthApi.resendVerification(),
    onSuccess: () => {
      setVerifyError(null)
      setVerifyFeedback('Novo e-mail de confirmação enviado. Verifique sua caixa de entrada.')
    },
    onError: (err) => {
      setVerifyFeedback(null)
      setVerifyError(humanizeError(err, 'Não foi possível reenviar o e-mail de verificação.'))
    },
  })

  const switchOrgMutation = useMutation({
    mutationFn: (orgId: string) => OrgsApi.switch(orgId),
    onSuccess: async () => {
      await Promise.all([
        refreshAuth(),
        refreshPermissions(),
        queryClient.invalidateQueries({ queryKey: queryKeys.orgs.list }),
        queryClient.invalidateQueries({ queryKey: ['orgs', 'members'] }),
      ])
    },
  })

  const quickPasskeyMutation = useMutation({
    mutationFn: async () => {
      const { options, challenge } = await TwoFactorApi.passkeyRegisterOptions()
      const credential = await navigator.credentials.create({
        publicKey: toRegistrationOptions(options),
      })
      if (!(credential instanceof PublicKeyCredential)) return false
      const resp = credential.response
      if (!(resp instanceof AuthenticatorAttestationResponse)) return false
      const payload: PasskeyRegisterIn = {
        challenge,
        name: 'Acesso rápido',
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
      return true
    },
    onSuccess: async (registered) => {
      if (!registered) return
      setPasskeyPromptDismissed(true)
      setPasskeyPromptMsg('Passkey ativada com sucesso! Na próxima vez, entre com 1 clique.')
      await queryClient.invalidateQueries({ queryKey: queryKeys.twofa.status })
    },
    onError: (err) => {
      if (!(err instanceof DOMException && err.name === 'NotAllowedError')) {
        setPasskeyPromptMsg(humanizeError(err, 'Não foi possível ativar a Passkey agora.'))
      }
    },
  })

  // O RequireAuth garante a sessão; isto é só estreitamento de tipo.
  if (!user) return null

  const health = healthQuery.data ?? null
  const usersPage = usersQuery.data ?? null
  const usersList = usersPage?.items ?? []
  const usersColumns: DataTableColumn<UserOut>[] = [
    {
      key: 'email',
      header: 'E-mail',
      render: (u) => (
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium text-slate-800">{u.email}</span>
          {u.is_superuser && <Badge variant="neutral">admin</Badge>}
        </div>
      ),
    },
    {
      key: 'full_name',
      header: 'Nome',
      render: (u) => <span className="text-slate-600">{u.full_name ?? '—'}</span>,
    },
    {
      key: 'actions',
      header: 'Ações',
      className: 'text-right',
      render: (u) =>
        can('delete', 'user', { id: u.id }) && u.id !== user.id ? (
          <button
            type="button"
            onClick={() => setDeleteTarget({ id: u.id, email: u.email })}
            disabled={deleteUserMutation.isPending}
            className="btn-ghost min-h-8 px-2.5 py-1 text-xs text-red-600 hover:bg-red-50"
          >
            Remover
          </button>
        ) : null,
    },
  ]
  const orgs = orgsQuery.data ?? []
  const activeOrg =
    orgs.find((o) => o.is_active_org || o.id === user.active_org_id) ?? orgs[0] ?? null
  const showPasskeyPrompt = Boolean(
    twoFaQuery.data && twoFaQuery.data.passkeys.length === 0 && !passkeyPromptDismissed,
  )

  async function handleLogout() {
    await logout()
    void navigate('/login', { replace: true })
  }

  return (
    <main className="mx-auto max-w-3xl space-y-6 p-4 sm:p-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold sm:text-2xl">{t('nav.dashboard')}</h1>
          <p className="break-words text-sm text-slate-500">
            {t('dashboard.loggedAs', { email: user.email })}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <LocaleSwitcher />
          <button type="button" onClick={() => void handleLogout()} className="btn-ghost">
            {t('common.logout')}
          </button>
        </div>
      </header>

      {user.email_verified_at === null && (
        <Alert variant="warning" className="flex flex-wrap items-center justify-between gap-3">
          <span>Seu e-mail ainda não foi confirmado. Verifique sua caixa de entrada.</span>
          <button
            type="button"
            disabled={resendVerifyMutation.isPending}
            onClick={() => resendVerifyMutation.mutate()}
            className="btn-ghost text-xs"
          >
            {resendVerifyMutation.isPending ? 'Reenviando…' : 'Reenviar verificação'}
          </button>
        </Alert>
      )}
      {verifyFeedback && <Alert variant="success">{verifyFeedback}</Alert>}
      {verifyError && <Alert variant="error">{verifyError}</Alert>}

      {showPasskeyPrompt && (
        <section className="card space-y-3 border-brand-200 bg-brand-50/40">
          <div className="space-y-1">
            <h2 className="text-base font-semibold text-slate-900">
              Entrar sem senha da próxima vez?
            </h2>
            <p className="text-sm text-slate-600">
              Ative uma Passkey (digital, Face ID ou chave do dispositivo) para acessar sua conta em
              1 clique, com máxima proteção contra phishing.
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => quickPasskeyMutation.mutate()}
              disabled={quickPasskeyMutation.isPending}
              className="btn-primary"
            >
              {quickPasskeyMutation.isPending
                ? 'Aguardando dispositivo…'
                : 'Ativar Passkey em 1 clique'}
            </button>
            <button
              type="button"
              onClick={() => setPasskeyPromptDismissed(true)}
              className="btn-ghost"
            >
              Agora não
            </button>
          </div>
        </section>
      )}

      {passkeyPromptMsg && <Alert variant="success">{passkeyPromptMsg}</Alert>}

      <section className="card flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap gap-2">
          <Link to="/security" className="btn-ghost inline-block">
            Configurar 2FA →
          </Link>
          <Link to="/organization" className="btn-ghost inline-block">
            Organizações
          </Link>
        </div>

        {orgs.length > 0 && activeOrg && (
          <div className="flex items-center gap-2">
            <label htmlFor="workspace-select" className="text-xs font-medium text-slate-500">
              Workspace:
            </label>
            <select
              id="workspace-select"
              value={activeOrg.id}
              disabled={switchOrgMutation.isPending}
              onChange={(e) => switchOrgMutation.mutate(e.target.value)}
              className="input py-1.5 text-sm"
            >
              {orgs.map((org) => (
                <option key={org.id} value={org.id}>
                  {org.name} ({org.role})
                </option>
              ))}
            </select>
          </div>
        )}
      </section>

      <section className="card space-y-2">
        <h2 className="text-base font-semibold">Saúde do sistema</h2>
        {health ? (
          <p className="text-sm" aria-live="polite">
            API: <span className="font-medium">{health.status}</span> · DB:{' '}
            <span className="font-medium">{health.db ? 'ok' : 'down'}</span>
          </p>
        ) : healthQuery.isError ? (
          <p role="alert" className="text-sm text-red-600">
            Não foi possível verificar a saúde da API.
          </p>
        ) : (
          <p role="status" className="text-sm text-slate-500">
            checando…
          </p>
        )}
      </section>

      <Can action="create" resource="email">
        <section className="card space-y-3">
          <h2 className="text-base font-semibold">Disparar job no Postgres</h2>
          <p className="text-sm text-slate-500">
            Enfileira um <code>email.send</code> na fila do Procrastinate (Postgres). O worker
            reivindica o job com <code>SELECT … FOR UPDATE SKIP LOCKED</code>.
          </p>
          <button
            type="button"
            onClick={() => enqueueMutation.mutate(user.email)}
            disabled={enqueueMutation.isPending}
            className="btn-primary w-full sm:w-auto"
          >
            {enqueueMutation.isPending ? 'Enfileirando…' : 'Enfileirar e-mail'}
          </button>
          {enqueueError && (
            <p role="alert" className="text-sm text-red-600">
              {enqueueError}
            </p>
          )}
          {lastJob && (
            <p role="status" className="text-sm">
              Último job: <span className="font-mono">{lastJob.job_id}</span> ({lastJob.status})
            </p>
          )}
        </section>
      </Can>

      {canListUsers && (usersQuery.isPending || (usersPage && usersPage.total > 0)) && (
        <section className="card space-y-3">
          <header className="flex items-center justify-between gap-2">
            <h2 className="text-base font-semibold">Usuários cadastrados</h2>
            {usersPage && (
              <span className="text-xs text-slate-500">{usersPage.total} usuário(s)</span>
            )}
          </header>
          <DataTable
            columns={usersColumns}
            rows={usersList}
            getRowKey={(u) => u.id}
            loading={usersQuery.isPending}
            emptyTitle="Nenhum usuário encontrado"
            pagination={
              usersPage
                ? {
                    total: usersPage.total,
                    limit: usersPage.limit,
                    offset: usersPage.offset,
                    has_more: usersPage.has_more,
                    onPageChange: setUsersOffset,
                  }
                : undefined
            }
          />
          {usersError && (
            <p role="alert" className="text-sm text-red-600">
              {usersError}
            </p>
          )}
        </section>
      )}

      <ConfirmDialog
        open={deleteTarget !== null}
        title="Remover usuário"
        description={`Tem certeza que deseja remover permanentemente ${deleteTarget?.email ?? ''}?`}
        confirmLabel="Remover"
        destructive
        loading={deleteUserMutation.isPending}
        onCancel={() => setDeleteTarget(null)}
        onConfirm={() => {
          if (!deleteTarget) return
          deleteUserMutation.mutate(deleteTarget.id)
        }}
      />
    </main>
  )
}
