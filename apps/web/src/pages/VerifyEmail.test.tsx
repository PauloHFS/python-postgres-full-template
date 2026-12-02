import { QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { AuthApi } from '../api/endpoints'
import { createAppQueryClient } from '../api/queryClient'
import { AuthProvider } from '../lib/auth'
import { VerifyEmail } from './VerifyEmail'

function renderVerify(initialEntry: string) {
  const qc = createAppQueryClient()
  vi.spyOn(AuthApi, 'me').mockResolvedValue({
    id: 'user-1',
    email: 'dev@example.com',
    full_name: 'Dev',
    is_active: true,
    is_superuser: false,
    email_verified_at: null,
    active_org_id: 'org-1',
    has_password: true,
  })

  return render(
    <QueryClientProvider client={qc}>
      <AuthProvider>
        <MemoryRouter initialEntries={[initialEntry]}>
          <Routes>
            <Route path="/verify-email" element={<VerifyEmail />} />
          </Routes>
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  )
}

describe('VerifyEmail', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('mostra erro imediato quando token está ausente', () => {
    renderVerify('/verify-email')
    expect(screen.getByRole('alert')).toHaveTextContent('Token de verificação ausente ou inválido.')
  })

  it('confirma e-mail quando API retorna sucesso', async () => {
    const spy = vi.spyOn(AuthApi, 'verifyEmail').mockResolvedValue({ ok: true })
    renderVerify('/verify-email?token=abc123')

    await waitFor(() => {
      expect(spy).toHaveBeenCalledWith({ token: 'abc123' })
    })
    expect(await screen.findByText(/E-mail confirmado com sucesso/i)).toBeInTheDocument()
  })

  it('exibe mensagem de erro quando API rejeita token', async () => {
    vi.spyOn(AuthApi, 'verifyEmail').mockRejectedValue(new Error('expired'))
    renderVerify('/verify-email?token=bad-token')

    await waitFor(() => {
      expect(screen.getByRole('alert')).toBeInTheDocument()
    })
  })
})
