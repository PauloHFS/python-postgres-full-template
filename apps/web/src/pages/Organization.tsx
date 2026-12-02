import { useMutation, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'

import { OrgsApi } from '../api/endpoints'
import { queryKeys, useOrgMembersQuery, useOrgsQuery } from '../api/queries'
import type { MemberOut, OrgRole } from '../api/types'
import { BillingSection } from '../components/orgs/BillingSection'
import { Alert } from '../components/ui/Alert'
import { Badge } from '../components/ui/Badge'
import { ConfirmDialog } from '../components/ui/ConfirmDialog'
import { LocaleSwitcher } from '../components/ui/LocaleSwitcher'
import { useAuth } from '../lib/auth'
import { humanizeError } from '../lib/errors'
import { Can, usePermissions } from '../lib/permissions'
import { useRealtimeEvents } from '../lib/realtime'

const ROLE_LABELS: Record<OrgRole, string> = {
  owner: 'Proprietário (owner)',
  admin: 'Administrador (admin)',
  member: 'Membro (member)',
}

export function Organization() {
  const { t } = useTranslation()
  const { user, refresh: refreshAuth } = useAuth()
  useRealtimeEvents({ enabled: Boolean(user) })
  const { can, refresh: refreshPermissions } = usePermissions()
  const queryClient = useQueryClient()

  const orgsQuery = useOrgsQuery(Boolean(user))
  const orgs = orgsQuery.data ?? []
  const activeOrg =
    orgs.find((o) => o.is_active_org || o.id === user?.active_org_id) ?? orgs[0] ?? null

  const membersQuery = useOrgMembersQuery(activeOrg?.id, Boolean(activeOrg))
  const members = membersQuery.data ?? []

  const [newName, setNewName] = useState('')
  const [newSlug, setNewSlug] = useState('')
  const [editName, setEditName] = useState('')
  const [editSlug, setEditSlug] = useState('')
  const [inviteEmail, setInviteEmail] = useState('')
  const [inviteRole, setInviteRole] = useState<OrgRole>('member')
  const [feedback, setFeedback] = useState<string | null>(null)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [removeTarget, setRemoveTarget] = useState<MemberOut | null>(null)
  const [confirmDeleteOrg, setConfirmDeleteOrg] = useState(false)

  useEffect(() => {
    setEditName(activeOrg?.name ?? '')
    setEditSlug(activeOrg?.slug ?? '')
  }, [activeOrg?.name, activeOrg?.slug])

  async function syncOrgState() {
    await Promise.all([
      refreshAuth(),
      refreshPermissions(),
      queryClient.invalidateQueries({ queryKey: queryKeys.orgs.list }),
      queryClient.invalidateQueries({ queryKey: ['orgs', 'members'] }),
    ])
  }

  const switchMutation = useMutation({
    mutationFn: (orgId: string) => OrgsApi.switch(orgId),
    onSuccess: async () => {
      setErrorMsg(null)
      setFeedback('Organização ativa alterada.')
      await syncOrgState()
    },
    onError: (err) => {
      setFeedback(null)
      setErrorMsg(humanizeError(err, 'Não foi possível trocar de organização.'))
    },
  })

  const createMutation = useMutation({
    mutationFn: () =>
      OrgsApi.create({
        name: newName.trim(),
        slug: newSlug.trim() ? newSlug.trim() : null,
      }),
    onSuccess: async (created) => {
      setNewName('')
      setNewSlug('')
      setErrorMsg(null)
      await OrgsApi.switch(created.id).catch(() => undefined)
      await syncOrgState()
      setFeedback(`Organização "${created.name}" criada.`)
    },
    onError: (err) => {
      setFeedback(null)
      setErrorMsg(humanizeError(err, 'Não foi possível criar a organização.'))
    },
  })

  const updateOrgMutation = useMutation({
    mutationFn: (orgId: string) =>
      OrgsApi.update(orgId, {
        name: editName.trim() || undefined,
        slug: editSlug.trim() || undefined,
      }),
    onSuccess: async (updated) => {
      setErrorMsg(null)
      setFeedback(`Organização "${updated.name}" atualizada.`)
      await syncOrgState()
    },
    onError: (err) => {
      setFeedback(null)
      setErrorMsg(humanizeError(err, 'Não foi possível atualizar a organização.'))
    },
  })

  const deleteOrgMutation = useMutation({
    mutationFn: (orgId: string) => OrgsApi.delete(orgId),
    onSuccess: async () => {
      setConfirmDeleteOrg(false)
      setErrorMsg(null)
      setFeedback('Organização excluída.')
      await syncOrgState()
    },
    onError: (err) => {
      setConfirmDeleteOrg(false)
      setFeedback(null)
      setErrorMsg(humanizeError(err, 'Não foi possível excluir a organização.'))
    },
  })

  const inviteMemberMutation = useMutation({
    mutationFn: (orgId: string) =>
      OrgsApi.inviteMember(orgId, { email: inviteEmail.trim(), role: inviteRole }),
    onSuccess: () => {
      const targetEmail = inviteEmail.trim()
      setInviteEmail('')
      setInviteRole('member')
      setErrorMsg(null)
      setFeedback(`Convite enviado para ${targetEmail}.`)
    },
    onError: (err) => {
      setFeedback(null)
      setErrorMsg(humanizeError(err, 'Não foi possível enviar o convite.'))
    },
  })

  const roleMutation = useMutation({
    mutationFn: ({ orgId, userId, role }: { orgId: string; userId: string; role: OrgRole }) =>
      OrgsApi.updateMemberRole(orgId, userId, { role }),
    onSuccess: async () => {
      setErrorMsg(null)
      setFeedback('Papel atualizado.')
      await queryClient.invalidateQueries({ queryKey: ['orgs', 'members'] })
      await refreshPermissions()
    },
    onError: (err) => {
      setFeedback(null)
      setErrorMsg(humanizeError(err, 'Não foi possível atualizar o papel do membro.'))
    },
  })

  const removeMutation = useMutation({
    mutationFn: ({ orgId, userId }: { orgId: string; userId: string }) =>
      OrgsApi.removeMember(orgId, userId),
    onSuccess: async () => {
      setRemoveTarget(null)
      setErrorMsg(null)
      setFeedback('Membro removido da organização.')
      await queryClient.invalidateQueries({ queryKey: ['orgs', 'members'] })
      await syncOrgState()
    },
    onError: (err) => {
      setRemoveTarget(null)
      setFeedback(null)
      setErrorMsg(humanizeError(err, 'Não foi possível remover o membro.'))
    },
  })

  if (!user) return null

  function handleCreateOrg(e: FormEvent) {
    e.preventDefault()
    if (!newName.trim() || createMutation.isPending) return
    createMutation.mutate()
  }

  function handleUpdateOrg(e: FormEvent) {
    e.preventDefault()
    if (!activeOrg || updateOrgMutation.isPending) return
    if (!editName.trim() && !editSlug.trim()) return
    updateOrgMutation.mutate(activeOrg.id)
  }

  function handleInviteMember(e: FormEvent) {
    e.preventDefault()
    if (!activeOrg || !inviteEmail.trim() || inviteMemberMutation.isPending) return
    inviteMemberMutation.mutate(activeOrg.id)
  }

  return (
    <main className="mx-auto max-w-3xl space-y-6 p-4 sm:p-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold sm:text-2xl">{t('organization.title')}</h1>
          <p className="text-sm text-slate-500">{t('organization.subtitle')}</p>
        </div>
        <div className="flex items-center gap-2">
          <LocaleSwitcher />
          <Link to="/dashboard" className="btn-ghost">
            {t('common.backToDashboard')}
          </Link>
        </div>
      </header>

      {feedback && <Alert variant="success">{feedback}</Alert>}
      {errorMsg && <Alert variant="error">{errorMsg}</Alert>}

      <section className="card space-y-4">
        <header>
          <h2 className="text-base font-semibold">Suas organizações</h2>
          <p className="text-xs text-slate-500">
            As permissões de workspace refletem a organização selecionada como ativa.
          </p>
        </header>

        {orgsQuery.isLoading ? (
          <p role="status" className="text-sm text-slate-500">
            Carregando organizações…
          </p>
        ) : orgs.length === 0 ? (
          <p className="text-sm text-slate-500">Nenhuma organização vinculada à sua conta.</p>
        ) : (
          <ul className="divide-y divide-slate-200 rounded-md border border-slate-200">
            {orgs.map((org) => {
              const isActive = org.is_active_org || org.id === activeOrg?.id
              return (
                <li
                  key={org.id}
                  className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5 text-sm"
                >
                  <div className="space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium text-slate-900">{org.name}</span>
                      <Badge variant={isActive ? 'brand' : 'neutral'}>{org.role}</Badge>
                      {isActive && <Badge variant="success">Ativa</Badge>}
                    </div>
                    <p className="text-xs text-slate-500">slug: {org.slug}</p>
                  </div>
                  {!isActive && (
                    <button
                      type="button"
                      disabled={switchMutation.isPending}
                      onClick={() => switchMutation.mutate(org.id)}
                      className="btn-ghost text-xs"
                    >
                      Ativar
                    </button>
                  )}
                </li>
              )
            })}
          </ul>
        )}
      </section>

      <section className="card space-y-4">
        <h2 className="text-base font-semibold">Nova organização</h2>
        <form onSubmit={handleCreateOrg} className="grid gap-3 sm:grid-cols-2">
          <div>
            <label htmlFor="org-name" className="block text-sm text-slate-700">
              Nome
            </label>
            <input
              id="org-name"
              type="text"
              required
              minLength={2}
              maxLength={120}
              placeholder="Acme Corp"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              className="input mt-1"
            />
          </div>
          <div>
            <label htmlFor="org-slug" className="block text-sm text-slate-700">
              Slug (opcional)
            </label>
            <input
              id="org-slug"
              type="text"
              maxLength={80}
              placeholder="acme-corp"
              value={newSlug}
              onChange={(e) => setNewSlug(e.target.value)}
              className="input mt-1"
            />
          </div>
          <div className="sm:col-span-2">
            <button
              type="submit"
              disabled={createMutation.isPending || !newName.trim()}
              className="btn-primary w-full sm:w-auto"
            >
              {createMutation.isPending ? 'Criando…' : 'Criar organização'}
            </button>
          </div>
        </form>
      </section>

      {activeOrg && (
        <Can action="update" resource="organization" entity={{ org_id: activeOrg.id }}>
          <section className="card space-y-4">
            <header className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-base font-semibold">Configurações — {activeOrg.name}</h2>
              <Can action="delete" resource="organization" entity={{ org_id: activeOrg.id }}>
                <button
                  type="button"
                  disabled={deleteOrgMutation.isPending}
                  onClick={() => setConfirmDeleteOrg(true)}
                  className="btn-ghost text-xs text-red-600 hover:bg-red-50"
                >
                  Excluir organização
                </button>
              </Can>
            </header>
            <form onSubmit={handleUpdateOrg} className="grid gap-3 sm:grid-cols-2">
              <div>
                <label htmlFor="edit-org-name" className="block text-sm text-slate-700">
                  Nome da organização
                </label>
                <input
                  id="edit-org-name"
                  type="text"
                  required
                  minLength={2}
                  maxLength={120}
                  value={editName}
                  onChange={(e) => setEditName(e.target.value)}
                  className="input mt-1"
                />
              </div>
              <div>
                <label htmlFor="edit-org-slug" className="block text-sm text-slate-700">
                  Slug da organização
                </label>
                <input
                  id="edit-org-slug"
                  type="text"
                  required
                  minLength={2}
                  maxLength={60}
                  value={editSlug}
                  onChange={(e) => setEditSlug(e.target.value)}
                  className="input mt-1"
                />
              </div>
              <div className="sm:col-span-2">
                <button
                  type="submit"
                  disabled={updateOrgMutation.isPending || (!editName.trim() && !editSlug.trim())}
                  className="btn-primary w-full sm:w-auto"
                >
                  {updateOrgMutation.isPending ? 'Salvando…' : 'Salvar alterações'}
                </button>
              </div>
            </form>
          </section>
        </Can>
      )}

      {activeOrg && (
        <section className="card space-y-4">
          <header className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-base font-semibold">Membros — {activeOrg.name}</h2>
              <p className="text-xs text-slate-500">
                Papéis controlam gestão de membros (owner/admin) na organização ativa.
              </p>
            </div>
            <Badge variant="neutral">{members.length} membro(s)</Badge>
          </header>

          {membersQuery.isLoading ? (
            <p role="status" className="text-sm text-slate-500">
              Carregando membros…
            </p>
          ) : (
            <ul className="divide-y divide-slate-200 rounded-md border border-slate-200">
              {members.map((m) => {
                const isOwnerActor = activeOrg.role === 'owner'
                const canUpdateRole =
                  can('update', 'membership', {
                    org_id: activeOrg.id,
                    user_id: m.user_id,
                    role: m.role,
                  }) && m.user_id !== user.id
                const canDeleteMember = can('delete', 'membership', {
                  org_id: activeOrg.id,
                  user_id: m.user_id,
                  role: m.role,
                })
                return (
                  <li
                    key={m.user_id}
                    className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5 text-sm"
                  >
                    <div>
                      <p className="font-medium text-slate-800">
                        {m.email} {m.user_id === user.id && <Badge variant="brand">Você</Badge>}
                      </p>
                      {m.full_name && <p className="text-xs text-slate-500">{m.full_name}</p>}
                    </div>
                    <div className="flex items-center gap-2">
                      {canUpdateRole ? (
                        <select
                          aria-label={`Papel de ${m.email}`}
                          value={m.role}
                          disabled={roleMutation.isPending}
                          onChange={(e) =>
                            roleMutation.mutate({
                              orgId: activeOrg.id,
                              userId: m.user_id,
                              role: e.target.value as OrgRole,
                            })
                          }
                          className="input py-1 text-xs"
                        >
                          {isOwnerActor && <option value="owner">owner</option>}
                          <option value="admin">admin</option>
                          <option value="member">member</option>
                        </select>
                      ) : (
                        <Badge variant="neutral">{ROLE_LABELS[m.role] ?? m.role}</Badge>
                      )}
                      {canDeleteMember && (
                        <button
                          type="button"
                          disabled={removeMutation.isPending}
                          onClick={() => setRemoveTarget(m)}
                          className="btn-ghost text-xs text-red-600 hover:bg-red-50"
                        >
                          {m.user_id === user.id ? 'Sair' : 'Remover'}
                        </button>
                      )}
                    </div>
                  </li>
                )
              })}
            </ul>
          )}

          <Can action="create" resource="membership" entity={{ org_id: activeOrg.id }}>
            <form
              onSubmit={handleInviteMember}
              className="flex flex-col gap-2 border-t border-slate-200 pt-4 sm:flex-row sm:items-end"
            >
              <div className="flex-1">
                <label htmlFor="member-email" className="block text-sm text-slate-700">
                  E-mail do convidado
                </label>
                <input
                  id="member-email"
                  type="email"
                  required
                  placeholder="colega@empresa.com"
                  value={inviteEmail}
                  onChange={(e) => setInviteEmail(e.target.value)}
                  className="input mt-1"
                />
              </div>
              <div>
                <label htmlFor="member-role" className="block text-sm text-slate-700">
                  Papel
                </label>
                <select
                  id="member-role"
                  value={inviteRole}
                  onChange={(e) => setInviteRole(e.target.value as OrgRole)}
                  className="input mt-1"
                >
                  <option value="member">member</option>
                  <option value="admin">admin</option>
                  {activeOrg.role === 'owner' && <option value="owner">owner</option>}
                </select>
              </div>
              <button
                type="submit"
                disabled={inviteMemberMutation.isPending || !inviteEmail.trim()}
                className="btn-primary w-full sm:w-auto"
              >
                {inviteMemberMutation.isPending ? 'Enviando…' : 'Enviar convite'}
              </button>
            </form>
          </Can>
        </section>
      )}

      {activeOrg && (
        <Can action="read" resource="billing" entity={{ org_id: activeOrg.id }}>
          <BillingSection orgId={activeOrg.id} orgName={activeOrg.name} />
        </Can>
      )}

      <ConfirmDialog
        open={confirmDeleteOrg}
        title="Excluir organização"
        description={`Excluir permanentemente "${activeOrg?.name ?? ''}" e todos os vínculos de membros?`}
        confirmLabel="Excluir"
        destructive
        loading={deleteOrgMutation.isPending}
        onCancel={() => setConfirmDeleteOrg(false)}
        onConfirm={() => {
          if (!activeOrg) return
          deleteOrgMutation.mutate(activeOrg.id)
        }}
      />

      <ConfirmDialog
        open={removeTarget !== null}
        title={removeTarget?.user_id === user.id ? 'Sair da organização' : 'Remover membro'}
        description={
          removeTarget?.user_id === user.id
            ? `Deseja sair de ${activeOrg?.name ?? 'esta organização'}?`
            : `Remover ${removeTarget?.email ?? ''} de ${activeOrg?.name ?? 'esta organização'}?`
        }
        confirmLabel={removeTarget?.user_id === user.id ? 'Sair' : 'Remover'}
        destructive
        loading={removeMutation.isPending}
        onCancel={() => setRemoveTarget(null)}
        onConfirm={() => {
          if (!activeOrg || !removeTarget) return
          removeMutation.mutate({ orgId: activeOrg.id, userId: removeTarget.user_id })
        }}
      />
    </main>
  )
}
