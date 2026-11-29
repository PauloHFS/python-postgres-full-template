import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '../api/client'
import { AuthApi, TwoFactorApi } from '../api/endpoints'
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
})
