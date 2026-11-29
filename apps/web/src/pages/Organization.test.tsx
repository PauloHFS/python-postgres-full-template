import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { OrgsApi } from '../api/endpoints'
import type { MemberOut, OrgMembershipOut } from '../api/types'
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

describe('Organization', () => {
  beforeEach(() => {
    vi.spyOn(OrgsApi, 'list').mockResolvedValue(orgs)
    vi.spyOn(OrgsApi, 'listMembers').mockResolvedValue(members)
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

  it('owner adiciona membro com o papel escolhido', async () => {
    mockSession(adminPolicy)
    const addSpy = vi.spyOn(OrgsApi, 'addMember').mockResolvedValue({
      user_id: 'user-3',
      email: 'novo@example.com',
      full_name: null,
      role: 'admin',
      joined_at: '2026-01-04T00:00:00Z',
    })
    const user = userEvent.setup()
    renderWithProviders(<Organization />)

    await user.type(
      await screen.findByLabelText('E-mail de usuário já cadastrado'),
      'novo@example.com',
    )
    await user.selectOptions(screen.getByLabelText('Papel'), 'admin')
    await user.click(screen.getByRole('button', { name: 'Adicionar membro' }))

    await waitFor(() =>
      expect(addSpy).toHaveBeenCalledWith('org-1', { email: 'novo@example.com', role: 'admin' }),
    )
    expect(await screen.findByText(/novo@example.com adicionado/)).toBeInTheDocument()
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

  it('membro comum não vê o formulário de adicionar membro nem remover outros', async () => {
    mockSession(memberPolicy)
    renderWithProviders(<Organization />)

    expect(await screen.findByText('colega@example.com')).toBeInTheDocument()
    expect(screen.queryByLabelText('E-mail de usuário já cadastrado')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Remover' })).not.toBeInTheDocument()
  })
})
