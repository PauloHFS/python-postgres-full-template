import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { BillingApi, ConfigApi, OrgsApi } from '../api/endpoints'
import type { MemberOut, OrgBillingOut, OrgMembershipOut } from '../api/types'
import { adminPolicy, memberPolicy, mockSession, renderWithProviders } from '../test/render'
import { Organization } from './Organization'

const orgs: OrgMembershipOut[] = [
  {
    id: 'org-1',
    name: 'Pessoal',
    slug: 'pessoal',
    role: 'owner',
    is_active_org: true,
    created_at: '2026-01-01T00:00:00Z',
  },
  {
    id: 'org-2',
    name: 'Acme',
    slug: 'acme',
    role: 'member',
    is_active_org: false,
    created_at: '2026-01-02T00:00:00Z',
  },
]

const members: MemberOut[] = [
  {
    user_id: 'user-1',
    email: 'dev@example.com',
    full_name: 'Dev',
    role: 'owner',
    joined_at: '2026-01-01T00:00:00Z',
  },
  {
    user_id: 'user-2',
    email: 'colega@example.com',
    full_name: null,
    role: 'member',
    joined_at: '2026-01-03T00:00:00Z',
  },
]

const defaultBilling: OrgBillingOut = {
  org_id: 'org-1',
  provider: 'none',
  plan_code: 'free',
  plan_name: 'Gratuito',
  status: 'active',
  billing_type: null,
  current_period_end: null,
  cancel_at_period_end: false,
  max_members: 5,
  max_api_keys: 2,
  max_storage_bytes: 100 * 1024 * 1024,
  features: [],
  usage: {
    members: 2,
    api_keys: 0,
    storage_bytes: 0,
  },
  available_plans: [
    {
      code: 'free',
      name: 'Gratuito',
      price_brl_cents: 0,
      cycle: 'MONTHLY',
      max_members: 5,
      max_api_keys: 2,
      max_storage_bytes: 100 * 1024 * 1024,
      features: [],
    },
    {
      code: 'pro',
      name: 'Pro',
      price_brl_cents: 9900,
      cycle: 'MONTHLY',
      max_members: 25,
      max_api_keys: 20,
      max_storage_bytes: 10 * 1024 * 1024 * 1024,
      features: ['audit_export'],
    },
  ],
}

describe('Organization', () => {
  beforeEach(() => {
    vi.spyOn(OrgsApi, 'list').mockResolvedValue(orgs)
    vi.spyOn(OrgsApi, 'listMembers').mockResolvedValue(members)
    vi.spyOn(BillingApi, 'get').mockResolvedValue(defaultBilling)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('lista organizações, marca a ativa e troca de workspace', async () => {
    mockSession(adminPolicy)
    const switchSpy = vi.spyOn(OrgsApi, 'switch').mockResolvedValue({ ok: true })
    const user = userEvent.setup()
    renderWithProviders(<Organization />)

    expect(await screen.findByText('Acme')).toBeInTheDocument()
    expect(screen.getByText('Ativa')).toBeInTheDocument()

    // Só a organização inativa oferece "Ativar".
    await user.click(screen.getByRole('button', { name: 'Ativar' }))
    await waitFor(() => expect(switchSpy.mock.calls[0]?.[0]).toBe('org-2'))
  })

  it('owner envia convite para membro com o papel escolhido', async () => {
    mockSession(adminPolicy)
    const inviteSpy = vi.spyOn(OrgsApi, 'inviteMember').mockResolvedValue({ ok: true })
    const user = userEvent.setup()
    renderWithProviders(<Organization />)

    await user.type(await screen.findByLabelText('E-mail do convidado'), 'novo@example.com')
    await user.selectOptions(screen.getByLabelText('Papel'), 'admin')
    await user.click(screen.getByRole('button', { name: 'Enviar convite' }))

    await waitFor(() =>
      expect(inviteSpy).toHaveBeenCalledWith('org-1', { email: 'novo@example.com', role: 'admin' }),
    )
    expect(await screen.findByText(/Convite enviado para novo@example\.com/)).toBeInTheDocument()
  })

  it('owner pode atualizar e excluir a organização ativa', async () => {
    mockSession(adminPolicy)
    const updateSpy = vi.spyOn(OrgsApi, 'update').mockResolvedValue({
      ...orgs[0],
      name: 'Pessoal Editada',
      slug: 'pessoal-editada',
    })
    const deleteSpy = vi.spyOn(OrgsApi, 'delete').mockResolvedValue(undefined)
    const user = userEvent.setup()
    renderWithProviders(<Organization />)

    const nameInput = await screen.findByLabelText('Nome da organização')
    await user.clear(nameInput)
    await user.type(nameInput, 'Pessoal Editada')
    await user.click(screen.getByRole('button', { name: 'Salvar alterações' }))

    await waitFor(() =>
      expect(updateSpy).toHaveBeenCalledWith('org-1', {
        name: 'Pessoal Editada',
        slug: 'pessoal',
      }),
    )

    await user.click(screen.getByRole('button', { name: 'Excluir organização' }))
    const dialog = screen.getByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: 'Excluir' }))
    await waitFor(() => expect(deleteSpy).toHaveBeenCalledWith('org-1'))
  })

  it('remover membro exige confirmação no diálogo', async () => {
    mockSession(adminPolicy)
    const removeSpy = vi.spyOn(OrgsApi, 'removeMember').mockResolvedValue(undefined)
    const user = userEvent.setup()
    renderWithProviders(<Organization />)

    // O botão "Remover" da linha de colega@example.com abre o diálogo; não remove direto.
    await user.click(await screen.findByRole('button', { name: 'Remover' }))
    expect(removeSpy).not.toHaveBeenCalled()

    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText(/colega@example.com/)).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Remover' }))

    await waitFor(() => expect(removeSpy).toHaveBeenCalledWith('org-1', 'user-2'))
  })

  it('membro comum não vê o formulário de convite nem remover outros', async () => {
    mockSession(memberPolicy)
    renderWithProviders(<Organization />)

    expect(await screen.findByText('colega@example.com')).toBeInTheDocument()
    expect(screen.queryByLabelText('E-mail do convidado')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Remover' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Excluir organização' })).not.toBeInTheDocument()
    expect(screen.queryByText(/Plano e Cobrança|Plan & Billing/)).not.toBeInTheDocument()
  })

  it('exibe Plano e Cobrança com aviso quando billing externo está desabilitado', async () => {
    mockSession(adminPolicy)
    renderWithProviders(<Organization />)

    expect(await screen.findByText(/Plano e Cobrança|Plan & Billing/)).toBeInTheDocument()
    expect(
      await screen.findByText(/Pagamentos externos desabilitados|External payments disabled/),
    ).toBeInTheDocument()
    expect(screen.getByText('2 / 5')).toBeInTheDocument()
  })

  it('inicia checkout Asaas quando billing está habilitado e cancela assinatura paga', async () => {
    mockSession(adminPolicy)
    vi.spyOn(ConfigApi, 'get').mockResolvedValue({
      app_name: 'App Teste',
      require_email_verification: false,
      oauth_providers: [],
      billing_enabled: true,
      billing_provider: 'asaas',
    })
    vi.spyOn(BillingApi, 'get').mockResolvedValue({
      ...defaultBilling,
      provider: 'asaas',
      plan_code: 'pro',
      plan_name: 'Pro',
      status: 'active',
      max_members: 25,
    })
    const checkoutSpy = vi.spyOn(BillingApi, 'checkout').mockResolvedValue({
      subscription_id: 'sub_asaas_1',
      invoice_url: 'https://sandbox.asaas.com/i/sub_asaas_1',
      status: 'pending',
      plan_code: 'pro',
      billing_type: 'PIX',
    })
    const cancelSpy = vi.spyOn(BillingApi, 'cancel').mockResolvedValue({
      ...defaultBilling,
      provider: 'asaas',
      plan_code: 'pro',
      plan_name: 'Pro',
      cancel_at_period_end: true,
    })

    const user = userEvent.setup()
    renderWithProviders(<Organization />)

    await user.selectOptions(await screen.findByLabelText(/Forma de pagamento/), 'PIX')
    await user.click(
      screen.getByRole('button', { name: /Assinar \/ Alterar plano|Subscribe \/ Change plan/ }),
    )

    await waitFor(() =>
      expect(checkoutSpy).toHaveBeenCalledWith('org-1', {
        plan_code: 'pro',
        billing_type: 'PIX',
        cpf_cnpj: null,
      }),
    )
    expect(await screen.findByRole('link', { name: /Abrir fatura/ })).toHaveAttribute(
      'href',
      'https://sandbox.asaas.com/i/sub_asaas_1',
    )

    await user.click(
      screen.getByRole('button', { name: /Cancelar assinatura|Cancel subscription/ }),
    )
    const dialog = screen.getByRole('dialog')
    await user.click(within(dialog).getByRole('button', { name: /Confirmar|Confirm/ }))
    await waitFor(() => expect(cancelSpy).toHaveBeenCalledWith('org-1'))
  })
})
