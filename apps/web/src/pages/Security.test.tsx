import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '../api/client'
import { AuthApi, TwoFactorApi, UsersApi } from '../api/endpoints'
import { adminPolicy, mockSession, renderWithProviders } from '../test/render'
import { Security } from './Security'

describe('Security (step-up auth)', () => {
  beforeEach(() => {
    mockSession(adminPolicy)
    vi.spyOn(TwoFactorApi, 'status').mockResolvedValue({
      totp_enabled: true,
      recovery_codes_remaining: 5,
      passkeys: [
        {
          id: 'pk-1',
          name: 'MacBook',
          created_at: '2026-01-01T00:00:00Z',
          last_used_at: null,
        },
      ],
    })
    vi.spyOn(AuthApi, 'listSessions').mockResolvedValue([])
    vi.spyOn(AuthApi, 'listIdentities').mockResolvedValue([])
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('desativar TOTP pede a senha e a envia como step-up', async () => {
    const disableSpy = vi.spyOn(TwoFactorApi, 'totpDisable').mockResolvedValue({ ok: true })
    const user = userEvent.setup()
    renderWithProviders(<Security />)

    await user.click(await screen.findByRole('button', { name: 'Desativar TOTP' }))
    expect(disableSpy).not.toHaveBeenCalled()

    const dialog = screen.getByRole('dialog')
    await user.type(within(dialog).getByLabelText('Senha atual'), 'senha-correta')
    await user.click(within(dialog).getByRole('button', { name: 'Desativar TOTP' }))

    await waitFor(() =>
      expect(disableSpy).toHaveBeenCalledWith({ current_password: 'senha-correta' }),
    )
  })

  it('senha incorreta mantém o modal aberto e mostra o erro', async () => {
    vi.spyOn(TwoFactorApi, 'totpDisable').mockRejectedValue(new ApiError(401, 'invalid'))
    const user = userEvent.setup()
    renderWithProviders(<Security />)

    await user.click(await screen.findByRole('button', { name: 'Desativar TOTP' }))
    const dialog = screen.getByRole('dialog')
    await user.type(within(dialog).getByLabelText('Senha atual'), 'errada')
    await user.click(within(dialog).getByRole('button', { name: 'Desativar TOTP' }))

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/senha incorreta/i)
  })

  it('remover passkey faz reauth e só então remove', async () => {
    const order: string[] = []
    vi.spyOn(AuthApi, 'reauth').mockImplementation(() => {
      order.push('reauth')
      return Promise.resolve({ ok: true })
    })
    const deleteSpy = vi.spyOn(TwoFactorApi, 'passkeyDelete').mockImplementation(() => {
      order.push('delete')
      return Promise.resolve()
    })
    const user = userEvent.setup()
    renderWithProviders(<Security />)

    await user.click(await screen.findByRole('button', { name: 'Remover' }))
    const dialog = screen.getByRole('dialog')
    await user.type(within(dialog).getByLabelText('Senha atual'), 'senha-correta')
    await user.click(within(dialog).getByRole('button', { name: 'Remover passkey' }))

    await waitFor(() => expect(deleteSpy).toHaveBeenCalledWith('pk-1'))
    expect(order).toEqual(['reauth', 'delete'])
  })

  it('gerar novos códigos exige a senha e exibe os códigos retornados', async () => {
    const regenSpy = vi
      .spyOn(TwoFactorApi, 'totpRegenerateRecoveryCodes')
      .mockResolvedValue({ enabled: true, recovery_codes: ['AAAA-1111', 'BBBB-2222'] })
    const user = userEvent.setup()
    renderWithProviders(<Security />)

    await user.click(await screen.findByRole('button', { name: 'Gerar novos códigos' }))
    const dialog = screen.getByRole('dialog')
    await user.type(within(dialog).getByLabelText('Senha atual'), 'senha-correta')
    await user.click(within(dialog).getByRole('button', { name: 'Gerar novos códigos' }))

    await waitFor(() =>
      expect(regenSpy).toHaveBeenCalledWith({ current_password: 'senha-correta' }),
    )
    expect(await screen.findByText('AAAA-1111')).toBeInTheDocument()
  })

  it('excluir conta exige reauth (step-up) antes de chamar DELETE /users/{id}', async () => {
    const order: string[] = []
    vi.spyOn(AuthApi, 'reauth').mockImplementation(() => {
      order.push('reauth')
      return Promise.resolve({ ok: true })
    })
    const deleteSpy = vi.spyOn(UsersApi, 'delete').mockImplementation(() => {
      order.push('delete')
      return Promise.resolve()
    })
    vi.spyOn(AuthApi, 'logout').mockResolvedValue(undefined)

    const user = userEvent.setup()
    renderWithProviders(<Security />)

    await user.click(await screen.findByRole('button', { name: 'Excluir minha conta' }))
    const dialog = screen.getByRole('dialog')
    await user.type(within(dialog).getByLabelText('Senha atual'), 'senha-correta')
    await user.click(within(dialog).getByRole('button', { name: 'Excluir permanentemente' }))

    await waitFor(() => expect(deleteSpy).toHaveBeenCalledTimes(1))
    expect(order).toEqual(['reauth', 'delete'])
  })

  it('exportar dados chama GET /users/me/export e dispara download', async () => {
    const exportSpy = vi.spyOn(UsersApi, 'exportMe').mockResolvedValue({
      exported_at: '2026-11-29T10:00:00Z',
      profile: {
        id: '00000000-0000-0000-0000-000000000001',
        email: 'admin@example.com',
        full_name: 'Admin',
        is_active: true,
        email_verified_at: null,
        totp_enabled: false,
        created_at: '2026-11-29T00:00:00Z',
      },
      organizations: [],
      sessions: [],
      passkeys: [],
      identities: [],
    })
    const createUrlSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:lgpd')
    const revokeUrlSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    const user = userEvent.setup()
    renderWithProviders(<Security />)

    await user.click(await screen.findByRole('button', { name: 'Exportar meus dados (JSON)' }))

    await waitFor(() => expect(exportSpy).toHaveBeenCalledTimes(1))
    expect(createUrlSpy).toHaveBeenCalledTimes(1)
    expect(clickSpy).toHaveBeenCalledTimes(1)
    expect(revokeUrlSpy).toHaveBeenCalledWith('blob:lgpd')
  })
})
